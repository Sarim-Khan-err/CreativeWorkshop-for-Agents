"""Provider tests for color-names adapter."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "adapter.py")


class ColorNamesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, *requests):
        env = {**os.environ, "PYTHONUTF8": "1",
               "CW_SOURCE_DIR": os.path.join(os.path.dirname(os.path.dirname(sys.executable)), "source")}
        lines = "".join(json.dumps({"jsonrpc": "2.0", "id": i, **r}) + "\n" for i, r in enumerate(requests))
        out = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=lines, capture_output=True, text=True,
                             encoding="utf-8", env=env).stdout
        return [json.loads(line) for line in out.splitlines()]

    def lookup(self, color):
        inp = os.path.join(self.tmp, "c.json")
        with open(inp, "w", encoding="utf-8") as f:
            json.dump({"color": color}, f)
        res = self.call({"method": "invoke", "params": {
            "capability": "color.convert.name@1", "settings": {"top": 3},
            "inputs": {"color": {"path": inp, "format": "json"}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["named"]
        with open(res["path"], encoding="utf-8") as f:
            return json.load(f)

    def test_nearest_name_lookup(self):
        data = self.lookup("#ff0000")
        self.assertEqual(len(data["matches"]), 3)
        self.assertLess(data["delta_e"], 1.0)
        self.assertTrue(len(data["name"]) > 0)

    def test_json_with_a_byte_order_mark_is_read(self):
        inp = os.path.join(self.tmp, "marked.json")
        with open(inp, "w", encoding="utf-8-sig") as f:
            json.dump({"color": "#ff0000"}, f)
        res = self.call({"method": "invoke", "params": {
            "capability": "color.convert.name@1", "settings": {},
            "inputs": {"color": {"path": inp, "format": "json"}}, "output_dir": self.tmp,
        }})[0]
        self.assertIn("result", res)

    def test_perceptual_match_outside_nearest_rgb_colors(self):
        self.assertEqual(self.lookup("#2988ba")["closest_hex"], "#0087bd")


if __name__ == "__main__":
    unittest.main()
