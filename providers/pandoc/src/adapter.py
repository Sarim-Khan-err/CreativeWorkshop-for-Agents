"""Pandoc provider: speaks provider-protocol@1 via the single prebuilt Pandoc binary (GPL process boundary)."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

PROVIDER = "pandoc"

TO_FORMAT = {
    "html": "html5",
    "docx": "docx",
    "epub": "epub",
    "md": "gfm",
    "rst": "rst",
    "tex": "latex",
    "rtf": "rtf",
    "odt": "odt",
}


def _bin():
    name = "pandoc.exe" if os.name == "nt" else "pandoc"
    bin_dir = os.environ.get("CW_BIN_DIR") or os.path.join(os.path.dirname(os.path.dirname(sys.executable)), "bin")
    exe = os.path.join(bin_dir, name)
    if not os.path.isfile(exe):
        exe = shutil.which(name) or exe
    return exe


def _version():
    proc = subprocess.run([_bin(), "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    m = re.search(r"pandoc\s+(\S+)", proc.stdout or "")
    return m.group(1) if m else "3.15"


class MissingResource(ValueError):
    """A successful exit alone does not guarantee that the output kept the content."""


def _render(args, log):
    proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace")
    # A missing CSV include can exit with 99 before a log is written. Other missing
    # resources are warnings, even when an entire section disappeared.
    if proc.returncode == 99:
        raise MissingResource("a required document resource was unavailable")
    if proc.returncode != 0:
        raise RuntimeError(f"pandoc failed: {(proc.stderr or proc.stdout).strip()[-400:]}")
    with open(log, encoding="utf-8") as f:
        events = json.load(f)
    # TeX style packages use the same event type at INFO. Only missing content is a warning.
    warnings = {event["type"] for event in events if event["verbosity"] == "WARNING"}
    if warnings & {"CouldNotFetchResource", "CouldNotLoadIncludeFile"}:
        raise MissingResource("conversion stopped because an image or included section would be missing")
    return {event["type"] for event in events}


def convert_markup(inp, s, out_dir):
    fmt = s.get("format", "html")
    standalone = bool(s.get("standalone", True))
    to_fmt = TO_FORMAT[fmt]
    out = os.path.join(out_dir, f"document.{fmt}")
    with tempfile.TemporaryDirectory(dir=out_dir) as tmp:
        staged = os.path.join(tmp, f"document.{fmt}")
        log = os.path.join(tmp, "messages.json")
        args = [_bin(), "--sandbox", "--log", log, inp, "-t", to_fmt, "-o", staged]
        if standalone or fmt in ("docx", "epub", "odt", "rtf"):
            args.append("--standalone")
        if fmt == "html":
            args.append("--verbose")
            if standalone and inp.lower().endswith((".docx", ".odt", ".epub")):
                args.append("--embed-resources")
        events = _render(args, log)
        if fmt == "html" and "NoTitleElement" in events:
            _render([*args, "--metadata", "pagetitle=Document"], log)
        os.replace(staged, out)
    return {"document": {"path": out, "format": fmt,
                         "props": {"format": fmt, "bytes": os.path.getsize(out)}}}


def invoke(params):
    cap = params["capability"].split("@")[0]
    if cap != "document.convert.markup":
        raise LookupError(cap)
    return {"outputs": convert_markup(params["inputs"]["document"]["path"],
                                      params.get("settings") or {}, params["output_dir"])}


def describe(_params):
    return {"provider": PROVIDER, "upstream_version": _version(),
            "bindings": ["document.convert.markup@1"]}


METHODS = {"describe": describe, "invoke": invoke}


def _error(request_id, code, message, fix):
    return {"jsonrpc": "2.0", "id": request_id,
            "error": {"code": -32000, "message": message,
                      "data": {"code": code, "message": message, "fix": fix}}}


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        req = json.loads(line)
        rid = req.get("id")
        method = METHODS.get(req.get("method"))
        try:
            if method is None:
                resp = _error(rid, "protocol.unknown-method", f"unknown method {req.get('method')!r}", "use describe or invoke")
            else:
                resp = {"jsonrpc": "2.0", "id": rid, "result": method(req.get("params") or {})}
        except MissingResource as exc:
            resp = _error(rid, "provider.failed", str(exc),
                          "embed images in the document and paste included sections or tables inline, then try again")
        except LookupError as exc:
            resp = _error(rid, "provider.unsupported", f"pandoc does not implement {exc}", "check machine.yaml bindings")
        except Exception as exc:
            resp = _error(rid, "provider.failed", f"{type(exc).__name__}: {exc}", "check that the input is a supported markup document")
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
