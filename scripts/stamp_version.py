"""Writes a release's version into the files a build reads it from, so the package a release builds carries the version of that release (PyPA Packaging User Guide, "Single-sourcing the package version"; ProjectTemplate issue 109). scripts/ship.py computes the version from the news fragments and commits nothing back, so the project's release workflow runs this in its checkout of the release's tag before it builds.
Run from the repository root:
  python -I scripts/stamp_version.py <x.y.z>
It stamps each file scripts/stamp_version.json lists under `files`, a path from the repository root whose file name gives its kind: `pyproject.toml` (the `version` of its [project] table), `package.json` (its top-level `version`) and `package-lock.json` (its top-level `version` and that of its root package under "packages" -> ""). It exits 1 with a line naming each file it could not stamp, and stamps none of them then.
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SETTINGS = os.path.join(HERE, "stamp_version.json")
VERSION = re.compile(r"\d+\.\d+\.\d+")


def stamp_pyproject(text, version):
    # The [project] table's version line, and nothing outside that table; None when the table holds no version line.
    table = re.search(r"(?ms)^\[project\][ \t]*\r?\n(.*?)(?=^\[|\Z)", text)
    if not table:
        return None
    body, count = re.subn(r'(?m)^version\s*=\s*"[^"\r\n]*"', f'version = "{version}"', table.group(1), count=1)
    return text[: table.start(1)] + body + text[table.end(1):] if count else None


def stamp_package(text, version, lock=False):
    # The top-level version of package.json, and in package-lock.json also that of the root package under "packages" -> ""; None when the file holds no top-level version.
    data = json.loads(text)
    if not isinstance(data, dict) or "version" not in data:
        return None
    data["version"] = version
    if lock:
        data.setdefault("packages", {}).setdefault("", {})["version"] = version
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


KINDS = {
    "pyproject.toml": stamp_pyproject,
    "package.json": stamp_package,
    "package-lock.json": lambda text, version: stamp_package(text, version, lock=True),
}


def file_problem(root, rel, present=True):
    # The line naming why a listed file cannot be stamped by its name or place: of no kind in KINDS, or, when present is true, missing under root; None when neither holds.
    if os.path.basename(rel) not in KINDS:
        return f"{rel} is of no kind this script stamps: {', '.join(KINDS)}"
    if present and not os.path.isfile(os.path.join(root, rel)):
        return f"{rel} is missing"
    return None


def check(root, files, present=True):
    # 1 line per listed file of no kind in KINDS and, when present is true, per listed file missing under root; 1 line when the list is empty.
    if not files:
        return ["scripts/stamp_version.json lists no file under `files`"]
    return [line for line in (file_problem(root, rel, present) for rel in files) if line]


def stamp(root, version, files):
    # Stamps each listed file under root and returns 1 line per file it could not stamp; writes nothing unless every file can be stamped.
    if not files:
        return check(root, files)
    problems, changed = [], {}
    for rel in files:
        line = file_problem(root, rel)
        if line:
            problems.append(line)
            continue
        change = KINDS[os.path.basename(rel)]
        path = os.path.join(root, rel)
        with open(path, encoding="utf-8", newline="") as handle:
            text = handle.read()
        try:
            result = change(text, version)
        except ValueError as error:
            problems.append(f"{rel} is not valid JSON: {error}")
            continue
        if result is None:
            problems.append(f"{rel} holds no version to stamp")
            continue
        changed[path] = result
    if problems:
        return problems
    for path, result in changed.items():
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(result)
    return []


def listed(settings=SETTINGS):
    # The paths scripts/stamp_version.json lists under `files`.
    with open(settings, encoding="utf-8") as handle:
        return list(json.load(handle).get("files", []))


def main(args, root=ROOT, settings=SETTINGS):
    if len(args) != 1 or not VERSION.fullmatch(args[0]):
        sys.exit("Usage: python -I scripts/stamp_version.py <x.y.z>, the release's tag without its v")
    files = listed(settings)
    problems = stamp(root, args[0], files)
    for line in problems:
        print(f"Not stamped: {line}")
    if problems:
        sys.exit(1)
    print(f"Stamped {args[0]} into {', '.join(files)}")


if __name__ == "__main__":
    main(sys.argv[1:])
