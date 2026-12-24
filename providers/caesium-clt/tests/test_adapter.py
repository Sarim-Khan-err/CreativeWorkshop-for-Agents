"""Provider tests for caesium-clt adapter."""
import base64
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "adapter.py")
IMG = os.path.join(ROOT, "conformance", "fixtures", "image", "landscape.png")
GIF = os.path.join(ROOT, "conformance", "fixtures", "image", "anim.gif")
ROTATED_JPEG = (
    "/9j/4AAQSkZJRgABAQAAAQABAAD/4QAiRXhpZgAATU0AKgAAAAgAAQESAAMAAAABAAYAAAAAAAD/2wBDAAgGBgcGBQgHBwcJCQgK"
    "DBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIy"
    "MjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/wAARCAABAAEDASIAAhEBAxEB/8QAHwAAAQUBAQEB"
    "AQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAk"
    "M2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKj"
    "pKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAA"
    "AAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl"
    "8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmq"
    "srO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwD5/ooooA//2Q=="
)
ALPHA_WEBP = (      # 8x8, transparent, with a colour profile and an orientation tag
    "UklGRiwBAABXRUJQVlA4WAoAAAA4AAAABwAABwAASUNDUIQAAAAAAAAAAAAAAAAAAAAAAAAAUkdCIFhZWiAAAAAAAAAAAAAAAABhY3Nw"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAABBTFBIDQAAAAEP8K3/iIgw/xH9jwcAVlA4IEoAAADwAgCdASoIAAgAAMASJagCdLoB+AH4gTAC3/wQ7Co00ABh"
    "e3pH/++D6Udwj8ft/vi//HF/98Av/xnOy7/fAL/8Z1/lSH/ykQAAAEVYSUYaAAAATU0AKgAAAAgAAQESAAMAAAABAAYAAAAAAAA="
)

sys.path.insert(0, os.path.dirname(ADAPTER))
import adapter  # noqa: E402
MOVING_WEBP = (      # 16x16, four frames shown for 100, 200, 300 and 400 ms
    "UklGRuYAAABXRUJQVlA4WAoAAAACAAAADwAADwAAQU5JTQYAAAAAAAAAAABBTk1GKAAAAAAAAAAAAA8AAA8AAGQAAAJWUDhMDwAAAC8PwAMABxD9"
    "j/4HIqL/AQBBTk1GKAAAAAAAAAAAAA8AAA8AAMgAAABWUDhMDwAAAC8PwAMAB9D/iP4HIqL/AQBBTk1GKAAAAAAAAAAAAA8AAA8AACwBAABWUDhM"
    "DwAAAC8PwAMABxDR//4HIqL/AQBBTk1GKgAAAAAAAAAAAA8AAA8AAJABAABWUDhMEQAAAC8PwAMAB9D//ve//4GI6H8AAA=="
)
MOVING_PNG = (      # 16x16, the same four frames
    "iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAYAAAAf8/9hAAAACGFjVEwAAAAEAAAAAHzNZtAAAAAaZmNUTAAAAAAAAAAQAAAAEAAAAAAAAAAAAAEA"
    "BQAAaBqIGAAAACVJREFUeJxj/M/A8J+BAsBEieZRAyCAiYFCwDRqAMNoGDBQHgYAWG0CHuZTvPwAAAAaZmNUTAAAAAEAAAAQAAAAEAAAAAAAAAAA"
    "AAEABQAA82lizAAAAClmZEFUAAAAAnicY2T4z/CfgQLARInmUQMggImBQsA0agDDaBgwUB4GAFduAh4/QZG3AAAAGmZjVEwAAAADAAAAEAAAABAA"
    "AAAAAAAAAAABAAUAAB7/sSUAAAApZmRBVAAAAAR4nGNkYPj/n4ECwESJ5lEDIICJgULANGoAw2gYMFAeBgBWbwIeENphhAAAABpmY1RMAAAABQAA"
    "ABAAAAAQAAAAAAAAAAAAAQAFAADzNcNfAAAAKmZkQVQAAAAGeJxj/P///38GCgATJZpHDYAAJgYKAdOoAQyjYcBAeRgAAGvKBBzATaYHAAAAAElF"
    "TkSuQmCC"
)


class CaesiumTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, *requests):
        bin_dir = os.path.join(os.path.dirname(os.path.dirname(sys.executable)), "bin")
        env = {**os.environ, "CW_BIN_DIR": bin_dir, "PYTHONUTF8": "1"}
        lines = "".join(json.dumps({"jsonrpc": "2.0", "id": i, **r}) + "\n" for i, r in enumerate(requests))
        out = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=lines, capture_output=True,
                             text=True, encoding="utf-8", env=env).stdout
        return [json.loads(line) for line in out.splitlines()]

    def test_lossy_lossless_and_gif(self):
        lossy = self.call({"method": "invoke", "params": {
            "capability": "image.compress.lossy@1", "settings": {"quality": 70, "max_size": 0, "keep_metadata": False},
            "inputs": {"image": {"path": IMG, "format": "png"}}, "output_dir": tempfile.mkdtemp(dir=self.tmp),
        }})[0]["result"]["outputs"]["image"]
        self.assertTrue(os.path.isfile(lossy["path"]))
        self.assertGreater(lossy["props"]["bytes_after"], 0)

        opt = self.call({"method": "invoke", "params": {
            "capability": "image.compress.optimize@1", "settings": {"keep_metadata": False},
            "inputs": {"image": {"path": IMG, "format": "png"}}, "output_dir": tempfile.mkdtemp(dir=self.tmp),
        }})[0]["result"]["outputs"]["image"]
        self.assertTrue(os.path.isfile(opt["path"]))

        gif = self.call({"method": "invoke", "params": {
            "capability": "image.animated.optimize@1", "settings": {"quality": 80, "lossless": False},
            "inputs": {"image": {"path": GIF, "format": "gif"}}, "output_dir": tempfile.mkdtemp(dir=self.tmp),
        }})[0]["result"]["outputs"]["image"]
        self.assertEqual(gif["format"], "gif")
        self.assertTrue(os.path.isfile(gif["path"]))

    def compress(self, path, capability, settings):
        out = self.call({"method": "invoke", "params": {
            "capability": capability, "settings": settings, "inputs": {"image": {"path": path}},
            "output_dir": tempfile.mkdtemp(dir=self.tmp)}})[0]["result"]["outputs"]["image"]["path"]
        with open(out, "rb") as f:
            return f.read()

    RUNS = (("image.compress.lossy@1", {"quality": 60}), ("image.compress.lossy@1", {"max_size": 3000}),
            ("image.compress.lossy@1", {"quality": 60, "keep_metadata": True}), ("image.compress.optimize@1", {}))

    def test_png_keeps_its_colour_profile(self):
        def chunk(name, data):
            return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))

        icc = (bytes(16) + b"RGB XYZ " + bytes(12) + b"acsp").ljust(132, b"\0")
        rows = b"".join(b"\0" + bytes(v for x in range(32) for v in (x * 8, y * 8, 60)) for y in range(32))
        path = os.path.join(self.tmp, "wide.png")
        with open(path, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 32, 32, 8, 2, 0, 0, 0))
                    + chunk(b"iCCP", b"icc\0\0" + zlib.compress(icc)) + chunk(b"IDAT", zlib.compress(rows))
                    + chunk(b"IEND", b""))
        for capability, settings in self.RUNS:
            with self.subTest(capability=capability, settings=settings):
                chunks = adapter._chunks(self.compress(path, capability, settings))
                names = [name for name, _ in chunks]
                self.assertEqual(names.count(b"iCCP"), 1)
                self.assertLess(names.index(b"iCCP"), min(names.index(n) for n in names if n in (b"PLTE", b"IDAT")))
                profile = dict(chunks)[b"iCCP"]
                self.assertEqual(zlib.decompress(profile[profile.index(b"\0", 8) + 2:-4]), icc)

    def test_transparent_webp_stays_readable_with_its_profile(self):
        path = os.path.join(self.tmp, "wide.webp")
        with open(path, "wb") as f:
            f.write(base64.b64decode(ALPHA_WEBP))
        for capability, settings in self.RUNS:
            with self.subTest(capability=capability, settings=settings):
                data = self.compress(path, capability, settings)
                self.assertEqual(struct.unpack_from("<I", data, 4)[0], len(data) - 8)
                (first, header), (second, _), *rest = adapter._chunks(data)
                self.assertEqual((first, second), (b"VP8X", b"ICCP"))      # the only order decoders accept
                self.assertEqual(header[12:18], b"\7\0\0\7\0\0")           # 8x8, stored minus one
                has_exif = any(name == b"EXIF" for name, _ in rest)
                self.assertEqual(header[8], 0x20 | 0x10 | 0x08 * has_exif)  # profile, transparency, metadata
                self.assertEqual(has_exif or not settings.get("keep_metadata"), True)

    def test_size_limit_applies_to_the_final_webp(self):
        path = os.path.join(self.tmp, "wide.webp")
        with open(path, "wb") as f:
            f.write(base64.b64decode(ALPHA_WEBP))
        self.assertLessEqual(len(self.compress(path, "image.compress.lossy@1", {"max_size": 300})), 300)
        dest = tempfile.mkdtemp(dir=self.tmp)
        with self.assertRaisesRegex(ValueError, "200 bytes"):
            adapter.compress_lossy(path, {"max_size": 200}, dest)
        self.assertFalse(os.path.exists(os.path.join(dest, "compressed.webp")))

    def test_invalid_profile_does_not_get_copied(self):
        profile = b"\0\0\0\x08iCCPicc\0\0bad" + bytes(4)
        target = os.path.join(self.tmp, "test.png")
        shutil.copyfile(IMG, target)
        with self.assertRaisesRegex(ValueError, "colour profile"):
            adapter._restore_profile(target, profile)

    def test_a_tiff_is_sent_to_a_tool_that_reads_it(self):
        for name, header in (("a.tif", b"II*\0"), ("b.tiff", b"MM\0*"), ("no-extension", b"II*\0")):
            path = os.path.join(self.tmp, name)
            with open(path, "wb") as f:
                f.write(header + bytes(64))
            for op in ("lossy", "optimize"):
                with self.subTest(name=name, op=op):
                    error = self.call({"method": "invoke", "params": {
                        "capability": f"image.compress.{op}@1", "settings": {},
                        "inputs": {"image": {"path": path, "format": "tiff"}}, "output_dir": self.tmp}})[0]["error"]
                    self.assertIn("TIFF", error["message"])
                    self.assertIn("image.compress.web-budget", error["data"]["fix"])

    def test_unreadable_input_is_named(self):
        with open(IMG, "rb") as f:
            truncated_png = f.read(100)
        for name, data, expected in (("empty.png", b"", "input file is empty"),
                                     ("photo.bmp", b"BM" + bytes(56), "could not read the input image"),
                                     ("truncated.png", truncated_png, "Error compressing file")):
            with self.subTest(name=name):
                src = os.path.join(self.tmp, name)
                with open(src, "wb") as f:
                    f.write(data)
                response = self.call({"method": "invoke", "params": {
                    "capability": "image.compress.lossy@1", "inputs": {"image": {"path": src}},
                    "output_dir": tempfile.mkdtemp(dir=self.tmp),
                }})[0]
                self.assertIn(expected, response["error"]["message"])

    def test_skipped_compression_keeps_the_original_image(self):
        # Require more savings than the input size so the CLI explicitly skips this image.
        out = adapter._run_compress(IMG, ["-q", "78", "--min-savings", "1MB"], self.tmp)["image"]
        with open(IMG, "rb") as src, open(out["path"], "rb") as saved:
            self.assertEqual(src.read(), saved.read())

    def test_bad_quality_is_not_reported_as_an_input_error(self):
        src = os.path.join(self.tmp, "empty.png")
        with open(src, "wb"):
            pass
        response = self.call({"method": "invoke", "params": {
            "capability": "image.compress.lossy@1", "settings": {"quality": 101},
            "inputs": {"image": {"path": src}}, "output_dir": self.tmp,
        }})[0]
        self.assertIn("--quality", response["error"]["message"])

    def test_stripped_output_keeps_exif_orientation(self):
        # 1x1 JPEG tagged "rotate 90" (EXIF orientation 6), the way phones save portraits.
        src = os.path.join(self.tmp, "portrait.jpg")
        with open(src, "wb") as f:
            f.write(base64.b64decode(ROTATED_JPEG))
        for cap in ("image.compress.lossy@1", "image.compress.optimize@1"):
            out = self.call({"method": "invoke", "params": {
                "capability": cap, "inputs": {"image": {"path": src, "format": "jpeg"}},
                "output_dir": tempfile.mkdtemp(dir=self.tmp),
            }})[0]["result"]["outputs"]["image"]
            with open(out["path"], "rb") as f:
                data = f.read()
            # Orientation entry (tag 0x0112, SHORT, count 1, value 6) in either byte order.
            self.assertTrue(b"\x01\x12\x00\x03\x00\x00\x00\x01\x00\x06" in data
                            or b"\x12\x01\x03\x00\x01\x00\x00\x00\x06\x00" in data, cap)


    def save(self, name, data):
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def test_animations_keep_their_frames_and_timing(self):
        webp = self.save("moving.webp", base64.b64decode(MOVING_WEBP))
        png = self.save("moving.png", base64.b64decode(MOVING_PNG))
        for capability in ("image.compress.lossy@1", "image.compress.optimize@1", "image.animated.optimize@1"):
            with self.subTest(capability=capability):
                data, at, times = self.compress(webp, capability, {}), 12, []
                while at < len(data):
                    size = int.from_bytes(data[at + 4:at + 8], "little")
                    if data[at:at + 4] == b"ANMF":
                        times.append(int.from_bytes(data[at + 20:at + 23], "little"))
                    at += 8 + size + size % 2
                self.assertEqual(times, [100, 200, 300, 400])
                self.assertEqual(self.compress(png, capability, {}).count(b"fcTL"), 4)

    def test_animation_after_a_long_png_comment(self):
        png = base64.b64decode(MOVING_PNG)
        text = b"tEXtComment\0" + b"a" * 5000
        chunk = struct.pack(">I", len(text) - 4) + text + struct.pack(">I", zlib.crc32(text))
        path = self.save("commented.png", png[:33] + chunk + png[33:])
        self.assertEqual(self.compress(path, "image.compress.lossy@1", {}).count(b"fcTL"), 4)

    def test_print_size_survives(self):
        def chunk(name, data):
            return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))
        rows = b"".join(b"\0" + bytes((x * y) % 256 for x in range(192)) for y in range(64))
        density = chunk(b"pHYs", struct.pack(">IIB", 11811, 11811, 1))
        png = self.save("print.png", b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 64, 64, 8, 2, 0, 0, 0))
                        + density + chunk(b"IDAT", zlib.compress(rows, 1)) + chunk(b"IEND", b""))
        jpeg = base64.b64decode(ROTATED_JPEG)
        jpeg = self.save("print.jpg", jpeg[:13] + b"\x01\x01\x2c\x01\x2c" + jpeg[18:])
        for capability in ("image.compress.lossy@1", "image.compress.optimize@1"):
            with self.subTest(capability=capability):
                data = self.compress(png, capability, {})
                self.assertEqual(data.count(density), 1)
                self.assertLess(data.index(density), data.index(b"IDAT"))
                self.assertEqual(self.compress(jpeg, capability, {})[13:18], b"\x01\x01\x2c\x01\x2c")

    def test_compression_never_makes_a_picture_larger(self):
        def chunk(name, data):
            return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))
        rows = b"".join(b"\0" + b"".join(struct.pack(">H", x * 256) for x in range(256)) for _ in range(64))
        parts = [b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 256, 64, 16, 0, 0, 0, 0)),
                 chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b"")]
        plain = b"".join(parts)
        self.assertEqual(self.compress(self.save("plain.png", plain), "image.compress.lossy@1", {}), plain)
        # The original must not come back when that would pass on a private note.
        noted = self.save("noted.png", chunk(b"tEXt", b"Comment\0home address").join(parts))
        self.assertNotIn(b"home address", self.compress(noted, "image.compress.lossy@1", {}))


if __name__ == "__main__":
    unittest.main()
