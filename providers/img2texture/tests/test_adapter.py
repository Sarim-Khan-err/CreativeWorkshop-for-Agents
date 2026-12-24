"""Provider tests for img2texture adapter."""
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

from PIL import Image, ImageCms

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "adapter.py")
IMG = os.path.join(ROOT, "conformance", "fixtures", "image", "landscape.png")


class Img2TextureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, *requests):
        lines = "".join(json.dumps({"jsonrpc": "2.0", "id": i, **r}) + "\n" for i, r in enumerate(requests))
        env = {**os.environ, "PYTHONUTF8": "1"}
        out = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=lines, capture_output=True,
                             text=True, encoding="utf-8", env=env).stdout
        return [json.loads(line) for line in out.splitlines()]

    def test_makes_seamless_tileable_png(self):
        img = self.call({"method": "invoke", "params": {
            "capability": "material.texture.make-tileable@1", "settings": {"overlap": 0.2},
            "inputs": {"image": {"path": IMG, "format": "png"}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["image"]
        self.assertEqual(img["format"], "png")
        self.assertGreater(img["props"]["width"], 100)
        self.assertGreater(img["props"]["height"], 100)

    def test_keeps_orientation_depth_and_transparency(self):
        exif = Image.Exif()
        exif[0x0112] = 6  # stored landscape, displayed portrait
        cases = (("phone.jpg", Image.new("RGB", (100, 60), (0, 0, 255)), {"exif": exif}),
                 ("gray16.png", Image.new("I;16", (100, 60), 20000), {}),
                 ("clear.png", Image.new("RGBA", (100, 60), (255, 0, 0, 0)), {}))
        for name, image, options in cases:
            with self.subTest(name=name):
                path = os.path.join(self.tmp, name)
                image.save(path, **options)
                out = self.call({"method": "invoke", "params": {
                    "capability": "material.texture.make-tileable@1", "inputs": {"image": {"path": path}},
                    "output_dir": self.tmp,
                }})[0]["result"]["outputs"]["image"]
                with Image.open(out["path"]) as result:
                    if name == "phone.jpg":
                        self.assertGreater(result.height, result.width)
                    elif name == "gray16.png":
                        self.assertEqual(result.getpixel((5, 5)), (78, 78, 78))
                    else:
                        self.assertEqual(result.getpixel((5, 5))[3], 0)


    def tile(self, name, image, **options):
        path = os.path.join(self.tmp, name)
        image.save(path, **options)
        out = self.call({"method": "invoke", "params": {
            "capability": "material.texture.make-tileable@1", "inputs": {"image": {"path": path}},
            "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["image"]
        with Image.open(out["path"]) as result:
            result.load()
            return result

    def test_only_a_fitting_colour_profile_is_kept(self):
        rgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        for mode in ("RGB", "RGBA"):
            result = self.tile("photo.png", Image.new(mode, (60, 60), "red"), icc_profile=rgb, dpi=(300, 300))
            self.assertEqual(result.info.get("icc_profile"), rgb, mode)
            self.assertEqual(round(result.info["dpi"][0]), 300)
        # A print or grayscale profile on an RGB picture makes programs refuse it or show wrong colours.
        for name, mode, space in (("print.jpg", "CMYK", b"CMYK"), ("gray.png", "L", b"GRAY"), ("clear.png", "LA", b"GRAY")):
            result = self.tile(name, Image.new(mode, (60, 60)), icc_profile=rgb[:16] + space + rgb[20:])
            self.assertNotIn("icc_profile", result.info, name)

    def test_a_grayscale_profile_is_applied(self):
        # A linear profile: the stored middle gray is meant to look much lighter than it does as sRGB.
        curve = b"curv\0\0\0\0\0\0\0\0"
        white = b"XYZ \0\0\0\0" + struct.pack(">3i", 63190, 65536, 54061)
        tags = struct.pack(">I4sII4sII", 2, b"wtpt", 156, 20, b"kTRC", 176, 12)
        head = struct.pack(">I4sI4s4s4s", 188, b"\0" * 4, 0x02400000, b"mntr", b"GRAY", b"XYZ ") + b"\0" * 12 + b"acsp"
        icc = head + b"\0" * 28 + struct.pack(">3i", 63190, 65536, 54061) + b"\0" * 48 + tags + white + curve
        result = self.tile("linear.png", Image.new("L", (60, 60), 128), icc_profile=icc)
        self.assertGreater(result.getpixel((5, 5))[0], 180)


if __name__ == "__main__":
    unittest.main()
