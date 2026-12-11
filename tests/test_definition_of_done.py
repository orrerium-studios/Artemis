"""Proves DEFINITION_OF_DONE.md agrees with itself and with scripts\\run_tests.py (issue 103).

Run from the repository root:
  python -I tests/test_definition_of_done.py
The table of steps is the source. Step 1 and "Automated tests" name the last line run_tests.py prints; JP's view of a change to how the window or the
page looks comes before install and before the merge that is the release; "What the gate cannot judge" names that step; the opening paragraph
requires only what a step of the table produces.
"""

import contextlib
import io
import os
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import run_tests

DOD = os.path.join(ROOT, "DEFINITION_OF_DONE.md")
CELL = re.compile(r"(?<!\\)\|")
CODE = re.compile(r"`([^`]+)`")
STEP = re.compile(r"\b[Ss]tep (\d+)\b")
TABLE = "Steps and their pass criteria"
NAMES = ("Tests", "JP views", "Required checks", "Install", "Measured run")
# Words for a thing a step must produce; the opening paragraph may name one only when the table does.
PRODUCTS = ("gate report", "hash", "PASS", "ledger")


def sections(text):
    # The text before the first "## " heading under the key "", and each section's text under its heading.
    out, key = {"": []}, ""
    for line in text.splitlines():
        if line.startswith("## "):
            key = line[3:].strip()
            out[key] = []
        elif not line.startswith("# "):
            out[key].append(line)
    return {k: "\n".join(v).strip() for k, v in out.items()}


def steps(table):
    # The table's rows as (number, name, tool, output, criterion), with an escaped pipe read as a pipe.
    rows = []
    for line in table.splitlines():
        cells = [c.strip().replace("\\|", "|") for c in CELL.split(line.strip())[1:-1]]
        match = re.match(r"(\d+) (.+)", cells[0]) if len(cells) == 4 else None
        if match:
            rows.append((int(match.group(1)), match.group(2), cells[1], cells[2], cells[3]))
    return rows


def last_line():
    # The last line run_tests.py prints for a run where every test passes, with its count written <count>.
    with tempfile.TemporaryDirectory() as root:
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        with open(os.path.join(root, "test_one.py"), "w", encoding="utf-8") as handle:
            handle.write("import sys\nsys.exit(0)\n")
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            code = run_tests.main(root)
    if code != 0:
        raise RuntimeError("run_tests.py failed a passing test: " + printed.getvalue())
    return re.sub(r"\b1 passed", "<count> passed", printed.getvalue().strip().splitlines()[-1])


def problems(text, line):
    # Each place the Definition of Done disagrees with its table or with the line run_tests.py prints; empty when it agrees.
    parts = sections(text)
    found = []
    rows = steps(parts.get(TABLE, ""))
    by_name = {row[1]: row for row in rows}
    numbers = [row[0] for row in rows]
    table = parts.get(TABLE, "").replace("\\|", "|")
    if numbers != list(range(1, len(rows) + 1)):
        found.append(f"the steps are numbered {numbers}, not 1 to {len(rows)}")
    missing = [name for name in NAMES if name not in by_name]
    if missing:
        return found + [f"the table has no step {name!r}" for name in missing]
    if f"`{line}`" not in by_name["Tests"][4]:
        found.append(f"step 1 does not name the line run_tests.py prints, `{line}`")
    if f"`{line}`" not in parts.get("Automated tests", ""):
        found.append(f"\"Automated tests\" does not name the line run_tests.py prints, `{line}`")
    view = by_name["JP views"]
    if not (view[0] < by_name["Install"][0] and view[0] < by_name["Measured run"][0] and "before it merges" in view[2]):
        found.append(f"step {view[0]} JP views does not come before install and before the merge")
    named = [int(n) for n in STEP.findall(parts.get("What the gate cannot judge", ""))]
    if not named or named[0] != view[0]:
        found.append(f"\"What the gate cannot judge\" names step {named[0] if named else 'none'}, not step {view[0]} JP views")
    opening = parts[""]
    for number in STEP.findall(opening) + [str(n) for n in named]:
        if int(number) not in numbers:
            found.append(f"step {number} is named but the table has no such step")
    for span in CODE.findall(opening):
        if span not in table:
            found.append(f"the opening paragraph names {span!r}, which no step produces")
    for word in PRODUCTS:
        if word in opening and word not in table:
            found.append(f"the opening paragraph requires a {word}, which no step produces")
    return found


# The Definition of Done as it stood when issue 103 was found, cut to the lines its 3 contradictions stand in.
OLD = """# Artemis: Definition of Done

A deliverable is done only when every step below has run, its gate report in `gate\\` says PASS, JP has viewed it and his words are recorded against the file's hash, and it reached its destination only through the project's install or release script.

## Steps and their pass criteria

| Step | Tool | Output | Pass criterion |
|---|---|---|---|
| 1 Tests | `python -I scripts\\run_tests.py` | its last line | `TESTS: <count> passed, 0 failed` |
| 2 Required checks | the job `test` of `ci` on GitHub | the run on the pull request's commit | passed |
| 3 Install | StudioPolicy `deploy\\pull_release.ps1` | the log | `smoke: passed` |
| 4 Measured run | the service | the ledger | Artemis starts the next group's session |
| 5 JP views | JP, in the window | his words in `docs\\DECISIONS.md` | a change reaches a release only after he has seen it |

## Automated tests

Its last line reads `TESTS | <count> passed, 0 failed`.

## What the gate cannot judge

Whether it looks or feels right. Step 4 exists for that and nothing reaches step 5 without it.
"""


class DefinitionOfDone(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.line = last_line()

    def test_run_tests_prints_the_line_step_1_names(self):
        self.assertEqual(self.line, "TESTS | <count> passed, 0 failed")

    def test_the_definition_of_done_agrees_with_itself(self):
        with open(DOD, encoding="utf-8") as handle:
            self.assertEqual(problems(handle.read(), self.line), [])

    def test_the_text_issue_103_found_fails_on_each_contradiction(self):
        found = problems(OLD, self.line)
        self.assertIn(f"step 1 does not name the line run_tests.py prints, `{self.line}`", found)
        self.assertIn("step 5 JP views does not come before install and before the merge", found)
        self.assertIn("\"What the gate cannot judge\" names step 4, not step 5 JP views", found)
        self.assertIn("the opening paragraph names 'gate\\\\', which no step produces", found)
        self.assertIn("the opening paragraph requires a gate report, which no step produces", found)
        self.assertIn("the opening paragraph requires a hash, which no step produces", found)


if __name__ == "__main__":
    unittest.main()
