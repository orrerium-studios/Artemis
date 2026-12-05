import io
import json
import os
import sys
import unittest
from contextlib import redirect_stdout
from unittest import mock

# Usage: python -I scripts/test_release_issues.py
# Proves the release check: which issues a pull request's text closes, which open issues are left, the exit code and the lines printed, and the 2 calls it makes to the GitHub CLI; and the merged-back check: its 2 results and the comparison it asks GitHub for. It writes no file.

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import release_issues

ISSUES = [{"number": 12, "title": "A defect"}, {"number": 5, "title": "Apply the rulesets"}, {"number": 20, "title": "The pipeline"}]


class Closes(unittest.TestCase):
    def test_each_of_githubs_9_keywords_closes_its_issue(self):
        for number, word in enumerate(("close", "closes", "closed", "fix", "fixes", "fixed", "resolve", "resolves", "resolved"), 1):
            self.assertEqual(release_issues.closed_by(f"This will {word} #{number}."), {number}, word)

    def test_the_keyword_counts_in_any_letter_case_and_with_a_colon(self):
        self.assertEqual(release_issues.closed_by("CLOSES #7\nFixes: #8"), {7, 8})

    def test_control_an_issue_only_named_is_not_closed(self):
        self.assertEqual(release_issues.closed_by("See #7. Part of #8, discloses #9, and closes nothing."), set())

    def test_control_an_empty_text_closes_nothing(self):
        self.assertEqual(release_issues.closed_by(None), set())


class Blocking(unittest.TestCase):
    def test_an_open_issue_the_text_does_not_close_is_left(self):
        self.assertEqual([issue["number"] for issue in release_issues.blocking(ISSUES, "Closes #20")], [5, 12])

    def test_control_every_open_issue_closed_leaves_none(self):
        self.assertEqual(release_issues.blocking(ISSUES, "Closes #20\nCloses #12\nCloses #5"), [])

    def test_control_no_open_issue_leaves_none(self):
        self.assertEqual(release_issues.blocking([], ""), [])


class Command(unittest.TestCase):
    def run_check(self, body, issues):
        # Runs the command with a stand-in for the GitHub CLI and returns its exit code, its lines and the calls it made.
        calls = []

        def stand_in(args, **given):
            calls.append(args)
            said = json.dumps({"body": body}) if args[1:3] == ["pr", "view"] else json.dumps(issues)
            return mock.Mock(returncode=0, stdout=said, stderr="")

        printed = io.StringIO()
        with mock.patch.object(release_issues.subprocess, "run", stand_in), mock.patch.object(sys, "argv", ["release_issues.py", "--pull-request", "31"]), redirect_stdout(printed):
            code = release_issues.main()
        return code, printed.getvalue().splitlines(), calls

    def test_a_release_over_an_open_issue_exits_1_and_names_it(self):
        code, lines, _ = self.run_check("Release 3.0.0\n\nCloses #20", ISSUES)
        self.assertEqual(code, 1)
        self.assertEqual(lines, ["OPEN #5 Apply the rulesets", "OPEN #12 A defect", "RELEASE REFUSED | 3 open release blockers, 1 closed by pull request 31, 2 left"])

    def test_control_a_release_that_closes_every_open_issue_exits_0(self):
        code, lines, _ = self.run_check("Closes #20, closes #12 and closes #5", ISSUES)
        self.assertEqual((code, lines), (0, ["RELEASE ALLOWED | 3 open release blockers, 3 closed by pull request 31, 0 left"]))

    def test_control_a_repository_with_no_open_issue_exits_0(self):
        code, lines, _ = self.run_check("", [])
        self.assertEqual((code, lines), (0, ["RELEASE ALLOWED | 0 open release blockers, 0 closed by pull request 31, 0 left"]))

    def test_the_command_reads_the_pull_request_and_the_open_issues_through_the_github_cli(self):
        _, _, calls = self.run_check("", [])
        self.assertEqual(calls, [["gh", "pr", "view", "31", "--json", "body"], ["gh", "issue", "list", "--state", "open", "--label", "release-blocker", "--limit", "1000", "--json", "number,title"]])

    def test_a_failed_call_ends_the_check_with_the_clis_words(self):
        failed = mock.Mock(returncode=1, stdout="", stderr="HTTP 403: Resource not accessible by integration")
        with mock.patch.object(release_issues.subprocess, "run", return_value=failed), mock.patch.object(sys, "argv", ["release_issues.py", "--pull-request", "31"]):
            with self.assertRaises(SystemExit) as ended:
                release_issues.main()
        self.assertEqual(str(ended.exception), "FAILED: gh pr view: HTTP 403: Resource not accessible by integration")


class MergedBack(unittest.TestCase):
    def run_check(self, ahead, *more):
        # Runs the second form with a stand-in for the GitHub CLI and returns its exit code, its lines and the calls it made.
        calls = []

        def stand_in(args, **given):
            calls.append(args)
            return mock.Mock(returncode=0, stdout=json.dumps({"ahead_by": ahead, "behind_by": 9}), stderr="")

        printed = io.StringIO()
        with mock.patch.object(release_issues.subprocess, "run", stand_in), mock.patch.object(sys, "argv", ["release_issues.py", "--merged-back", "abc123", *more]), redirect_stdout(printed):
            code = release_issues.main()
        return code, printed.getvalue().splitlines(), calls

    def test_a_branch_that_lacks_a_commit_of_the_production_line_is_refused(self):
        code, lines, _ = self.run_check(1)
        self.assertEqual((code, lines), (1, ["MERGE BACK NEEDED | main holds 1 commits this branch lacks; a pull request that merges main into the development line comes first"]))

    def test_control_a_branch_that_holds_the_production_line_passes(self):
        code, lines, _ = self.run_check(0)
        self.assertEqual((code, lines), (0, ["MERGED BACK | this branch holds every commit of main"]))

    def test_the_check_asks_github_to_compare_the_commit_with_the_production_line(self):
        _, _, calls = self.run_check(0)
        self.assertEqual(calls, [["gh", "api", "repos/{owner}/{repo}/compare/abc123...main"]])
        _, _, calls = self.run_check(0, "--production", "release")
        self.assertEqual(calls, [["gh", "api", "repos/{owner}/{repo}/compare/abc123...release"]])

    def test_the_command_needs_exactly_1_of_its_2_forms(self):
        for given in ([], ["--pull-request", "31", "--merged-back", "abc123"]):
            with mock.patch.object(sys, "argv", ["release_issues.py", *given]), mock.patch.object(sys, "stderr", io.StringIO()):
                with self.assertRaises(SystemExit) as ended:
                    release_issues.main()
            self.assertEqual(ended.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
