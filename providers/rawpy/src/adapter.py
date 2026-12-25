"""rawpy provider: speaks provider-protocol@1 and develops camera RAW photos with LibRaw."""
import contextlib
import ctypes
import datetime
import io
import json
import os
import re
import struct
import sys
import tempfile
import time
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
NAMES = (271, 272, 315, 33432)          # who made the camera, its model, the photographer and the copyright
DATE, ISO, APERTURE, MAKERS_OWN, LENS_LOSS = 36867, 34855, 33437, 37500, 51009
TEXTS = (*NAMES, DATE)
CUT_SHORT = "image.incomplete", "this photo was cut short: part of the picture is missing", "copy it from the camera or card again"
DAMAGED = "image.unreadable", "this photo is damaged or was cut short", "copy it from the camera or card again"
WHITE_BALANCE = {"camera": {"use_camera_wb": True}, "daylight": {}, "auto": {"use_auto_wb": True}}


class Stop(Exception):
    """The photo cannot be developed; say why and what to do."""

    def __init__(self, code, message, fix):
        super().__init__(message)
        self.code, self.fix = code, fix


class Clock:
    """Makes the dates for rawpy, which refuses the whole photo if it was taken at a time that it cannot show.

    On Windows it has 32 bits for the seconds, so that a time after January 2038 arrives as a negative number.
    """

    @staticmethod
    def fromtimestamp(seconds):
        try:
            return datetime.datetime.fromtimestamp(seconds + 2**32 if seconds < 0 else seconds)
        except (OSError, OverflowError, ValueError):
            return None


sys.modules[rawpy.RawPy.__module__].datetime = Clock
# LibRaw takes the camera's clock for one in the time zone of this computer. In UTC no hour is skipped in spring,
# and the seconds that old Canons count by their own clock give the time that they showed.
os.environ["TZ"] = "UTC0"
if hasattr(time, "tzset"):
    time.tzset()
else:
    ctypes.CDLL("ucrtbase")._tzset()            # Windows


def develop(path, settings, out_dir):
    known = _check_whole(path)
    lens_loss = known.pop(LENS_LOSS, b"")
    try:
        with rawpy.imread(path) as photo:
            shown, says = _preview(photo)
        with _unpacked(path) as photo:
            exif = _facts(photo.other, photo.lens, {**says, **known})
            _even_out(photo, lens_loss)
            # Straight from the sensor: linear light, nothing brightened, nothing clipped that was not.
            with _repeatable(photo):
                light = photo.postprocess(output_bps=16, gamma=(1, 1), no_auto_bright=True, **WHITE_BALANCE[settings["white_balance"]])
            light = _without_dark_strips(light, photo)
    except (rawpy.LibRawIOError, rawpy.LibRawDataError):
        raise Stop(*DAMAGED) from None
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
    """Refuse a file that ends before its picture does, and return what its own tables say.

    For many cameras LibRaw fills up what is missing with rubbish and reports success. Most RAW
    files are TIFF inside, which says where the picture data should end.
    """
    size = os.path.getsize(path)
    known, seen = {}, set()
    with open(path, "rb") as f:
        head = f.read(8)
        if head[4:] == b"ftyp":
            return _canon_tables(f, size)
        if head == b"FUJIFILM":
            f.seek(84)
            parts = struct.unpack(">6I", f.read(24).ljust(24, b"\0"))           # where the preview, the facts and the picture are
            if max(parts[0] + parts[1], parts[2] + parts[3], parts[4] + parts[5]) > size:
                raise Stop(*CUT_SHORT)
            return known
        order = TIFF_LIKE.get(head[:4])
        if order is None or len(head) < 8:
            return known
        waiting = [struct.unpack(order + "I", head[4:])[0]]
        named = set(waiting)
        while waiting:
            place = waiting.pop()
            if not place or place in seen or len(seen) > 100:
                continue
            seen.add(place)
            tags, after, end = _tags(f, place, order)
            parts = tags.get(330, []) + tags.get(34665, [])
            waiting += [after, *parts]
            named.update(parts)
            if not tags and place not in named:
                continue                # some phones write nonsense where the place of a next table should be
            if tags.get(259) == [52546] and tags.get(254, [0]) == [0]:
                raise Stop("image.unsupported", "this DNG is packed with JPEG XL, which cannot be read yet",
                           "save it as a DNG with lossless JPEG inside; an iPhone does so with the ProRAW format JPEG Lossless (Most Compatible)")
            starts, lengths = tags.get(273) or tags.get(324) or [], tags.get(279) or tags.get(325) or []
            if tags.get(259) == [34713] and starts:
                f.seek(starts[0])
                if b"CONTACT_INTOPIX" in f.read(64):
                    raise Stop("image.unsupported", "this NEF is packed with Nikon's High Efficiency compression, which cannot be read yet",
                               "save it as a 16-bit TIFF in Nikon's free NX Studio; for new photos, set the camera to Lossless compression")
            if tags.get(254) == [1] and tags.get(259) == [1]:
                starts = []             # a bare little picture, which is not used here; some Galaxy phones give a wrong length for it
            if head[2:4] == b"U\0":
                # Panasonic's own tags. Kinds 4 to 7 pack at most 14 dots in 16 bytes; from 5 on, the usual tag is right as well.
                wide, high, packing, start, length = ((tags.get(tag) or [0])[0] for tag in (2, 3, 45, 280, 279))
                starts, lengths = [start], [max(wide * high * 8 // 7, length if packing > 4 else 0) if packing in (4, 5, 6, 7) else 0]
            starts, lengths = starts + tags.get(513, []), lengths + tags.get(514, [])           # a preview kept as a whole JPEG
            if max([end, *(start + length for start, length in zip(starts, lengths))]) > size:
                raise Stop(*CUT_SHORT)
            _keep(known, tags)
    return known


def _canon_tables(f, size):
    """What the tables in a CR3 say. The file is a movie inside: parts that each start with their length."""
    place, length = 0, 8
    while length >= 8 and place < size:
        f.seek(place)
        length, _, long = struct.unpack(">I4sQ", f.read(16).ljust(16, b"\0"))
        length = long if length == 1 else length
        place += length
    if place > size:
        raise Stop(*CUT_SHORT)
    f.seek(0)
    start, known = f.read(65536), {}
    for name in (b"CMT1", b"CMT2"):
        table = start.partition(name)[2]
        if table[:4] in TIFF_LIKE and len(table) > 8:
            order = TIFF_LIKE[table[:4]]
            _keep(known, _tags(io.BytesIO(table), struct.unpack(order + "I", table[4:8])[0], order)[0])
    return known


def _keep(known, tags):
    """Add the facts in these tags that a picture should keep, or that developing needs."""
    for tag in (*NAMES, ISO, LENS_LOSS):
        value = tags.get(tag)
        if value and value != [0]:
            known.setdefault(tag, value[0] if tag == ISO else value)
    if DATE in tags:
        known[DATE] = known.get(DATE) or _date(tags[DATE])          # nothing if it is no date, and then LibRaw is not asked for one
    if (tags.get(APERTURE) or [1])[0] == 0:
        known[APERTURE] = 0             # not known, as with a lens that has no contacts; LibRaw may say f/1.0 then


def _tags(f, place, order):
    """What one table of a TIFF file says, the place of the next table, and where the last value ends."""
    f.seek(place)
    count = int.from_bytes(f.read(2), "little" if order == "<" else "big")
    rows = f.read(12 * count + 4)
    kinds = [struct.unpack_from(order + "HH", rows, 12 * number) for number in range(min(count, len(rows) // 12))]
    if any(kind not in WIDTHS and (tag, kind) != (0, 0) for tag, kind in kinds):
        return {}, 0, 0         # an early Sony points at its picture here, not at a table; some Samsungs have an empty row
    if len(rows) < 12 * count + 4:
        return {}, 0, place + 6 + 12 * count
    found, end = {}, 0
    for number in range(count):
        tag, kind, many = struct.unpack_from(order + "HHI", rows, 12 * number)
        width = WIDTHS.get(kind, 0)
        data = rows[12 * number + 8:12 * number + 12]
        if width * many > 4 and tag != MAKERS_OWN:          # programs that change a photo often leave that one with a wrong place
            end = max(end, struct.unpack(order + "I", data)[0] + width * many)
        if tag != LENS_LOSS and (kind not in ((2,) if tag in TEXTS else (5,) if tag == APERTURE else (3, 4, 13)) or many > 65536):
            continue
        if width * many > 4:
            f.seek(struct.unpack(order + "I", data)[0])
            data = f.read(width * many)
        data = data[:width * many]
        if len(data) == width * many:
            if tag == LENS_LOSS:
                found[tag] = data
            elif tag in TEXTS:
                found[tag] = _text(data.split(b"\0")[0].decode("utf-8", "replace"))
            else:
                found[tag] = [int(value) for value in np.frombuffer(data, f"{order}u{min(width, 4)}")]
    return found, struct.unpack_from(order + "I", rows, 12 * count)[0], end


def _unpacked(path):
    """The photo with what its sensor saw read into memory."""
    photo = rawpy.imread(path)
    try:
        photo.unpack()
    except rawpy.LibRawError as exc:
        photo.close()
        photo = _with_too_bright_spots(path) if isinstance(exc, rawpy.LibRawDataError) else None
        if photo is None:
            raise
    return photo


def _with_too_bright_spots(path):
    """Open a DNG whose brightest spots go a little beyond the 12 or 14 bits it promises. None if that is not what is wrong.

    Samsung's Galaxy S23 writes such files, and LibRaw takes them for damaged. A lossless JPEG counts from the middle of
    its range, so with 16 bits promised instead, LibRaw reads every value, and each comes out higher by the same amount.
    """
    with open(path, "rb") as f:
        data = bytearray(f.read())
    places = [head.start() + 4 for head in re.finditer(rb"\xff\xc3\0\x11[\x0c\x0e]", data)]
    bits = {data[place] for place in places}
    if len(bits) != 1:
        return None
    for place in places:
        data[place] = 16
    photo = rawpy.imread(io.BytesIO(data))
    photo.unpack()
    picture = photo.raw_image
    top = (1 << min(bits)) - 1
    more = (1 << 15) - (1 << min(bits) - 1)
    if picture.ndim != 3 or picture[..., :3].min() < more or picture[..., :3].max() > more + top * 1.05:
        photo.close()
        return None                     # damage goes much further, or below nothing
    picture[..., :3] = np.minimum(picture[..., :3] - more, top)
    return photo


def _without_dark_strips(light, photo):
    """Cut off strips at the edges that got no light. A few cameras hand them over too, and LibRaw does not know them all."""
    seen = photo.raw_image_visible
    seen = seen if seen.ndim == 2 else seen[..., :3]
    if sorted(seen.shape[:2]) != sorted(light.shape[:2]):
        return light                    # old Fujifilm sensors, which are turned by 45 degrees
    black = max(photo.black_level_per_channel)
    dark = black + (photo.white_level - black) * 0.01
    cuts = []
    for lines in (seen, seen[::-1], seen.swapaxes(0, 1), seen.swapaxes(0, 1)[::-1]):
        reach = min(64, len(lines) // 20)
        near = [line.ravel() for line in lines[:reach + 3]]
        # A strip is dark from end to end and stops at once. A dark scene is never that even.
        ends = [n + 1 for n in range(reach) if np.median(near[n + 3]) > dark and np.percentile(near[n], 99) <= dark]
        cuts.append(ends[-1] + 8 if ends else 0)            # colours close to a strip are made from its dots as well
    top, bottom, left, right = cuts
    top, bottom, left, right = {3: (bottom, top, right, left), 5: (right, left, top, bottom),
                                6: (left, right, bottom, top)}.get(photo.sizes.flip, (top, bottom, left, right))
    height, width = light.shape[:2]
    return light[top:height - bottom, left:width - right]


def _even_out(photo, table):
    """Make the corners as bright as the middle, the way the camera asks for in its DNG.

    The small lenses of phones lose much light there, and more of some colours than of others.
    """
    maps = _gain_maps(table)
    if not maps:
        return
    picture = photo.raw_image_visible
    flat = picture.ndim == 2                    # one colour for each dot, not all three
    picture = picture[..., None] if flat else picture
    height, width, depth = picture.shape
    if any(top >= height or left >= width for _, top, left, *_ in maps):
        return
    for gains, top, left, bottom, right, first, many, down, across, step_y, step_x, start_y, start_x in maps:
        rows, columns, layers = gains.shape
        # Some phones leave out the last row and column, which would stay dark.
        bottom, right = height if bottom + down > height else bottom, width if right + across > width else right
        at_y = np.interp((np.arange(top, bottom, down) + 0.5) / height, start_y + step_y * np.arange(rows), np.arange(rows))
        at_x = np.interp((np.arange(left, right, across) + 0.5) / width, start_x + step_x * np.arange(columns), np.arange(columns))
        for layer in range(first, min(first + many, depth)):
            colour = photo.raw_color(top + photo.sizes.top_margin, left + photo.sizes.left_margin) if flat else layer
            black = photo.black_level_per_channel[colour if colour < 4 else 0]              # above 3 it is a camera without filters
            lines = np.stack([np.interp(at_x, np.arange(columns), line) for line in gains[..., min(layer - first, layers - 1)]])
            for line, at in zip(picture[top:bottom:down, left:right:across, layer], at_y):
                above = int(at)
                gain = lines[above] + (lines[min(above + 1, rows - 1)] - lines[above]) * (at - above)
                line[:] = np.clip(np.rint(black + (line - float(black)) * gain), 0, photo.white_level)


def _gain_maps(table):
    """The maps in a DNG's table of corrections that say how much brighter each part should be. None if any is damaged."""
    maps, place = [], 4
    try:
        for _ in range(int.from_bytes(table[:4], "big")):
            kind, _, _, size = struct.unpack_from(">4I", table, place)
            if kind == 9:
                *area, rows, columns = struct.unpack_from(">10I", table, place + 16)
                *spread, layers = struct.unpack_from(">4dI", table, place + 56)
                gains = np.frombuffer(table, ">f4", rows * columns * layers, place + 92).reshape(rows, columns, layers).astype(float)
                if not gains.size or not (np.isfinite(gains) & (gains > 0)).all() or not np.isfinite(spread).all() or not all(area[6:]) or min(spread[:2]) <= 0:
                    return []
                maps.append((gains, *area, *spread))
            place += 16 + size
    except (struct.error, ValueError):
        return []
    return maps


@contextlib.contextmanager
def _repeatable(photo):
    """Several threads at once get in each other's way with Fujifilm's X-Trans filters, a little different each time."""
    filters = photo.raw_pattern
    if filters is None or len(filters) != 6 or not rawpy.flags["OPENMP"]:
        yield
        return
    threads = _openmp()
    usual = threads.omp_get_max_threads()
    threads.omp_set_num_threads(1)
    try:
        yield
    finally:
        threads.omp_set_num_threads(usual)


def _openmp():
    """The library that starts LibRaw's threads. Windows finds it by name, as it is in use already; elsewhere rawpy leads to it."""
    return ctypes.CDLL("vcomp140" if os.name == "nt" else sys.modules[rawpy.RawPy.__module__].__file__)


def _preview(photo):
    """The picture that the camera made of the same photo, or None, and the names and the date written in it."""
    try:
        thumb = photo.extract_thumb()
        if thumb.format != rawpy.ThumbFormat.JPEG:
            return None, {}         # a bare bitmap does not say how bright it is meant to be
        with Image.open(io.BytesIO(thumb.data)) as picture:
            exif = picture.getexif()
            says = {tag: _text(value) for tag, value in exif.items() if tag in NAMES and _text(value)}
            if DATE in exif.get_ifd(34665):
                says[DATE] = _date(exif.get_ifd(34665)[DATE])
            picture.draft("RGB", (512, 512))
            try:
                return np.asarray(picture.convert("RGB")), says
            except OSError:
                raise Stop(*DAMAGED) from None          # the preview ends early, and some cameras keep it last in the file
    except (rawpy.LibRawError, NotImplementedError, OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        return None, {}


def _date(value):
    """The date in the way that EXIF writes it, or nothing if it is none, as from a camera whose clock was never set."""
    found = re.match(r"([1-9]\d{3})\D+(\d+)\D+(\d+)\D+(\d+)\D+(\d+)\D+(\d+)", str(value))
    try:
        return f"{datetime.datetime(*map(int, found.groups())):%Y:%m:%d %H:%M:%S}" if found else ""
    except (OverflowError, ValueError):
        return ""


def _text(value):
    text = str(value).split("\0")[0].strip()
    return "" if text.lower() == "unknown" else text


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


def _facts(shot, lens, known):
    """The facts about the shot that are known, for the EXIF part of the picture."""
    exif = Image.Exif()
    for tag in NAMES:
        if known.get(tag):
            exif[tag] = known[tag]
    details = exif.get_ifd(34665)
    date = known[DATE] if DATE in known else shot.timestamp and 1980 < shot.timestamp.year < 2100 and _date(shot.timestamp)
    if date:
        exif[306] = details[DATE] = date
    aperture = 0 if shot.aperture == 1 and known.get(APERTURE) == 0 else shot.aperture
    for tag, value in ((33434, shot.shutter_speed), (APERTURE, aperture), (ISO, shot.iso_speed or known.get(ISO, 0)), (37386, shot.focal_length)):
        if 0 < value < 1e7:
            details[tag] = min(round(value), 65535) if tag == ISO else float(f"{value:.6g}")
    if _text(lens.model):
        details[42036] = _text(lens.model)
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
