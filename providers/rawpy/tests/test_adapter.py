"""Provider tests, run inside the tool's own isolated environment.

    .cw/envs/rawpy/bin/python -I providers/rawpy/tests/test_adapter.py
"""
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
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
SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 10: 8}
# Six patches of light, as linear red, green and blue.
PATCHES = ((0.6, 0.6, 0.6), (0.5, 0.05, 0.05), (0.05, 0.5, 0.05), (0.05, 0.05, 0.5), (0.18, 0.18, 0.18), (0.02, 0.02, 0.02))


def scene(patches=PATCHES, size=64):
    return np.concatenate([np.full((size, size, 3), p, float) for p in patches], 1)


def encode(light):
    return np.where(light <= 0.0031308, light * 12.92, 1.055 * np.maximum(light, 0.0031308) ** (1 / 2.4) - 0.055)


def dng(light, order="<", neutral=(1.0, 1.0, 1.0), turned=1, preview=None, shot=True, before=b""):
    """A camera's file of this light, seen through red, green and blue filters: a DNG with 14 bits for each spot."""
    light = np.asarray(light) * neutral
    height, width = light.shape[:2]
    spots = light[..., 1].copy()
    spots[::2, ::2], spots[1::2, 1::2] = light[::2, ::2, 0], light[1::2, 1::2, 2]
    data = np.clip(np.rint(spots * 15871 + 512), 0, 16383).astype(order + "u2").tobytes()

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
    tags = {254: (4, [0]), 256: (4, [width]), 257: (4, [height]), 258: (3, [16]), 259: (3, [1]), 262: (3, [32803]),
            271: (2, b"Tester\0"), 272: (2, b"Box One\0"), 273: (4, [at_data]), 274: (3, [turned]), 277: (3, [1]),
            278: (4, [height]), 279: (4, [len(data)]), 315: (2, "Zoë\0".encode()), 33421: (3, [2, 2]), 33422: (1, [0, 1, 1, 2]),
            33432: (2, b"(c) Zoe\0"), 50706: (1, [1, 4, 0, 0]), 50708: (2, b"Tester Box One\0"), 50714: (3, [512]), 50717: (3, [16383]),
            50721: (10, fractions(FROM_XYZ)), 50728: (5, fractions(neutral)), 50778: (3, [21])}
    at = at_data + len(data)
    body = b""
    if shot:
        exif = table({33434: (5, [1, 200]), 33437: (5, [28, 10]), 34855: (3, [400]), 36867: (2, b"2026:03:04 05:06:07\0"),
                      37386: (5, [50, 1])}, at)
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

    def test_facts_of_the_shot_are_kept(self):
        self.develop(dng(scene()))
        main, shot = self.exif
        self.assertEqual((main[271], main[272], main[33432]), ("Tester", "Box One", "(c) Zoe"))
        self.assertEqual((shot[36867], shot[34855]), ("2026:03:04 05:06:07", 400))
        self.assertEqual([round(float(shot[tag]), 4) for tag in (33434, 33437, 37386)], [0.005, 2.8, 50])
        self.assertIn(b"sRGB", self.parts)
        self.develop(dng(scene(), shot=False))
        self.assertEqual(self.exif[1].keys() & {36867, 34855, 33434, 33437, 37386}, set())      # unknown is left out, not zero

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
        rows = [(2, 100), (3, 70), (45, 4), (279, 1 << 30), (280, 200)]
        table = struct.pack("<4sIH", b"IIU\0", 8, len(rows)) + b"".join(struct.pack("<HHII", tag, 4, 1, n) for tag, n in rows) + b"\0" * 4
        self.assertEqual(adapter._check_whole(self.save("whole.rw2", table.ljust(200 + 8000, b"\0"))), {})
        self.refuse(self.save("cut.rw2", table.ljust(200 + 7999, b"\0")), "image.incomplete")
        for part in (0, 3, 100, len(whole) // 2):
            self.refuse(self.save("cut.dng", whole[:part]), "image.unreadable")
        self.refuse(self.save("cut.dng", whole[:-40]), "image.incomplete")          # only its colour table is missing
        picture = io.BytesIO()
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
