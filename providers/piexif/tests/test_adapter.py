import json
import os
import sys
import tempfile
import unittest
import wave

from mutagen.flac import FLAC, Picture
from mutagen.wave import RiffFile
from PIL import ExifTags, Image, ImageCms, PngImagePlugin

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import adapter  # noqa: E402


class TestPiexifAdapter(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.jpg = os.path.join(self.tmp.name, "photo.jpg")
        Image.new("RGB", (64, 48), (120, 80, 40)).save(self.jpg, format="JPEG")

    def tearDown(self):
        self.tmp.cleanup()

    def test_title_edits_preserve_jpeg_and_webp_pixels_and_profile(self):
        image = Image.frombytes("RGB", (16, 16), bytes(range(256)) * 3)
        profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        exif = Image.Exif()
        exif[ExifTags.Base.DocumentName] = "Original"
        for ext in ("jpg", "webp"):
            with self.subTest(ext=ext):
                src = os.path.join(self.tmp.name, f"source.{ext}")
                image.save(src, quality=95, exif=exif, icc_profile=profile, dpi=(300, 240))
                tagged, _, _ = adapter._write_metadata(src, self.tmp.name, {"title": "Revised"})
                with Image.open(src) as original, Image.open(tagged) as result:
                    self.assertEqual(result.getexif()[ExifTags.Base.DocumentName], "Revised")
                    self.assertEqual(result.tobytes(), original.tobytes())
                    self.assertEqual(result.info.get("icc_profile"), profile)
                    if ext == "jpg":
                        self.assertEqual(result.info["dpi"], (300, 240))

    def test_strip_keeps_jpeg_quality_and_lossless_webp_pixels(self):
        image = Image.effect_noise((64, 64), 60).convert("RGB")
        jpg = os.path.join(self.tmp.name, "fine.jpg")
        webp = os.path.join(self.tmp.name, "exact.webp")
        image.save(jpg, quality=97, subsampling=0)
        image.save(webp, lossless=True)
        for src in (jpg, webp):
            with self.subTest(src=src):
                stripped, _, _ = adapter._strip_metadata(src, self.tmp.name, True, True)
                with Image.open(src) as original, Image.open(stripped) as result:
                    if src == jpg:
                        self.assertEqual(result.quantization, original.quantization)
                    else:
                        self.assertEqual(result.tobytes(), original.tobytes())

    def test_cmyk_jpeg_replaces_existing_exif(self):
        src = os.path.join(self.tmp.name, "print.jpeg")
        exif = Image.Exif()
        exif[ExifTags.Base.DocumentName] = "Original"
        Image.new("CMYK", (16, 16)).save(src, exif=exif)
        tagged, _, props = adapter._write_metadata(src, self.tmp.name, {"title": "Revised"})
        with Image.open(tagged) as result:
            self.assertEqual(result.mode, "CMYK")
            self.assertEqual(props["mode"], result.mode)
            self.assertEqual(sum(data.startswith(b"Exif\0\0") for _, data in result.applist), 1)
            self.assertEqual(result.getexif()[ExifTags.Base.DocumentName], "Revised")

    def test_read_reports_tiff_title_and_author(self):
        src = os.path.join(self.tmp.name, "scan.tiff")
        Image.new("RGB", (8, 8)).save(src)
        tagged, _, _ = adapter._write_metadata(src, self.tmp.name, {"title": "Scan", "author": "Alice"})
        tags = adapter._read_metadata(tagged)["tags"]["exif"]
        self.assertEqual((tags["0th.DocumentName"], tags["0th.Artist"]), ("Scan", "Alice"))
        self.assertNotIn("0th.StripOffsets", tags)

    def test_png_edits_keep_palette_transparency_and_unrelated_text(self):
        src = os.path.join(self.tmp.name, "indexed.png")
        im = Image.new("P", (2, 1))
        im.putpalette([255, 0, 0, 0, 255, 0])
        im.putpixel((1, 0), 1)
        tags = PngImagePlugin.PngInfo()
        tags.add_text("Author", "Alice")
        im.save(src, transparency=1, pnginfo=tags)
        tagged, _, _ = adapter._write_metadata(src, self.tmp.name, {"title": "Test"})
        with Image.open(tagged) as result:
            self.assertEqual(result.text, {"Author": "Alice", "Title": "Test"})
        for orient in (True, False):
            stripped, _, _ = adapter._strip_metadata(tagged, self.tmp.name, True, orient)
            with Image.open(stripped) as result, Image.open(src) as original:
                self.assertEqual(result.text, {})
                self.assertEqual(result.convert("RGBA").tobytes(), original.convert("RGBA").tobytes())

    def test_metadata_edits_cannot_silently_drop_frames_or_pass_through(self):
        path = os.path.join(self.tmp.name, "animated.png")
        Image.new("RGB", (2, 2)).save(path, save_all=True, append_images=[Image.new("RGB", (2, 2), "red")])
        for src in (path, os.path.join(self.tmp.name, "unknown.bin")):
            if src != path:
                with open(src, "wb") as f:
                    f.write(b"private")
            with self.assertRaises(ValueError):
                adapter._strip_metadata(src, self.tmp.name, True, True)
            with self.assertRaises(ValueError):
                adapter._write_metadata(src, self.tmp.name, {"author": "Alice"})

    def test_wave_tags_round_trip(self):
        src = os.path.join(self.tmp.name, "clip.wav")
        with wave.open(src, "wb") as f:
            f.setparams((1, 2, 8000, 0, "NONE", ""))
            f.writeframes(bytes(range(256)))
        with open(src, "r+b") as f:
            riff = RiffFile(f)
            riff.insert_chunk("LIST", b"adtl")
            f.seek(0)
            original = f.read()
            riff.insert_chunk("LIST", b"INFO").insert_chunk("IART", b"Alice\0")
            riff.insert_chunk("LIST", b"INFO").insert_chunk("INAM", b"Private\0")
        tagged, _, _ = adapter._write_metadata(src, self.tmp.name, {"title": "Music", "description": "Test"})
        self.assertCountEqual(adapter._read_metadata(tagged)["tags"].values(), ["Music", "Test"])
        stripped, _, _ = adapter._strip_metadata(tagged, self.tmp.name, True, True)
        self.assertEqual(adapter._read_metadata(stripped)["tags"], {})
        with open(stripped, "rb") as f:
            self.assertEqual(f.read(), original)

    def test_strip_removes_flac_artwork(self):
        path = os.path.join(self.tmp.name, "song.flac")
        # a FLAC header alone: 44.1 kHz, stereo, 16-bit, no samples
        info = (4096).to_bytes(2, "big") * 2 + bytes(6) + (44100 << 44 | 1 << 41 | 15 << 36).to_bytes(8, "big") + bytes(16)
        with open(path, "wb") as f:
            f.write(b"fLaC\x80" + len(info).to_bytes(3, "big") + info)
        song = FLAC(path)
        song["artist"] = ["Jane Roe"]
        cover = Picture()
        cover.type, cover.mime, cover.desc, cover.data = 3, "image/jpeg", "Jane at home", b"\xff\xd8\xff\xd9"
        song.add_picture(cover)
        song.save()
        stripped, _, _ = adapter._strip_metadata(path, self.tmp.name, True, True)
        clean = FLAC(stripped)
        self.assertFalse(clean.tags)
        self.assertEqual(clean.pictures, [])
        with open(stripped, "rb") as f:
            self.assertNotIn(b"Jane", f.read())

    def test_write_read_strip(self):
        out_dir = os.path.join(self.tmp.name, "out")
        os.makedirs(out_dir)

        rw = adapter.invoke({
            "capability": "media.metadata.write@1",
            "inputs": {"file": {"path": self.jpg, "format": "jpg"}},
            "settings": {"author": "Alice", "copyright": "CC0", "description": "Test shot"},
            "output_dir": out_dir,
        })
        tagged = rw["outputs"]["file"]["path"]

        rr = adapter.invoke({
            "capability": "media.metadata.read@1",
            "inputs": {"file": {"path": tagged, "format": "jpg"}},
            "settings": {},
            "output_dir": out_dir,
        })
        with open(rr["outputs"]["metadata"]["path"], encoding="utf-8") as f:
            meta = json.load(f)
        self.assertEqual(meta["tags"]["exif"]["0th.Artist"], "Alice")

        rs = adapter.invoke({
            "capability": "media.metadata.strip@1",
            "inputs": {"file": {"path": tagged, "format": "jpg"}},
            "settings": {"keep_icc": True},
            "output_dir": out_dir,
        })
        stripped = rs["outputs"]["file"]["path"]
        rr2 = adapter.invoke({
            "capability": "media.metadata.read@1",
            "inputs": {"file": {"path": stripped, "format": "jpg"}},
            "settings": {},
            "output_dir": out_dir,
        })
        with open(rr2["outputs"]["metadata"]["path"], encoding="utf-8") as f:
            meta2 = json.load(f)
        self.assertNotIn("exif", meta2["tags"])

    def test_tiff_write_keeps_existing_text_tags(self):
        src = os.path.join(self.tmp.name, "owned.tif")
        Image.new("RGB", (8, 8)).save(src, tiffinfo={ExifTags.Base.Artist: "José".encode("utf-8"),
                                                     ExifTags.Base.Copyright: "(c) Alice",
                                                     ExifTags.Base.PageName: "Cover"})
        tagged, _, _ = adapter._write_metadata(src, self.tmp.name, {"title": "Scan"})
        with Image.open(tagged) as out:
            self.assertEqual(out.tag_v2[ExifTags.Base.PageName], "Cover")
        tags = adapter._read_metadata(tagged)["tags"]["exif"]
        self.assertEqual((tags["0th.DocumentName"], tags["0th.Artist"], tags["0th.Copyright"]),
                         ("Scan", "José", "(c) Alice"))

    def test_tiff_text_keeps_non_ascii_characters(self):
        src = os.path.join(self.tmp.name, "scan.tif")
        Image.new("RGB", (8, 8)).save(src)
        tagged, _, _ = adapter._write_metadata(src, self.tmp.name, {"title": "Café 日本", "author": "José"})
        with Image.open(tagged) as result:
            tags = result.getexif()
            for tag, expected in ((ExifTags.Base.DocumentName, "Café 日本"), (ExifTags.Base.Artist, "José")):
                self.assertEqual(tags[tag].encode("latin-1").decode("utf-8"), expected)


if __name__ == "__main__":
    unittest.main()
