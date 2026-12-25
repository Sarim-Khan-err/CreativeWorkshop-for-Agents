"""Provider tests, run inside the tool's own isolated environment.

    .cw/envs/rawpy/bin/python -I providers/rawpy/tests/test_adapter.py
"""
import datetime
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import zlib
from unittest import mock

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
ADAPTER = os.path.join(os.path.dirname(HERE), "src", "adapter.py")
FIXTURE = os.path.join(HERE, "..", "..", "..", "conformance", "fixtures", "raw", "landscape.dng")
sys.path.insert(0, os.path.dirname(ADAPTER))
import adapter  # noqa: E402

SETTINGS = {"white_balance": "camera", "tone": "plain", "brightness": 0, "bits": 16}
FROM_XYZ = (3.2406, -1.5372, -0.4986, -0.9689, 1.8758, 0.0415, 0.0557, -0.2040, 1.0570)     # a camera that sees in sRGB
SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1, 10: 8}
# Six patches of light, as linear red, green and blue.
PATCHES = ((0.6, 0.6, 0.6), (0.5, 0.05, 0.05), (0.05, 0.5, 0.05), (0.05, 0.05, 0.5), (0.18, 0.18, 0.18), (0.02, 0.02, 0.02))
X_TRANS = ((1, 1, 0, 1, 1, 2), (1, 1, 2, 1, 1, 0), (2, 0, 1, 0, 2, 1), (1, 1, 2, 1, 1, 0), (1, 1, 0, 1, 1, 2), (0, 2, 1, 2, 0, 1))


def scene(patches=PATCHES, size=64):
    return np.concatenate([np.full((size, size, 3), p, float) for p in patches], 1)


def encode(light):
    return np.where(light <= 0.0031308, light * 12.92, 1.055 * np.maximum(light, 0.0031308) ** (1 / 2.4) - 0.055)


def dng(light, order="<", neutral=(1.0, 1.0, 1.0), turned=1, preview=None, shot=True, packed=1, named=True, more=(), filters=None, stored=None):
    """A camera's file of this light, seen through red, green and blue filters: a DNG with 14 bits for each spot."""
    light = np.asarray(light) * neutral
    height, width = light.shape[:2]
    filters = np.array(((0, 1), (1, 2)) if filters is None else filters)
    size = len(filters)
    spots = np.take_along_axis(light, np.tile(filters, (height // size + 1, width // size + 1))[:height, :width, None], 2)[..., 0]
    data = np.clip(np.rint(spots * 15871 + 512), 0, 16383).astype(order + "u2").tobytes() if stored is None else stored

    def fractions(values):
        return [part for value in values for part in (round(value * 10000), 10000)]

    def table(tags, at, after=0):
        """The tags of one picture and, behind them, the values that do not fit in a tag."""
        rows, more = b"", b""
        for tag, (kind, values) in sorted(tags.items()):
            values = values if isinstance(values, bytes) else struct.pack(order + {3: "H", 4: "I", 5: "I", 10: "i", 1: "B"}[kind] * len(values), *values)
            count = len(values) // SIZES[kind]
            if len(values) > 4:
                values, more = struct.pack(order + "I", at + 6 + 12 * len(tags) + len(more)), more + values + b"\0" * (len(values) % 2)
            rows += struct.pack(order + "HHI", tag, kind, count) + values.ljust(4, b"\0")
        return struct.pack(order + "H", len(tags)) + rows + struct.pack(order + "I", after) + more

    small = b""
    if preview is not None:
        small = io.BytesIO()
        Image.fromarray(np.rint(encode(np.clip(preview, 0, 1)) * 255).astype("u1")).save(small, "JPEG", quality=95)
        small = small.getvalue()
        small += b"\0" * (len(small) % 2)
    at_data = 8 + len(small)
    tags = {254: (4, [0]), 256: (4, [width]), 257: (4, [height]), 258: (3, [16]), 259: (3, [packed]), 262: (3, [32803]),
            271: (2, b"Tester\0"), 272: (2, b"Box One\0"), 273: (4, [at_data]), 274: (3, [turned]), 277: (3, [1]),
            278: (4, [height]), 279: (4, [len(data)]), 315: (2, "Zoë\0".encode()), 33421: (3, [size, size]), 33422: (1, filters.ravel().tolist()),
            33432: (2, b"(c) Zoe\0"), 50706: (1, [1, 4, 0, 0]), 50708: (2, b"Tester Box One\0"), 50714: (3, [512]), 50717: (3, [16383]),
            50721: (10, fractions(FROM_XYZ)), 50728: (5, fractions(neutral)), 50778: (3, [21]), **dict(more)}
    if not named:
        tags = {tag: value for tag, value in tags.items() if tag not in (271, 272, 315, 33432)}
    tags = {tag: value for tag, value in tags.items() if value is not None}
    at = at_data + len(data)
    body = b""
    if shot:
        exif = table({33434: (5, [1, 200]), 33437: (5, [28, 10]), 34855: (3, [400]), 36867: (2, b"2026:03:04 05:06:07\0"),
                      37386: (5, [50, 1]), **({} if shot is True else shot)}, at)
        tags[34665], body = (4, [at]), exif
    if small:
        extra = {254: (4, [1]), 256: (4, [preview.shape[1]]), 257: (4, [preview.shape[0]]), 258: (3, [8, 8, 8]), 259: (3, [7]),
                 262: (3, [6]), 273: (4, [8]), 277: (3, [3]), 278: (4, [preview.shape[0]]), 279: (4, [len(small)])}
        place = at + len(body)
        body += table(extra, place)
        tags[330] = (4, [place])
    first = at + len(body)
    head = (b"II" if order == "<" else b"MM") + struct.pack(order + "HI", 42, first)
    return head + small + data + body + table(tags, first)


def lens_maps(gains, height, width, short=1):
    """The table in which phones keep how much light their lens loses: one map for each spot of the filter."""
    rows, columns = np.shape(gains)[:2]
    parts = b""
    for spot, colour in enumerate((0, 1, 1, 2)):
        body = struct.pack(">10I4dI", spot // 2, spot % 2, height - short, width - short, 0, 1, 2, 2, rows, columns,
                           1 / max(rows - 1, 1), 1 / max(columns - 1, 1), 0, 0, 1) + np.asarray(gains, ">f4")[..., colour].tobytes()
        parts += struct.pack(">4I", 9, 0x01030000, 0, len(body)) + body
    return struct.pack(">2I2I", 5, 4, 0x01030000, 0) + struct.pack(">I", 4) + b"\0" * 4 + parts       # another kind comes first


def three_colours(values):
    """A DNG as some phones write it: all three colours for each dot, with 12 bits, packed as a lossless JPEG."""
    before = np.empty_like(values)
    before[:, 1:], before[1:, 0], before[0, 0] = values[:, :-1], values[:-1, 0], 1 << 11
    bits = ""
    for step in (values - before).ravel().tolist():
        size = abs(step).bit_length()
        bits += f"{size:05b}" + (f"{step if step > 0 else step + (1 << size) - 1:0{size}b}" if size else "")
    packed = int(bits.ljust(-(-len(bits) // 8) * 8, "1"), 2).to_bytes(-(-len(bits) // 8), "big").replace(b"\xff", b"\xff\0")
    head = struct.pack(">2sHBHHB9B", b"\xff\xc3", 17, 12, *values.shape, 1, 17, 0, 2, 17, 0, 3, 17, 0)
    codes = b"\xff\xc4" + struct.pack(">HB", 36, 0) + bytes([0, 0, 0, 0, 17] + [0] * 11) + bytes(range(17))
    packed = b"\xff\xd8" + head + codes + b"\xff\xda" + struct.pack(">HB9B", 12, 3, 1, 0, 2, 0, 3, 0, 1, 0, 0) + packed + b"\xff\xd9"
    more = {258: (3, [12] * 3), 259: (3, [7]), 262: (3, [34892]), 277: (3, [3]), 33421: None, 33422: None, 50714: (3, [0] * 3),
            50717: (3, [4095] * 3)}
    return dng(values / 4095, stored=packed + b"\0" * (len(packed) % 2), more=more)


def read_png(path):
    """The pixels of a PNG at their full depth, which Pillow does not give, and its other parts."""
    with open(path, "rb") as f:
        raw = f.read()
    parts, place = {}, 8
    while place < len(raw):
        length, kind = struct.unpack(">I4s", raw[place:place + 8])
        body = raw[place + 8:place + 8 + length]
        assert struct.unpack(">I", raw[place + 8 + length:place + 12 + length])[0] == zlib.crc32(kind + body)
        parts[kind] = parts.get(kind, b"") + body
        place += 12 + length
    width, height, bits, colour = struct.unpack(">IIBB", parts[b"IHDR"][:10])
    assert colour == 2
    step = 3 * bits // 8
    rows = np.frombuffer(zlib.decompress(parts[b"IDAT"]), np.uint8).reshape(height, 1 + width * step)
    pixels = rows[:, 1:].copy()
    for y, kind in enumerate(rows[:, 0]):
        if kind == 1:
            pixels[y] = np.cumsum(pixels[y].reshape(-1, step), 0, dtype=np.uint8).ravel()
        elif kind == 2 and y:
            pixels[y] += pixels[y - 1]
        else:
            assert kind in (0, 2)
    return np.frombuffer(pixels.tobytes(), ">u2" if bits == 16 else "u1").reshape(height, width, 3).astype(int), parts


class DevelopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def save(self, name, data):
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def develop(self, data, **settings):
        path = self.save("photo.dng", data) if isinstance(data, bytes) else data
        out = tempfile.mkdtemp(dir=self.tmp)
        result = adapter.develop(path, {**SETTINGS, **settings}, out)["image"]
        self.assertEqual(os.listdir(out), ["image.png"])
        pixels, self.parts = read_png(result["path"])
        self.assertEqual((result["props"]["width"], result["props"]["height"]), pixels.shape[1::-1])
        with Image.open(result["path"]) as image:            # other programs read the same picture
            other = np.asarray(image.convert("RGB")).astype(int)
            self.exif = dict(image.getexif()), dict(image.getexif().get_ifd(34665))
        top = 65535 if settings.get("bits", 16) == 16 else 255
        self.assertLessEqual(np.abs(other - pixels * 255 / top).max(), 1)
        return pixels / top

    def develop_only(self, data, **settings):
        out = tempfile.mkdtemp(dir=self.tmp)
        path = adapter.develop(self.save("photo.dng", data), {**SETTINGS, **settings}, out)["image"]["path"]
        return read_png(path)[0] / 65535

    def refuse(self, path, code, settings=SETTINGS):
        out = tempfile.mkdtemp(dir=self.tmp)
        with self.assertRaises(adapter.Stop) as caught:
            adapter.develop(path, settings, out)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(os.listdir(out), [])
        return str(caught.exception)

    def patches(self, picture):
        return np.array([picture[16:48, 64 * i + 16:64 * i + 48].mean((0, 1)) for i in range(picture.shape[1] // 64)])

    def test_measured_colours_match_the_light_that_was_there(self):
        for order in "<>":
            np.testing.assert_allclose(self.patches(self.develop(dng(scene(), order))), encode(np.array(PATCHES)), atol=0.006)
        np.testing.assert_allclose(self.patches(self.develop(dng(scene()), bits=8)), encode(np.array(PATCHES)), atol=0.008)

    def test_white_balance(self):
        warm = dng(scene(), neutral=(0.8, 1.0, 0.5))        # the sensor sees less red and blue; the camera noted that
        np.testing.assert_allclose(self.patches(self.develop(warm)), encode(np.array(PATCHES)), atol=0.01)
        camera, daylight = self.develop(warm), self.develop(warm, white_balance="daylight")
        self.assertGreater(np.abs(camera - daylight).max(), 0.05)
        grey = scene(((0.3, 0.3, 0.3), (0.1, 0.1, 0.1), (0.5, 0.5, 0.5)))
        auto = self.patches(self.develop(dng(grey * (1.0, 0.7, 0.4)), white_balance="auto"))
        self.assertLess(np.ptp(auto, 1).max(), 0.03)
        self.assertGreater(np.ptp(self.patches(self.develop(dng(grey * (1.0, 0.7, 0.4)))), 1).max(), 0.1)

    def test_the_camera_tone_follows_the_preview(self):
        light = scene(((0.02,) * 3, (0.05,) * 3, (0.1,) * 3, (0.2,) * 3, (0.9,) * 3)) * 0.5
        plain = np.median(self.develop(dng(light)))
        for shown in (3, 0.4):
            preview = np.clip(light * shown, 0, 1)
            picture = self.develop(dng(light, preview=preview), tone="camera")
            self.assertAlmostEqual(np.median(picture), np.median(encode(preview)), delta=0.02)
            self.assertGreater(abs(np.median(picture) - plain), 0.05)
        plain = self.develop(dng(light, preview=light * 2), tone="plain")
        np.testing.assert_array_equal(plain, self.develop(dng(light)))

    def test_a_missing_or_empty_preview_gives_a_usual_picture(self):
        light = scene(((0.02,) * 3, (0.1,) * 3, (0.4,) * 3))
        without = self.develop(dng(light), tone="camera")
        self.assertGreater(np.median(without), np.median(self.develop(dng(light))) + 0.03)
        for empty in (0, 1):
            np.testing.assert_array_equal(without, self.develop(dng(light, preview=np.full(light.shape, empty)), tone="camera"))

    def test_brightness_never_burns_out_what_the_sensor_caught(self):
        light = np.repeat(np.linspace(0.01, 0.95, 256)[None, :, None], 64, 0) * np.ones(3)
        before = self.develop(dng(light))
        for stops in (-3, 3):
            after = self.develop(dng(light), brightness=stops)
            self.assertGreater(np.sign(stops) * (np.median(after) - np.median(before)), 0.1)
            columns = after[32, 8:-8].mean(1)
            self.assertGreaterEqual(np.diff(columns).min(), -1e-4)           # brighter light is never drawn darker
            self.assertLess(columns.max(), 0.999)
            self.assertGreater(columns[-1] - columns[-40], 0.002)               # and the highlights keep their steps
        white = self.develop(dng(scene(((1.2,) * 3, (0.1,) * 3))), brightness=-3)
        self.assertGreater(white[32, 32].min(), 0.99)

    def test_burnt_out_highlights_are_white_not_pink(self):
        bright = dng(scene(((3, 3, 3), (0.2, 0.2, 0.2))), neutral=(0.5, 1.0, 0.6))
        for tone in ("plain", "camera"):
            patch = self.patches(self.develop(bright, tone=tone))[0]
            self.assertGreater(patch.min(), 0.98)

    def test_the_picture_stands_upright(self):
        light = scene(((0.6,) * 3, (0.1,) * 3))
        light[:32] *= 0.3
        level = self.develop(dng(light))
        for turned, times in ((3, 2), (6, 3), (8, 1)):
            picture = self.develop(dng(light, turned=turned))
            want = np.rot90(level, times)
            self.assertEqual(picture.shape, want.shape)
            np.testing.assert_allclose(picture[4:-4, 4:-4], want[4:-4, 4:-4], atol=0.05)
            self.assertNotIn(274, self.exif[0])             # or a viewer would turn it again

    def test_a_strip_that_got_no_light_is_cut_off(self):
        light = np.full((300, 400, 3), 0.4)
        light[:5] = light[:, -12:] = 0
        for turned, size in ((1, (287, 380)), (3, (287, 380)), (6, (380, 287)), (8, (380, 287))):
            for beyond in (0, 1):               # the Pentax 645Z has a white strip beside the black one
                light[:, -4:] = beyond
                picture = self.develop(dng(light, turned=turned))
                self.assertEqual(picture.shape[:2], size)
                self.assertLess(np.abs(picture - picture[150, 150]).max(), 0.02)
        for dark in (np.zeros((300, 400, 3)), np.repeat(np.linspace(0, 0.4, 300) ** 2, 1200).reshape(300, 400, 3)):
            self.assertEqual(self.develop(dng(dark)).shape, dark.shape)         # a dark scene, not a strip

    def test_spots_brighter_than_the_file_allows_are_white(self):
        light = np.tile(np.linspace(300, 4000, 90).astype(int)[None, :, None], (64, 1, 3))
        light[20:40, 60:80] = 4095
        want = self.develop(three_colours(light))
        self.assertGreater(want[30, 70].min(), 0.99)
        light[20:40, 60:80] = 4190
        np.testing.assert_array_equal(self.develop(three_colours(light)), want)
        light[30, 70] = 4500                    # so far off, it is damage
        self.refuse(self.save("photo.dng", three_colours(light)), "image.unreadable")

    def test_facts_of_the_shot_are_kept(self):
        self.develop(dng(scene()))
        main, shot = self.exif
        self.assertEqual((main[271], main[272], main[33432]), ("Tester", "Box One", "(c) Zoe"))
        self.assertEqual((shot[36867], shot[34855]), ("2026:03:04 05:06:07", 400))
        self.assertEqual([round(float(shot[tag]), 4) for tag in (33434, 33437, 37386)], [0.005, 2.8, 50])
        self.assertIn(b"sRGB", self.parts)
        self.develop(dng(scene(), shot=False))
        self.assertEqual(self.exif[1].keys() & {36867, 34855, 33434, 33437, 37386}, set())      # unknown is left out, not zero

    def test_the_camera_is_named_also_when_only_the_preview_says_it(self):
        # CR3, RAF and CRW files are not TIFF inside; there LibRaw writes the name into the preview.
        for tone in ("camera", "plain"):
            self.develop(dng(scene(), preview=scene(), named=False), tone=tone)
            self.assertEqual((self.exif[0].get(271), self.exif[0].get(272)), ("Tester", "Box One"))
            self.assertNotIn(315, self.exif[0])
        self.develop(dng(scene(), named=False))
        self.assertNotIn(271, self.exif[0])             # nothing says it

    def test_the_date_in_the_preview_comes_before_the_one_that_libraw_counted(self):
        # RAF files are not TIFF inside either, and LibRaw loses dates after 2105 on Windows.
        for date, kept in (("2150:06:01 00:00:00",) * 2, ("2026:99:01 00:00:00", "")):
            exif, small = Image.Exif(), io.BytesIO()
            exif.get_ifd(34665)[36867] = date
            Image.new("RGB", (32, 32), "gray").save(small, "JPEG", exif=exif)
            photo = mock.Mock()
            photo.extract_thumb.return_value = mock.Mock(format=adapter.rawpy.ThumbFormat.JPEG, data=small.getvalue())
            self.assertEqual(adapter._preview(photo)[1].get(36867), kept)

    def test_an_empty_row_in_a_table_does_not_hide_the_others(self):
        data = dng(scene(), more={0: (3, [])})                                              # some Samsungs leave one at the end
        first = struct.unpack("<I", data[4:8])[0]
        self.assertEqual(data[first + 2:first + 14], struct.pack("<HHII", 0, 3, 0, 0))
        path = self.save("photo.srw", data[:first + 2] + b"\0" * 12 + data[first + 14:])
        self.assertEqual(adapter._check_whole(path).get(33432), "(c) Zoe")

    def test_a_cr3_keeps_what_only_its_own_tables_say(self):
        def table(rows, texts):
            at = 8 + 2 + 12 * len(rows) + 4
            return struct.pack("<4sIH", b"II*\0", 8, len(rows)) + b"".join(
                struct.pack("<HHII", tag, 2, 64, at + 64 * i) for i, tag in enumerate(rows)) + b"\0" * 4 + b"".join(t.ljust(64, b"\0") for t in texts)
        boxes = [(b"CMT1", table((271, 272, 315, 33432), (b"Canon", b"Canon EOS R8", b"", b"(c) Zoe"))), (b"CMT2", table((36867,), (b"2026:03:04 05:06:07",)))]
        inside = b"".join(struct.pack(">I", 8 + len(data)) + name + data for name, data in boxes)
        path = self.save("photo.cr3", b"\0\0\0\x18ftypcrx \0\0\0\x01crx isom" + struct.pack(">I", 8 + len(inside)) + b"moov" + inside)
        self.assertEqual(adapter._check_whole(path), {271: "Canon", 272: "Canon EOS R8", 33432: "(c) Zoe", 36867: "2026:03:04 05:06:07"})
        self.assertEqual(adapter._check_whole(self.save("bare.cr3", b"\0\0\0\x10ftypcrx CMT1")), {})
        with open(path, "rb") as f:
            whole = f.read()
        for size in (9, 17):                        # the picture comes last; its size has 4 or 8 bytes
            photo = whole + (struct.pack(">I4s", 5000, b"mdat") if size == 9 else struct.pack(">I4sQ", 1, b"mdat", 5000))
            self.assertIn(271, adapter._check_whole(self.save("whole.cr3", photo.ljust(len(whole) + 5000, b"\0"))))
            self.refuse(self.save("cut.cr3", photo.ljust(len(whole) + 4999, b"\0")), "image.incomplete")

    def test_facts_that_libraw_misses_are_read_from_the_file(self):
        date = b"2015:08:18 16:21:55\0"
        self.develop(dng(scene(), shot=False, more={34855: (3, [60]), 36867: (2, date)}))          # where some phones keep them
        self.assertEqual((self.exif[1][34855], self.exif[1][36867]), (60, "2015:08:18 16:21:55"))
        self.develop(dng(scene(), shot=False, more={34855: (3, [0]), 36867: (2, b"0000:00:00 00:00:00\0")}))
        self.assertEqual(self.exif[1].keys() & {34855, 36867}, set())

    def test_a_lens_that_does_not_say_its_aperture_is_not_f_1(self):
        for order in "<>":
            for number, value, kept in ((0, 0, None), (1, 0, 1), (0, 3, 2.828)):            # a real f/1.0 exists; 3 means f/2.8 as well
                self.develop(dng(scene(), order, shot={33437: (5, [number, 1]), 37378: (5, [value, 1])}))
                found = self.exif[1].get(33437)
                self.assertEqual(found and round(float(found), 3), kept)
        self.develop(dng(scene(), shot={33437: (5, [])}))                          # a tag with nothing in it
        self.assertNotIn(33437, self.exif[1])

    def test_the_time_is_the_one_the_camera_wrote(self):
        date = b"2026:03:08 02:30:00\0"                                                 # in New York clocks skip this hour
        for number, photo in enumerate((dng(scene(), shot={36867: (2, date)}), dng(scene(), shot=False, more={306: (2, date)}))):
            out = os.path.join(self.tmp, str(number))
            os.mkdir(out)
            call = {"id": 1, "method": "invoke", "params": {"capability": "image.format.develop-raw@1", "settings": SETTINGS, "output_dir": out,
                                                            "inputs": {"image": {"path": self.save("photo.dng", photo)}}}}
            subprocess.run([sys.executable, "-I", ADAPTER], input=json.dumps(call), env={**os.environ, "TZ": "EST5EDT"}, capture_output=True, text=True, check=True)
            with Image.open(os.path.join(out, "image.png")) as picture:
                self.assertEqual(picture.getexif().get_ifd(34665).get(36867), "2026:03:08 02:30:00")
        # Old Canons count seconds, by their own clock and not in UTC. This is what a PowerShot G5 wrote.
        code = "import sys; sys.path.insert(0, sys.argv[1]); import adapter; print(adapter.Clock.fromtimestamp(1059363106))"
        done = subprocess.run([sys.executable, "-I", "-c", code, os.path.dirname(ADAPTER)], env={**os.environ, "TZ": "EST5EDT"},
                              capture_output=True, text=True, check=True)
        self.assertEqual(done.stdout.strip(), "2003-07-28 03:31:46")

    def test_a_clock_that_was_set_wrongly_does_not_stop_the_photo(self):
        for date, kept in (("2040:06:01 00:00:00", "2040:06:01 00:00:00"), ("2150:06:01 00:00:00", "2150:06:01 00:00:00"),
                           ("2019- 3-26 13:44:16", "2019:03:26 13:44:16"), ("99999:1:01 01:01:01", None), ("9999:99:99 99:99:99", None),
                           ("2026:02:30 05:06:07", None), ("2026:99:99 99:99:99", None), ("0000:00:00 00:00:00", None), ("2026:03:04", None)):
            self.develop(dng(scene(), shot={36867: (2, date.encode() + b"\0")}))
            self.assertEqual(self.exif[1].get(36867), kept)
            self.assertEqual([round(float(self.exif[1][tag]), 4) for tag in (33434, 33437, 34855, 37386)], [0.005, 2.8, 400, 50])

    def test_a_date_after_2037_is_right_where_rawpy_has_32_bits_for_it(self):
        rawpys_own = sys.modules[adapter.rawpy.RawPy.__module__].datetime              # what rawpy makes its dates with
        for year in (2026, 2040, 2099):
            date = datetime.datetime(year, 6, 1, 12, 30)
            seconds = int(date.replace(tzinfo=datetime.UTC).timestamp())
            for number in (seconds, (seconds + 2**31) % 2**32 - 2**31):                 # as on Linux, and as on Windows
                self.assertEqual(rawpys_own.fromtimestamp(number), date)

    def test_a_placeholder_is_not_a_name(self):
        self.develop(dng(scene(), more={315: (2, b"unknown\0")}))
        self.assertNotIn(315, self.exif[0])

    def test_a_preview_in_a_format_of_its_own_is_left_out(self):
        photo = mock.Mock()
        photo.extract_thumb.side_effect = NotImplementedError("thumb type: 4")          # HEIF, from Canons set to HDR
        self.assertEqual(adapter._preview(photo), (None, {}))

    def test_the_lens_is_named_when_it_is_known(self):
        lens = adapter.rawpy._rawpy.Lens
        for model, kept in ((" Big Glass 50mm ", "Big Glass 50mm"), ("", None), ("\0\0", None)):
            exif = Image.Exif()
            exif.load(adapter._facts(adapter.rawpy._rawpy.Other(0, 0, 0, 0, None, 0, ""), lens(model, "", 0, 0), {}))
            self.assertEqual(exif.get_ifd(34665).get(42036), kept)

    def test_a_preview_too_large_to_open_safely_is_left_out(self):
        light = scene(((0.02,) * 3, (0.1,) * 3, (0.4,) * 3))
        without = self.develop(dng(light), tone="camera")
        with mock.patch.object(Image, "MAX_IMAGE_PIXELS", 100):
            np.testing.assert_array_equal(without, self.develop_only(dng(light, preview=light), tone="camera"))

    def test_a_preview_that_ends_early_is_not_passed_over(self):
        # Some Olympus cameras keep it at the end of the file, and only their own tags say so. Without it the brightness is a guess.
        small = io.BytesIO()
        Image.fromarray(np.random.default_rng(1).integers(0, 256, (96, 160, 3), np.uint8)).save(small, "JPEG")
        photo = mock.Mock()
        photo.extract_thumb.return_value = mock.Mock(format=adapter.rawpy.ThumbFormat.JPEG, data=small.getvalue())
        self.assertEqual(adapter._preview(photo)[0].shape, (96, 160, 3))
        photo.extract_thumb.return_value.data = small.getvalue()[:-500]
        with self.assertRaises(adapter.Stop) as caught:
            adapter._preview(photo)
        self.assertEqual(caught.exception.code, "image.unreadable")

    def test_a_dng_packed_with_jpeg_xl_says_what_to_do(self):
        path = self.save("phone.dng", dng(scene(), packed=52546))
        with self.assertRaises(adapter.Stop) as caught:
            adapter.develop(path, SETTINGS, self.tmp)
        self.assertEqual(caught.exception.code, "image.unsupported")
        self.assertIn("JPEG XL", str(caught.exception))
        self.assertNotIn("save it as DNG", caught.exception.fix)

    def test_a_nef_with_high_efficiency_says_what_to_do(self):
        rows = [(259, 34713), (273, 200), (279, 300)]
        table = struct.pack("<4sIH", b"II*\0", 8, len(rows)) + b"".join(struct.pack("<HHII", tag, 4, 1, n) for tag, n in rows) + b"\0" * 4
        self.assertEqual(adapter._check_whole(self.save("usual.nef", table.ljust(500, b"\0"))), {})
        path = self.save("photo.nef", table.ljust(206, b"\0") + b"CONTACT_INTOPIX_".ljust(294, b"\0"))
        self.assertIn("High Efficiency", self.refuse(path, "image.unsupported"))

    def test_a_small_picture_that_claims_too_much_does_not_matter(self):
        # Galaxy phones say that their bare little preview has three bytes for each dot, and write one and a half.
        for packed, seen in ((1, True), (7, False)):
            rows = [(254, 1), (259, packed), (273, 200), (279, 600)]
            table = struct.pack("<4sIH", b"II*\0", 8, len(rows)) + b"".join(struct.pack("<HHII", tag, 4, 1, n) for tag, n in rows) + b"\0" * 4
            path = self.save("phone.dng", table.ljust(500, b"\0"))
            if seen:
                self.assertEqual(adapter._check_whole(path), {})
            else:
                self.refuse(path, "image.incomplete")

    def test_cut_off_and_wrong_files_are_refused(self):
        whole = dng(scene(), preview=scene())
        for order in "<>":
            # LibRaw fills up the missing part of some cameras' files with rubbish and says nothing.
            data = bytearray(dng(scene(), order))
            with mock.patch.object(adapter.rawpy, "imread", side_effect=AssertionError("should not get here")):
                first = struct.unpack(order + "I", data[4:8])[0]
                place = first + 2
                while struct.unpack(order + "H", data[place:place + 2])[0] != 279:
                    place += 12
                data[place + 8:place + 12] = struct.pack(order + "I", len(data))
                self.assertIn("cut", self.refuse(self.save("long.dng", bytes(data)), "image.incomplete"))
        # The same for Panasonic, which has tags of its own, and wrong numbers in the usual ones.
        for packing, says, size in ((4, 1 << 30, 8000), (5, 11200, 11200), (6, 0, 8000), (7, 12500, 12500)):
            rows = [(2, 100), (3, 70), (45, packing), (279, says), (280, 200)]
            table = struct.pack("<4sIH", b"IIU\0", 8, len(rows)) + b"".join(struct.pack("<HHII", tag, 4, 1, n) for tag, n in rows) + b"\0" * 4
            self.assertEqual(adapter._check_whole(self.save("whole.rw2", table.ljust(200 + size, b"\0"))), {})
            self.refuse(self.save("cut.rw2", table.ljust(200 + size - 1, b"\0")), "image.incomplete")
        # Fujifilm names three parts at the start: the preview, the facts and the picture.
        for last in range(3):
            parts = [200, 300, 500, 100, 600, 400]
            parts[2 * last] = 1000
            size = 1000 + parts[2 * last + 1]
            table = b"FUJIFILMCCD-RAW ".ljust(84, b"0") + struct.pack(">6I", *parts)
            self.assertEqual(adapter._check_whole(self.save("whole.raf", table.ljust(size, b"\0"))), {})
            self.refuse(self.save("cut.raf", table.ljust(size - 1, b"\0")), "image.incomplete")
        # Pentax keeps the preview at the end, named by tags of its own; without it the brightness would be a guess.
        rows = [(513, 100), (514, 400)]
        table = struct.pack("<4sIH", b"II*\0", 8, len(rows)) + b"".join(struct.pack("<HHII", tag, 4, 1, n) for tag, n in rows) + b"\0" * 4
        self.assertEqual(adapter._check_whole(self.save("whole.pef", table.ljust(500, b"\0"))), {})
        self.refuse(self.save("cut.pef", table.ljust(499, b"\0")), "image.incomplete")
        for part in (0, 3):
            self.refuse(self.save("cut.dng", whole[:part]), "image.unreadable")
        for part in (100, len(whole) // 2):
            self.refuse(self.save("cut.dng", whole[:part]), "image.incomplete")
        for tag in (330, 34665):                    # a table that begins in the file and ends beyond it, or lies beyond it
            for place in (len(whole) - 40, len(whole) + 5000):
                data = bytearray(dng(scene(), shot=False, more={tag: (4, [place])}).ljust(len(whole), b"\0"))
                data[-40:-2] = struct.pack("<H", 20) + struct.pack("<HHII", 256, 4, 1, 100) * 3
                self.refuse(self.save("cut.dng", bytes(data)), "image.incomplete")
        self.refuse(self.save("cut.dng", whole[:-40]), "image.incomplete")          # only its colour table is missing
        for kind in ("JPEG", "PNG", "TIFF"):
            picture = io.BytesIO()
            Image.fromarray(np.uint8(scene() * 255)).save(picture, kind)
            self.refuse(self.save("photo.nef", picture.getvalue()), "image.unreadable")
        self.refuse(self.save("text.cr3", b"not a photo" * 1000), "image.unreadable")

    def test_loops_and_nonsense_in_the_tags_do_not_hang(self):
        data = bytearray(dng(scene()))
        first = struct.unpack("<I", data[4:8])[0]
        count = struct.unpack("<H", data[first:first + 2])[0]
        data[first + 2 + 12 * count:first + 6 + 12 * count] = struct.pack("<I", first)        # the next picture is this one
        self.develop(bytes(data))
        self.refuse(self.save("odd.dng", b"II*\0\x08\0\0\0\xff\xff" + b"\xff" * 5000), "image.unreadable")
        plain = self.develop(dng(scene(), shot=False))
        swapped = {34855: (2, b"many\0"), 51009: (2, b"text\0\0"), 330: (2, b"no\0"), 36867: (3, [7]), 315: (3, [7])}
        np.testing.assert_array_equal(self.develop(dng(scene(), shot=False, more=swapped)), plain)             # numbers for texts, texts for numbers

    def test_the_corners_are_as_bright_as_the_camera_asks_for(self):
        height, width = 130, 194
        y, x = np.meshgrid(np.linspace(0, 1, 5), np.linspace(0, 1, 7), indexing="ij")
        loss = ((y - 0.5) ** 2 + (x - 0.5) ** 2)[..., None]
        gains = 1 + loss * (3, 2, 1)                # in the corners the lens loses more red than blue
        at_y, at_x = (np.arange(height) + 0.5) / height * 4, (np.arange(width) + 0.5) / width * 6
        across = np.stack([[np.interp(at_x, np.arange(7), row) for row in gains[..., c]] for c in range(3)], -1)
        full = np.stack([[np.interp(at_y, np.arange(5), across[:, i, c]) for i in range(width)] for c in range(3)], -1).transpose(1, 0, 2)
        full = full.reshape(height, width, 3)
        light = np.full((height, width, 3), 0.3)
        dark = self.develop(dng(light / full))
        self.assertGreater(np.ptp(dark), 0.15)
        for short in (0, 1):                        # Android phones leave out the last row and column
            for tone in ("plain", "camera"):
                picture = self.develop(dng(light / full, more={51009: (7, lens_maps(gains, height, width, short))}), tone=tone)
                self.assertLess(np.ptp(picture), 0.01)
        burnt = self.develop(dng(np.ones((64, 64, 3)), more={51009: (7, lens_maps(np.full((2, 2, 3), 2.0), 64, 64))}))
        self.assertGreater(burnt.min(), 0.999)      # white stays white

    def test_a_damaged_table_for_the_corners_is_left_out(self):
        light = scene()
        good = lens_maps(np.full((2, 2, 3), 1.5), *light.shape[:2])
        plain = self.develop(dng(light))
        self.assertGreater(np.abs(self.develop(dng(light, more={51009: (7, good)})) - plain).max(), 0.1)
        zero = good.replace(struct.pack(">2I2I", 2, 2, 2, 2), struct.pack(">2I2I", 0, 0, 2, 2))
        self.assertNotEqual(zero, good)
        away = good.replace(struct.pack(">10I", 0, 0, 63, 383, 0, 1, 2, 2, 2, 2), struct.pack(">10I", 1 << 31, 0, 1 << 31, 383, 0, 1, 2, 2, 2, 2))
        self.assertNotEqual(away, good)
        for bad in (good[:7], good[:60], good[:-4], b"\xff" * 200, zero, away, lens_maps(np.full((2, 2, 3), np.nan), *light.shape[:2]),
                    lens_maps(np.full((2, 2, 3), -1), *light.shape[:2])):
            np.testing.assert_array_equal(self.develop(dng(light, more={51009: (7, bad)})), plain)

    def test_a_camera_without_colour_filters(self):
        light = np.repeat(np.linspace(0.05, 0.4, 192)[None, :, None], 128, 0) * np.ones(3)
        grey = {262: (3, [34892]), 33421: (3, [1, 1]), 33422: (1, [1])}
        picture = self.develop(dng(light, more=grey))
        self.assertEqual(np.ptp(picture, 2).max(), 0)
        np.testing.assert_allclose(picture[64, 8:-8, 0], encode(light[64, 8:-8, 0]), atol=0.01)
        doubled = self.develop(dng(light / 2, more={**grey, 51009: (7, lens_maps(np.full((2, 2, 3), 2.0), 128, 192))}))
        np.testing.assert_allclose(doubled, picture, atol=0.01)

    def test_a_photo_from_x_trans_filters_is_the_same_every_time(self):
        light = np.random.default_rng(1).uniform(0.05, 0.9, (1500, 1500, 3))
        path = self.save("fuji.dng", dng(light, filters=X_TRANS))
        with adapter.rawpy.imread(path) as photo:
            self.assertEqual(photo.raw_pattern.shape, (6, 6))
        pictures = []
        for _ in range(3):
            adapter.develop(path, SETTINGS, self.tmp)
            with open(os.path.join(self.tmp, "image.png"), "rb") as f:
                pictures.append(f.read())
        self.assertEqual(pictures[0], pictures[1])
        self.assertEqual(pictures[0], pictures[2])

    @unittest.skipUnless(adapter.rawpy.flags["OPENMP"], "LibRaw uses no threads here")
    def test_only_x_trans_filters_are_held_to_one_thread(self):
        threads = adapter._openmp()
        usual = threads.omp_get_max_threads()
        self.addCleanup(threads.omp_set_num_threads, usual)
        threads.omp_set_num_threads(3)
        for filters, wanted in ((X_TRANS, 1), (((0, 1), (1, 2)), 3)):
            path = self.save("photo.dng", dng(np.full((60, 60, 3), 0.4), filters=filters))
            with adapter.rawpy.imread(path) as photo, adapter._repeatable(photo):
                self.assertEqual(threads.omp_get_max_threads(), wanted)
            self.assertEqual(threads.omp_get_max_threads(), 3)

    @unittest.skipUnless(adapter.rawpy.flags["OPENMP"], "LibRaw uses no threads here")
    def test_threads_that_cannot_be_held_back_are_not_passed_over(self):
        path = self.save("fuji.dng", dng(np.full((60, 60, 3), 0.4), filters=X_TRANS))
        with mock.patch.object(adapter.ctypes, "CDLL", side_effect=OSError("not found")), self.assertRaises(OSError):
            adapter.develop(path, SETTINGS, self.tmp)
        self.assertNotIn("image.png", os.listdir(self.tmp))

    def test_the_same_photo_gives_the_same_picture(self):
        np.testing.assert_array_equal(self.develop(FIXTURE, tone="camera"), self.develop(FIXTURE, tone="camera"))

    def test_a_failure_keeps_the_picture_from_before(self):
        out = os.path.join(self.tmp, "out")
        os.mkdir(out)
        path = adapter.develop(FIXTURE, SETTINGS, out)["image"]["path"]
        with open(path, "rb") as f:
            before = f.read()
        with mock.patch.object(adapter.zlib, "crc32", side_effect=OSError("disk full")), self.assertRaises(OSError):
            adapter.develop(FIXTURE, SETTINGS, out)
        with open(path, "rb") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(os.listdir(out), ["image.png"])

    def test_a_bad_request_does_not_stop_the_next(self):
        good = {"id": 5, "method": "invoke", "params": {"capability": "image.format.develop-raw@1", "inputs": {"image": {"path": FIXTURE}},
                                                        "settings": SETTINGS, "output_dir": self.tmp}}
        lines = ["{broken", "[]", '{"id": 2}', '{"id": 3, "method": "dance"}', '{"id": 4, "method": "invoke", "params": 5}',
                 "[" * 100000, json.dumps(good), '{"id": 6, "method": "describe"}']
        done = subprocess.run([sys.executable, "-I", ADAPTER], input="\n".join(lines), capture_output=True, text=True, check=True)
        replies = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual([r["id"] for r in replies], [None, None, 2, 3, 4, None, 5, 6])
        self.assertEqual([r["error"]["code"] for r in replies[:6]], [-32700, -32600, -32600, -32601, -32000, -32700])
        self.assertIn("image", replies[6]["result"]["outputs"])
        with open(os.path.join(HERE, "..", "machine.yaml"), encoding="utf-8") as f:
            manifest = f.read()
        self.assertEqual(replies[7]["result"]["bindings"], re.findall(r"^  - (\S+@\d+)$", manifest, re.MULTILINE))
        self.assertIn(f'version: "{replies[7]["result"]["upstream_version"]}"', manifest)


if __name__ == "__main__":
    unittest.main()
