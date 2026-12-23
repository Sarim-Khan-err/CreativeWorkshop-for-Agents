"""Pack the MCP server into one file an app can install, with its registry entry.

    .venv/bin/python tools/build_bundle.py [dist]

Writes creative-workshop.mcpb (an MCP bundle: https://github.com/modelcontextprotocol/mcpb) and
server.json (its entry for the official MCP registry). The version is the MCP interface's own.
Building the same commit twice gives the same bytes, so the hash in server.json can be checked.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import zipfile

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = "https://github.com/imagine-art/CreativeWorkshop-for-Agents"
SITE = "https://imagine-art.github.io/CreativeWorkshop-for-Agents/"
CARRIED = ["assembly", "bin", "interfaces", "modules", "providers", "recipes", "runtimes", "spec",
           "LICENSE", "NOTICE", "PIONEERS.md"]
LEFT_OUT = re.compile(r"/tests/|^bin/cw-sync")          # syncing needs a git checkout
SHORT = "Edit images, video, audio, PDF, SVG, 3D and fonts on your own computer, with open-source tools."


def manifest(version):
    return {
        "manifest_version": "0.3", "name": "creative-workshop", "display_name": "CreativeWorkshop", "version": version,
        "description": SHORT,
        "long_description": "Ask for what you want done to a photo, video, recording, PDF, SVG, 3D model or font. "
                            "CreativeWorkshop finds the right tool and runs it on your computer. Files are not "
                            "uploaded. Setup and the first use of each tool need the internet, because tools are "
                            "downloaded when they are first needed.",
        "author": {"name": "Imagine Art", "url": "https://www.imagine.art"},
        "repository": {"type": "git", "url": REPO}, "homepage": SITE, "documentation": REPO + "#readme",
        "support": REPO + "/issues", "icon": "icon.png", "license": "Apache-2.0",
        "keywords": ["image", "video", "audio", "pdf", "svg", "3d", "fonts"],
        "server": {
            "type": "binary", "entry_point": "bin/cw-mcp",
            "mcp_config": {
                "command": "/bin/sh", "args": ["${__dirname}/bin/cw-mcp"],
                "env": {"CW_WORKSPACE": "${user_config.workspace}"},
                "platform_overrides": {"win32": {"command": "cmd.exe", "args": ["/c", "${__dirname}\\bin\\cw-mcp.cmd"]}}}},
        "tools": [{"name": "search", "description": "Find a tool for what you want done"},
                  {"name": "describe", "description": "See a tool's inputs and settings"},
                  {"name": "plan", "description": "Preview the steps without running them"},
                  {"name": "run", "description": "Run a tool or workflow on your files"},
                  {"name": "inspect", "description": "Read a file's properties"}],
        "user_config": {"workspace": {
            "type": "directory", "title": "Folder for results", "required": False, "default": "${DOCUMENTS}",
            "description": "Results are saved in a cw-out folder inside this one."}},
        "compatibility": {"platforms": ["darwin", "win32", "linux"]}}


def registry_entry(version, sha256):
    return {
        "$schema": "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json",
        "name": "io.github.imagine-art/creative-workshop", "title": "CreativeWorkshop", "description": SHORT,
        "repository": {"url": REPO, "source": "github"}, "websiteUrl": SITE, "version": version,
        "packages": [{"registryType": "mcpb", "fileSha256": sha256, "transport": {"type": "stdio"},
                      "identifier": f"{REPO}/releases/download/v{version}/creative-workshop.mcpb"}]}


def main(out="dist"):
    with open(os.path.join(ROOT, "interfaces", "interface-mcp", "machine.yaml"), encoding="utf-8") as f:
        version = yaml.safe_load(f)["version"]
    listed = subprocess.run(["git", "-C", ROOT, "ls-files", "-z", "--", *CARRIED], check=True, capture_output=True)
    files = {name: os.path.join(ROOT, name) for name in listed.stdout.decode().split("\0")
             if name and not LEFT_OUT.search(name)}
    files["icon.png"] = os.path.join(ROOT, "docs", "brand", "mark.png")
    content = {"manifest.json": json.dumps(manifest(version), indent=2).encode()}
    for name, path in files.items():
        with open(path, "rb") as f:
            content[name] = f.read()
    os.makedirs(out, exist_ok=True)
    bundle = os.path.join(out, "creative-workshop.mcpb")
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as z:
        for name in sorted(content):
            entry = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            entry.compress_type, entry.create_system = zipfile.ZIP_DEFLATED, 3
            runs = name.startswith("bin/") and not name.endswith(".cmd")
            entry.external_attr = (0o100755 if runs else 0o100644) << 16
            z.writestr(entry, content[name])
    with open(bundle, "rb") as f:
        sha256 = hashlib.sha256(f.read()).hexdigest()
    with open(os.path.join(out, "server.json"), "w", encoding="utf-8") as f:
        json.dump(registry_entry(version, sha256), f, indent=2)
        f.write("\n")
    print(f"✓ {bundle} · v{version} · {os.path.getsize(bundle) / 1e6:.1f} MB · {len(content)} files")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main(*sys.argv[1:2])
