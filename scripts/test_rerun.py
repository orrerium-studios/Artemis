"""Proves rerun.py starts a failed run of ci again once, names the flake when the second attempt passes, and does neither for anything else; it calls nothing on GitHub.

Run from the repository root:
  python -I scripts/test_rerun.py
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rerun

REPO = "owner/name"
URL = "https://github.com/owner/name/actions/runs/50"
TESTS_FAILED = {"test": ["Tests"]}


def completed(conclusion, attempt, **more):
    return {"id": 50, "name": "ci", "run_attempt": attempt, "conclusion": conclusion, "head_branch": "fix/a b", "head_sha": "c" * 40, "event": "pull_request", "workflow_id": 9, "html_url": URL, **more}


class Hub:
    # A recorded GitHub: the jobs that failed in the first attempt of run 50 and the newest run of its branch; it records every call.

    def __init__(self, failed=TESTS_FAILED, latest=50):
        self.failed = failed
        self.latest = latest
        self.calls = []

    def gh(self, *args):
        self.calls.append(args)
        if args[0] == "run":
            return ""
        if "/attempts/" in args[-1]:
            jobs = [{"name": name, "conclusion": "failure", "steps": [{"name": step, "conclusion": "failure"} for step in steps] + [{"name": "Set up job", "conclusion": "success"}]} for name, steps in self.failed.items()]
            return json.dumps([{"jobs": jobs + [{"name": "changes", "conclusion": "success", "steps": []}]}])
        return json.dumps({"workflow_runs": [{"id": self.latest}] if self.latest else []})

    def reruns(self):
        return [call for call in self.calls if call[0] == "run"]


class Rerun(unittest.TestCase):
    def test_a_first_attempt_that_failed_in_the_job_test_is_started_again_once(self):
        hub = Hub()
        line = rerun.act(REPO, completed("failure", 1), hub.gh)
        self.assertEqual(line, f"RERUN | run 50 of ci on fix/a b | job test, step Tests | {URL}")
        self.assertEqual(hub.reruns(), [("run", "rerun", "50", "--failed", "--repo", REPO)])
        self.assertEqual(hub.calls[0][-1], f"repos/{REPO}/actions/runs/50/attempts/1/jobs?per_page=100")
        self.assertEqual(hub.calls[1][-1], f"repos/{REPO}/actions/workflows/9/runs?branch=fix%2Fa+b&event=pull_request&per_page=1")

    def test_control_a_second_attempt_that_failed_is_not_started_a_third_time(self):
        hub = Hub()
        line = rerun.act(REPO, completed("failure", 2), hub.gh)
        self.assertEqual(line, "NONE | run 50 of ci on fix/a b ended failure on attempt 2")
        self.assertEqual(hub.calls, [])

    def test_control_a_run_that_failed_outside_the_job_test_is_not_started_again(self):
        hub = Hub(failed={"workflow-files": ["Workflow files"]})
        line = rerun.act(REPO, completed("failure", 1), hub.gh)
        self.assertEqual(line, "NONE | run 50 of ci on fix/a b failed outside the job test: job workflow-files, step Workflow files")
        self.assertEqual(hub.reruns(), [])

    def test_control_a_run_a_newer_run_replaced_is_not_started_again(self):
        # A rerun would join the newer run's concurrency group and cancel it.
        hub = Hub(latest=51)
        line = rerun.act(REPO, completed("failure", 1), hub.gh)
        self.assertEqual(line, "NONE | run 50 of ci on fix/a b is not the newest run of its branch and event (run 51 is)")
        self.assertEqual(hub.reruns(), [])

    def test_control_a_cancelled_run_and_a_first_attempt_that_passed_are_left_alone(self):
        for conclusion in ("cancelled", "success", "skipped", "action_required"):
            with self.subTest(conclusion=conclusion):
                hub = Hub()
                self.assertTrue(rerun.act(REPO, completed(conclusion, 1), hub.gh).startswith("NONE | "))
                self.assertEqual(hub.calls, [])

    def test_a_second_attempt_that_passed_names_the_flake(self):
        hub = Hub(failed={"test": ["Tests", "Structure"], "workflow-files": []})
        line = rerun.act(REPO, completed("success", 2), hub.gh)
        self.assertEqual(line, f"FLAKE | run 50 of ci on fix/a b failed on attempt 1 and passed on attempt 2 | job test, step Tests, Structure; job workflow-files | {URL}")
        self.assertEqual(hub.reruns(), [])

    def test_control_a_second_attempt_that_passed_after_no_failure_names_no_flake(self):
        line = rerun.act(REPO, completed("success", 2), Hub(failed={}).gh)
        self.assertEqual(line, "NONE | run 50 of ci on fix/a b passed on attempt 2 and no job failed on attempt 1")

    def test_a_run_with_no_branch_is_named_by_its_commit(self):
        line = rerun.act(REPO, completed("failure", 2, head_branch=None), Hub().gh)
        self.assertEqual(line, "NONE | run 50 of ci on cccccccccc ended failure on attempt 2")


class Program(unittest.TestCase):
    def run_main(self, run, hub):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        event, summary = os.path.join(holder.name, "event.json"), os.path.join(holder.name, "summary")
        with open(event, "w", encoding="utf-8") as handle:
            json.dump({"workflow_run": run}, handle)
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            code = rerun.main({"GITHUB_EVENT_PATH": event, "GITHUB_REPOSITORY": REPO, "GITHUB_STEP_SUMMARY": summary}, hub.gh)
        written = ""
        if os.path.exists(summary):
            with open(summary, encoding="utf-8") as handle:
                written = handle.read()
        return code, printed.getvalue().splitlines(), written

    def test_a_flake_is_logged_as_a_line_a_warning_and_a_summary(self):
        code, lines, summary = self.run_main(completed("success", 2), Hub())
        flake = f"FLAKE | run 50 of ci on fix/a b failed on attempt 1 and passed on attempt 2 | job test, step Tests | {URL}"
        self.assertEqual(code, 0)
        self.assertEqual(lines, [flake, f"::warning title=Flaky run of ci::{flake}"])
        self.assertEqual(summary, flake + "\n")

    def test_control_a_rerun_logs_no_flake(self):
        code, lines, summary = self.run_main(completed("failure", 1), Hub())
        self.assertEqual(code, 0)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("RERUN | "))
        self.assertEqual(summary, "")

    def test_control_a_call_github_refuses_fails_the_program(self):
        def refused(*args):
            raise RuntimeError("gh api failed: HTTP 502")
        with self.assertRaises(RuntimeError):
            self.run_main(completed("failure", 1), type("Refusing", (), {"gh": staticmethod(refused)}))

    def test_the_program_is_ascii_and_names_no_file_of_its_own(self):
        # The job gives the program to Python on standard input, where it has no path and the runner's code page reads it.
        with open(os.path.join(HERE, "rerun.py"), "rb") as handle:
            source = handle.read()
        self.assertEqual(source.decode("ascii").count("__file__"), 0)


if __name__ == "__main__":
    unittest.main()
