"""vtracer provider: speaks provider-protocol@1 (JSON-RPC 2.0, one JSON object per line on stdio).

Maps the tool-neutral contract settings (palette, curves …) to vtracer's own options.
"""
import json
import os
import re
import sys
from importlib.metadata import version

import vtracer
from PIL import ExifTags, Image, ImageOps

CURVES = {"smooth": "spline", "polygon": "polygon", "pixel": "pixel"}


def _upright(path, folder):
    """vtracer ignores the EXIF orientation tag phones write, so hand it a turned copy of a tagged photo."""
    try:
        with Image.open(path) as im:
            if im.getexif().get(ExifTags.Base.Orientation, 1) == 1:
                return path
            turned = ImageOps.exif_transpose(im)
    except (OSError, Image.DecompressionBombError):     # leave unreadable and huge files to vtracer
        return path
    copy = os.path.join(folder, "upright.png")
    (turned.convert("RGB") if turned.mode == "CMYK" else turned).save(copy)
    return copy


def _cutout(path):
    """The picture with its transparency, or None when it has none to show."""
    try:
        with Image.open(path) as im:
            if not im.has_transparency_data:
                return None
            rgba = im.convert("RGBA")
    except (OSError, Image.DecompressionBombError):
        return None
    return rgba if rgba.getchannel("A").getextrema()[0] < 255 else None


def _trace_black_and_white(source, target, config, folder):
    """In black and white vtracer also traces the colours hidden under transparent pixels, so give it paper instead."""
    cutout = _cutout(source)
    if cutout is None:
        return vtracer.convert_file(source, target, config)
    flat = os.path.join(folder, "flat.png")
    paper = Image.new("RGBA", cutout.size, "white")
    Image.alpha_composite(paper, cutout).convert("RGB").save(flat)
    vtracer.convert_file(flat, target, config)
    with open(target, encoding="utf-8") as f:
        if "<path" in f.read():
            return
    # Light artwork, such as a white logo, cannot be seen on white: trace its shape.
    alpha = cutout.getchannel("A")
    threshold = max(1, (alpha.getextrema()[1] + 1) // 2)
    alpha.point(lambda a: 0 if a >= threshold else 255).convert("RGB").save(flat)
    vtracer.convert_file(flat, target, config)


def trace(params):
    s = params.get("settings", {})
    folder = params["output_dir"]
    source = _upright(params["inputs"]["image"]["path"], folder)
    target = os.path.join(folder, "vector.svg")
    config = vtracer.Config(
        clustering="binary" if s["palette"] == "black-and-white" else "color-cluster",
        mode=CURVES[s["curves"]],
        filter_speckle=s["ignore_specks"],
        color_precision=s["color_detail"],
    )
    if s["palette"] == "black-and-white":
        _trace_black_and_white(source, target, config, folder)
    else:
        vtracer.convert_file(source, target, config)
    with open(target, encoding="utf-8") as f:
        svg = f.read()
    size = re.search(r'width="(\d+)" height="(\d+)"', svg)
    props = {"paths": svg.count("<path"), "bytes": len(svg.encode())}
    if size:
        props.update(width=int(size.group(1)), height=int(size.group(2)))
    return {"outputs": {"vector": {"path": target, "format": "svg", "props": props}}}


CAPABILITIES = {"image.vectorize.trace": trace}


def invoke(params):
    capability = params["capability"].split("@")[0]
    if capability not in CAPABILITIES:
        raise LookupError(capability)
    return CAPABILITIES[capability](params)


def describe(_params):
    return {"provider": "vtracer", "upstream_version": version("vtracer"),
            "bindings": [f"{name}@1" for name in CAPABILITIES]}


METHODS = {"describe": describe, "invoke": invoke}


def _error(request_id, code, message, fix):
    return {"jsonrpc": "2.0", "id": request_id,
            "error": {"code": -32000, "message": message, "data": {"code": code, "message": message, "fix": fix}}}


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        request = json.loads(line)
        request_id, method = request.get("id"), METHODS.get(request.get("method"))
        try:
            if method is None:
                response = _error(request_id, "protocol.unknown-method", f"unknown method {request.get('method')!r}",
                                  "use describe or invoke")
            else:
                response = {"jsonrpc": "2.0", "id": request_id, "result": method(request.get("params") or {})}
        except LookupError as exc:
            response = _error(request_id, "provider.unsupported", f"vtracer does not implement {exc}",
                              "check the bindings in machine.yaml")
        except Exception as exc:
            response = _error(request_id, "provider.failed", f"{type(exc).__name__}: {exc}",
                              "check that the input file is a valid image")
        sys.stdout.write(json.dumps(response) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
