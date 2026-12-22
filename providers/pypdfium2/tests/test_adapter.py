"""Provider tests for pypdfium2 adapter."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "adapter.py")
SAMPLE_PDF = os.path.join(ROOT, "conformance", "fixtures", "document", "sample.pdf")


class Pypdfium2Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, *requests):
        lines = "".join(json.dumps({"jsonrpc": "2.0", "id": i, **r}) + "\n" for i, r in enumerate(requests))
        env = {**os.environ, "PYTHONUTF8": "1"}
        out = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=lines, capture_output=True, text=True,
                             encoding="utf-8", env=env).stdout
        return [json.loads(line) for line in out.splitlines()]

    def test_invalid_page_selection_never_extracts_the_entire_document(self):
        for pages in ("3", "2-1", "0", "1,3", "1-3", ",", "-"):
            with self.subTest(pages=pages):
                response = self.call({"method": "invoke", "params": {
                    "capability": "document.extract.text@1", "settings": {"pages": pages},
                    "inputs": {"document": {"path": SAMPLE_PDF, "format": "pdf"}}, "output_dir": self.tmp,
                }})[0]
                self.assertEqual(response["error"]["data"]["code"], "provider.failed")

    def test_render_shows_filled_form_values(self):
        # A one-page form whose only visible content is the field's appearance: a black box.
        source = os.path.join(self.tmp, "form.pdf")
        ink = b"0 g 0 0 80 80 re f"
        objects = [
            b"<</Type/Catalog/Pages 2 0 R/AcroForm<</Fields[4 0 R]>>>>",
            b"<</Type/Pages/Count 1/Kids[3 0 R]>>",
            b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 100 100]/Annots[4 0 R]>>",
            b"<</Type/Annot/Subtype/Widget/FT/Tx/T(name)/V(Ada)/F 4/Rect[10 10 90 90]/AP<</N 5 0 R>>>>",
            b"<</Type/XObject/Subtype/Form/BBox[0 0 80 80]/Length %d>>stream\n%s\nendstream" % (len(ink), ink),
        ]
        with open(source, "wb") as f:
            f.write(b"%PDF-1.7\n")
            offsets = []
            for number, body in enumerate(objects, 1):
                offsets.append(f.tell())
                f.write(b"%d 0 obj\n%s\nendobj\n" % (number, body))
            xref = f.tell()
            f.write(b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % o for o in offsets))
            f.write(b"trailer\n<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % xref)
        img = self.call({"method": "invoke", "params": {
            "capability": "document.render.pages@1", "settings": {"dpi": 72},
            "inputs": {"document": {"path": source}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["image"]
        with Image.open(img["path"]) as rendered:
            self.assertEqual(rendered.getpixel((50, 50)), (0, 0, 0))

    def test_extracted_lines_end_with_a_single_newline(self):
        source = os.path.join(self.tmp, "lines.pdf")
        text = b"BT /F1 12 Tf 72 700 Td (Line one) Tj 0 -20 Td (Line two) Tj ET"
        objects = [
            b"<</Type/Catalog/Pages 2 0 R>>",
            b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
            b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
            b"<</Length %d>>stream\n%s\nendstream" % (len(text), text),
            b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
        ]
        with open(source, "wb") as f:
            f.write(b"%PDF-1.7\n" + b"".join(b"%d 0 obj\n%s\nendobj\n" % (n, body) for n, body in enumerate(objects, 1))
                    + b"trailer\n<</Root 1 0 R/Size 6>>\n%%EOF")
        out = self.call({"method": "invoke", "params": {
            "capability": "document.extract.text@1", "settings": {},
            "inputs": {"document": {"path": source, "format": "pdf"}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["text"]
        with open(out["path"], "rb") as f:
            self.assertEqual(f.read(), b"Line one\nLine two\n")

    def test_extract_text_and_render_pages(self):
        txt = self.call({"method": "invoke", "params": {
            "capability": "document.extract.text@1", "settings": {"pages": ""},
            "inputs": {"document": {"path": SAMPLE_PDF, "format": "pdf"}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["text"]
        with open(txt["path"], encoding="utf-8") as f:
            content = f.read()
        self.assertIn("CreativeWorkshop", content)

        img = self.call({"method": "invoke", "params": {
            "capability": "document.render.pages@1", "settings": {"page": 1, "dpi": 100, "format": "png"},
            "inputs": {"document": {"path": SAMPLE_PDF, "format": "pdf"}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["image"]
        self.assertGreater(img["props"]["width"], 100)
        self.assertGreater(img["props"]["height"], 100)

    def test_stacked_jpeg_over_the_size_limit_says_what_to_do(self):
        source = os.path.join(self.tmp, "long.pdf")
        pages = [Image.new("RGB", (10, 1000)) for _ in range(66)]
        pages[0].save(source, save_all=True, append_images=pages[1:], resolution=72)
        res = self.call({"method": "invoke", "params": {
            "capability": "document.render.pages@1", "settings": {"page": 0, "dpi": 72, "format": "jpeg"},
            "inputs": {"document": {"path": source}}, "output_dir": self.tmp,
        }})[0]
        self.assertIn("use format png", res["error"]["message"])


if __name__ == "__main__":
    unittest.main()
