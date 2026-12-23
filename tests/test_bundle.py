"""The release bundle: one file that installs the MCP server, started the way an app starts it."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def build(out):
    subprocess.run([sys.executable, os.path.join(ROOT, "tools", "build_bundle.py"), out], check=True,
                   stdout=subprocess.DEVNULL)


class Bundle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.out = os.path.join(cls.tmp.name, "dist")
        build(cls.out)
        cls.file = os.path.join(cls.out, "creative-workshop.mcpb")
        cls.home = os.path.join(cls.tmp.name, "My Extensions", "creative workshop")
        with zipfile.ZipFile(cls.file) as z:
            cls.names = z.namelist()
            z.extractall(cls.home)
        with open(os.path.join(cls.home, "manifest.json"), encoding="utf-8") as f:
            cls.manifest = json.load(f)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_it_starts_and_answers_from_a_folder_with_spaces(self):
        config = self.manifest["server"]["mcp_config"]
        config = {**config, **config["platform_overrides"].get(sys.platform, {})}
        workspace = os.path.join(self.tmp.name, "my files")
        os.makedirs(workspace)
        fill = lambda s: s.replace("${__dirname}", self.home).replace("${user_config.workspace}", workspace)
        env = {**os.environ, **{k: fill(v) for k, v in config["env"].items()},
               "UV_CACHE_DIR": os.environ.get("UV_CACHE_DIR") or os.path.join(ROOT, ".cw", "cache", "uv")}
        ask = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
               {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {"name": "describe", "arguments": {"block": "image.geometry.resize"}}}]
        done = subprocess.run([fill(config["command"]), *map(fill, config["args"])], env=env, cwd=self.tmp.name,
                              input="".join(json.dumps(m) + "\n" for m in ask), capture_output=True, text=True,
                              encoding="utf-8", timeout=180)
        hello, answer = [json.loads(line)["result"] for line in done.stdout.splitlines()] or self.fail(done.stderr)
        self.assertEqual(hello["serverInfo"]["version"], self.manifest["version"])
        self.assertFalse(answer["isError"], answer)

    def test_it_carries_credits_and_leaves_out_tests_and_local_state(self):
        self.assertLessEqual({"LICENSE", "NOTICE", "PIONEERS.md", "icon.png", "bin/cw-mcp", "bin/cw-mcp.cmd"},
                             set(self.names))
        for name in self.names:
            self.assertNotRegex(name, r"(^|/)(tests|\.cw|\.venv|\.git|__pycache__)(/|$)")

    def test_the_registry_entry_matches_the_file(self):
        with open(os.path.join(self.out, "server.json"), encoding="utf-8") as f:
            entry = json.load(f)
        with open(self.file, "rb") as f:
            self.assertEqual(entry["packages"][0]["fileSha256"], hashlib.sha256(f.read()).hexdigest())
        self.assertEqual(entry["version"], self.manifest["version"])
        self.assertIn(f"/download/v{entry['version']}/creative-workshop.mcpb", entry["packages"][0]["identifier"])
        self.assertLessEqual(len(entry["description"]), 100)          # the registry refuses longer ones

    def test_building_twice_gives_the_same_file(self):
        again = os.path.join(self.tmp.name, "again")
        build(again)
        with open(self.file, "rb") as a, open(os.path.join(again, "creative-workshop.mcpb"), "rb") as b:
            self.assertEqual(a.read(), b.read())


if __name__ == "__main__":
    unittest.main()
