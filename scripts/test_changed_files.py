"""Proves changed_files.py skips the checks only for a change of records alone, and runs them for everything else and for whatever it cannot read; it calls nothing on GitHub.

Run from the repository root:
  python -I scripts/test_changed_files.py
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
import changed_files

REPO = "owner/name"
COMMIT = "c" * 40
RECORDS = ["*.md", "docs/**", "review/**", "approved/**"]
PULL = {"pull_request": {"number": 7}}


def entry(path, earlier=None):
    return {"filename": path, "status": "renamed" if earlier else "modified", **({"previous_filename": earlier} if earlier else {})}


class Hub:
    # A recorded GitHub: the files of pull request 7 and the settings file.

    def __init__(self, files, count=None, records=RECORDS, settings=None, refuse=False):
        self.files = [entry(*item) if isinstance(item, tuple) else entry(item) for item in files]
        self.count = len(self.files) if count is None else count
        self.settings = json.dumps({"records": records}) if settings is None else settings
        self.refuse = refuse
        self.asked = []

    def pages(self, path):
        self.asked.append(path)
        if self.refuse:
            raise RuntimeError("gh api failed: HTTP 502")
        # 2 pages, as GitHub answers a long list.
        return [self.files[:1], self.files[1:]]

    def one(self, path):
        self.asked.append(path)
        return {"changed_files": self.count}

    def raw(self, path):
        self.asked.append(path)
        return self.settings

    def decide(self, name="pull_request", event=PULL):
        return changed_files.decide(name, event, REPO, COMMIT, self.pages, self.one, self.raw)


class Decision(unittest.TestCase):
    def test_a_pull_request_of_records_alone_skips_the_checks(self):
        hub = Hub(["docs/DECISIONS.md", "approved/LEDGER.md", "review/sheets/a.png", "CHANGELOG.md"])
        run, lines = hub.decide()
        self.assertFalse(run, lines)
        self.assertEqual(lines[-1], "SKIP | 4 changed, 0 not a record")
        self.assertEqual(hub.asked, [f"repos/{REPO}/pulls/7", f"repos/{REPO}/pulls/7/files?per_page=100", f"repos/{REPO}/contents/scripts/changed_files.json?ref={COMMIT}"])

    def test_control_each_kind_of_file_that_is_not_a_record_runs_the_checks(self):
        for path in ("scripts/ship.py", "Source/Game/Beam.cpp", "Content/Maps/Sewer.umap", ".github/workflows/ci.yml", "ProjectBeam.uproject", "requirements.txt", "template.json", "backlog.json", "gate/standard.json", "Source/README.md"):
            with self.subTest(path=path):
                run, lines = Hub(["docs/DECISIONS.md", path]).decide()
                self.assertTrue(run, lines)
                self.assertIn(f"CHECKED {path}", lines)
                self.assertEqual(lines[-1], "RUN | 2 changed, 1 not a record")

    def test_control_a_file_renamed_out_of_code_into_the_records_runs_the_checks(self):
        run, lines = Hub([("docs/old_tool.md", "scripts/tool.py")]).decide()
        self.assertTrue(run, lines)
        self.assertEqual(lines[0], "CHECKED docs/old_tool.md (was scripts/tool.py)")

    def test_a_record_moved_between_the_record_folders_skips_the_checks(self):
        run, lines = Hub([("approved/sheet.png", "review/sheet.png")]).decide()
        self.assertFalse(run, lines)

    def test_control_a_workflow_and_the_files_that_decide_are_never_records(self):
        # Patterns that would take everything as a record.
        for path in (".github/workflows/ci.yml", ".github/notes.md", "scripts/changed_files.json", "scripts/changed_files.py"):
            with self.subTest(path=path):
                run, lines = Hub([path], records=["**"]).decide()
                self.assertTrue(run, lines)
        self.assertFalse(Hub(["scripts/ship.py"], records=["**"]).decide()[0])

    def test_a_pull_request_that_changes_no_file_skips_the_checks(self):
        run, lines = Hub([]).decide()
        self.assertFalse(run, lines)
        self.assertEqual(lines, ["SKIP | 0 changed, 0 not a record"])

    def test_control_a_list_shorter_than_the_pull_requests_count_runs_the_checks(self):
        run, lines = Hub(["docs/DECISIONS.md"], count=2).decide()
        self.assertTrue(run, lines)
        self.assertEqual(lines, ["RUN | GitHub listed 1 of the pull request's 2 changed files"])

    def test_control_a_pull_request_at_githubs_limit_runs_the_checks(self):
        run, lines = Hub(["docs/DECISIONS.md"], count=3000).decide()
        self.assertTrue(run, lines)
        self.assertIn("3000", lines[0])

    def test_control_every_other_event_runs_the_checks(self):
        # A push to working is always checked: scripts/ship.py releases the merge on its checks, where a skipped check would count as passed.
        for name in ("push", "workflow_dispatch", "schedule", "pull_request_target", "merge_group"):
            with self.subTest(name=name):
                hub = Hub(["docs/DECISIONS.md"])
                run, lines = hub.decide(name, {"before": "b" * 40, "after": "a" * 40})
                self.assertTrue(run, lines)
                self.assertEqual(lines, [f"RUN | the event {name} is no pull request"])
                self.assertEqual(hub.asked, [])

    def test_control_what_cannot_be_read_runs_the_checks(self):
        cases = {
            "GitHub refuses the list": Hub(["docs/DECISIONS.md"], refuse=True),
            "the settings do not parse": Hub(["docs/DECISIONS.md"], settings="{"),
            "the settings hold no records": Hub(["docs/DECISIONS.md"], settings="{}"),
            "records is not a list": Hub(["docs/DECISIONS.md"], settings='{"records": "docs/**"}'),
            "a pattern is empty": Hub(["docs/DECISIONS.md"], records=["docs/**", ""]),
        }
        for label, hub in cases.items():
            with self.subTest(label=label):
                run, lines = hub.decide()
                self.assertTrue(run, lines)
                self.assertTrue(lines[0].startswith("RUN | the changed files could not be read: "), lines)
        self.assertTrue(changed_files.decide("pull_request", {}, REPO, COMMIT, None, None, None)[0])

    def test_a_pattern_reads_as_a_workflow_paths_filter(self):
        matches = lambda glob, path: changed_files.pattern(glob).fullmatch(path) is not None
        self.assertTrue(matches("*.md", "README.md"))
        self.assertFalse(matches("*.md", "docs/README.md"))
        self.assertFalse(matches("*.md", "README.md.py"))
        self.assertTrue(matches("docs/**", "docs/a/b/c.md"))
        self.assertFalse(matches("docs/**", "docs"))
        self.assertFalse(matches("docs/**", "Source/docs/a.md"))
        self.assertTrue(matches("**/*.md", "a/b/c.md"))
        self.assertTrue(matches("review/?.png", "review/a.png"))
        self.assertFalse(matches("review/?.png", "review/ab.png"))
        self.assertFalse(matches("a.md", "aXmd"))


class Lines:
    # A recorded GitHub for the tree check: the tree of each commit, the newest commits of each branch, and the runs of build on each. A branch it does not hold is refused as GitHub refuses a deleted branch, and each branch asked for is kept.

    def __init__(self, trees, lines, builds, refuse=False):
        self.trees, self.lines, self.builds, self.refuse = trees, lines, builds, refuse
        self.asked = []
        self.files = Hub(["Source/Game/Beam.cpp"])

    def one(self, path):
        if self.refuse:
            raise RuntimeError("gh api failed: HTTP 502")
        if path.startswith(f"repos/{REPO}/git/commits/"):
            return {"tree": {"sha": self.trees[path.rsplit("/", 1)[1]]}}
        if path.startswith(f"repos/{REPO}/commits?sha="):
            branch = path.split("sha=", 1)[1].split("&", 1)[0]
            self.asked.append(branch)
            if branch not in self.lines:
                raise RuntimeError(f"gh api failed: No commit found for SHA: {branch} (HTTP 422)")
            return [{"sha": sha, "commit": {"tree": {"sha": self.trees[sha]}}} for sha in self.lines.get(branch, [])]
        if "/check-runs?check_name=build" in path:
            return {"check_runs": [{"name": "build", "conclusion": c} for c in self.builds.get(path.split("/commits/", 1)[1].split("/", 1)[0], [])]}
        return self.files.one(path)

    def decide(self, name="pull_request", event=PULL, commit=COMMIT):
        return changed_files.decide(name, event, REPO, commit, self.files.pages, self.one, self.files.raw, "build")


class Reuse(unittest.TestCase):
    # Issue 79: a commit whose tree already passed build on working is not built again. Issue 103: working is the only branch read.
    PASSED, MERGE = "p" * 40, "m" * 40

    def test_a_merge_commit_with_the_tree_of_a_passed_commit_skips_the_build(self):
        hub = Lines({self.MERGE: "t1", self.PASSED: "t1", "o" * 40: "t0"}, {"working": ["o" * 40, self.PASSED]}, {self.PASSED: ["success"]})
        for name in ("push", "workflow_dispatch", "pull_request"):
            with self.subTest(name=name):
                run, lines = hub.decide(name, commit=self.MERGE)
                self.assertFalse(run, lines)
                self.assertEqual(lines, [f"SKIP | the tree of {self.MERGE[:10]} already passed build on {self.PASSED[:10]}"])

    def test_known_bad_with_main_deleted_working_alone_is_read_and_no_refusal_is_reported(self):
        # Before issue 103 the check went on to read main, which GitHub refuses once it is deleted, and reported the earlier runs as unreadable.
        hub = Lines({self.MERGE: "t2", "o" * 40: "t0"}, {"working": ["o" * 40]}, {})
        run, lines = hub.decide("push", {}, self.MERGE)
        self.assertTrue(run, lines)
        self.assertEqual((lines[0], hub.asked), ("no commit on working with this tree passed build", ["working"]))

    def test_control_a_passed_tree_held_on_another_branch_alone_runs_the_build(self):
        hub = Lines({self.MERGE: "t1", self.PASSED: "t1", "o" * 40: "t0"}, {"working": ["o" * 40], "main": [self.PASSED]}, {self.PASSED: ["success"]})
        run, lines = hub.decide("push", {}, self.MERGE)
        self.assertTrue(run, lines)
        self.assertEqual((lines[0], hub.asked), ("no commit on working with this tree passed build", ["working"]))

    def test_control_one_byte_changed_runs_the_build(self):
        hub = Lines({self.MERGE: "t2", self.PASSED: "t1"}, {"working": [self.PASSED]}, {self.PASSED: ["success"]})
        run, lines = hub.decide(commit=self.MERGE)
        self.assertTrue(run, lines)
        self.assertEqual(lines[0], "no commit on working with this tree passed build")
        self.assertEqual(lines[-1], "RUN | 1 changed, 1 not a record")

    def test_control_a_tree_whose_build_was_skipped_or_failed_runs_the_build(self):
        for conclusions in (["skipped"], ["failure"], []):
            with self.subTest(conclusions=conclusions):
                hub = Lines({self.MERGE: "t1", self.PASSED: "t1"}, {"working": [self.PASSED]}, {self.PASSED: conclusions})
                self.assertTrue(hub.decide("push", {}, self.MERGE)[0])

    def test_control_earlier_runs_that_cannot_be_read_fall_through_to_the_changed_files(self):
        hub = Lines({}, {}, {}, refuse=True)
        run, lines = hub.decide("push", {})
        self.assertTrue(run, lines)
        self.assertTrue(lines[0].startswith("the earlier runs of build could not be read: "), lines)

    def test_control_with_no_check_named_no_tree_is_read(self):
        hub = Hub(["docs/DECISIONS.md"])
        run, lines = hub.decide("push", {})
        self.assertEqual((run, lines, hub.asked), (True, ["RUN | the event push is no pull request"], []))


class Program(unittest.TestCase):
    def run_main(self, event, name="pull_request"):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        event_path, output = os.path.join(holder.name, "event.json"), os.path.join(holder.name, "output")
        if event is not None:
            with open(event_path, "w", encoding="utf-8") as handle:
                json.dump(event, handle)
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            code = changed_files.main({"GITHUB_EVENT_PATH": event_path, "GITHUB_EVENT_NAME": name, "GITHUB_REPOSITORY": REPO, "GITHUB_SHA": COMMIT, "GITHUB_OUTPUT": output})
        with open(output, encoding="utf-8") as handle:
            return code, handle.read(), printed.getvalue()

    def test_the_answer_is_written_for_the_job(self):
        code, written, printed = self.run_main({}, "workflow_dispatch")
        self.assertEqual((code, written), (0, "run=true\n"))
        self.assertEqual(printed, "RUN | the event workflow_dispatch is no pull request\n")

    def test_a_skip_is_written_for_the_job(self):
        hub = Hub(["docs/DECISIONS.md"])
        decide = changed_files.decide
        self.addCleanup(setattr, changed_files, "decide", decide)
        changed_files.decide = lambda name, event, repo, commit, check="": decide(name, event, repo, commit, hub.pages, hub.one, hub.raw, check)
        code, written, printed = self.run_main(PULL)
        self.assertEqual((code, written), (0, "run=false\n"))
        self.assertEqual(printed, "record  docs/DECISIONS.md\nSKIP | 1 changed, 0 not a record\n")

    def test_control_an_event_that_cannot_be_read_runs_the_checks(self):
        code, written, printed = self.run_main(None)
        self.assertEqual((code, written), (0, "run=true\n"))
        self.assertTrue(printed.startswith("RUN | the event could not be read: "), printed)

    def test_the_program_is_ascii_and_names_no_file_of_its_own(self):
        # The job gives the program to Python on standard input, where it has no path and the runner's code page reads it.
        with open(os.path.join(HERE, "changed_files.py"), "rb") as handle:
            source = handle.read()
        self.assertEqual(source.decode("ascii").count("__file__"), 0)

    def test_the_settings_of_the_project_parse_and_keep_code_out_of_the_records(self):
        with open(os.path.join(HERE, "changed_files.json"), encoding="utf-8") as handle:
            records = json.load(handle)["records"]
        patterns = [changed_files.pattern(glob) for glob in records]
        for path in ("docs/DECISIONS.md", "approved/LEDGER.md", "CHANGELOG.md", "changelog.d/100.changed.md", "changelog.d/+adopt.added.md"):
            self.assertTrue(changed_files.is_record(path, patterns), path)
        for path in ("scripts/run_tests.py", ".github/workflows/ci.yml", "template.json", ".copier-answers.yml", "scripts/changed_files.json", "towncrier.toml"):
            self.assertFalse(changed_files.is_record(path, patterns), path)


if __name__ == "__main__":
    unittest.main()
