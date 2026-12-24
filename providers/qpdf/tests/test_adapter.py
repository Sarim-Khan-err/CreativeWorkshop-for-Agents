"""Provider tests for qpdf adapter."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import pikepdf

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "adapter.py")
SAMPLE_PDF = os.path.join(ROOT, "conformance", "fixtures", "document", "sample.pdf")


class QpdfTests(unittest.TestCase):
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

    def test_repair_and_flatten(self):
        rep = self.call({"method": "invoke", "params": {
            "capability": "document.pdf.repair@1", "settings": {"linearize": True},
            "inputs": {"document": {"path": SAMPLE_PDF, "format": "pdf"}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["document"]
        self.assertEqual(rep["props"]["pages"], 2)

        flt = self.call({"method": "invoke", "params": {
            "capability": "document.pdf.flatten@1", "settings": {},
            "inputs": {"document": {"path": SAMPLE_PDF, "format": "pdf"}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["document"]
        self.assertEqual(flt["props"]["pages"], 2)

    def decrypt(self, path, password):
        return self.call({"method": "invoke", "params": {
            "capability": "document.pdf.decrypt@1", "settings": {"password": password},
            "inputs": {"document": {"path": path, "format": "pdf"}}, "output_dir": tempfile.mkdtemp(dir=self.tmp),
        }})[0]

    def test_decrypt_opens_every_kind_of_lock(self):
        with pikepdf.open(SAMPLE_PDF) as pdf:
            text = pdf.pages[0].Contents.read_bytes()
            for level in (2, 3, 4, 6):
                locked = os.path.join(self.tmp, f"locked{level}.pdf")
                pdf.save(locked, encryption=pikepdf.Encryption(user="us\u00e9r", owner="owner", R=level, aes=level >= 4,
                                                               metadata=level >= 4))
                # the same lock written straight into the trailer, as MuPDF does
                with open(locked, "rb") as f:
                    data = f.read()
                ref = re.search(rb"/Encrypt (\d+) 0 R", data)
                lock = re.search(rb"\n" + ref[1] + rb" 0 obj\s*(<<.*?>>)\s*endobj", data, re.S)[1]
                inline = os.path.join(self.tmp, f"inline{level}.pdf")
                with open(inline, "wb") as f:
                    f.write(data[:ref.start()] + b"/Encrypt " + lock + data[ref.end():])
                for path in (locked, inline):
                    for password in ("us\u00e9r", "owner"):
                        out = self.decrypt(path, password)["result"]["outputs"]["document"]
                        self.assertTrue(out["props"]["was_encrypted"])
                        self.assertEqual(out["props"]["pages"], 2)
                        with pikepdf.open(out["path"]) as opened:
                            self.assertFalse(opened.is_encrypted)
                            self.assertEqual(opened.pages[0].Contents.read_bytes(), text)
                    self.assertIn("password", self.decrypt(path, "wrong")["error"]["message"])
        plain = self.decrypt(SAMPLE_PDF, "secret")["result"]["outputs"]["document"]
        self.assertFalse(plain["props"]["was_encrypted"])

    def form(self, value, flags=0, encoding=None, **extra):
        path = os.path.join(self.tmp, "fields.pdf")
        with pikepdf.new() as pdf:
            pdf.add_blank_page()
            font = pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica)
            widget = pdf.make_indirect(pikepdf.Dictionary(
                Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Widget, FT=pikepdf.Name.Tx, F=4, Ff=flags,
                T=pikepdf.String("name"), V=pikepdf.String(value), Rect=[50, 600, 250, 700],
                DA=pikepdf.String("/Helv 12 Tf 0 g"), **extra))
            if encoding:    # how a reader with the right font drew it before
                look = pdf.make_stream(b"/Tx BMC q BT /Own 12 Tf (" + encoding + b") Tj ET Q EMC")
                look.Type, look.Subtype, look.BBox = pikepdf.Name.XObject, pikepdf.Name.Form, [0, 0, 200, 100]
                look.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(Own=font, Helv=font))
                widget.AP = pikepdf.Dictionary(N=look)
            pdf.pages[0].obj.Annots = [widget]
            pdf.Root.AcroForm = pikepdf.Dictionary(Fields=[widget], NeedAppearances=True, DR=pikepdf.Dictionary(
                Font=pikepdf.Dictionary(Helv=pdf.make_indirect(font))))
            pdf.save(path)
        return path

    def flatten(self, path):
        return self.call({"method": "invoke", "params": {
            "capability": "document.pdf.flatten@1", "settings": {},
            "inputs": {"document": {"path": path, "format": "pdf"}}, "output_dir": tempfile.mkdtemp(dir=self.tmp),
        }})[0]

    def lines(self, path):
        response = self.flatten(path)
        self.assertIn("result", response, response)
        with pikepdf.open(response["result"]["outputs"]["document"]["path"]) as pdf:
            return [b"".join(bytes(s) for s in (ops[0] if str(op) == "TJ" else ops) if isinstance(s, pikepdf.String))
                    for form in pdf.pages[0].obj.Resources.XObject.values()
                    for ops, op in pikepdf.parse_content_stream(form) if str(op) in ("Tj", "TJ")]

    def test_flatten_draws_each_kind_of_text_field(self):
        long = "This sentence is much too long for a single line of the box"
        wrapped = self.lines(self.form(long, 1 << 12))
        self.assertGreater(len(wrapped), 1)
        self.assertEqual(b" ".join(wrapped).decode(), long)
        self.assertEqual(self.lines(self.form("one\ntwo", 1 << 12)), [b"one", b"two"])
        self.assertEqual(self.lines(self.form("AB12", 1 << 24, MaxLen=4)), [b"AB12"])
        self.assertEqual(self.lines(self.form("hidden", 1 << 13)), [b"******"])
        self.assertEqual(self.lines(self.form("Zo\u00eb? \u20ac5")), ["Zo\u00eb? \u20ac5".encode("cp1252")])

    def test_flatten_never_replaces_letters_with_question_marks(self):
        for flags in (0, 1 << 12):
            message = self.flatten(self.form("\u0141\u00f3d\u017a\nPL", flags)).get("error", {}).get("message", "")
            self.assertIn("cannot draw every letter in the field 'name'", message)
        self.assertEqual(self.lines(self.form("\u0141\u00f3d\u017a", encoding=b"\1\2\3\4")), [b"\1\2\3\4"])

    def test_locked_pdf_says_what_to_do(self):
        locked = os.path.join(self.tmp, "locked.pdf")
        with pikepdf.open(SAMPLE_PDF) as pdf:
            pdf.save(locked, encryption=pikepdf.Encryption(user="u", owner="o"))
        self.assertIn("document.pdf.decrypt", self.flatten(locked)["error"]["message"])

    def test_flatten_keeps_values_without_appearance(self):
        source = os.path.join(self.tmp, "form.pdf")
        with pikepdf.new() as pdf:
            pdf.add_blank_page()
            font = pdf.make_indirect(pikepdf.Dictionary(
                Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica))
            widget = pdf.make_indirect(pikepdf.Dictionary(
                Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Widget, FT=pikepdf.Name.Tx, F=4,
                T=pikepdf.String("name"), V=pikepdf.String("Jane Doe"), Rect=[50, 700, 300, 720],
                DA=pikepdf.String("/Helv 12 Tf 0 g")))
            pdf.pages[0].obj.Annots = [widget]
            pdf.Root.AcroForm = pikepdf.Dictionary(
                Fields=[widget], NeedAppearances=True,
                DR=pikepdf.Dictionary(Font=pikepdf.Dictionary(Helv=font)))
            pdf.save(source)

        flt = self.call({"method": "invoke", "params": {
            "capability": "document.pdf.flatten@1", "settings": {},
            "inputs": {"document": {"path": source, "format": "pdf"}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["document"]
        with pikepdf.open(flt["path"]) as pdf:
            drawn = b"".join(x.read_bytes() for x in pdf.pages[0].obj.Resources.XObject.values())
        self.assertIn(b"Jane Doe", drawn)


if __name__ == "__main__":
    unittest.main()
