"""qpdf provider (via pikepdf / libqpdf): speaks provider-protocol@1."""
import json
import os
import re
import shutil
import sys
import textwrap

import pikepdf
from pikepdf.form import ExtendedAppearanceStreamGenerator

PROVIDER = "qpdf"
MULTILINE, PASSWORD, COMB = 1 << 12, 1 << 13, 1 << 24  # text field flags


def _open(path):
    try:
        return pikepdf.open(path)
    except pikepdf.PasswordError as exc:
        raise ValueError("this PDF is password-protected. Run document.pdf.decrypt on it first") from exc


def _drawn(widget):
    """The text drawn for a form field."""
    look = widget.obj.get("/AP", {}).get("/N")
    if not isinstance(look, pikepdf.Stream):
        return b""
    return b"".join(bytes(part) for operands, operator in pikepdf.parse_content_stream(look)
                    if str(operator) in ("Tj", "TJ")
                    for item in operands for part in (item if isinstance(item, pikepdf.Array) else [item])
                    if isinstance(part, pikepdf.String))


def _name_letters(form):
    """Fonts every reader has may leave out how letters are numbered, and then only plain ASCII could be drawn.

    Returns the fonts without letter widths. Copies are changed, so what is already drawn stays the same.
    """
    fonts, unmeasured = form.get("/DR", {}).get("/Font", {}), set()
    for name, font in list(fonts.items()):
        if "/Widths" not in font:
            unmeasured.add(name)
            if "/Encoding" not in font and str(font.get("/BaseFont")).startswith(("/Helvetica", "/Times", "/Courier", "/Arial")):
                fonts[name] = pikepdf.Dictionary({**dict(font.items()), "/Encoding": pikepdf.Name.WinAnsiEncoding})
    return unmeasured


def _wrap(field, width):
    """Break lines by an average letter width, for fonts that do not say how wide their letters are."""
    size = float(re.search(rb"([\d.]+)\s+Tf", field.default_appearance)[1]) or 11     # 0 means automatic
    return "\n".join(row for line in field.value_as_string.splitlines()
                     for row in textwrap.wrap(line, max(1, int(width / (size * 0.55)))) or [""])


def _draw_values(pdf):
    """Draw the values of a form that leaves it to the reader. QPDF alone puts every value on a single line."""
    form = pdf.acroform
    if not form.needs_appearances:
        return
    unmeasured = _name_letters(pdf.Root.AcroForm)
    fields = [field for field in form.fields if field.field_type in ("/Tx", "/Ch") and field.value_as_string]
    saved = []      # how the last program to fill the form drew it, with whatever fonts it had
    for field in fields:
        looks = [widget.obj.get("/AP", {}).get("/N") for widget in form.get_annotations_for_field(field)]
        saved.append([(look, look.read_bytes()) if isinstance(look, pikepdf.Stream) else None for look in looks])
        if field.field_type == "/Tx" and field.flags & PASSWORD:    # readers never show it
            field.obj.V = pikepdf.String("*" * len(field.value_as_string))
    pdf.generate_appearance_streams()
    for field, looks in zip(fields, saved):
        value, widgets = field.value_as_string, form.get_annotations_for_field(field)
        width = min((float(widget.rect.width) for widget in widgets), default=0)
        wraps = field.flags & MULTILINE and (len(value.splitlines()) > 1 or len(value) * 8 > width)
        if field.field_type == "/Tx" and width and (wraps or field.flags & COMB):
            try:
                font = re.search(rb"(/\S+)\s+[\d.]+\s+Tf", field.default_appearance)
                if wraps and font and font[1].decode("latin-1") in unmeasured:
                    field.obj.V = pikepdf.String(_wrap(field, width))
                ExtendedAppearanceStreamGenerator(pdf, form).generate_text(field)
            except (AttributeError, LookupError, NotImplementedError, RuntimeError, TypeError, ValueError):
                pass    # an unusual font: keep the single line
        # Letters the form's font does not have are drawn as question marks.
        for widget, look in zip(widgets, looks):
            if _drawn(widget).count(b"?") <= value.count("?"):
                continue
            if look:
                look[0].write(look[1])
                widget.obj.AP.N = look[0]
            if not look or not _drawn(widget):
                raise ValueError(f"the form's font cannot draw every letter in the field "
                                 f"{field.fully_qualified_name!r}: {value[:80]!r}. "
                                 "Save the filled form in a PDF reader first, or use plain letters")


def repair(inp, s, out_dir):
    linearize = bool(s.get("linearize", True))
    out = os.path.join(out_dir, "repaired.pdf")
    with _open(inp) as pdf:
        pages = len(pdf.pages)
        pdf.save(out, linearize=linearize, fix_metadata_version=True)
    return {"document": {"path": out, "format": "pdf",
                         "props": {"pages": pages, "linearized": linearize, "bytes": os.path.getsize(out)}}}


def flatten(inp, s, out_dir):
    out = os.path.join(out_dir, "flattened.pdf")
    with _open(inp) as pdf:
        pages = len(pdf.pages)
        _draw_values(pdf)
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
