import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import adapter  # noqa: E402


class TestScourAdapter(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.svg = os.path.join(self.tmp.name, "icon.svg")
        with open(self.svg, "w", encoding="utf-8") as f:
            f.write(
                '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="200" viewBox="0 0 200 200">'
                '<!-- editor comment -->'
                '<rect x="40" y="50" width="60" height="40" fill="#ff0000" stroke="#0000ff"/>'
                '</svg>'
            )

    def tearDown(self):
        self.tmp.cleanup()

    def test_crop_follows_transforms(self):
        with open(self.svg, "w", encoding="utf-8") as f:
            f.write('<svg xmlns="http://www.w3.org/2000/svg"><g transform="translate(100 50)">'
                    '<rect width="10" height="20" transform="scale(2)"/></g></svg>')
        result = adapter.invoke({
            "capability": "vector.svg.crop-to-content@1",
            "inputs": {"vector": {"path": self.svg, "format": "svg"}},
            "settings": {},
            "output_dir": self.tmp.name,
        })
        self.assertEqual(result["outputs"]["vector"]["props"]["viewBox"], "100 50 20 40")

    def test_crop_ignores_defs_and_other_non_rendered_containers(self):
        with open(self.svg, "w", encoding="utf-8") as f:
            f.write('<svg xmlns="http://www.w3.org/2000/svg" width="200" height="200">'
                    '<defs><rect x="500" y="500" width="100" height="100"/>'
                    '<clipPath id="clip"><rect x="-50" y="-50" width="10" height="10"/></clipPath></defs>'
                    '<symbol id="s"><circle cx="900" cy="900" r="10"/></symbol>'
                    '<rect x="10" y="10" width="20" height="20"/></svg>')
        result = adapter.invoke({
            "capability": "vector.svg.crop-to-content@1",
            "inputs": {"vector": {"path": self.svg, "format": "svg"}},
            "settings": {},
            "output_dir": self.tmp.name,
        })
        self.assertEqual(result["outputs"]["vector"]["props"]["viewBox"], "10 10 20 20")

    def test_crop_keeps_artwork_drawn_by_use(self):
        dot = '<defs><circle id="c" cx="100" cy="100" r="50"/></defs>'
        square = '<rect x="10" y="10" width="20" height="20"/>'
        icon = '<symbol id="s" viewBox="0 0 24 24"><rect x="2" y="2" width="20" height="20"/></symbol>'
        for body, expected in (
                (f'{dot}{square}<use href="#c"/>', "10 10 140 140"),
                (f'{dot}{square}<use xlink:href="#c" x="200" y="100"/>', "10 10 340 240"),
                (f'{icon}<use href="#s" x="10" width="240" height="240"/>', "30 20 200 200"),
                (f'{icon}<use href="#s" width="480" height="240"/>', "140 20 200 200"),
                (f'{icon}<use href="#s"/>', "66.6667 66.6667 666.667 666.667"),
                (f'<g id="g">{square}<use href="#g" x="5"/></g>', "10 10 20 20")):
            with self.subTest(body=body):
                with open(self.svg, "w", encoding="utf-8") as f:
                    f.write('<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
                            f'viewBox="0 0 800 800">{body}</svg>')
                result = adapter.invoke({
                    "capability": "vector.svg.crop-to-content@1",
                    "inputs": {"vector": {"path": self.svg, "format": "svg"}},
                    "settings": {},
                    "output_dir": self.tmp.name,
                })
                self.assertEqual(result["outputs"]["vector"]["props"]["viewBox"], expected)

    def test_crop_keeps_embedded_pictures(self):
        with open(self.svg, "w", encoding="utf-8") as f:
            f.write('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><rect x="10" y="10" width="10" height="10"/>'
                    '<image x="30" y="30" width="50" height="50" href="photo.png"/></svg>')
        result = adapter.invoke({
            "capability": "vector.svg.crop-to-content@1",
            "inputs": {"vector": {"path": self.svg, "format": "svg"}},
            "settings": {},
            "output_dir": self.tmp.name,
        })
        self.assertEqual(result["outputs"]["vector"]["props"]["viewBox"], "10 10 70 70")

    def test_crop_stops_at_runaway_use(self):
        levels = "".join(f'<g id="l{i}"><use href="#l{i - 1}"/><use href="#l{i - 1}"/></g>' for i in range(1, 40))
        with open(self.svg, "w", encoding="utf-8") as f:
            f.write('<svg xmlns="http://www.w3.org/2000/svg"><defs><rect id="l0" width="1" height="1"/>'
                    f'{levels}</defs><use href="#l39"/></svg>')
        with self.assertRaisesRegex(ValueError, "too many"):
            adapter.invoke({"capability": "vector.svg.crop-to-content@1", "settings": {}, "output_dir": self.tmp.name,
                            "inputs": {"vector": {"path": self.svg, "format": "svg"}}})

    def test_colors_in_a_style_block(self):
        with open(self.svg, "w", encoding="utf-8") as f:
            f.write('<svg xmlns="http://www.w3.org/2000/svg"><style>.a{fill:#f00}'
                    '.b{fill:none; stroke: #FF0000 !important;stroke-width:2}.c{fill:#00f}</style>'
                    '<path class="a" d="M0 0h9v9z"/><path class="b" d="M0 0h9v9z"/><path class="c" d="M0 0h9v9z"/></svg>')
        for source, replaced, expected in (
            ("#ff0000", 2, ".a{fill:#00aa88}.b{fill:none; stroke: #00aa88 !important;stroke-width:2}.c{fill:#00f}"),
            ("", 3, ".a{fill:#00aa88}.b{fill:none; stroke: #00aa88 !important;stroke-width:2}.c{fill:#00aa88}"),
        ):
            with self.subTest(source=source):
                out = adapter.invoke({
                    "capability": "vector.svg.recolor@1",
                    "inputs": {"vector": {"path": self.svg, "format": "svg"}},
                    "settings": {"from_color": source, "to_color": "#00aa88"},
                    "output_dir": self.tmp.name,
                })["outputs"]["vector"]
                self.assertEqual(out["props"]["replaced"], replaced)
                with open(out["path"], encoding="utf-8") as f:
                    self.assertIn(f"<style>{expected}</style>", f.read())
        with open(self.svg, encoding="utf-8") as f:
            self.assertEqual(adapter._properties(f.read())["colors"], 2)

    def recolor(self, body, settings):
        src = os.path.join(self.tmp.name, "spelled.svg")
        with open(src, "w", encoding="utf-8") as f:
            f.write(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 9 9">{body}</svg>')
        vector = adapter.invoke({"capability": "vector.svg.recolor@1", "inputs": {"vector": {"path": src}},
                                 "settings": settings, "output_dir": self.tmp.name})["outputs"]["vector"]
        with open(vector["path"], encoding="utf-8") as f:
            return vector["props"]["replaced"], f.read()

    def test_recolor_matches_every_spelling_of_a_colour(self):
        spellings = ("#f00", "#F00F", "#ff0000", "#FF0000ff", "red", "Red", "rgb(255,0,0)", "rgb( 255 , 0 , 0 )",
                     "rgb(255 0 0)", "rgb(100%, 0%, 0%)", "rgba(255, 0, 0, 1)", "rgb(255 0 0 / 100%)")
        for wanted in spellings:
            for written in spellings:
                with self.subTest(wanted=wanted, written=written):
                    body = f'<style>.a{{fill:{written}}}</style><path fill="{written}" style="stroke: {written}"/>'
                    count, svg = self.recolor(body, {"from_color": wanted, "to_color": "#0000ff"})
                    self.assertEqual((count, svg.count("#0000ff")), (3, 3))

    def test_recolor_leaves_other_colours_as_written(self):
        others = ("none", "currentColor", "inherit", "url(#red)", "rgba(255, 0, 0, 0.5)", "#ff000080", "#f008",
                  "rgb(255/0/0)", "rgb(255,,0,0)", "rgb(255, 0 0)", "rgba(255, 0, 0, NaN)",
                  "rgb(255 0 0 1)", "rgb(255 0 0 / 1 /)", "rgb(254, 0, 0)", "darkred", "rgb(var(--r))", "rgb()", "rgb(255, 0)", "rgb(a, b, c)", "#ff00", "#ff00000")
        for other in others:
            with self.subTest(other=other):
                count, svg = self.recolor(f'<path fill="{other}"/>', {"from_color": "#ff0000", "to_color": "#0000ff"})
                self.assertEqual(count, 0)
                self.assertIn(f'fill="{other}"', svg)

    def test_optimize_recolor_crop(self):
        out_dir = os.path.join(self.tmp.name, "out")
        os.makedirs(out_dir)

        r1 = adapter.invoke({
            "capability": "vector.svg.optimize@1",
            "inputs": {"vector": {"path": self.svg, "format": "svg"}},
            "settings": {"precision": 3, "strip_comments": True},
            "output_dir": out_dir,
        })
        with open(r1["outputs"]["vector"]["path"], encoding="utf-8") as f:
            opt = f.read()
        self.assertNotIn("editor comment", opt)

        r2 = adapter.invoke({
            "capability": "vector.svg.recolor@1",
            "inputs": {"vector": {"path": self.svg, "format": "svg"}},
            "settings": {"from_color": "#ff0000", "to_color": "#00aa88"},
            "output_dir": out_dir,
        })
        with open(r2["outputs"]["vector"]["path"], encoding="utf-8") as f:
            rec = f.read()
        self.assertIn("#00aa88", rec)

        r3 = adapter.invoke({
            "capability": "vector.svg.crop-to-content@1",
            "inputs": {"vector": {"path": self.svg, "format": "svg"}},
            "settings": {"padding": 5},
            "output_dir": out_dir,
        })
        self.assertEqual(r3["outputs"]["vector"]["props"]["viewBox"], "35 45 70 50")

    def test_declared_encoding_is_honoured(self):
        body = ('<svg xmlns="http://www.w3.org/2000/svg"><title>Caf\u00e9\\new</title>'
                '<rect width="5" height="5"/></svg>')
        for name, codec in (
            ("ISO-8859-1", "latin-1"), ("windows-1252", "cp1252"),
            ("UTF-16", "utf-16"), ("UTF-16LE", "utf-16-le"), ("UTF-16BE", "utf-16-be"),
            # The byte order mark wins over an incorrect declaration.
            ("ISO-8859-1", "utf-8-sig"), ("ISO-8859-1", "utf-16"),
            # Python transforms are not XML character encodings.
            ("unicode_escape", "utf-8"), ("base64", "utf-8"),
        ):
            gap = " " * 220 if codec == "cp1252" else " "
            data = f'<?xml version="1.0"{gap}encoding="{name}"?>{body}'.encode(codec)
            with open(self.svg, "wb") as f:
                f.write(data)
            for op in ("optimize", "recolor", "crop-to-content"):
                with self.subTest(name=name, codec=codec, op=op):
                    result = adapter.invoke({
                        "capability": f"vector.svg.{op}@1",
                        "inputs": {"vector": {"path": self.svg, "format": "svg"}},
                        "settings": {},
                        "output_dir": self.tmp.name,
                    })["outputs"]["vector"]
                    with open(result["path"], encoding="utf-8") as f:
                        out = f.read()
                    self.assertIn("Caf\u00e9\\new", out)
                    self.assertNotIn(name, out)
                    if op == "optimize":
                        self.assertEqual(result["props"]["bytes_in"], len(data))

    def test_crop_covers_the_whole_arc(self):
        with open(self.svg, "w", encoding="utf-8") as f:
            f.write('<svg xmlns="http://www.w3.org/2000/svg"><path d="M10 50a40 40 0 1080 0a40 40 0 10-80 0z"/></svg>')
        result = adapter.invoke({
            "capability": "vector.svg.crop-to-content@1",
            "inputs": {"vector": {"path": self.svg, "format": "svg"}},
            "settings": {},
            "output_dir": self.tmp.name,
        })
        self.assertEqual(result["outputs"]["vector"]["props"]["viewBox"], "10 10 80 80")

    def test_properties(self):
        result = adapter.invoke({
            "capability": "vector.analyze.properties@1",
            "inputs": {"vector": {"path": self.svg, "format": "svg"}},
            "settings": {},
            "output_dir": self.tmp.name,
        })
        props = result["outputs"]["properties"]["props"]
        self.assertEqual((props["width"], props["elements"], props["colors"]), ("200", 2, 2))


if __name__ == "__main__":
    unittest.main()
