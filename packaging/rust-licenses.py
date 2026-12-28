#!/usr/bin/env python3
"""Prints the licence texts of the Rust crates built into the package.

    rust-licenses.py Cargo.toml[:PACKAGE] ...

Each argument is a workspace; PACKAGE limits it to what that package uses.
Run after `cargo fetch`. Crates without a licence file get the standard
text of their SPDX identifiers.
"""
import json, re, subprocess, sys
from pathlib import Path

# Arch ships no MIT or BSD text (each project writes its own), so those are here.
SPDX = Path("/usr/share/licenses/spdx")
SPDX_DIRS = (Path(__file__).resolve().parent / "spdx", SPDX, SPDX / "exceptions")


def crates(manifest, only):
    """The third-party packages linked into the workspace's (or `only`'s) output."""
    meta = json.loads(subprocess.run(
        ["cargo", "metadata", "--format-version", "1", "--frozen", "--filter-platform",
         "x86_64-unknown-linux-gnu", "--manifest-path", manifest],
        capture_output=True, text=True, check=True).stdout)
    packages = {p["id"]: p for p in meta["packages"]}
    nodes = {n["id"]: n for n in meta["resolve"]["nodes"]}
    todo = [i for i in meta["workspace_members"] if not only or packages[i]["name"] == only]
    seen = set()
    while todo:
        i = todo.pop()
        if i in seen:
            continue
        seen.add(i)
        # Normal dependencies only: build and test tools are not shipped.
        todo += [d["pkg"] for d in nodes[i]["deps"] if any(k["kind"] is None for k in d["dep_kinds"])]
    # Registry and git crates, and copies vendored inside a source tree.
    return [packages[i] for i in seen
            if packages[i]["source"] or "/vendor/" in packages[i]["manifest_path"]]


def texts(crate):
    root = Path(crate["manifest_path"]).parent
    files = {f for f in root.rglob("*")
             if f.is_file() and re.match(r"(licen[cs]e|copying|copyright|notice|unlicense)", f.name, re.I)
             and f.suffix not in (".rs", ".toml", ".json")}
    if crate["license_file"]:
        files.add(root / crate["license_file"])
    if files:
        return [f.read_text(errors="replace").strip() for f in sorted(files)]
    ids = sorted(set(re.findall(r"[A-Za-z0-9.+-]+", crate["license"] or "")) - {"OR", "AND", "WITH"})
    if not ids:
        sys.exit(f"rust-licenses: {crate['name']} states no licence")
    authors = ", ".join(crate["authors"]) or "the crate's authors"
    out = [f"Copyright (c) {authors}. No licence file is shipped; the standard texts follow."]
    for i in ids:
        f = next((d / f"{i}.txt" for d in SPDX_DIRS if (d / f"{i}.txt").exists()), None)
        if not f:
            sys.exit(f"rust-licenses: no standard text for {i} ({crate['name']})")
        out.append(f.read_text().strip())
    return out


def main():
    found = {}
    for arg in sys.argv[1:]:
        manifest, _, only = arg.partition(":")
        for c in crates(manifest, only):
            found[f"{c['name']} {c['version']}"] = c
    # The same text is printed once, under all the crates it covers.
    by_text = {}
    for name in sorted(found):
        for text in texts(found[name]):
            by_text.setdefault(text, []).append(name)
    print("Rust crates built into this package\n")
    for name, c in sorted(found.items()):
        print(f"{name}: {c['license'] or 'see its licence file'}  {c['repository'] or ''}".rstrip())
    for text, names in by_text.items():
        print("\n" + "=" * 72 + "\n" + ", ".join(names) + "\n" + "=" * 72 + "\n" + text)


if __name__ == "__main__":
    main()
