"""Writes a release's version into the files a build reads it from, so the wheel of artemis and the window app carry the version of the release they belong to (PyPA Packaging User Guide, "Single-sourcing the package version"; issue 112). ship.py computes the version from the news fragments and commits nothing back, so the release workflow runs this in its checkout before it builds.
Run from the repository root:
  python scripts/stamp_version.py <x.y.z>
It sets `version` in the [project] table of pyproject.toml, the top-level `version` of app/package.json and the 2 version fields of app/package-lock.json that name the app itself, and exits 1 with a line naming each file it could not stamp.
"""
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VERSION = re.compile(r"\d+\.\d+\.\d+")


def stamp_pyproject(text, version):
    # The [project] table's version line, and nothing outside that table; None when the table holds no version line.
    table = re.search(r"(?ms)^\[project\]\n(.*?)(?=^\[|\Z)", text)
    if not table:
        return None
    body, count = re.subn(r'(?m)^version\s*=\s*"[^"]*"', f'version = "{version}"', table.group(1), count=1)
    return text[: table.start(1)] + body + text[table.end(1):] if count else None


def stamp_package(text, version, lock=False):
    # The top-level version of package.json, and in package-lock.json also that of the root package under "packages" -> "".
    data = json.loads(text)
    data["version"] = version
    if lock:
        data.setdefault("packages", {}).setdefault("", {})["version"] = version
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def stamp(root, version):
    # Stamps each file under root and returns 1 line per file it could not stamp.
    problems = []
    files = [("pyproject.toml", lambda text: stamp_pyproject(text, version)), ("app/package.json", lambda text: stamp_package(text, version)), ("app/package-lock.json", lambda text: stamp_package(text, version, lock=True))]
    for rel, change in files:
        path = os.path.join(root, rel)
        if not os.path.isfile(path):
            problems.append(f"{rel} is missing")
            continue
        with open(path, encoding="utf-8", newline="") as handle:
            text = handle.read()
        changed = change(text)
        if changed is None:
            problems.append(f"{rel} holds no version to stamp")
            continue
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(changed)
    return problems


def main(args):
    if len(args) != 1 or not VERSION.fullmatch(args[0]):
        sys.exit("Usage: python scripts/stamp_version.py <x.y.z>")
    problems = stamp(ROOT, args[0])
    for line in problems:
        print(f"Not stamped: {line}")
    if problems:
        sys.exit(1)
    print(f"Stamped {args[0]} into pyproject.toml, app/package.json and app/package-lock.json")


if __name__ == "__main__":
    main(sys.argv[1:])
