"""Runs every test file of the project and fails when any of them fails (continuous integration practice, Fowler 2006: every test runs on every change, so a test file no workflow names cannot be missed).

Run from the repository root:
  python -I scripts/run_tests.py
A test file is any file named test_*.py that git tracks or would add: the files git lists with `git ls-files --cached --others --exclude-standard`, in every folder. Each runs as `python -I -B <file>` from the repository root, writing no bytecode into the project, as many at once as the machine has processors, and passes when it exits 0. One line per file in path order: PASS or FAIL, its path and its seconds, with the last 20 lines a failing file printed under it. The last line counts the passes and failures. Exits 1 when a file fails and 2 when git lists no test file.
"""

import concurrent.futures
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# The seconds a test file may run before it fails.
LIMIT = 1800
# The lines of a failing file's output printed under its line.
TAIL = 20


def test_files(root):
    # Every test_*.py git tracks or would add, as paths with forward slashes, in order; None when git cannot list them.
    out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"], cwd=root, capture_output=True, stdin=subprocess.DEVNULL)
    if out.returncode != 0:
        return None
    names = {name for name in out.stdout.decode("utf-8", "replace").split("\0") if name}
    return sorted(name for name in names if os.path.basename(name).startswith("test_") and name.endswith(".py") and os.path.isfile(os.path.join(root, name)))


def run_one(root, name):
    # Runs 1 test file and returns its exit code, its seconds and its output.
    started = time.monotonic()
    try:
        out = subprocess.run([sys.executable, "-I", "-B", name], cwd=root, capture_output=True, stdin=subprocess.DEVNULL, timeout=LIMIT)
        code, text = out.returncode, (out.stdout + out.stderr).decode("utf-8", "replace")
    except subprocess.TimeoutExpired as late:
        code, text = "timeout", ((late.stdout or b"") + (late.stderr or b"")).decode("utf-8", "replace") + f"\nstopped after {LIMIT} seconds"
    return code, round(time.monotonic() - started, 1), text


def main(root=ROOT):
    names = test_files(root)
    if names is None:
        print("REFUSED git could not list the files of this folder")
        return 2
    if not names:
        print("REFUSED git lists no test_*.py file")
        return 2
    with concurrent.futures.ThreadPoolExecutor(max_workers=os.cpu_count() or 1) as pool:
        results = list(pool.map(lambda name: run_one(root, name), names))
    failed = 0
    for name, (code, seconds, text) in zip(names, results):
        if code == 0:
            print(f"PASS {name} | {seconds} s")
            continue
        failed += 1
        print(f"FAIL {name} | {seconds} s | exit {code}")
        for line in [line for line in text.splitlines() if line.strip()][-TAIL:]:
            print(f"  {line}")
    print(f"TESTS | {len(names) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
