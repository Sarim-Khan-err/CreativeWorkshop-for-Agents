import hashlib
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import adapter  # noqa: E402


class TestFiletypePyAdapter(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.png = os.path.join(self.tmp.name, "mislabeled.bin")
        with open(self.png, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)

    def tearDown(self):
        self.tmp.cleanup()

    def test_text_signatures_follow_the_outer_document(self):
        for sample, expected in (
            ("<html><body><svg/></body></html>", "html"),
            ('\ufeff{"icon":"<svg/>"}', "json"),
            ('<?xml version="1.0"?><svg/>', "svg"),
            ("x" * 4095 + "☃", "txt"),
        ):
            with open(self.png, "w", encoding="utf-8") as f:
                f.write(sample)
            self.assertEqual(adapter._probe_file_type(self.png)["extension"], expected)

    def probe(self, data):
        with open(self.png, "wb") as f:
            f.write(data)
        info = adapter._probe_file_type(self.png)
        return info["extension"], info["category"]

    def test_sentences_are_not_mistaken_for_binary_files(self):
        for text in (b"BMW is a car brand", b"A file starts with %PDF-1.7", b"glTF is a format", b"MZ is a prefix", b"ID3 tags explained", b"GIF is a format", b"FWS notes",
                     b"BZh is short for bzip"):
            self.assertEqual(self.probe(text), ("txt", "text"), text)
        self.assertEqual(self.probe(b"BM" + (58).to_bytes(4, "little") + bytes(4) + b"\x36\0\0\0\x28" + bytes(43))[0], "bmp")
        self.assertEqual(self.probe(b"ID3\x03\0\0\0\0\0\x0a" + bytes(20))[0], "mp3")
        self.assertEqual(self.probe(b"GIF89a\1\0\1\0\x80\0\0" + b"\xff" * 6 + b",\0\0\0\0\1\0\1\0\0\2\2D\1\0;")[0], "gif")
        for text, extension in ((b"%PDF-1.7\n% plain", "pdf"), (b"%!PS-Adobe-3.0", "ps"), (b"{\\rtf1 hi}", "rtf")):
            self.assertEqual(self.probe(text)[0], extension)

    def test_text_in_other_encodings_is_still_text(self):
        for encoding in ("utf-16", "cp1252"):
            self.assertEqual(self.probe("caf\u00e9 au lait, s'il vous pla\u00eet".encode(encoding)), ("txt", "text"), encoding)
        self.assertEqual(self.probe('{"name": "caf\u00e9"}'.encode("utf-16")), ("json", "data"))
        self.assertEqual(self.probe(b"\xff\xfe" + bytes(40))[1], "binary")
        self.assertEqual(self.probe(bytes(range(128, 256)) * 4)[1], "binary")

    def test_subtitles_are_recognised(self):
        self.assertEqual(self.probe(b"\xef\xbb\xbf1\r\n00:00:01,000 --> 00:00:02,000\r\nHi\r\n"), ("srt", "subtitle"))
        self.assertEqual(self.probe(b"[Script Info]\nTitle: x\n"), ("ass", "subtitle"))
        self.assertEqual(self.probe(b"WEBVTT\n\n00:01.000 --> 00:02.000\nHi\n"), ("vtt", "subtitle"))
        self.assertEqual(self.probe(b"1\n12:30 lunch --> cafe\n"), ("txt", "text"))

    def test_svg_is_found_after_comments_and_declarations(self):
        for start in ("<!-- <b>made</b> by hand -->", '<!DOCTYPE svg [<!ENTITY a "<b>">]>', "<!-- " + "x" * 9000 + " -->"):
            for name in ("svg", "svg:svg"):
                svg = f'<?xml version="1.0"?>\n{start}\n<{name} xmlns:svg="http://www.w3.org/2000/svg"/>'
                self.assertEqual(self.probe(svg.encode()), ("svg", "vector"), (start[:20], name))
        self.assertEqual(self.probe(b'<?xml version="1.0"?><!-- <svg/> --><feed/>'), ("xml", "data"))

    def test_newer_containers_are_recognised(self):
        for brand, expected in ((b"iso5", ("mp4", "video")), (b"iso6", ("mp4", "video")), (b"dash", ("mp4", "video")),
                                (b"heix", ("heic", "image")), (b"avif", ("avif", "image")), (b"M4A ", ("m4a", "audio"))):
            self.assertEqual(self.probe(b"\0\0\0\x14ftyp" + brand + bytes(4) + brand + bytes(40)), expected, brand)
        self.assertEqual(self.probe(b"glTF\2\0\0\0" + bytes(40)), ("glb", "model"))
        self.assertEqual(self.probe(b"\xff\x0a" + bytes(40)), ("jxl", "image"))
        self.assertEqual(self.probe(b"\n\n%PDF-1.4\n\xe2\xe3\0")[0], "pdf")

    def test_checksums_are_compared_with_the_right_algorithm(self):
        with open(self.png, "rb") as f:
            data = f.read()
        for name in ("sha512", "sha256", "sha1", "md5"):
            digest = hashlib.new(name, data).hexdigest()
            for expected in (digest, f" {digest.upper()}\n", f"{name}:{digest}", f"{digest} *cafe1234.zip",
                             f"{name.upper()} (photo.png) = {digest}"):
                for algorithm in ("all", "sha256", "crc32"):
                    result = adapter._checksums(self.png, algorithm, expected)
                    self.assertEqual((result["verified"], result["matched_algorithm"]), (True, name), (algorithm, expected))
            self.assertFalse(adapter._checksums(self.png, "all", digest[:-1] + ("0" if digest[-1] != "0" else "1"))["verified"])
        self.assertFalse(adapter._checksums(self.png, "all", "not a checksum")["verified"])
        self.assertEqual(list(adapter._checksums(self.png, "md5", "")["checksums"]), ["md5"])

    def test_filename_is_not_a_checksum(self):
        with open(self.png, "rb") as f:
            name = hashlib.sha256(f.read()).hexdigest() + ".png"
        for line in (f"{'0' * 32} *{name}", f"MD5 ({name}) = {'0' * 32}"):
            self.assertFalse(adapter._checksums(self.png, "all", line)["verified"])

    def test_probe_and_checksum(self):
        out_dir = os.path.join(self.tmp.name, "out")
        os.makedirs(out_dir)

        r1 = adapter.invoke({
            "capability": "media.probe.file-type@1",
            "inputs": {"file": {"path": self.png, "format": "bin"}},
            "settings": {},
            "output_dir": out_dir,
        })
        with open(r1["outputs"]["info"]["path"], encoding="utf-8") as f:
            info = json.load(f)
        self.assertEqual(info["extension"], "png")
        self.assertEqual(info["mime"], "image/png")

        with open(self.png, "rb") as f:
            want_sha = hashlib.sha256(f.read()).hexdigest()
        r2 = adapter.invoke({
            "capability": "media.hash.checksum@1",
            "inputs": {"file": {"path": self.png, "format": "bin"}},
            "settings": {"algorithm": "all", "expected": want_sha},
            "output_dir": out_dir,
        })
        with open(r2["outputs"]["checksums"]["path"], encoding="utf-8") as f:
            ck = json.load(f)
        self.assertTrue(ck["verified"])
        self.assertEqual(ck["matched_algorithm"], "sha256")


if __name__ == "__main__":
    unittest.main()
