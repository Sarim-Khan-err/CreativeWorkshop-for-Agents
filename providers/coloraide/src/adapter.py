"""ColorAide provider: speaks provider-protocol@1 (JSON-RPC 2.0, one JSON object per line on stdio).

This file is the whole adapter. It knows ColorAide and the protocol; it knows nothing about
the rest of CreativeWorkshop.
"""
import json
import math
import os
import re
import sys
import xml.etree.ElementTree as ET

import coloraide
from coloraide import Color

PROVIDER = "coloraide"


# ---------------------------------------------------------------- helpers

def _read_json(path):
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def _color(text):
    """A colour as people paste it: with spaces around it, or a hex code without its #."""
    text = text.strip()
    bare = re.fullmatch(r"(?:[0-9a-fA-F]{3,4}){1,2}", text)
    return Color("#" + text if bare else text)


def _read_gpl(path):
    """The palette file of GIMP, Inkscape and Krita: red, green, blue and an optional name on each line."""
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        lines = f.read().splitlines()
    if not lines or not lines[0].startswith("GIMP Palette"):
        return None
    rows = [re.match(r"\s*(\d+)\s+(\d+)\s+(\d+)(?:\s+(.*\S))?", line) for line in lines[1:]]
    return [{"rgb": [int(row[n]) for n in (1, 2, 3)], **({"name": row[4]} if row[4] else {})} for row in rows if row]


def _write_json(output_dir, name, payload, props):
    path = os.path.join(output_dir, f"{name}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
        f.write("\n")
    return {"path": path, "format": "json", "props": props}


def _color_string(payload, key="color"):
    if isinstance(payload, str):
        return payload
    if isinstance(payload, dict) and isinstance(payload.get(key), str):
        return payload[key]
    raise ValueError(f"expected a colour string or a JSON object with a string {key!r} field")


def _to_srgb(color, mapping="oklch-chroma"):
    # fit() maps into the sRGB gamut but may leave the colour in its current space,
    # so convert afterwards before reading the sRGB channels.
    return color.clone().fit("srgb", method=mapping).convert("srgb")


def _rgb8(srgb):
    channels = [max(0.0, min(1.0, float(v))) for v in srgb.coords(nans=False)[:3]]
    return [int(round(v * 255)) for v in channels]


def _hex(rgb):
    return "#" + "".join(f"{v:02x}" for v in rgb)


def _swatch(color, mapping="oklch-chroma", source=None):
    srgb = _to_srgb(color, mapping)
    rgb = _rgb8(srgb)
    swatch = {"hex": _hex(rgb), "rgb": rgb}
    if isinstance(source, dict):
        for keep in ("name", "share"):
            if keep in source:
                swatch[keep] = source[keep]
    if color.alpha() < 1.0:
        swatch["alpha"] = round(float(color.alpha()), 4)
    return swatch


def _channel(value, maximum):
    number = float(value)
    if isinstance(value, bool) or not math.isfinite(number):
        raise ValueError("palette RGB and alpha channels must be finite numbers")
    return max(0.0, min(maximum, number)) / maximum


def _swatch_color(item):
    if isinstance(item, str):
        return _color(item), None
    if not isinstance(item, dict):
        raise ValueError("palette colours must be strings or objects with hex or rgb")
    if isinstance(item.get("hex"), str):
        color = _color(item["hex"])
    elif isinstance(item.get("rgb"), list) and len(item["rgb"]) == 3:
        color = Color("srgb", [_channel(v, 255.0) for v in item["rgb"]])
    else:
        raise ValueError("palette colours need a 'hex' or a three-number 'rgb' field")
    if "alpha" in item:
        color = color.set("alpha", _channel(item["alpha"], 1.0))
    return color, item


def _load_palette(path):
    items = _read_gpl(path)
    if items is None:
        payload = _read_json(path)
        items = payload.get("colors") if isinstance(payload, dict) else None
    if not isinstance(items, list) or not items:
        raise ValueError("palette must contain a non-empty 'colors' list")
    return [_swatch_color(item) for item in items]


def _write_palette(output_dir, swatches, extra_props=None):
    payload = {"colors": swatches, "count": len(swatches)}
    path = os.path.join(output_dir, "palette.palette")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
        f.write("\n")
    props = {"count": len(swatches), "colors": [s["hex"] for s in swatches]}
    if extra_props:
        props.update(extra_props)
    return {"path": path, "format": "palette", "props": props}


# ---------------------------------------------------------------- capabilities

def convert_values(params):
    s = params["settings"]
    text = _color_string(_read_json(params["inputs"]["color"]["path"]))
    source = _color(text)
    target = source.convert(s["space"])
    names = Color.CS_MAP[s["space"]].channels
    values = dict(zip(names, target.coords(nans=False)))
    values["alpha"] = target.alpha(nans=False)
    srgb = _to_srgb(source, s["mapping"])
    rgb = _rgb8(srgb)
    report = {
        "input": text,
        "space": s["space"],
        "values": values,
        "css": target.to_string(fit=s["mapping"]),
        "hex": _hex(rgb),
        "rgb": rgb,
        "in_srgb_gamut": source.in_gamut("srgb"),
    }
    out = _write_json(params["output_dir"], "converted", report,
                      {"space": s["space"], "hex": report["hex"]})
    return {"outputs": {"converted": out}}


def accessibility_contrast(params):
    payload = _read_json(params["inputs"]["colors"]["path"])
    if not isinstance(payload, dict):
        raise ValueError("expected a JSON object with foreground and background colours")
    foreground, background = payload.get("foreground"), payload.get("background")
    if not isinstance(foreground, str) or not isinstance(background, str):
        raise ValueError("contrast JSON needs string 'foreground' and 'background' fields")
    front, back = _color(foreground), _color(background)
    if back.alpha(nans=False) < 1:
        raise ValueError("the background is see-through, so its contrast depends on what is behind it. "
                         "Give the solid colour that people see")
    ratio = Color.layer([front, back]).contrast(back)
    passes = {
        "aa_normal": ratio >= 4.5,
        "aa_large": ratio >= 3.0,
        "aaa_normal": ratio >= 7.0,
        "aaa_large": ratio >= 4.5,
    }
    report = {"foreground": foreground, "background": background,
              "ratio": math.floor(ratio * 100 + 1e-9) / 100, "passes": passes}
    out = _write_json(params["output_dir"], "contrast", report,
                      {"ratio": report["ratio"], "aa_normal": passes["aa_normal"],
                       "aaa_normal": passes["aaa_normal"]})
    return {"outputs": {"report": out}}


def accessibility_simulate_cvd(params):
    s = params["settings"]
    entries = _load_palette(params["inputs"]["palette"]["path"])
    swatches = []
    for color, item in entries:
        changed = color.filter(s["condition"], s["amount"], method=s["method"])
        swatches.append(_swatch(changed, source=item))
    out = _write_palette(params["output_dir"], swatches, {"condition": s["condition"]})
    return {"outputs": {"palette": out}}


def palette_harmony(params):
    s = params["settings"]
    text = _color_string(_read_json(params["inputs"]["color"]["path"]))
    base = _color(text)
    options = {"count": s["count"]} if s["harmony"] == "mono" else {}
    colors = base.harmony(s["harmony"], space=s["space"], **options)
    swatches = [_swatch(color) for color in colors]
    out = _write_palette(params["output_dir"], swatches, {"harmony": s["harmony"]})
    return {"outputs": {"palette": out}}


def palette_scale(params):
    s = params["settings"]
    entries = _load_palette(params["inputs"]["palette"]["path"])
    if len(entries) < 2:
        raise ValueError("a palette needs at least two colours to build a scale")
    colors = [color for color, _ in entries]
    scaled = Color.steps(colors, steps=s["steps"], space=s["space"])
    swatches = [_swatch(color) for color in scaled]
    out = _write_palette(params["output_dir"], swatches, {"space": s["space"]})
    return {"outputs": {"palette": out}}


def palette_swatches(params):
    entries = _load_palette(params["inputs"]["palette"]["path"])
    size = params["settings"]["size"]
    columns = min(params["settings"]["columns"], len(entries))
    rows = (len(entries) + columns - 1) // columns
    width, height = columns * size, rows * size
    svg = ET.Element("svg", xmlns="http://www.w3.org/2000/svg", width=str(width), height=str(height),
                     viewBox=f"0 0 {width} {height}", attrib={"font-family": "DejaVu Sans Mono, Consolas, monospace"})
    ET.SubElement(svg, "title").text = f"Palette of {len(entries)} colours"
    ET.SubElement(svg, "rect", width="100%", height="100%", fill="#ffffff")
    for i, (color, item) in enumerate(entries):
        rgb = _rgb8(_to_srgb(color))
        code = _hex(rgb)
        alpha = color.alpha(nans=False)
        label = code if alpha == 1 else f"{code}{round(alpha * 255):02x}"
        visible = Color.layer([Color(code).set("alpha", alpha), "white"])
        ink = max(("#000000", "#ffffff"), key=visible.contrast)
        x, y = (i % columns) * size, (i // columns) * size
        tile = ET.SubElement(svg, "g", id=f"swatch-{i + 1}", fill=ink,
                             transform=f"translate({x} {y}) scale({size / 200})")
        ET.SubElement(tile, "rect", x="4", y="4", width="192", height="192", rx="10", fill=code,
                      stroke="#000000", attrib={"stroke-opacity": "0.1", "fill-opacity": str(alpha)})
        ET.SubElement(tile, "text", x="20", y="33", attrib={"font-size": "14"}).text = f"{i + 1:02d}"
        share = item.get("share") if item else None
        if type(share) in (int, float) and 0 <= share <= 1:
            ET.SubElement(tile, "text", x="180", y="33",
                          attrib={"font-size": "14", "text-anchor": "end"}).text = f"{share:.1%}"
        ET.SubElement(tile, "text", x="20", y="150",
                      attrib={"font-size": "30" if alpha == 1 else "26", "font-weight": "bold"}).text = label.upper()
        ET.SubElement(tile, "text", x="20", y="176",
                      attrib={"font-size": "14"}).text = f"RGB {rgb[0]} {rgb[1]} {rgb[2]}"

    path = os.path.join(params["output_dir"], "swatches.svg")
    ET.indent(svg)
    ET.ElementTree(svg).write(path, encoding="utf-8")
    props = {"width": width, "height": height, "count": len(entries), "columns": columns, "rows": rows}
    return {"outputs": {"vector": {"path": path, "format": "svg", "props": props}}}


def palette_export_tokens(params):
    entries = _load_palette(params["inputs"]["palette"]["path"])
    prefix = params["settings"]["prefix"].strip()
    if not prefix or prefix.startswith("$") or any(c in prefix for c in "{}."):
        raise ValueError("token prefix must be non-empty, cannot start with $ or contain braces or dots")
    tokens = {}
    for i, (color, item) in enumerate(entries, start=1):
        srgb = _to_srgb(color)
        value = {
            "colorSpace": "srgb",
            "components": [round(max(0.0, min(1.0, v)), 8) for v in srgb.coords(nans=False)],
            "alpha": round(srgb.alpha(nans=False), 8),
            "hex": _hex(_rgb8(srgb)),
        }
        token = {"$type": "color", "$value": value}
        if item and isinstance(item.get("name"), str) and item["name"].strip():
            token["$description"] = item["name"]
        tokens[f"{prefix}-{i}"] = token
    out = _write_json(params["output_dir"], "palette.tokens", tokens, {"count": len(tokens)})
    return {"outputs": {"tokens": out}}


CAPABILITIES = {
    "color.convert.values": convert_values,
    "color.accessibility.contrast": accessibility_contrast,
    "color.accessibility.simulate-cvd": accessibility_simulate_cvd,
    "color.palette.harmony": palette_harmony,
    "color.palette.scale": palette_scale,
    "color.palette.swatches": palette_swatches,
    "color.palette.export-tokens": palette_export_tokens,
}


def invoke(params):
    capability = params["capability"].split("@")[0]
    if capability not in CAPABILITIES:
        raise LookupError(capability)
    return CAPABILITIES[capability](params)


def describe(_params):
    return {"provider": PROVIDER, "upstream_version": coloraide.__version__,
            "bindings": [f"{name}@1" for name in CAPABILITIES]}


# ---------------------------------------------------------------- protocol loop

METHODS = {"describe": describe, "invoke": invoke}


def _error(request_id, code, message, fix):
    return {"jsonrpc": "2.0", "id": request_id,
            "error": {"code": -32000, "message": message,
                      "data": {"code": code, "message": message, "fix": fix}}}


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        request = json.loads(line)
        request_id = request.get("id")
        method = METHODS.get(request.get("method"))
        try:
            if method is None:
                response = _error(request_id, "protocol.unknown-method",
                                  f"unknown method {request.get('method')!r}", "use describe or invoke")
            else:
                response = {"jsonrpc": "2.0", "id": request_id, "result": method(request.get("params") or {})}
        except LookupError as exc:
            response = _error(request_id, "provider.unsupported",
                              f"coloraide does not implement {exc}", "check the bindings in machine.yaml")
        except Exception as exc:  # the provider must never crash the caller
            response = _error(request_id, "provider.failed", f"{type(exc).__name__}: {exc}",
                              "check that the input JSON holds valid colours and the settings are in range")
        sys.stdout.write(json.dumps(response) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
