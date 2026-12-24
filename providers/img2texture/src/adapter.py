"""img2texture provider: speaks provider-protocol@1 for creating seamless tileable textures."""
import importlib.metadata
import io
import json
import os
import sys

from PIL import Image, ImageCms, ImageOps
from img2texture import image_to_seamless

PROVIDER = "img2texture"


def _to_8bit(image):
    """Scale 16-bit grays to 8-bit; Pillow's own convert() clips them to white."""
    if not image.mode.startswith("I;16"):
        return image
    samples = image.convert("I")
    transparent = samples.info.pop("transparency", None)
    image = samples.point(lambda value: (value + 128) / 257).convert("L")
    if transparent is not None:
        alpha = [255] * 65536
        alpha[transparent] = 0
        image.putalpha(samples.point(alpha, "L"))
    return image


def _to_rgb(image, icc):
    """The texture is RGB, so a print or grayscale profile no longer fits it: apply that one, and keep an RGB one."""
    alpha = image.convert("RGBA").getchannel("A") if image.has_transparency_data else None
    if icc and icc[16:20] != b"RGB ":
        kind = {b"CMYK": "CMYK", b"GRAY": "L"}.get(icc[16:20])
        if kind and (image.mode == "CMYK") == (kind == "CMYK"):
            try:
                image = ImageCms.profileToProfile(image.convert(kind), ImageCms.ImageCmsProfile(io.BytesIO(icc)),
                                                  ImageCms.createProfile("sRGB"), outputMode="RGB")
            except (ImageCms.PyCMSError, OSError):
                pass                    # a damaged profile says nothing about the colours
        icc = None
    if alpha:
        image = image.convert("RGB")
        image.putalpha(alpha)
    return image, icc


def make_tileable(inp, s, out_dir):
    overlap = float(s.get("overlap", 0.2))
    with Image.open(inp) as im:
        im.load()
        src, icc = _to_rgb(_to_8bit(ImageOps.exif_transpose(im)), im.info.get("icc_profile"))
        dpi = im.info.get("dpi")
    if src.has_transparency_data:
        # the library returns RGB only, so blend premultiplied colour and alpha separately
        pre = src.convert("RGBA").convert("RGBa")
        color = image_to_seamless(Image.merge("RGB", pre.split()[:3]), overlap=overlap)
        alpha = image_to_seamless(pre.split()[3].convert("RGB"), overlap=overlap).getchannel(0)
        result = Image.merge("RGBa", (*color.split(), alpha)).convert("RGBA")
    else:
        result = image_to_seamless(src.convert("RGB"), overlap=overlap)
    out = os.path.join(out_dir, "tileable.png")
    result.info.pop("icc_profile", None)
    result.save(out, "PNG", icc_profile=icc, dpi=dpi)
    return {"image": {"path": out, "format": "png",
                      "props": {"width": result.width, "height": result.height, "format": "png",
                                "overlap": overlap, "bytes": os.path.getsize(out)}}}


def invoke(params):
    cap = params["capability"].split("@")[0]
    if cap != "material.texture.make-tileable":
        raise LookupError(cap)
    return {"outputs": make_tileable(params["inputs"]["image"]["path"],
                                     params.get("settings") or {}, params["output_dir"])}


def describe(_params):
    try:
        ver = importlib.metadata.version("img2texture")
    except Exception:
        ver = "1.1.2.post2"
    return {"provider": PROVIDER, "upstream_version": ver,
            "bindings": ["material.texture.make-tileable@1"]}


METHODS = {"describe": describe, "invoke": invoke}


def _error(request_id, code, message, fix):
    return {"jsonrpc": "2.0", "id": request_id,
            "error": {"code": -32000, "message": message,
                      "data": {"code": code, "message": message, "fix": fix}}}


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        req = json.loads(line)
        rid = req.get("id")
        method = METHODS.get(req.get("method"))
        try:
            if method is None:
                resp = _error(rid, "protocol.unknown-method", f"unknown method {req.get('method')!r}", "use describe or invoke")
            else:
                resp = {"jsonrpc": "2.0", "id": rid, "result": method(req.get("params") or {})}
        except LookupError as exc:
            resp = _error(rid, "provider.unsupported", f"img2texture does not implement {exc}", "check machine.yaml bindings")
        except Exception as exc:
            resp = _error(rid, "provider.failed", f"{type(exc).__name__}: {exc}", "check that the input is a valid image")
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
