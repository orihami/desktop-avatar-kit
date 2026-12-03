#!/usr/bin/env python3
"""desktop-avatar kit: integrity + acceptance check.

Run this after copying the kit, before installing. It verifies that every
file is byte-identical to the release (MANIFEST.sha256) and that the app
passes its selftest. The kit is "the same thing for everyone" only while
this prints PASS; a FAIL means the copy was changed somewhere and must be
re-fetched, not repaired by hand.

Usage: python3 verify.py   (exit 0 = PASS, 1 = FAIL)
"""
import hashlib
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    problems = []
    listed = {}
    mpath = os.path.join(ROOT, "MANIFEST.sha256")
    with open(mpath, encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line:
                continue
            digest, rel = line.split("  ", 1)
            listed[rel] = digest
    for rel, digest in sorted(listed.items()):
        p = os.path.join(ROOT, rel.replace("/", os.sep))
        if not os.path.isfile(p):
            problems.append(f"missing: {rel}")
        elif sha256(p) != digest:
            problems.append(f"changed: {rel}")
    for dirpath, _dirs, files in os.walk(ROOT):
        for name in files:
            rel = os.path.relpath(os.path.join(dirpath, name), ROOT).replace(os.sep, "/")
            if rel.startswith(".git/") or "__pycache__" in rel or rel in ("MANIFEST.sha256",) or rel.startswith("app/avatar_vt") or rel.startswith("app/actions") or "/queue/" in rel or rel.startswith("app/work") or rel.startswith("ask-relay/box/"):
                continue
            if rel not in listed:
                problems.append(f"extra: {rel}")
    ver = ""
    vpath = os.path.join(ROOT, "VERSION")
    if os.path.isfile(vpath):
        ver = open(vpath, encoding="utf-8").read().strip()
    if problems:
        print(f"FAIL (kit {ver}): the copy differs from the release")
        for p in problems:
            print(" -", p)
        return 1
    r = subprocess.run([sys.executable, os.path.join(ROOT, "app", "selftest.py")],
                       capture_output=True, text=True)
    if r.returncode != 0 or "fails: 0" not in r.stdout:
        print(f"FAIL (kit {ver}): selftest did not pass")
        print(r.stdout[-500:], r.stderr[-500:])
        return 1
    print(f"PASS (kit {ver}): identical to the release, selftest OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
