"""scour provider: SVG minification, recoloring, and tight viewBox cropping."""
import codecs
import itertools
import json
import math
import os
import re
import sys
import xml.etree.ElementTree as ET

from scour import scour as scour_mod

_SVG_NS = "http://www.w3.org/2000/svg"
ET.register_namespace("", _SVG_NS)
ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")

_NUM_RE = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


def _channel(text, full):
    """One number of an rgb() colour, as a share of its full value from 0 to 1."""
    number = text.removesuffix("%")
    if not _NUM_RE.fullmatch(number) or not math.isfinite(float(number)):
        raise ValueError("invalid colour channel")
    share = float(number) / (100 if text.endswith("%") else full)
    return max(0.0, min(1.0, share))


def _norm_hex(val):
    """One spelling for each solid colour: red, #f00, #ff0000ff and rgb(255, 0, 0) are all #ff0000.

    Anything else, see-through colours included, keeps its own spelling.
    """
    if not val:
        return ""
    s = val.strip().lower()
    solid = scour_mod.colors.get(s, s)
    if re.fullmatch(r"#(?:[0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})", solid):
        h = solid[1:]
        if len(h) < 6:
            h = "".join(c * 2 for c in h)
        return "#" + h[:6] if h[6:] in ("", "ff") else s
    rgb = re.fullmatch(r"rgba?\(([^()]*)\)", solid)
    if rgb:
        if "," in rgb[1]:
            parts = [part.strip() for part in rgb[1].split(",")]
        else:
            channels, slash, alpha = rgb[1].partition("/")
            parts = channels.split()
            if len(parts) != 3:
                return s
            if slash:
                parts.append(alpha.strip())
        try:
            if len(parts) == 3 or (len(parts) == 4 and _channel(parts[3], 1) == 1):
                return "#" + "".join(f"{math.floor(_channel(part, 255) * 255 + 0.5):02x}" for part in parts[:3])
        except ValueError:  # not numbers, such as rgb(var(--brand))
            pass
    return s


def _recolor_value(val, src_norm, dst_hex):
    cur = _norm_hex(val)
    if not cur or cur in ("none", "transparent", "currentcolor") or cur.startswith("url("):
        return val, False
    if not src_norm or cur == src_norm:
        return dst_hex, True
    return val, False


# A colour set by a rule in a <style> block, as Illustrator and Figma write them: .cls-1{fill:#f00}
_CSS_COLOR = re.compile(r"(?<![\w-])((?:fill|stroke|stop-color)\s*:\s*)([^;{}!]*[^;{}!\s])", re.IGNORECASE)


def _is_style(elem):
    return isinstance(elem.tag, str) and elem.tag.split("}")[-1] == "style"


def _recolor_svg(svg_text, from_color, to_color):
    root = ET.fromstring(svg_text)
    src_norm = _norm_hex(from_color) if from_color else ""
    dst_hex = _norm_hex(to_color) or "#111111"
    changed = 0

    def recolor_rule(match):
        nonlocal changed
        value, did = _recolor_value(match.group(2), src_norm, dst_hex)
        changed += did
        return match.group(1) + value

    for elem in root.iter():
        if _is_style(elem):
            elem.text = _CSS_COLOR.sub(recolor_rule, elem.text or "")
        for attr in ("fill", "stroke", "stop-color"):
            if attr in elem.attrib:
                new_val, did = _recolor_value(elem.attrib[attr], src_norm, dst_hex)
                if did:
                    elem.attrib[attr] = new_val
                    changed += 1
        style = elem.attrib.get("style")
        if style:
            parts = []
            style_changed = False
            for item in style.split(";"):
                if ":" not in item:
                    if item.strip():
                        parts.append(item)
                    continue
                k, v = item.split(":", 1)
                if k.strip().lower() in ("fill", "stroke", "stop-color"):
                    new_v, did = _recolor_value(v, src_norm, dst_hex)
                    if did:
                        v = new_v
                        changed += 1
                        style_changed = True
                parts.append(f"{k.strip()}:{v.strip()}")
            if style_changed:
                elem.attrib["style"] = ";".join(parts)
    if changed == 0 and not src_norm:
        root.attrib["fill"] = dst_hex
        changed = 1
    return ET.tostring(root, encoding="unicode", xml_declaration=False), changed


def _f(val, default=0.0):
    if val is None:
        return default
    m = _NUM_RE.search(str(val))
    return float(m.group(0)) if m else default


def _arc_points(x1, y1, rx, ry, angle, large, sweep, x2, y2):
    """Endpoint of an arc, plus the leftmost/rightmost/top/bottom points it passes through."""
    rx, ry, phi = abs(rx), abs(ry), math.radians(angle)
    cos, sin = math.cos(phi), math.sin(phi)
    u = (cos * (x1 - x2) + sin * (y1 - y2)) / 2
    v = (cos * (y1 - y2) - sin * (x1 - x2)) / 2
    if not rx or not ry or not (u or v):
        return [(x2, y2)]
    grow = max(1.0, math.hypot(u / rx, v / ry))  # radii too small to reach are scaled up, as renderers do
    rx, ry = rx * grow, ry * grow
    num = (rx * ry) ** 2 - (rx * v) ** 2 - (ry * u) ** 2
    k = math.sqrt(max(0.0, num) / ((rx * v) ** 2 + (ry * u) ** 2))
    if bool(large) == bool(sweep):
        k = -k
    cu, cv = k * rx * v / ry, -k * ry * u / rx
    cx = cos * cu - sin * cv + (x1 + x2) / 2
    cy = sin * cu + cos * cv + (y1 + y2) / 2
    start = math.atan2((v - cv) / ry, (u - cu) / rx)
    span = (math.atan2((-v - cv) / ry, (-u - cu) / rx) - start) % math.tau
    if not sweep:
        span -= math.tau
    pts = []
    for t in (math.atan2(-ry * sin, rx * cos), math.atan2(ry * cos, rx * sin)):
        for t in (t, t + math.pi):
            if (t - start if sweep else start - t) % math.tau <= abs(span):
                pts.append((cx + rx * cos * math.cos(t) - ry * sin * math.sin(t),
                            cy + rx * sin * math.cos(t) + ry * cos * math.sin(t)))
    return pts + [(x2, y2)]


def _path_points(d):
    tokens = re.findall(r"[A-Za-z]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", d or "")
    pts = []
    i = 0
    cmd = ""
    cx, cy = 0.0, 0.0
    sx, sy = 0.0, 0.0
    while i < len(tokens):
        if tokens[i].isalpha():
            cmd = tokens[i]
            i += 1
            if cmd in ("Z", "z"):
                cx, cy = sx, sy
                continue
        if not cmd:
            break
        u = cmd.upper()
        rel = cmd.islower()
        try:
            if u in ("M", "L", "T"):
                x, y = float(tokens[i]), float(tokens[i + 1])
                i += 2
                cx, cy = (cx + x, cy + y) if rel else (x, y)
                if u == "M":
                    sx, sy = cx, cy
                    cmd = "l" if rel else "L"
                pts.append((cx, cy))
            elif u == "H":
                x = float(tokens[i])
                i += 1
                cx = cx + x if rel else x
                pts.append((cx, cy))
            elif u == "V":
                y = float(tokens[i])
                i += 1
                cy = cy + y if rel else y
                pts.append((cx, cy))
            elif u == "C":
                vals = [float(tokens[i + k]) for k in range(6)]
                i += 6
                for k in (0, 2, 4):
                    px, py = (cx + vals[k], cy + vals[k + 1]) if rel else (vals[k], vals[k + 1])
                    pts.append((px, py))
                cx, cy = pts[-1]
            elif u in ("S", "Q"):
                vals = [float(tokens[i + k]) for k in range(4)]
                i += 4
                for k in (0, 2):
                    px, py = (cx + vals[k], cy + vals[k + 1]) if rel else (vals[k], vals[k + 1])
                    pts.append((px, py))
                cx, cy = pts[-1]
            elif u == "A":
                for k in (3, 4):  # minified paths glue the two flags to what follows: "0 011 1"
                    flag = tokens[i + k]
                    if len(flag) > 1 and flag[0] in "01":
                        tokens[i + k:i + k + 1] = [flag[0], flag[1:]]
                rx, ry, angle, large, sweep, x, y = [float(tokens[i + k]) for k in range(7)]
                i += 7
                if rel:
                    x, y = cx + x, cy + y
                pts.extend(_arc_points(cx, cy, rx, ry, angle, large, sweep, x, y))
                cx, cy = x, y
            else:
                i += 1
        except (IndexError, ValueError):
            break
    return pts


def _transform(value):
    """A transform attribute as one (a, b, c, d, e, f) matrix."""
    total = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    for name, args in re.findall(r"(\w+)\s*\(([^)]*)\)", value or ""):
        v = [float(n) for n in _NUM_RE.findall(args)]
        if not v:
            continue
        m = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        if name == "matrix" and len(v) == 6:
            m = tuple(v)
        elif name == "translate":
            m = (1.0, 0.0, 0.0, 1.0, v[0], v[1] if len(v) > 1 else 0.0)
        elif name == "scale":
            m = (v[0], 0.0, 0.0, v[1] if len(v) > 1 else v[0], 0.0, 0.0)
        elif name == "rotate":
            cos, sin = math.cos(math.radians(v[0])), math.sin(math.radians(v[0]))
            cx, cy = v[1:3] if len(v) > 2 else (0.0, 0.0)
            m = (cos, sin, -sin, cos, cx - cos * cx + sin * cy, cy - sin * cx - cos * cy)
        elif name == "skewX":
            m = (1.0, 0.0, math.tan(math.radians(v[0])), 1.0, 0.0, 0.0)
        elif name == "skewY":
            m = (1.0, math.tan(math.radians(v[0])), 0.0, 1.0, 0.0, 0.0)
        total = _compose(total, m)
    return total


def _compose(outer, inner):
    a, b, c, d, e, f = outer
    g, h, i, j, k, l = inner
    return (a * g + c * h, b * g + d * h, a * i + c * j, b * i + d * j, a * k + c * l + e, b * k + d * l + f)


_NON_RENDERED = {"defs", "symbol", "clippath", "mask", "pattern", "marker", "lineargradient",
                 "radialgradient", "filter"}
_MAX_USES = 50_000


def _symbol_fit(symbol, use, canvas):
    """How a symbol's viewBox is scaled and aligned inside the <use> that draws it."""
    box = [float(n) for n in _NUM_RE.findall(symbol.get("viewBox") or "")]
    if len(box) != 4 or box[2] <= 0 or box[3] <= 0:
        return (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    size = []
    for name, full in zip(("width", "height"), canvas):
        value = use.get(name) or symbol.get(name) or "100%"
        size.append(full * _f(value) / 100 if value.strip().endswith("%") else _f(value))
    sx, sy = size[0] / box[2], size[1] / box[3]
    align = symbol.get("preserveAspectRatio") or "xMidYMid"
    if "none" not in align:
        sx = sy = max(sx, sy) if "slice" in align else min(sx, sy)
    x, y = (0.0 if f"{axis}Min" in align else 1.0 if f"{axis}Max" in align else 0.5 for axis in ("x", "Y"))
    return (sx, 0.0, 0.0, sy, (size[0] - box[2] * sx) * x - box[0] * sx, (size[1] - box[3] * sy) * y - box[1] * sy)


def _canvas(root):
    """The size percentages refer to: the viewBox, else the width and height."""
    box = [float(n) for n in _NUM_RE.findall(root.get("viewBox") or "")]
    return box[2:] if len(box) == 4 else (_f(root.get("width"), 100.0), _f(root.get("height"), 100.0))


def _walk(root):
    """Every element that is drawn, with its matrix. Shapes in <defs> or a <symbol> only show where a <use> draws them."""
    ids, canvas, uses = {e.get("id"): e for e in root.iter() if e.get("id")}, _canvas(root), itertools.count(1)

    def walk(elem, matrix, drawing):
        tag = elem.tag.split("}")[-1].lower()
        if tag in _NON_RENDERED:
            return
        drawing = drawing | {f"#{elem.get('id')}"}
        matrix = _compose(matrix, _transform(elem.get("transform")))
        yield elem, matrix
        for child in elem:
            yield from walk(child, matrix, drawing)
        if tag != "use":
            return
        link = (elem.get("href") or elem.get("{http://www.w3.org/1999/xlink}href") or "").strip()
        target = ids.get(link[1:]) if link.startswith("#") else None
        if target is None or link in drawing:  # a <use> that draws itself is an error renderers skip
            return
        if next(uses) > _MAX_USES:  # <use> inside <use> can double at every level
            raise ValueError(f"this SVG repeats its artwork through <use> more than {_MAX_USES} times, too many to measure")
        matrix = _compose(matrix, (1.0, 0.0, 0.0, 1.0, _f(elem.get("x")), _f(elem.get("y"))))
        if target.tag.split("}")[-1].lower() != "symbol":
            yield from walk(target, matrix, drawing)
            return
        matrix = _compose(matrix, _compose(_transform(target.get("transform")), _symbol_fit(target, elem, canvas)))
        for child in target:
            yield from walk(child, matrix, drawing | {link})

    return walk(root, (1.0, 0.0, 0.0, 1.0, 0.0, 0.0), frozenset())


def _box(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x0, y1), (x1, y1)]


def _crop_svg(svg_text, padding):
    root = ET.fromstring(svg_text)
    xs, ys = [], []
    for elem, (a, b, c, d, e, f) in _walk(root):
        tag = elem.tag.split("}")[-1].lower()
        pts = []
        if tag in ("rect", "image"):
            x, y = _f(elem.attrib.get("x")), _f(elem.attrib.get("y"))
            w, h = _f(elem.attrib.get("width")), _f(elem.attrib.get("height"))
            if w > 0 and h > 0:
                pts = _box(x, y, x + w, y + h)
        elif tag == "circle":
            cx, cy, r = _f(elem.attrib.get("cx")), _f(elem.attrib.get("cy")), _f(elem.attrib.get("r"))
            if r > 0:
                pts = _box(cx - r, cy - r, cx + r, cy + r)
        elif tag == "ellipse":
            cx, cy = _f(elem.attrib.get("cx")), _f(elem.attrib.get("cy"))
            rx, ry = _f(elem.attrib.get("rx")), _f(elem.attrib.get("ry"))
            if rx > 0 and ry > 0:
                pts = _box(cx - rx, cy - ry, cx + rx, cy + ry)
        elif tag == "line":
            pts = [(_f(elem.attrib.get("x1")), _f(elem.attrib.get("y1"))),
                   (_f(elem.attrib.get("x2")), _f(elem.attrib.get("y2")))]
        elif tag in ("polygon", "polyline"):
            nums = [float(n) for n in _NUM_RE.findall(elem.attrib.get("points", ""))]
            pts = list(zip(nums[0::2], nums[1::2]))
        elif tag == "path":
            pts = _path_points(elem.attrib.get("d", ""))
        for px, py in pts:
            xs.append(round(a * px + c * py + e, 9) + 0.0)  # no "-3e-16" after a rotate
            ys.append(round(b * px + d * py + f, 9) + 0.0)
    if xs and ys:
        min_x, max_x = min(xs) - padding, max(xs) + padding
        min_y, max_y = min(ys) - padding, max(ys) + padding
        w = max(1.0, max_x - min_x)
        h = max(1.0, max_y - min_y)
        root.attrib["viewBox"] = f"{min_x:g} {min_y:g} {w:g} {h:g}"
        root.attrib["width"] = f"{w:g}"
        root.attrib["height"] = f"{h:g}"
    return ET.tostring(root, encoding="unicode", xml_declaration=False), root.attrib.get("viewBox", "")


def _properties(svg_text):
    root = ET.fromstring(svg_text)
    if root.tag.split("}")[-1] != "svg":
        raise ValueError("not an SVG file")
    elements, colors = 0, set()
    for elem in root.iter():
        elements += 1
        values = [elem.get(k) for k in ("fill", "stroke", "stop-color")]
        for item in (elem.get("style") or "").split(";"):
            key, _, value = item.partition(":")
            if key.strip().lower() in ("fill", "stroke", "stop-color"):
                values.append(value)
        if _is_style(elem):
            values += [match[1] for match in _CSS_COLOR.findall(elem.text or "")]
        for value in values:
            color = _norm_hex(value)
            if color and color not in ("none", "transparent", "currentcolor", "inherit") and not color.startswith("url("):
                colors.add(color)
    return {"width": root.get("width"), "height": root.get("height"), "view_box": root.get("viewBox"),
            "elements": elements, "colors": len(colors), "source_format": "svg"}


def _svg_encoding(data):
    """Use the byte order mark or XML signature before consulting the declaration."""
    if data.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        return "utf-32"
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16"
    if data.startswith(b"<\0"):
        return "utf-16-le"
    if data.startswith(b"\0<"):
        return "utf-16-be"
    declared = re.match(rb"<\?xml\s[^>]*?\bencoding\s*=\s*[\"']([\w.-]+)[\"']", data)
    if declared:
        try:
            name = codecs.lookup(declared.group(1).decode("ascii")).name
        except LookupError:
            return "utf-8"
        # Only accept character sets here. Python also registers transforms such as unicode_escape.
        if name.startswith(("iso8859-", "cp", "mac-", "koi8-", "shift_jis", "euc_", "big5", "gb")):
            return name
    return "utf-8-sig"


def invoke(params):
    cap = params["capability"]
    src = params["inputs"]["vector"]["path"]
    s = params.get("settings") or {}
    out_dir = params["output_dir"]
    with open(src, "rb") as f:
        data = f.read()
    svg_text = data.decode(_svg_encoding(data), errors="replace")

    if cap == "vector.analyze.properties@1":
        props = _properties(svg_text)
        out = os.path.join(out_dir, "properties.json")
        with open(out, "w", encoding="utf-8", newline="\n") as f:
            json.dump(props, f, indent=2)
        return {"outputs": {"properties": {"path": out, "format": "json", "props": props}}}

    if cap == "vector.svg.optimize@1":
        opts = scour_mod.generateDefaultOptions()
        opts.digits = int(s.get("precision", 4))
        opts.strip_comments = bool(s.get("strip_comments", True))
        opts.remove_metadata = True
        opts.strip_ids = False
        opts.shorten_ids = bool(s.get("shorten_ids", False))
        opts.enable_viewboxing = True
        opts.indent_type = "none"
        opts.newlines = False
        optimized = scour_mod.scourString(svg_text, options=opts)
        out = os.path.join(out_dir, "optimized.svg")
        with open(out, "w", encoding="utf-8", newline="\n") as f:
            f.write(optimized)
        return {"outputs": {"vector": {"path": out, "format": "svg",
                                       "props": {"bytes_in": len(data),
                                                 "bytes_out": os.path.getsize(out)}}}}

    if cap == "vector.svg.recolor@1":
        out_svg, count = _recolor_svg(svg_text, str(s.get("from_color", "")), str(s.get("to_color", "#111111")))
        out = os.path.join(out_dir, "recolored.svg")
        with open(out, "w", encoding="utf-8", newline="\n") as f:
            f.write(out_svg)
        return {"outputs": {"vector": {"path": out, "format": "svg", "props": {"replaced": count}}}}

    if cap == "vector.svg.crop-to-content@1":
        out_svg, vb = _crop_svg(svg_text, float(s.get("padding", 0.0)))
        out = os.path.join(out_dir, "cropped.svg")
        with open(out, "w", encoding="utf-8", newline="\n") as f:
            f.write(out_svg)
        return {"outputs": {"vector": {"path": out, "format": "svg", "props": {"viewBox": vb}}}}

    raise ValueError(f"unsupported capability: {cap}")


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        req = json.loads(line)
        rid = req.get("id")
        try:
            method = req.get("method")
            if method == "describe":
                res = {"provider": 'scour', "upstream_version": '0.38.2', "bindings": ['vector.svg.optimize@1', 'vector.svg.recolor@1', 'vector.svg.crop-to-content@1', 'vector.analyze.properties@1']}
            elif method == "invoke":
                res = invoke(req.get("params") or {})
            elif method == "shutdown":
                sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {"ok": True}}) + "\n")
                sys.stdout.flush()
                return
            else:
                raise ValueError(f"unknown method: {method}")
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid, "result": res}) + "\n")
        except Exception as exc:
            err = {"code": -32000, "message": str(exc),
                   "data": {"code": "scour.failed", "message": str(exc), "fix": ""}}
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid, "error": err}) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
