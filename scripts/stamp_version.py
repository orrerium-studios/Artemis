<<<<<<< before updating
"""Writes a release's version into the files a build reads it from, so the wheel of artemis and the window app carry the version of the release they belong to (PyPA Packaging User Guide, "Single-sourcing the package version"; issue 112). ship.py computes the version from the news fragments and commits nothing back, so the release workflow runs this in its checkout before it builds.
Run from the repository root:
  python scripts/stamp_version.py <x.y.z>
It sets `version` in the [project] table of pyproject.toml, the top-level `version` of app/package.json and the 2 version fields of app/package-lock.json that name the app itself, and exits 1 with a line naming each file it could not stamp.
=======
"""Writes a release's version into the files a build reads it from, so the package a release builds carries the version of that release (PyPA Packaging User Guide, "Single-sourcing the package version"; ProjectTemplate issue 109). scripts/ship.py computes the version from the news fragments and commits nothing back, so the project's release workflow runs this in its checkout of the release's tag before it builds.
Run from the repository root:
  python -I scripts/stamp_version.py <x.y.z>
It stamps each file scripts/stamp_version.json lists under `files`, a path from the repository root whose file name gives its kind: `pyproject.toml` (the `version` of its [project] table), `package.json` (its top-level `version`) and `package-lock.json` (its top-level `version` and that of its root package under "packages" -> ""). It exits 1 with a line naming each file it could not stamp, and stamps none of them then.
>>>>>>> after updating
"""
import json
import os
import re
import sys

<<<<<<< before updating
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
=======
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SETTINGS = os.path.join(HERE, "stamp_version.json")
>>>>>>> after updating
VERSION = re.compile(r"\d+\.\d+\.\d+")


def stamp_pyproject(text, version):
    # The [project] table's version line, and nothing outside that table; None when the table holds no version line.
<<<<<<< before updating
    table = re.search(r"(?ms)^\[project\]\n(.*?)(?=^\[|\Z)", text)
    if not table:
        return None
    body, count = re.subn(r'(?m)^version\s*=\s*"[^"]*"', f'version = "{version}"', table.group(1), count=1)
=======
    table = re.search(r"(?ms)^\[project\][ \t]*\r?\n(.*?)(?=^\[|\Z)", text)
    if not table:
        return None
    body, count = re.subn(r'(?m)^version\s*=\s*"[^"\r\n]*"', f'version = "{version}"', table.group(1), count=1)
>>>>>>> after updating
    return text[: table.start(1)] + body + text[table.end(1):] if count else None


def stamp_package(text, version, lock=False):
<<<<<<< before updating
    # The top-level version of package.json, and in package-lock.json also that of the root package under "packages" -> "".
    data = json.loads(text)
=======
    # The top-level version of package.json, and in package-lock.json also that of the root package under "packages" -> ""; None when the file holds no top-level version.
    data = json.loads(text)
    if not isinstance(data, dict) or "version" not in data:
        return None
>>>>>>> after updating
    data["version"] = version
    if lock:
        data.setdefault("packages", {}).setdefault("", {})["version"] = version
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


<<<<<<< before updating
def stamp(root, version):
    # Stamps each file under root and returns 1 line per file it could not stamp.
    problems = []
    files = [("pyproject.toml", lambda text: stamp_pyproject(text, version)), ("app/package.json", lambda text: stamp_package(text, version)), ("app/package-lock.json", lambda text: stamp_package(text, version, lock=True))]
    for rel, change in files:
        path = os.path.join(root, rel)
=======
KINDS = {
    "pyproject.toml": stamp_pyproject,
    "package.json": stamp_package,
    "package-lock.json": lambda text, version: stamp_package(text, version, lock=True),
}


def stamp(root, version, files):
    # Stamps each listed file under root and returns 1 line per file it could not stamp; writes nothing unless every file can be stamped.
    if not files:
        return ["scripts/stamp_version.json lists no file under `files`"]
    problems, changed = [], {}
    for rel in files:
        change = KINDS.get(os.path.basename(rel))
        path = os.path.join(root, rel)
        if change is None:
            problems.append(f"{rel} is of no kind this script stamps: {', '.join(KINDS)}")
            continue
>>>>>>> after updating
        if not os.path.isfile(path):
            problems.append(f"{rel} is missing")
            continue
        with open(path, encoding="utf-8", newline="") as handle:
            text = handle.read()
<<<<<<< before updating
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
=======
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
>>>>>>> after updating
    for line in problems:
        print(f"Not stamped: {line}")
    if problems:
        sys.exit(1)
<<<<<<< before updating
    print(f"Stamped {args[0]} into pyproject.toml, app/package.json and app/package-lock.json")
=======
    print(f"Stamped {args[0]} into {', '.join(files)}")
>>>>>>> after updating


if __name__ == "__main__":
    main(sys.argv[1:])
