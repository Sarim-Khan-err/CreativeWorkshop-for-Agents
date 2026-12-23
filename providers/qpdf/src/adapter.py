"""qpdf provider (via pikepdf / libqpdf): speaks provider-protocol@1."""
import json
import os
import shutil
import sys

import pikepdf

PROVIDER = "qpdf"


def repair(inp, s, out_dir):
    linearize = bool(s.get("linearize", True))
    out = os.path.join(out_dir, "repaired.pdf")
    with pikepdf.open(inp) as pdf:
        pages = len(pdf.pages)
        pdf.save(out, linearize=linearize, fix_metadata_version=True)
    return {"document": {"path": out, "format": "pdf",
                         "props": {"pages": pages, "linearized": linearize, "bytes": os.path.getsize(out)}}}


def flatten(inp, s, out_dir):
    out = os.path.join(out_dir, "flattened.pdf")
    with pikepdf.open(inp) as pdf:
        pages = len(pdf.pages)
        pdf.generate_appearance_streams()  # draw values that have no appearance yet
        pdf.flatten_annotations("all")
        pdf.save(out)
    return {"document": {"path": out, "format": "pdf",
                         "props": {"pages": pages, "flattened": True, "bytes": os.path.getsize(out)}}}


def decrypt(inp, s, out_dir):
    out = os.path.join(out_dir, "document.pdf")
    password = str(s.get("password", "secret"))
    # Encode the supplied text losslessly for modern and legacy PDF readers.
    spellings = [password.encode("utf-8")]
    if not password.isascii() and all(ord(c) <= 255 for c in password):
        spellings.append(password.encode("latin-1"))
    for spelling in spellings:
        try:
            pdf = pikepdf.open(inp, password=spelling)
            break
        except pikepdf.PasswordError:
            continue
    else:
        raise ValueError("the password does not open this PDF; check it and try again")
    with pdf:
        pages, locked = len(pdf.pages), pdf.is_encrypted
        if locked:
            pdf.save(out)  # saving drops the encryption
    if not locked:
        shutil.copyfile(inp, out)
    return {"document": {"path": out, "format": "pdf",
                         "props": {"format": "pdf", "bytes": os.path.getsize(out), "pages": pages,
                                   "was_encrypted": locked}}}


HANDLERS = {
    "document.pdf.repair": repair,
    "document.pdf.flatten": flatten,
    "document.pdf.decrypt": decrypt,
}


def invoke(params):
    cap = params["capability"].split("@")[0]
    if cap not in HANDLERS:
        raise LookupError(cap)
    return {"outputs": HANDLERS[cap](params["inputs"]["document"]["path"],
                                     params.get("settings") or {}, params["output_dir"])}


def describe(_params):
    return {"provider": PROVIDER, "upstream_version": getattr(pikepdf, "__libqpdf_version__", pikepdf.__version__),
            "bindings": [f"{k}@1" for k in HANDLERS]}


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
        except LookupError as exc:
            resp = _error(rid, "provider.unsupported", f"qpdf does not implement {exc}", "check machine.yaml bindings")
        except Exception as exc:
            resp = _error(rid, "provider.failed", f"{type(exc).__name__}: {exc}", "check that the input is a valid PDF")
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
