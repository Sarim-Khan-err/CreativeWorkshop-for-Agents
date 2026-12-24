"""Pandoc provider: speaks provider-protocol@1 via the single prebuilt Pandoc binary (GPL process boundary)."""
import base64
import codecs
import html
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from urllib.parse import quote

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


PACKED = (".docx", ".odt", ".epub", ".rtf")     # documents that carry their pictures inside
TEXT = (".md", ".markdown", ".html", ".htm", ".rst", ".tex", ".txt", ".org", ".csv")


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

    def __init__(self, message, fix="embed images in the document and paste included sections or tables inline, then try again"):
        super().__init__(message)
        self.fix = fix


def _as_utf8(inp, folder):
    """Pandoc only reads UTF-8. Windows programs also save UTF-16 and, for older files, Windows-1252."""
    if not inp.lower().endswith(TEXT):
        return inp
    with open(inp, "rb") as f:
        data = f.read()
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        text = data.decode("utf-16", "replace")
    else:
        try:
            data.decode("utf-8")
            return inp
        except UnicodeDecodeError:
            text = data.decode("cp1252", "replace")
    copy = os.path.join(folder, "source" + os.path.splitext(inp)[1].lower())
    with open(copy, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    return copy


def _embed_pictures(path, folder, fmt, media):
    """The result is a single file, so the pictures unpacked next to it have to move into the text."""
    with open(path, encoding="utf-8", newline="") as f:
        text = f.read()
    if media + "/" not in text:
        return
    if fmt == "tex":
        raise MissingResource("LaTeX cannot hold the pictures of this document",
                              "choose html, md, docx, odt, epub or rtf, or remove the pictures first")
    pictures = [os.path.join(base, name) for base, _, names in os.walk(os.path.join(folder, media)) for name in names]
    for full in sorted(pictures, key=len, reverse=True):    # so that image1 does not match inside image10
        ref = os.path.relpath(full, folder).replace(os.sep, "/")
        with open(full, "rb") as f:
            data = base64.b64encode(f.read()).decode()
        uri = f"data:{mimetypes.guess_type(full)[0] or 'application/octet-stream'};base64,{data}"
        for spelling in {ref, quote(ref), html.escape(ref)}:
            text = text.replace(spelling, uri)
    if media + "/" in text:
        raise MissingResource("conversion stopped because an image would be missing")
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def _render(args, log):
    proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          cwd=os.path.dirname(log))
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
    with tempfile.TemporaryDirectory(dir=os.path.abspath(out_dir)) as tmp:
        staged = os.path.join(tmp, f"document.{fmt}")
        log = os.path.join(tmp, "messages.json")
        source = _as_utf8(os.path.abspath(inp), tmp)
        args = [_bin(), "--sandbox", "--log", log, source, "-t", to_fmt, "-o", staged]
        unpack = fmt in ("html", "md", "rst", "tex") and source.lower().endswith(PACKED)
        if unpack:
            # Only replace paths generated for this conversion, never literal paths in the author's text.
            media = "cw-pictures-" + uuid.uuid4().hex
            args.append(f"--extract-media={media}")
        if standalone or fmt in ("docx", "epub", "odt", "rtf"):
            args.append("--standalone")
        if fmt == "html":
            args.append("--verbose")
        events = _render(args, log)
        if fmt == "html" and "NoTitleElement" in events:
            _render([*args, "--metadata", "pagetitle=Document"], log)
        if unpack:
            _embed_pictures(staged, tmp, fmt, media)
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
            resp = _error(rid, "provider.failed", str(exc), exc.fix)
        except LookupError as exc:
            resp = _error(rid, "provider.unsupported", f"pandoc does not implement {exc}", "check machine.yaml bindings")
        except Exception as exc:
            resp = _error(rid, "provider.failed", f"{type(exc).__name__}: {exc}", "check that the input is a supported markup document")
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
