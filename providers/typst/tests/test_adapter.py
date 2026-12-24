"""Provider tests for Typst adapter."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "adapter.py")


class TypstTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.txt = os.path.join(self.tmp, "note.txt")
        with open(self.txt, "w", encoding="utf-8") as f:
            f.write("= Hello\n\nTypeset cleanly into PDF.\n")
        self.data = os.path.join(self.tmp, "data.json")
        with open(self.data, "w", encoding="utf-8") as f:
            json.dump({"title": "Invoice #42", "client": "Studio ] @name", "total": "$500"}, f)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, *requests):
        lines = "".join(json.dumps({"jsonrpc": "2.0", "id": i, **r}) + "\n" for i, r in enumerate(requests))
        env = {**os.environ, "PYTHONUTF8": "1"}
        out = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=lines, capture_output=True, text=True,
                             encoding="utf-8", env=env).stdout
        return [json.loads(line) for line in out.splitlines()]

    def test_typeset_and_from_template(self):
        pdf1 = self.call({"method": "invoke", "params": {
            "capability": "document.generate.typeset@1", "settings": {"margin_mm": 20, "paper": "a4"},
            "inputs": {"text": {"path": self.txt, "format": "txt"}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["document"]
        with open(pdf1["path"], "rb") as f:
            self.assertTrue(f.read(5).startswith(b"%PDF-"))

        pdf2 = self.call({"method": "invoke", "params": {
            "capability": "document.generate.from-template@1", "settings": {"layout": "report", "title": "Report"},
            "inputs": {"data": {"path": self.data, "format": "json"}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["document"]
        with open(pdf2["path"], "rb") as f:
            self.assertTrue(f.read(5).startswith(b"%PDF-"))

    def test_template_values_keep_their_json_spelling(self):
        with open(self.data, "w", encoding="utf-8") as f:
            json.dump({"paid": True, "void": False, "notes": None, "qty": 0, "who": "Ann"}, f)
        sys.path.insert(0, os.path.dirname(ADAPTER))
        import adapter
        with mock.patch.object(adapter.typst, "compile", return_value=b"%PDF-") as compile_pdf:
            adapter.from_template(self.data, {}, self.tmp)
        values = list(compile_pdf.call_args.kwargs["sys_inputs"].values())[1:]
        self.assertEqual(values, ["paid", "true", "void", "false", "notes", "", "qty", "0", "who", "Ann"])

    def markup(self, data):
        with open(self.data, "w", encoding="utf-8") as f:
            json.dump(data, f)
        sys.path.insert(0, os.path.dirname(ADAPTER))
        import adapter
        adapter.from_template(self.data, {}, self.tmp)      # a real run, so the markup has to be valid
        with mock.patch.object(adapter.typst, "compile", return_value=b"%PDF-") as compile_pdf:
            adapter.from_template(self.data, {}, self.tmp)
        with open(os.path.join(self.tmp, "template.typ"), encoding="utf-8") as f:
            return f.read(), list(compile_pdf.call_args.kwargs["sys_inputs"].values())[1:]

    def test_rows_become_a_table_with_one_column_per_name(self):
        rows = [{"item": "Logo", "price": 300}, {"item": "Icons", "note": "x ] #"}]
        cells = ["item", "price", "note", "Logo", "300", "", "Icons", "", "x ] #"]
        markup, values = self.markup(rows)
        self.assertEqual(values, cells)
        self.assertIn("#table(columns: 3,", markup)
        markup, values = self.markup({"title": "Invoice", "client": {"name": "Ann"}, "work": rows, "tags": ["a", "b"]})
        self.assertEqual(values, ["client", "name", "Ann", "work", *cells, "tags", '["a", "b"]'])
        self.assertEqual(markup.count("#table("), 3)

    def test_nothing_is_made_up_for_missing_data(self):
        for data in ({}, [], None):
            with self.assertRaisesRegex(ValueError, "empty"):
                self.markup(data)
        markup, values = self.markup({"title": "Only a title"})
        self.assertEqual((markup.count("#table("), values), (0, []))

    def test_byte_order_mark_is_ignored(self):
        for path, capability, port in ((self.txt, "typeset", "text"), (self.data, "from-template", "data")):
            with open(path, encoding="utf-8") as f:
                body = f.read()
            with open(path, "w", encoding="utf-8-sig") as f:
                f.write(body)
            res = self.call({"method": "invoke", "params": {
                "capability": f"document.generate.{capability}@1", "settings": {},
                "inputs": {port: {"path": path}}, "output_dir": self.tmp,
            }})[0]
            self.assertIn("result", res, res)
        with open(os.path.join(self.tmp, "source.typ"), encoding="utf-8") as f:
            self.assertNotIn("\ufeff", f.read())


if __name__ == "__main__":
    unittest.main()
