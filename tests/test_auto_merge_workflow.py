import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

# Usage: py -3.13 tests/test_auto_merge_workflow.py
# The workflow auto-merge turns on auto-merge for a pull request that is not a draft, and merges one itself when GitHub refuses auto-merge because the merge waits on no required check (issue 190):
# a pull request marked ready after its required checks passed is in clean or unstable status, and enablePullRequestAutoMerge refuses it.
# The test runs the script of the step "Turn on auto-merge" in Git's bash, as the runner does, with a fake gh first on the PATH that records each call.
HERE = os.path.dirname(os.path.abspath(__file__))
WORKFLOW = os.path.join(HERE, "..", ".github", "workflows", "auto-merge.yml")
STEP = "Turn on auto-merge"
PULL_REQUEST = "https://github.com/orrerium-studios/artemis/pull/999"
HEAD_SHA = "0123456789abcdef0123456789abcdef01234567"
UNSTABLE = "GraphQL: Pull request Pull request is in unstable status (enablePullRequestAutoMerge)"
CLEAN = "GraphQL: Pull request Pull request is in clean status (enablePullRequestAutoMerge)"
# The step as it was before issue 190: auto-merge alone, which never merges a pull request whose required checks already passed.
BEFORE = 'gh pr merge --auto --merge "$PULL_REQUEST"\n'
FAKE_GH = """#!/bin/bash
printf '%s\\n' "$*" >> "$GH_LOG"
case "$1 $2" in
  "pr merge")
    case " $* " in
      *" --auto "*)
        if [ -n "$FAKE_AUTO_REFUSAL" ]; then printf '%s\\n' "$FAKE_AUTO_REFUSAL" >&2; exit 1; fi ;;
    esac
    exit 0 ;;
  "pr checks") exit "${FAKE_CHECKS_EXIT:-0}" ;;
esac
exit 3
"""


def step(text, name):
    # The lines of the step named `name`, from its `- name:` line up to the next step or the end of the file; None when no step has that name.
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if re.fullmatch(rf"\s*- name: {re.escape(name)}\s*", line):
            indent = len(line) - len(line.lstrip())
            end = index + 1
            while end < len(lines) and not (lines[end].strip() and len(lines[end]) - len(lines[end].lstrip()) <= indent):
                end += 1
            return lines[index:end]
    return None


def block(lines, key):
    # The text of the `key: |` block of a step's lines, dedented; the value itself when it is on the key's line; None when the step has no such key.
    for index, line in enumerate(lines):
        match = re.fullmatch(rf"(\s*){key}:\s*(.*?)\s*", line)
        if not match:
            continue
        if match.group(2) != "|":
            return match.group(2) + "\n"
        indent = len(match.group(1))
        body = []
        for item in lines[index + 1:]:
            if item.strip() and len(item) - len(item.lstrip()) <= indent:
                break
            body.append(item)
        return textwrap.dedent("\n".join(body)).strip("\n") + "\n"
    return None


def git_bash():
    # The bash of the Git on the PATH, found beside git.exe as the workflow's step "Git bash on the job's PATH" finds it; bash itself off Windows.
    if os.name != "nt":
        return shutil.which("bash")
    git = shutil.which("git")
    if not git:
        return None
    folder = os.path.dirname(git)
    for candidate in (os.path.join(folder, "..", "bin", "bash.exe"), os.path.join(folder, "..", "..", "bin", "bash.exe")):
        if os.path.isfile(candidate):
            return os.path.normpath(candidate)
    return None


class AutoMergeWorkflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(WORKFLOW, encoding="utf-8") as handle:
            cls.lines = step(handle.read(), STEP)
        cls.bash = git_bash()

    def setUp(self):
        self.assertIsNotNone(self.lines, f"auto-merge.yml has no step named {STEP}")
        self.assertIsNotNone(self.bash, "no Git bash beside git on the PATH")
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        with open(os.path.join(self.folder, "gh"), "w", encoding="utf-8", newline="\n") as handle:
            handle.write(FAKE_GH)
        os.chmod(os.path.join(self.folder, "gh"), 0o755)
        self.log = os.path.join(self.folder, "gh.log")

    def run_step(self, script, refusal="", checks_exit=0):
        # Runs `script` as the runner runs a bash step and returns its exit code, its output and the gh calls it made, one string of arguments per call.
        path = os.path.join(self.folder, "step.sh")
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(script)
        environment = dict(os.environ)
        environment.update({
            "PATH": self.folder + os.pathsep + environment.get("PATH", ""),
            "GH_LOG": self.log.replace("\\", "/"),
            "GH_TOKEN": "not-a-token",
            "PULL_REQUEST": PULL_REQUEST,
            "HEAD_SHA": HEAD_SHA,
            "FAKE_AUTO_REFUSAL": refusal,
            "FAKE_CHECKS_EXIT": str(checks_exit),
        })
        out = subprocess.run([self.bash, "--noprofile", "--norc", "-eo", "pipefail", path.replace("\\", "/")], env=environment, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
        calls = []
        if os.path.isfile(self.log):
            with open(self.log, encoding="utf-8") as handle:
                calls = handle.read().splitlines()
        return out.returncode, out.stdout + out.stderr, calls

    def script(self):
        return block(self.lines, "run")

    def test_the_step_knows_the_head_commit_of_the_pull_request(self):
        environment = "\n".join(line.strip() for line in self.lines)
        self.assertIn("HEAD_SHA: ${{ github.event.pull_request.head.sha }}", environment)
        self.assertIn("PULL_REQUEST: ${{ github.event.pull_request.html_url }}", environment)

    def test_auto_merge_turned_on_is_all_it_does(self):
        code, output, calls = self.run_step(self.script())
        self.assertEqual(code, 0, output)
        self.assertEqual(calls, [f"pr merge --auto --merge {PULL_REQUEST}"])

    def test_a_pull_request_in_unstable_status_merges_once_its_required_checks_pass(self):
        code, output, calls = self.run_step(self.script(), refusal=UNSTABLE)
        self.assertEqual(code, 0, output)
        self.assertEqual(calls, [
            f"pr merge --auto --merge {PULL_REQUEST}",
            f"pr checks {PULL_REQUEST} --required --watch --fail-fast",
            f"pr merge --merge --match-head-commit {HEAD_SHA} {PULL_REQUEST}",
        ])

    def test_a_pull_request_in_clean_status_merges_once_its_required_checks_pass(self):
        code, output, calls = self.run_step(self.script(), refusal=CLEAN)
        self.assertEqual(code, 0, output)
        self.assertEqual(calls[-1], f"pr merge --merge --match-head-commit {HEAD_SHA} {PULL_REQUEST}")

    def test_a_failed_required_check_leaves_the_pull_request_unmerged(self):
        code, output, calls = self.run_step(self.script(), refusal=UNSTABLE, checks_exit=1)
        self.assertNotEqual(code, 0, output)
        self.assertNotIn(f"pr merge --merge --match-head-commit {HEAD_SHA} {PULL_REQUEST}", calls)

    def test_any_other_refusal_fails_the_job_and_merges_nothing(self):
        code, output, calls = self.run_step(self.script(), refusal="GraphQL: Pull request is in draft state")
        self.assertNotEqual(code, 0, output)
        self.assertEqual(calls, [f"pr merge --auto --merge {PULL_REQUEST}"])
        self.assertIn("draft", output)

    def test_known_bad_the_step_before_issue_190_never_merges_a_pull_request_in_unstable_status(self):
        code, output, calls = self.run_step(BEFORE, refusal=UNSTABLE)
        self.assertNotEqual(code, 0, output)
        self.assertEqual(calls, [f"pr merge --auto --merge {PULL_REQUEST}"])


if __name__ == "__main__":
    unittest.main()
