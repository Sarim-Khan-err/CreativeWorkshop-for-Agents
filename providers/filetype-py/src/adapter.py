"""filetype-py provider: true file-type signature detection and streaming checksums."""
import codecs
import hashlib
import json
import os
import re
import sys
import zlib

import filetype


LENGTHS = {8: ("crc32",), 32: ("md5",), 40: ("sha1",), 64: ("sha256",), 128: ("blake2b", "sha512")}
SAMPLE = 65536          # enough to get past the licence comments and font lists that open many SVG files
TEXT_FORMATS = {"pdf", "ps", "rtf"}     # formats with a signature that can still be plain text
BRANDS = {              # the kinds of MP4-like container; any other brand is a video
    b"avif": ("avif", "image/avif", "image"), b"avis": ("avif", "image/avif", "image"),
    b"heic": ("heic", "image/heic", "image"), b"heix": ("heic", "image/heic", "image"),
    b"hevc": ("heic", "image/heic", "image"), b"mif1": ("heic", "image/heic", "image"),
    b"msf1": ("heic", "image/heic", "image"), b"crx ": ("cr3", "image/x-canon-cr3", "image"),
    b"M4A ": ("m4a", "audio/mp4", "audio"), b"M4B ": ("m4b", "audio/mp4", "audio"),
    b"qt  ": ("mov", "video/quicktime", "video"),
}


def _decode(sample):
    """The text in a file and its encoding, or nothing when it is not text."""
    whole = len(sample) < SAMPLE
    if sample.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encodings = ["utf-16"]
    else:
        encodings = ["utf-8-sig"]
        # Older Windows files. Any bytes could pass for this, so most of them must be ordinary letters.
        if sum(32 <= byte < 127 or byte in b"\t\r\n" for byte in sample) > len(sample) * 0.75:
            encodings.append("cp1252")
    for encoding in encodings:
        try:
            text = codecs.getincrementaldecoder(encoding)().decode(sample, final=whole)
        except UnicodeDecodeError:
            continue
        if not re.search(r"[\x00-\x08\x0e-\x1a\x1c-\x1f]", text):
            return text, encoding
    return None, None


def _detect_text_kind(src, text, encoding):
    text = text.lstrip()
    if re.match(r"<!doctype\s+html", text, re.I):
        return {"extension": "html", "mime": "text/html", "category": "document"}
    # What a file is follows from its first element, after any comments and declarations.
    prolog = re.match(r"(?:\s|<\?.*?\?>|<!--.*?-->|<!doctype[^\[>]*(?:\[.*?\]\s*)?>)*", text, re.I | re.S)
    root = re.match(r"<(?:[\w.-]+:)?([a-z][\w.-]*)", text[prolog.end():], re.I)
    if root and root[1].lower() == "html":
        return {"extension": "html", "mime": "text/html", "category": "document"}
    if root and root[1].lower() == "svg":
        return {"extension": "svg", "mime": "image/svg+xml", "category": "vector"}
    if text[:5].lower() == "<?xml":
        return {"extension": "xml", "mime": "application/xml", "category": "data"}
    if text.startswith("{") or text.startswith("["):
        try:
            with open(src, encoding=encoding) as f:
                json.load(f)
            return {"extension": "json", "mime": "application/json", "category": "data"}
        except Exception:
            pass
    if text[:6].lower() == "webvtt":
        return {"extension": "vtt", "mime": "text/vtt", "category": "subtitle"}
    if re.match(r"(?:\d+\s*\n\s*)?\d+:\d\d:\d\d[,.]\d+\s*-->\s*\d", text):
        return {"extension": "srt", "mime": "application/x-subrip", "category": "subtitle"}
    if text[:13].lower() == "[script info]":
        return {"extension": "ass", "mime": "text/x-ssa", "category": "subtitle"}
    return {"extension": "txt", "mime": "text/plain", "category": "text"}


def _other_signature(sample):
    """Common files the signature library does not know."""
    if sample[4:8] == b"ftyp":
        return BRANDS.get(sample[8:12], ("mp4", "video/mp4", "video"))
    if sample[:4] == b"glTF":
        return "glb", "model/gltf-binary", "model"
    if sample[:2] == b"\xff\x0a" or sample[:12] == b"\0\0\0\x0cJXL \r\n\x87\n":
        return "jxl", "image/jxl", "image"
    if b"%PDF-" in sample[:1024]:       # readers accept a few bytes before the start
        return "pdf", "application/pdf", "application"
    return None


def _probe_file_type(src):
    size = os.path.getsize(src)
    with open(src, "rb") as f:
        sample = f.read(SAMPLE)
    text, encoding = _decode(sample)
    kind = filetype.guess(src)
    # Signatures can be as short as "BM" or "MZ", which ordinary sentences start with too.
    if kind is not None and (text is None or kind.extension in TEXT_FORMATS):
        found = kind.extension, kind.mime, kind.mime.split("/", 1)[0]
    else:
        found = _other_signature(sample) if text is None else None
    if found:
        return {**dict(zip(("extension", "mime", "category"), found)), "detected_by": "magic", "size_bytes": size}
    if text is not None:
        return {**_detect_text_kind(src, text, encoding), "detected_by": "text-signature", "size_bytes": size}
    return {
        "extension": os.path.splitext(src)[1].lstrip(".").lower() or "bin",
        "mime": "application/octet-stream",
        "category": "binary",
        "detected_by": "fallback",
        "size_bytes": size,
    }


def _expected_digest(expected):
    """The checksum itself, also from "sha256:<digest>" or a line of a checksum file with the file's name."""
    line = expected.strip().lower()
    # In a checksum file the name may itself be a digest. Only read the checksum column.
    match = re.fullmatch(r"([0-9a-f]+)(?:[ \t]+.*)?", line)
    if not match:
        match = re.fullmatch(r"[a-z0-9_-]+\s*(?:\(.*\)\s*=|:)\s*([0-9a-f]+)", line)
    return match[1] if match and len(match[1]) in LENGTHS else line


def _checksums(src, algorithm, expected):
    exp = _expected_digest(expected)
    algos = ["sha256", "sha1", "md5", "blake2b"] if algorithm == "all" else ([] if algorithm == "crc32" else [algorithm])
    algos += [a for a in LENGTHS.get(len(exp), ()) if a not in algos and a != "crc32"]    # what it has to be compared with
    hashers = {a: hashlib.new(a) for a in algos}
    need_crc = algorithm in ("all", "crc32") or len(exp) == 8
    crc = 0
    total = 0
    with open(src, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            total += len(chunk)
            for h in hashers.values():
                h.update(chunk)
            if need_crc:
                crc = zlib.crc32(chunk, crc)
    digests = {a: h.hexdigest() for a, h in hashers.items()}
    if need_crc:
        digests["crc32"] = f"{crc & 0xFFFFFFFF:08x}"
    payload = {"size_bytes": total, "checksums": digests}
    if exp:
        matched = [k for k, v in digests.items() if v.lower() == exp]
        payload["verified"] = bool(matched)
        payload["matched_algorithm"] = matched[0] if matched else None
    return payload


def invoke(params):
    cap = params["capability"]
    src = params["inputs"]["file"]["path"]
    s = params.get("settings") or {}
    out_dir = params["output_dir"]

    if cap == "media.probe.file-type@1":
        payload = _probe_file_type(src)
        out = os.path.join(out_dir, "file-type.json")
        with open(out, "w", encoding="utf-8", newline="\n") as f:
            json.dump(payload, f, indent=2)
        return {"outputs": {"info": {"path": out, "format": "json",
                                     "props": {"mime": payload["mime"], "extension": payload["extension"]}}}}

    if cap == "media.hash.checksum@1":
        payload = _checksums(src, str(s.get("algorithm", "all")), str(s.get("expected", "")))
        out = os.path.join(out_dir, "checksums.json")
        with open(out, "w", encoding="utf-8", newline="\n") as f:
            json.dump(payload, f, indent=2)
        return {"outputs": {"checksums": {"path": out, "format": "json",
                                          "props": {"size_bytes": payload["size_bytes"]}}}}

    raise ValueError(f"unsupported capability: {cap}")


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        req = json.loads(line)
        rid = req.get("id")
        try:
            method = req.get("method")
            if method == "describe":
                res = {"provider": 'filetype-py', "upstream_version": '1.2.0', "bindings": ['media.probe.file-type@1', 'media.hash.checksum@1']}
            elif method == "invoke":
                res = invoke(req.get("params") or {})
            elif method == "shutdown":
                sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {"ok": True}}) + "\n")
                sys.stdout.flush()
                return
            else:
                raise ValueError(f"unknown method: {method}")
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid, "result": res}) + "\n")
        except Exception as exc:
            err = {"code": -32000, "message": str(exc),
                   "data": {"code": "filetype-py.failed", "message": str(exc), "fix": ""}}
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid, "error": err}) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
