"""Tests for minimal-fetch runtime provisioning.

Verifies that runtime-venv:
  - fetches only declared `source.paths` from git at depth 1 and strips `.git` history
  - makes sparse sources importable inside isolated `python -I` provider processes
  - verifies SHA256 before extracting a single declared binary from an archive
  - rejects unsafe paths and non-HTTPS binary URLs

    .venv/bin/python -m unittest tests/test_runtime_sparse.py -v
"""
import hashlib
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNTIME_PATH = os.path.join(ROOT, "runtimes", "runtime-venv", "src", "machine.py")


def _rmtree(path):
    if not os.path.exists(path):
        return

    def _on_error(func, target, _exc):
        try:
            os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
            func(target)
        except OSError:
            pass

    shutil.rmtree(path, onerror=_on_error)


def _load_runtime():
    spec = importlib.util.spec_from_file_location("cw_runtime_venv_test", RUNTIME_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_git_repo(path):
    """Create a multi-commit repo with needed files and unrelated bloat."""
    os.makedirs(os.path.join(path, "core"), exist_ok=True)
    os.makedirs(os.path.join(path, "bloat"), exist_ok=True)
    subprocess.run(["git", "init", "--quiet", path], check=True)
    subprocess.run(["git", "-C", path, "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", path, "config", "user.name", "Test"], check=True)

    with open(os.path.join(path, "bloat", "huge.txt"), "w", encoding="utf-8") as f:
        f.write("unused bloat commit 1\n")
    subprocess.run(["git", "-C", path, "add", "."], check=True)
    subprocess.run(["git", "-C", path, "commit", "--quiet", "-m", "initial"], check=True)

    with open(os.path.join(path, "core", "helper.py"), "w", encoding="utf-8") as f:
        f.write("VALUE = 42\n")
    with open(os.path.join(path, "bloat", "extra.txt"), "w", encoding="utf-8") as f:
        f.write("more unused bloat commit 2\n")
    subprocess.run(["git", "-C", path, "add", "."], check=True)
    subprocess.run(["git", "-C", path, "commit", "--quiet", "-m", "add core"], check=True)
    head = subprocess.run(["git", "-C", path, "rev-parse", "HEAD"], capture_output=True, text=True,
                          encoding="utf-8", check=True)
    return head.stdout.strip()


class PinnedFileTests(unittest.TestCase):
    """`runtime.files`: model weights and fonts, checked and kept by checksum."""
    def test_files_are_verified_placed_and_downloaded_once(self):
        mod, body, calls = _load_runtime(), b"weights", []

        def fetch(url, sha256, dest):
            calls.append(url)
            with open(dest, "wb") as f:
                f.write(body)

        with tempfile.TemporaryDirectory() as folder:
            runtime = mod.VenvRuntime(folder)
            good = {"url": "https://example.com/m", "sha256": hashlib.sha256(body).hexdigest(), "path": "model/m.bin"}
            with mock.patch.object(mod, "_download_verified", side_effect=fetch):
                for env in ("one", "two"):
                    runtime._install_file(good, os.path.join(folder, env))
                    with open(os.path.join(folder, env, "model", "m.bin"), "rb") as f:
                        self.assertEqual(f.read(), body)
            self.assertEqual(len(calls), 1)
            for bad in ({**good, "path": "../escape"}, {**good, "sha256": ""}, {**good, "sha256": "../../x"}):
                with self.assertRaises(RuntimeError):
                    runtime._install_file(bad, os.path.join(folder, "three"))


class SparseSourceTests(unittest.TestCase):
    def setUp(self):
        self.mod = _load_runtime()
        self.tmp = tempfile.mkdtemp()
        self.state_dir = os.path.join(self.tmp, "state")
        self.repo_dir = os.path.join(self.tmp, "upstream")
        self.provider_dir = os.path.join(self.tmp, "provider")
        os.makedirs(os.path.join(self.provider_dir, "src"), exist_ok=True)

    def tearDown(self):
        _rmtree(self.tmp)

    def test_sparse_source_fetches_only_needed_paths_without_git_history(self):
        commit = _make_git_repo(self.repo_dir)
        adapter_path = os.path.join(self.provider_dir, "src", "adapter.py")
        with open(adapter_path, "w", encoding="utf-8") as f:
            f.write(
                "import json, os, sys\n"
                "from core import helper\n"
                "for line in sys.stdin:\n"
                "    req = json.loads(line)\n"
                "    res = {'value': helper.VALUE, 'src_dir': os.environ.get('CW_SOURCE_DIR', '')}\n"
                "    sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': req['id'], 'result': res}) + '\\n')\n"
                "    sys.stdout.flush()\n"
            )

        provider = {
            "dir": self.provider_dir,
            "manifest": {
                "machine": "tiny-sparse",
                "entry": "src/adapter.py",
                "runtime": {
                    "type": "venv",
                    "python": "3.12",
                    "network": "none",
                    "source": {
                        "repo": self.repo_dir,
                        "ref": commit,
                        "paths": ["core/helper.py"],
                    },
                },
            },
        }
        rt = self.mod.VenvRuntime(self.state_dir)
        env = rt.ensure(provider)
        src_dir = os.path.join(env, "source")

        self.assertTrue(os.path.isfile(os.path.join(src_dir, "core", "helper.py")))
        self.assertFalse(os.path.exists(os.path.join(src_dir, "bloat")))
        self.assertFalse(os.path.exists(os.path.join(src_dir, ".git")))

        session = rt.session(provider)
        try:
            res = session.call("describe")
            self.assertEqual(res["value"], 42)
            self.assertEqual(res["src_dir"], src_dir)
        finally:
            session.close()

    def test_provider_timeout_stops_a_stalled_call(self):
        path = os.path.join(self.provider_dir, "src", "adapter.py")
        with open(path, "w", encoding="utf-8") as f:
            f.write("import sys, time\nsys.stdin.readline()\ntime.sleep(10)\n")
        provider = {"dir": self.provider_dir, "manifest": {"machine": "slow", "entry": "src/adapter.py"}}
        rt = self.mod.VenvRuntime(self.state_dir)
        with mock.patch.dict(os.environ, CW_PROVIDER_TIMEOUT="1"):
            session = rt.session(provider)
        try:
            with self.assertRaises(RuntimeError) as ctx:
                session.call("describe")
            self.assertEqual(ctx.exception.error["code"], "runtime.timeout")
            self.assertIsNotNone(session.process.poll())
        finally:
            session.close()

    def answer_after(self, *stray, reply='{"jsonrpc": "2.0", "id": 1, "result": {"value": 42}}\n'):
        """What the engine makes of a tool that writes other things before its reply."""
        with open(os.path.join(self.provider_dir, "src", "adapter.py"), "w", encoding="utf-8") as f:
            f.write(f"import sys\nsys.stdin.readline()\nsys.stdout.write({''.join(stray) + reply!r})\n")
        provider = {"dir": self.provider_dir, "manifest": {"machine": "chatty", "entry": "src/adapter.py"}}
        runtime = self.mod.VenvRuntime(self.state_dir)
        with mock.patch.dict(os.environ, CW_PROVIDER_TIMEOUT="20"), \
                mock.patch.object(runtime, "ensure", return_value=self.tmp), \
                mock.patch.object(self.mod, "_python", return_value=sys.executable):
            session = runtime.session(provider)
        try:
            return session.call("describe")
        finally:
            session.close()

    def test_messages_a_library_prints_do_not_hide_the_reply(self):
        for stray in ("MuPDF error: syntax error: invalid key in dict\n\n", "42\n", '{"loss": 0.5}\n', "Loading 100% "):
            with self.subTest(stray=stray):
                self.assertEqual(self.answer_after(stray), {"value": 42})
        with open(os.path.join(self.state_dir, "logs", "chatty.log"), encoding="utf-8") as f:
            self.assertIn("MuPDF error: syntax error: invalid key in dict\n", f.read())

    def test_only_the_current_json_rpc_response_counts(self):
        for stray in ('{"error":"warning"}\n', '{"result":false}\n',
                      '{"jsonrpc":"2.0","id":2,"result":0}\n',
                      '{"jsonrpc":"2.0","id":true,"result":0}\n',
                      '{"jsonrpc":"2.0","id":1,"error":"warning"}\n'):
            with self.subTest(stray=stray):
                self.assertEqual(self.answer_after(stray), {"value": 42})
        reordered = '{ "id": 1, "result": {"value": 42}, "jsonrpc": "2.0"}\n'
        self.assertEqual(self.answer_after("progress {1/2} ", reply=reordered), {"value": 42})

    def test_errors_still_arrive_after_a_printed_message(self):
        reply = '{"jsonrpc": "2.0", "id": 1, "error": {"code": -32000, "message": "bad input"}}\n'
        with self.assertRaisesRegex(RuntimeError, "bad input"):
            self.answer_after("warning\n", reply=reply)

    def test_a_tool_that_only_prints_messages_is_reported_as_stopped(self):
        for reply in ("Killed\n", '{"jsonrpc": "2.0", "id": 1, "resu'):
            with self.subTest(reply=reply):
                with self.assertRaises(RuntimeError) as ctx:
                    self.answer_after(reply=reply)
                self.assertEqual(ctx.exception.error["code"], "runtime.crashed")

    def test_next_call_restarts_a_provider_that_crashed_or_timed_out(self):
        path = os.path.join(self.provider_dir, "src", "adapter.py")
        with open(path, "w", encoding="utf-8") as f:
            f.write(
                "import json, os, sys, time\n"
                "for line in sys.stdin:\n"
                "    req = json.loads(line)\n"
                "    mode = req['params']['settings']['mode']\n"
                "    if mode == 'crash': os._exit(1)\n"
                "    if mode == 'hang': time.sleep(30)\n"
                "    out = os.path.join(req['params']['output_dir'], 'out.txt')\n"
                "    open(out, 'w').close()\n"
                "    result = {'outputs': {'out': {'path': out}}}\n"
                "    print(json.dumps({'jsonrpc': '2.0', 'id': req['id'], 'result': result}), flush=True)\n"
            )
        spec = importlib.util.spec_from_file_location(
            "cw_executor_test", os.path.join(ROOT, "modules", "executor-local", "src", "machine.py"))
        executor_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(executor_mod)
        store = mock.Mock()
        store.workspace.side_effect = lambda: tempfile.mkdtemp(dir=self.tmp)
        executor = executor_mod.Executor(store, self.mod.VenvRuntime(self.state_dir))
        impl = {"machine": "flaky", "version": "1", "dir": self.provider_dir,
                "manifest": {"machine": "flaky", "entry": "src/adapter.py"}}

        def run(mode):
            step = {"impl": impl, "block_id": "x", "version": "1.0", "settings": {"mode": mode},
                    "deterministic": False, "out_port": "out", "outputs": {"out": {"type": "Text"}}, "where": "x"}
            return executor.execute(step, {})

        try:
            with mock.patch.dict(os.environ, CW_PROVIDER_TIMEOUT="5"):
                for mode, code in (("crash", "runtime.crashed"), ("hang", "runtime.timeout")):
                    with self.assertRaises(RuntimeError) as ctx:
                        run(mode)
                    self.assertEqual(ctx.exception.error["code"], code)
                    self.assertFalse(run("ok")["cached"])
        finally:
            executor.close()

    def test_invalid_timeout_fails_before_installing_the_provider(self):
        rt = self.mod.VenvRuntime(self.state_dir)
        for value in ("-1", "nan", "2 minutes"):
            with mock.patch.dict(os.environ, CW_PROVIDER_TIMEOUT=value), mock.patch.object(rt, "ensure") as ensure:
                with self.assertRaises(RuntimeError) as ctx:
                    rt.session({})
                self.assertEqual(ctx.exception.error["code"], "runtime.invalid-timeout")
                ensure.assert_not_called()

    def test_concurrent_first_installs_build_the_environment_once(self):
        with open(os.path.join(self.provider_dir, "requirements.txt"), "w", encoding="utf-8") as f:
            f.write("example==1.0\n")
        provider = {"dir": self.provider_dir, "manifest": {"machine": "shared"}}
        rt = self.mod.VenvRuntime(self.state_dir)
        builds = []

        def slow_run(command):
            builds.append(command)
            os.makedirs(os.path.join(rt.envs, "shared"), exist_ok=True)
            time.sleep(0.2)

        with mock.patch.object(self.mod, "_run", side_effect=slow_run):
            threads = [threading.Thread(target=rt.ensure, args=(provider,)) for _ in range(3)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

        self.assertEqual(len(builds), 2)        # one venv and one install, not three of each

    def test_rejects_path_traversal_in_sparse_paths(self):
        for path in ("../outside", "D:/outside", "src/D:outside", "first\nsecond"):
            with self.assertRaises(RuntimeError) as ctx:
                self.mod._safe_relpath(path)
            self.assertEqual(ctx.exception.error["code"], "runtime.invalid-path")

    def test_rejects_invalid_environment_name_before_provisioning(self):
        rt = self.mod.VenvRuntime(self.state_dir)
        with mock.patch.object(self.mod, "_run") as run, self.assertRaises(RuntimeError) as ctx:
            rt.ensure({"dir": self.provider_dir, "manifest": {"machine": "../other"}})
        self.assertEqual(ctx.exception.error["code"], "runtime.invalid-path")
        run.assert_not_called()


class BinaryProvisionTests(unittest.TestCase):
    def setUp(self):
        self.mod = _load_runtime()
        self.tmp = tempfile.mkdtemp()
        self.state_dir = os.path.join(self.tmp, "state")
        self.provider_dir = os.path.join(self.tmp, "provider")
        os.makedirs(os.path.join(self.provider_dir, "src"), exist_ok=True)

    def tearDown(self):
        _rmtree(self.tmp)

    def _make_tar_gz(self, exe_name):
        archive = os.path.join(self.tmp, "tool-1.0.tar.gz")
        with tarfile.open(archive, "w:gz") as tf:
            script = b"@echo hello-from-bin\r\n" if os.name == "nt" else b"#!/bin/sh\necho hello-from-bin\n"
            info = tarfile.TarInfo(f"tool-1.0/bin/{exe_name}")
            info.size = len(script)
            tf.addfile(info, io.BytesIO(script))
            readme = b"ignored doc file\n"
            rinfo = tarfile.TarInfo("tool-1.0/README.md")
            rinfo.size = len(readme)
            tf.addfile(rinfo, io.BytesIO(readme))
        with open(archive, "rb") as f:
            sha = hashlib.sha256(f.read()).hexdigest()
        return archive, sha

    def test_binary_extracts_only_declared_executable_and_runs_in_session(self):
        exe_name = "mytool.cmd" if os.name == "nt" else "mytool"
        archive, sha = self._make_tar_gz(exe_name)
        plat = self.mod._platform_key()
        adapter_path = os.path.join(self.provider_dir, "src", "adapter.py")
        with open(adapter_path, "w", encoding="utf-8") as f:
            f.write(
                "import json, os, subprocess, sys\n"
                "for line in sys.stdin:\n"
                "    req = json.loads(line)\n"
                f"    exe = os.path.join(os.environ['CW_BIN_DIR'], {exe_name!r})\n"
                "    cmd = ['cmd', '/c', exe] if os.name == 'nt' else [exe]\n"
                "    out = subprocess.check_output(cmd, text=True, encoding='utf-8').strip()\n"
                "    sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': req['id'], 'result': {'out': out}}) + '\\n')\n"
                "    sys.stdout.flush()\n"
            )

        provider = {
            "dir": self.provider_dir,
            "manifest": {
                "machine": "tiny-bin",
                "entry": "src/adapter.py",
                "runtime": {
                    "type": "venv",
                    "python": "3.12",
                    "network": "none",
                    "binary": {
                        plat: {
                            "url": "https://example.invalid/tool-1.0.tar.gz",
                            "sha256": sha,
                            "extract": f"tool-1.0/bin/{exe_name}",
                            "executable": exe_name,
                        }
                    },
                },
            },
        }

        def fake_download(url, expected_sha, dest):
            shutil.copyfile(archive, dest)
            self.assertEqual(expected_sha, sha)

        rt = self.mod.VenvRuntime(self.state_dir)
        with mock.patch.object(self.mod, "_download_verified", side_effect=fake_download):
            env = rt.ensure(provider)

        bin_dir = os.path.join(env, "bin")
        self.assertTrue(os.path.isfile(os.path.join(bin_dir, exe_name)))
        self.assertFalse(os.path.exists(os.path.join(bin_dir, "README.md")))

        session = rt.session(provider)
        try:
            res = session.call("describe")
            self.assertEqual(res["out"], "hello-from-bin")
        finally:
            session.close()

    def test_download_rejects_non_https_and_bad_sha256(self):
        with self.assertRaises(RuntimeError) as ctx:
            self.mod._download_verified("http://example.invalid/a.tar.gz", "0" * 64, os.path.join(self.tmp, "x"))
        self.assertEqual(ctx.exception.error["code"], "runtime.invalid-url")

        with self.assertRaises(RuntimeError) as ctx:
            self.mod._download_verified("https://example.invalid/a.tar.gz", "not-a-sha", os.path.join(self.tmp, "x"))
        self.assertEqual(ctx.exception.error["code"], "runtime.invalid-checksum")


if __name__ == "__main__":
    unittest.main()
