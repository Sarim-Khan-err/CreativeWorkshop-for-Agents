"""rawpy provider: speaks provider-protocol@1 and develops camera RAW photos with LibRaw."""
import io
import json
import os
import struct
import sys
import tempfile
import zlib

import numpy as np
import rawpy
from PIL import Image

PROVIDER, VERSION = "rawpy", "0.28.0"
# How cameras turn light into a picture, measured on the previews of about 60 models: with this much
# contrast, and brighter by a lift that differs for each photo and is most often near this one.
CONTRAST, USUAL_LIFT = 1.5, 6.4
TIFF_LIKE = {b"II*\0": "<", b"MM\0*": ">", b"IIRO": "<", b"IIRS": "<", b"IIU\0": "<"}      # also Olympus and Panasonic
WIDTHS = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4}         # bytes for each value
WHITE_BALANCE = {"camera": {"use_camera_wb": True}, "daylight": {}, "auto": {"use_auto_wb": True}}


class Stop(Exception):
    """The photo cannot be developed; say why and what to do."""

    def __init__(self, code, message, fix):
        super().__init__(message)
        self.code, self.fix = code, fix


def develop(path, settings, out_dir):
    named = _check_whole(path)
    try:
        with rawpy.imread(path) as photo:
            # Straight from the sensor: linear light, nothing brightened, nothing clipped that was not.
            light = photo.postprocess(output_bps=16, gamma=(1, 1), no_auto_bright=True, **WHITE_BALANCE[settings["white_balance"]])
            shown = _preview(photo) if settings["tone"] == "camera" else None
            exif = _facts(photo.other, named)
    except (rawpy.LibRawIOError, rawpy.LibRawDataError):
        raise Stop("image.unreadable", "this photo is damaged or was cut short", "copy it from the camera or card again") from None
    except rawpy.LibRawError as exc:
        raise Stop("image.unreadable", f"this is not a RAW photo that can be read: {_words(exc)}",
                   "if it is a normal picture, use image.format.convert; if the camera is very new, save it as DNG first") from None
    if light.shape[2] == 1:
        light = np.repeat(light, 3, 2)
    contrast, lift = (CONTRAST, _lift(light, shown)) if settings["tone"] == "camera" else (1, 1)
    table = _curve(contrast, lift * 2.0 ** settings["brightness"], settings["bits"])
    height, width = light.shape[:2]
    with tempfile.TemporaryDirectory(dir=out_dir) as work:
        staged = os.path.join(work, "image.png")
        _write_png(staged, light, table, exif)
        out = os.path.join(out_dir, "image.png")
        os.replace(staged, out)
    return {"image": {"path": out, "format": "png", "props": {"width": width, "height": height, "format": "png"}}}


def _words(exc):
    text = exc.args[0] if exc.args else exc
    return text.decode("utf-8", "replace") if isinstance(text, bytes) else str(text)


def _check_whole(path):
    """Refuse a file that ends before its picture does, and return the names written in it.

    For many cameras LibRaw fills up what is missing with rubbish and reports success. Most RAW
    files are TIFF inside, which says where the picture data should end.
    """
    size = os.path.getsize(path)
    named, seen = {}, set()
    with open(path, "rb") as f:
        head = f.read(8)
        order = TIFF_LIKE.get(head[:4])
        if order is None or len(head) < 8:
            return named
        waiting = [struct.unpack(order + "I", head[4:])[0]]
        while waiting:
            place = waiting.pop()
            if not place or place in seen or len(seen) > 100:
                continue
            seen.add(place)
            tags, after, end = _tags(f, place, order)
            waiting.append(after)
            waiting += tags.get(330, [])
            starts, lengths = tags.get(273) or tags.get(324) or [], tags.get(279) or tags.get(325) or []
            if head[2:4] == b"U\0":
                # Panasonic's own tags; the usual ones are wrong. Kinds 4 to 6 pack at most 14 dots in 16 bytes.
                wide, high, packing, start = ((tags.get(tag) or [0])[0] for tag in (2, 3, 45, 280))
                starts, lengths = [start], [wide * high * 8 // 7 if packing in (4, 5, 6) else 0]
            if max([end, *(start + length for start, length in zip(starts, lengths))]) > size:
                raise Stop("image.incomplete", "this photo was cut short: part of the picture is missing", "copy it from the camera or card again")
            for tag in (271, 272, 315, 33432):
                if tags.get(tag):
                    named.setdefault(tag, tags[tag])
    return named


def _tags(f, place, order):
    """The numbers and texts in one table of a TIFF file, the place of the next table, and where the last value ends."""
    f.seek(place)
    count = int.from_bytes(f.read(2), "little" if order == "<" else "big")
    rows = f.read(12 * count + 4)
    if len(rows) < 12 * count + 4:
        return {}, 0, 0
    if any(struct.unpack_from(order + "H", rows, 12 * number + 2)[0] not in WIDTHS for number in range(count)):
        return {}, 0, 0         # an early Sony points at its picture here, not at a table
    found, end = {}, 0
    for number in range(count):
        tag, kind, many = struct.unpack_from(order + "HHI", rows, 12 * number)
        width = WIDTHS.get(kind, 0)
        data = rows[12 * number + 8:12 * number + 12]
        if width * many > 4:
            end = max(end, struct.unpack(order + "I", data)[0] + width * many)
        if kind not in (2, 3, 4, 13) or many > 65536:
            continue
        if width * many > 4:
            f.seek(struct.unpack(order + "I", data)[0])
            data = f.read(width * many)
        data = data[:width * many]
        if len(data) == width * many:
            found[tag] = data.split(b"\0")[0].decode("utf-8", "replace").strip() if kind == 2 else [
                int(value) for value in np.frombuffer(data, f"{order}u{width}")]
    return found, struct.unpack_from(order + "I", rows, 12 * count)[0], end


def _preview(photo):
    """The picture that the camera made of the same photo, or None."""
    try:
        thumb = photo.extract_thumb()
        if thumb.format != rawpy.ThumbFormat.JPEG:
            return None         # a bare bitmap does not say how bright it is meant to be
        with Image.open(io.BytesIO(thumb.data)) as picture:
            picture.draft("RGB", (512, 512))
            return np.asarray(picture.convert("RGB"))
    except (rawpy.LibRawError, OSError, SyntaxError, ValueError):
        return None


def _lift(light, shown):
    """How strongly to brighten the photo, so that its middle tone is as bright as in the camera's own picture."""
    if shown is None:
        return USUAL_LIFT
    here = np.median(_brightness(_middle(light) / 65535)) ** CONTRAST
    there = np.median(_brightness(_linear(_middle(shown) / 255)))
    if not 0.0005 < there < 0.98 or not 0 < here < 1:
        return USUAL_LIFT           # an empty preview, or nothing to compare
    return float(np.clip(there * (1 - here) / (here * (1 - there)), USUAL_LIFT / 100, USUAL_LIFT * 100))


def _middle(picture):
    """About 40,000 dots from the middle, away from black bars and from edges that the camera cuts off."""
    height, width = picture.shape[:2]
    part = picture[height // 5:height - height // 5, width // 5:width - width // 5]
    return part[::max(1, part.shape[0] // 200), ::max(1, part.shape[1] // 200)]


def _brightness(light):
    return light @ np.array([0.2126, 0.7152, 0.0722])


def _linear(value):
    return np.where(value <= 0.04045, value / 12.92, ((value + 0.055) / 1.055) ** 2.4)


def _curve(contrast, lift, bits):
    """From light to sRGB. Black and white stay where they are, so a lift never burns out the highlights."""
    light = (np.arange(65536) / 65535) ** contrast
    light = lift * light / (1 + (lift - 1) * light)
    value = np.where(light <= 0.0031308, light * 12.92, 1.055 * np.maximum(light, 0.0031308) ** (1 / 2.4) - 0.055)
    return np.rint(value * (2 ** bits - 1)).astype(">u2" if bits == 16 else "u1")


def _facts(shot, named):
    """The facts about the shot that are known, for the EXIF part of the picture."""
    exif = Image.Exif()
    for tag, value in named.items():
        exif[tag] = value
    details = exif.get_ifd(34665)
    if shot.timestamp and shot.timestamp.year > 1980:
        exif[306] = details[36867] = shot.timestamp.strftime("%Y:%m:%d %H:%M:%S")
    for tag, value in ((33434, shot.shutter_speed), (33437, shot.aperture), (34855, shot.iso_speed), (37386, shot.focal_length)):
        if 0 < value < 1e7:
            details[tag] = min(round(value), 65535) if tag == 34855 else float(f"{value:.6g}")
    return exif.tobytes() if len(exif) or details else b""


def _write_png(path, light, table, exif):
    """Pillow has no 16-bit colour, so write the few parts of a PNG here, some rows at a time."""
    height, width = light.shape[:2]
    bits = 8 * table.itemsize
    with open(path, "wb") as f:
        def part(kind, body):
            f.write(struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body)))

        f.write(b"\x89PNG\r\n\x1a\n")
        part(b"IHDR", struct.pack(">IIBBBBB", width, height, bits, 2, 0, 0, 0))
        part(b"sRGB", b"\0")
        if exif:
            part(b"eXIf", exif.removeprefix(b"Exif\0\0"))
        packer = zlib.compressobj(3)
        above = np.zeros((1, width * 3 * table.itemsize), np.uint8)
        for y in range(0, height, 256):
            rows = np.ascontiguousarray(table[light[y:y + 256]]).view(np.uint8).reshape(-1, above.shape[1])
            steps = np.empty((len(rows), 1 + rows.shape[1]), np.uint8)
            steps[:, 0] = 2         # each row as its difference from the one above
            steps[:, 1:] = rows - np.concatenate([above, rows[:-1]])
            above = rows[-1:]
            body = packer.compress(steps)
            if body:
                part(b"IDAT", body)
        part(b"IDAT", packer.flush())
        part(b"IEND", b"")


HANDLERS = {"image.format.develop-raw": develop}


def invoke(params):
    capability = params["capability"].split("@")[0]
    if capability not in HANDLERS:
        raise Stop("provider.unsupported", f"rawpy does not implement {capability}", "check machine.yaml bindings")
    return {"outputs": HANDLERS[capability](params["inputs"]["image"]["path"], params["settings"], params["output_dir"])}


def describe(_params):
    return {"provider": PROVIDER, "upstream_version": VERSION, "bindings": [f"{name}@1" for name in HANDLERS]}


METHODS = {"describe": describe, "invoke": invoke}


def _error(request_id, code, message, fix, rpc_code=-32000):
    return {"jsonrpc": "2.0", "id": request_id,
            "error": {"code": rpc_code, "message": message, "data": {"code": code, "message": message, "fix": fix}}}


def _reply(line):
    try:
        request = json.loads(line)
    except (ValueError, RecursionError):
        return _error(None, "protocol.parse-error", "invalid JSON", "send one JSON object per line", -32700)
    request_id = request.get("id") if isinstance(request, dict) else None
    if not isinstance(request, dict) or not isinstance(request.get("method"), str):
        return _error(request_id, "protocol.invalid-request", "missing or invalid method",
                      "send a JSON object with a method name", -32600)
    method = METHODS.get(request["method"])
    if method is None:
        return _error(request_id, "protocol.unknown-method", f"unknown method {request['method']!r}",
                      "use describe or invoke", -32601)
    try:
        return {"jsonrpc": "2.0", "id": request_id, "result": method(request.get("params") or {})}
    except Stop as exc:
        return _error(request_id, exc.code, str(exc), exc.fix)
    except Exception as exc:
        return _error(request_id, "provider.failed", f"{type(exc).__name__}: {exc}", "check that the input is a RAW photo")


def main():
    for line in sys.stdin:
        if line.strip():
            print(json.dumps(_reply(line)), flush=True)


if __name__ == "__main__":
    main()
