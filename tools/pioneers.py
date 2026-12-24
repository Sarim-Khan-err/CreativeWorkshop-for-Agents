"""Pioneers: credit every project CreativeWorkshop builds on.

Reads every provider's `upstream.repo`, and writes:
  README.md      a small avatar grid between the pioneers markers
  PIONEERS.md    the full list: who, what, license, and which utilities they power

    .venv/bin/python tools/pioneers.py           # regenerate
    .venv/bin/python tools/pioneers.py --check   # fail if credits are out of date (used by validate.py)

A provider whose upstream isn't on GitHub can set `upstream.avatar` (an image URL) and
`upstream.owner` (a display name) in its machine.yaml. A provider that also stands on other work
(a model, its weights, test art) lists it under `upstream.also`, each with repo, license and version.
"""
import glob
import os
import re
import sys
from collections import OrderedDict

import yaml

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SIZE = 26
START, END = "<!-- pioneers:start -->", "<!-- pioneers:end -->"


def pioneers():
    """One entry per owner (a person or organisation), with every project of theirs we use."""
    owners = OrderedDict()
    for path in sorted(glob.glob(os.path.join(ROOT, "providers", "*", "machine.yaml"))):
        with open(path, encoding="utf-8") as f:
            m = yaml.safe_load(f)
        up = m.get("upstream") or {}
        for extra in [up] + list(up.get("also") or []):
            _credit(owners, m, extra)
    return sorted(owners.values(), key=lambda o: o["name"].lower())


def _credit(owners, m, up):
    repo = up.get("repo", "")
    match = re.match(r"https://github\.com/([^/]+)/([^/#?]+)", repo)
    login = match.group(1) if match else None
    key = (login or up.get("owner") or m["machine"]).lower()
    entry = owners.setdefault(key, {
        "login": login,
        "name": up.get("owner") or login or m["machine"],
        "url": f"https://github.com/{login}" if login else repo,
        "avatar": up.get("avatar") or (f"https://github.com/{login}.png" if login else None),
        "projects": []})
    entry["projects"].append({
        "name": match.group(2) if match else m["machine"], "repo": repo,
        "license": up.get("license", "?"), "version": up.get("version", "?"),
        "utilities": sorted(b.split("@")[0] for b in (m.get("bindings") or []))})


def grid(people):
    avatars = []
    for p in people:
        projects = ", ".join(x["name"] for x in p["projects"])
        count = sum(len(x["utilities"]) for x in p["projects"])
        title = f"{p['name']}: {projects} · powers {count} utilit{'y' if count == 1 else 'ies'}"
        image = (f'<img src="{_sized(p["avatar"], SIZE * 2)}" width="{SIZE}" height="{SIZE}" alt="{p["name"]}" title="{title}">'
                 if p["avatar"] else f'<sub title="{title}">{p["name"]}</sub>')
        avatars.append(f'<a href="{p["url"]}">{image}</a>')
    # HTML renders each newline as a small space and wraps to fit the page.
    return "\n".join(avatars)


def readme_section(people):
    return (f"{START}\n"
            "## Pioneers\n\n"
            "Every utility here exists because these people and projects built it first. Thank you.\n\n"
            f'<p align="left">\n{grid(people)}\n</p>\n\n'
            f"<sub>{len(people)} pioneers · who built what: [PIONEERS.md](PIONEERS.md)</sub>\n"
            f"{END}")


def pioneers_page(people):
    lines = ["# Pioneers", "",
             "CreativeWorkshop doesn't reinvent anything. Every utility it offers is built on the work",
             "below. This page is generated from the tools in `providers/` by running "
             "`.venv/bin/python tools/pioneers.py`.", "",
             "| | Pioneer | Project | License | Powers |", "|---|---|---|---|---|"]
    for p in people:
        avatar = f'<img src="{_sized(p["avatar"], 80)}" width="40" height="40" alt="">' if p["avatar"] else ""
        for i, x in enumerate(p["projects"]):
            who = f'[{p["name"]}]({p["url"]})' if i == 0 else ""
            utilities = "<br>".join(f"`{u}`" for u in x["utilities"])
            lines.append(f'| {avatar if i == 0 else ""} | {who} | [{x["name"]}]({x["repo"]}) {x["version"]} '
                         f'| {x["license"]} | {utilities} |')
    return "\n".join(lines) + "\n"


def _sized(url, pixels):
    """Ask GitHub for an image twice the display size, so avatars stay sharp on retina screens."""
    return f"{url}?size={pixels}" if url.startswith("https://github.com/") else url


def render():
    people = pioneers()
    with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as f:
        readme = f.read()
    section = readme_section(people)
    if START in readme:
        readme = readme[:readme.index(START)] + section + readme[readme.index(END) + len(END):]
    else:
        anchor = "\n## License"
        readme = readme.replace(anchor, f"\n{section}\n{anchor}") if anchor in readme else readme + "\n" + section + "\n"
    return {"README.md": readme, "PIONEERS.md": pioneers_page(people)}


def stale():
    """Files whose credits don't match the providers on disk."""
    out = []
    for name, content in render().items():
        path = os.path.join(ROOT, name)
        if not os.path.exists(path):
            out.append(name)
        else:
            with open(path, encoding="utf-8") as f:
                if f.read() != content:
                    out.append(name)
    return out


if __name__ == "__main__":
    if "--check" in sys.argv:
        missing = stale()
        if missing:
            print(f"✗ credits out of date in {', '.join(missing)}. Run: .venv/bin/python tools/pioneers.py")
            sys.exit(1)
        print("✓ every project we build on is credited")
        sys.exit(0)
    for name, content in render().items():
        with open(os.path.join(ROOT, name), "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
    print(f"✓ credited {len(pioneers())} pioneers in README.md and PIONEERS.md")
