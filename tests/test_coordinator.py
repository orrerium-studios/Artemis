import contextlib
import datetime
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

# Usage: py -3.13 tests/test_coordinator.py
# Artemis as coordinator (issue 109) and its check on recommendations (issue 110), in a data folder of their own, with stand-ins for GitHub, git and the terminal, so no test starts a session.
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
sys.path.insert(0, HERE)
from artemis import coordinator, producer, sessions, supervisor
from studio_jobs import jobs
from test_producer import Runner

# The real read of a repository's archived state, which every case replaces with a stand-in (issue 251).
ARCHIVED = coordinator.archived

GOOD = "I would fix it now under ITIL 4 Problem management, as StudioPolicy DECISIONS.md:180 sets."


class Case(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.patch(producer, "DATA", self.root)
        self.patch(producer, "POLL", os.path.join(self.root, "Artemis", "poll.json"))
        # No test reaches the service running on this PC, which would start a real session.
        self.patch(producer, "through_service", lambda path, fields, timeout=180: None)
        mark = os.environ.pop(producer.RUN_MARK, None)
        if mark:
            self.addCleanup(os.environ.__setitem__, producer.RUN_MARK, mark)
        # The session program's records of its live processes: a folder of the case's own, empty unless a case writes a record, and no sessions
        # of the service, so no session running on this PC refuses a start here (issue 212).
        os.makedirs(os.path.join(self.root, "records"))
        self.patch(sessions, "RECORDS", os.path.join(self.root, "records"))
        self.patch(sessions, "RUNNING", None)
        # No test asks GitHub whether a repository is archived: none is unless a case says so (issue 251).
        self.archived = set()
        self.patch(coordinator, "archived", lambda slug: slug.lower() in self.archived)

    def patch(self, owner, name, value):
        self.addCleanup(setattr, owner, name, getattr(owner, name))
        setattr(owner, name, value)


class RecommendationCase(Case):
    def test_a_recommendation_naming_neither_is_refused(self):
        self.assertEqual(coordinator.refused("What I would do: log it as a defect today (C104)."), ["What I would do: log it as a defect today (C104)."])

    def test_a_recommendation_naming_only_one_is_refused(self):
        self.assertEqual(len(coordinator.refused("I would fix it under ITIL 4 Problem management.")), 1)
        self.assertEqual(len(coordinator.refused("I would fix it, as DECISIONS.md:180 sets.")), 1)

    def test_a_recommendation_naming_both_in_the_same_sentence_passes(self):
        self.assertEqual(coordinator.refused(GOOD), [])
        self.assertEqual(coordinator.refused("I recommend the pull system (Anderson, Kanban, 2010) that row 177 rules."), [])

    def test_the_standard_in_another_sentence_does_not_count(self):
        self.assertEqual(len(coordinator.refused("Row 180 makes this a fix-now item under ITIL 4 Problem management. I would have it fixed that way.")), 1)

    def test_a_statement_and_a_quote_of_jp_are_not_recommendations(self):
        self.assertEqual(coordinator.refused('Version 1.24.1 is the last release. JP ruled "Artemis starts them (Recommended)".'), [])

    def test_a_refused_sentence_is_taken_out_and_an_emptied_item_goes(self):
        kept, gone = coordinator.strip_refused(f"## Drift\n- The runner is busy.\n  - What I would do: hold it.\n- {GOOD}\n")
        self.assertEqual(gone, ["What I would do: hold it."])
        self.assertNotIn("hold it", kept)
        self.assertIn("The runner is busy.", kept)
        self.assertIn(GOOD, kept)
        self.assertNotRegex(kept, r"\n\s*-\s*\n")

    def test_the_chat_keeps_no_refused_recommendation_and_journals_it(self):
        said = producer.chat("What next?", Runner("## Drift from the plan\n- What I would do: log it today.\n"))
        self.assertNotIn("log it today", said)
        self.assertIn("1 recommendation refused", said)
        refused = [entry for entry in producer.journal_tail(20) if entry.get("kind") == "refused"]
        self.assertEqual(refused[0]["sentences"], ["What I would do: log it today."])

    def test_an_answer_to_jp_is_held_to_the_same_check(self):
        text = producer.ask("What next?", Runner(f"I would wait.\n{GOOD}"))
        self.assertNotIn("I would wait.", text)
        self.assertIn(GOOD, text)

    def test_every_run_of_the_agent_is_told_the_rule(self):
        self.patch(producer, "role", lambda: "role")
        self.patch(producer, "assistant", lambda: "tool")
        self.assertIn(producer.RECOMMEND, producer.agent_options()["system_prompt"]["append"])


class PollCase(Case):
    # The service runs the supervisor once per interval and records each pass that did not fail (issues 31 and 88).
    def setUp(self):
        super().setUp()
        self.merged, self.opened, self.made = [], [], []
        self.steps = {"progress": [], "next": ["next: #121, #122 (defects)", "  #121 First defect", "  #122 Second defect"], "error": ""}
        self.patch(jobs, "github_slug", lambda repo: "orrerium-studios/" + os.path.basename(repo))
        self.patch(coordinator, "shared_milestone", lambda slug, issues: None)
        self.patch(coordinator, "project_name", lambda slug: "StudioOperations")
        self.patch(coordinator, "worktree", lambda repo, branch: self.made.append(branch) or f"{repo}-{branch}")

    def test_the_service_looks_once_per_interval(self):
        looks = []
        self.patch(supervisor, "supervise", lambda: looks.append(1))
        start = datetime.datetime(2026, 12, 4, 10).astimezone()
        last = producer.look_over(None, start)
        self.assertEqual(producer.look_over(last, start + datetime.timedelta(minutes=1)), last)
        producer.look_over(last, start + datetime.timedelta(minutes=coordinator.SPEC["poll_minutes"]))
        self.assertEqual(len(looks), 2)

    def test_a_poll_that_changed_nothing_rewrites_the_poll_record(self):
        # Issue 31: StudioPolicy's guard reads the record's time of change as the time of Artemis's last poll (StudioPolicy docs/DECISIONS.md:210).
        self.patch(supervisor, "supervise", lambda: [])
        start = datetime.datetime(2026, 12, 9, 2, 30).astimezone()
        producer.look_over(None, start)
        with open(producer.POLL, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["polled"], producer.stamp(start))
        os.utime(producer.POLL, (0, 0))
        later = start + datetime.timedelta(minutes=coordinator.SPEC["poll_minutes"])
        producer.look_over(start, later)
        self.assertGreater(os.path.getmtime(producer.POLL), 0)
        with open(producer.POLL, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["polled"], producer.stamp(later))

    def test_each_write_of_the_poll_record_is_journaled(self):
        # Issue 29: the poll record changes what StudioPolicy's guard decides, so each write is journaled.
        self.patch(supervisor, "supervise", lambda: [])
        start = datetime.datetime(2026, 12, 9, 2, 30).astimezone()
        producer.look_over(None, start)
        self.assertEqual([(one["kind"], one["polled"]) for one in producer.journal_tail(5)], [("poll", producer.stamp(start))])

    def test_a_failed_poll_does_not_rewrite_the_poll_record(self):
        def fail():
            raise RuntimeError("GitHub gave no answer")
        self.patch(supervisor, "supervise", fail)
        start = datetime.datetime(2026, 12, 9, 2, 30).astimezone()
        producer.look_over(None, start)
        self.assertFalse(os.path.exists(producer.POLL))
        os.makedirs(os.path.dirname(producer.POLL), exist_ok=True)
        with open(producer.POLL, "w", encoding="utf-8") as f:
            f.write('{"polled": "before"}\n')
        os.utime(producer.POLL, (0, 0))
        producer.look_over(None, start)
        self.assertEqual(os.path.getmtime(producer.POLL), 0)
        self.assertEqual([one["kind"] for one in producer.journal_tail(5)], ["coordinate_failed", "coordinate_failed"])

    def test_a_poll_record_that_cannot_be_written_does_not_stop_the_service(self):
        self.patch(supervisor, "supervise", lambda: [])
        os.makedirs(producer.POLL)  # A folder in the record's place makes the write fail.
        start = datetime.datetime(2026, 12, 9, 2, 30).astimezone()
        self.assertEqual(producer.look_over(None, start), start)
        self.assertEqual([one["kind"] for one in producer.journal_tail(5)], ["poll_record_failed"])

    def test_no_poll_record_is_written_before_the_old_data_folder_is_moved(self):
        # Writing the record would make the new data folder, and the service's start then would never move the old one there.
        self.patch(supervisor, "supervise", lambda: [])
        self.patch(producer, "OLD_DATA", self.root)
        producer.look_over(None, datetime.datetime(2026, 12, 9, 2, 30).astimezone())
        self.assertFalse(os.path.exists(producer.POLL))


class StartCase(Case):
    # The start on JP's word in the chat (issue 113), with stand-ins for GitHub, git, the claim and the terminal.
    def setUp(self):
        super().setUp()
        self.calls, self.opened, self.made, self.claim_reply = [], [], [], (0, "Claimed: #140 of orrerium-studios/StudioOperations is in progress.")
        self.steps = {"progress": [], "next": [], "error": ""}
        self.patch(jobs, "routine_repositories", lambda repos=None: ["C:/code/StudioOperations"])
        self.patch(jobs, "github_slug", lambda repo: ("orrerium-studios/" + os.path.basename(repo)).lower())
        self.patch(coordinator, "project_name", lambda slug: "StudioOperations")
        self.patch(coordinator, "worktree", lambda repo, branch: self.made.append(branch) or f"{repo}-{branch}")
        self.patch(producer, "assistant", lambda: "tool")
        self.patch(coordinator, "run_text", self.run_text)

    def run_text(self, args, cwd=None, data=None):
        self.calls.append((args, cwd, data))
        if args[:3] == ["gh", "issue", "create"]:
            return 0, "https://github.com/orrerium-studios/StudioOperations/issues/140"
        if "claim" in args:
            return self.claim_reply
        return 0, ""

    def start(self, title="Build the thing", body="What it is."):
        return coordinator.open_and_start("orrerium-studios/StudioOperations", title, body, lambda *args: self.opened.append(args), lambda slug: self.steps)

    def test_jps_word_opens_the_issue_claims_it_from_its_worktree_and_opens_the_session(self):
        entry = self.start()
        self.assertEqual((entry["issues"], entry["title"], entry["branch"]), ([140], "StudioOperations: #140 Build the thing", "group-140"))
        created, claimed = self.calls
        self.assertEqual(created[0][-4:], ["--title", "Build the thing", "--body-file", "-"])
        self.assertEqual(created[2], "What it is.")
        self.assertEqual(claimed[0][-5:], ["claim", "--repo", "orrerium-studios/StudioOperations", "--issue", "140"])
        self.assertEqual(claimed[1], "C:/code/StudioOperations-group-140")
        folder, name, session_id, prompt = self.opened[0]
        self.assertEqual((folder, name, session_id), (claimed[1], entry["title"], entry["session_id"]))
        self.assertIn("claimed it from this worktree", prompt)
        self.assertEqual(coordinator.read_ledger()["started"], [entry])

    def test_an_issue_whose_claim_fails_is_closed_and_no_session_opens(self):
        self.claim_reply = (1, "Not claimed: #139 in progress.")
        with self.assertRaises(RuntimeError):
            self.start()
        self.assertEqual(self.calls[-1][0][:4], ["gh", "issue", "close", "140"])
        self.assertEqual((self.opened, coordinator.read_ledger()["started"]), ([], []))

    def test_each_step_of_a_start_on_jps_word_is_journaled_in_order(self):
        # Known bad (issue 29): an issue opened and closed again when its claim failed left no entry, since only the finished start was journaled.
        self.steps = {"progress": [], "next": ["cleanup: deleted the branch group-139", "next: none (no issue is waiting)"], "error": ""}
        entry = self.start()
        self.assertEqual([one["kind"] for one in producer.journal_tail(10)], ["cleanup", "issue opened", "claim", "start"])
        self.assertEqual(producer.journal_tail(1)[0]["session_id"], entry["session_id"])
        self.claim_reply = (1, "Not claimed: #139 in progress.")
        self.steps = {"progress": [], "next": [], "error": ""}
        with self.assertRaises(RuntimeError):
            self.start()
        self.assertEqual([one["kind"] for one in producer.journal_tail(3)], ["issue opened", "claim_failed", "issue closed"])

    def test_nothing_reaches_github_while_a_group_is_in_progress_or_when_it_names_the_assistant(self):
        self.steps = {"progress": ["#139 Work"], "next": [], "error": ""}
        with self.assertRaises(RuntimeError):
            self.start()
        self.steps = {"progress": [], "next": [], "error": ""}
        with self.assertRaises(ValueError):
            self.start(body="Ask the Tool to build it.")
        with self.assertRaises(RuntimeError):
            coordinator.open_and_start("orrerium-studios/elsewhere", "A", "B", lambda *args: None, lambda slug: self.steps)
        self.assertEqual((self.calls, self.opened), ([], []))

    def test_the_command_line_starts_it_and_says_where(self):
        self.patch(coordinator, "open_and_start", lambda slug, title, body: {"title": f"StudioOperations: #140 {title}", "session_id": "id-1", "folder": "C:/w", "branch": "group-140", "body": body})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            producer.main(["start", "orrerium-studios/StudioOperations", "Build it", "What", "it is."])
        self.assertEqual(out.getvalue().strip(), "Started: StudioOperations: #140 Build it, session id-1, in C:/w on group-140.")


class StartExistingCase(StartCase):
    # The start of issues that already exist and that JP decided "do" (JP, 2026-12-05: his start through Artemis for StudioPolicy #181).
    def setUp(self):
        super().setUp()
        self.patch(coordinator, "shared_milestone", self.shared_milestone)
        self.patch(coordinator, "group_pattern", lambda: coordinator.re.compile(r"Group #\d+"))
        self.issues = {181: {"state": "OPEN", "title": "Point the checks at Artemis", "labels": [{"name": "do"}]}}

    def shared_milestone(self, slug, issues):
        seen = {(one["number"], one["title"]) if one else None for one in (self.issues[number].get("milestone") for number, _ in issues)}
        return seen.pop() if len(seen) == 1 else None

    def lister(self, slug, name):
        return [{"number": number, **held} for number, held in sorted(self.issues.items()) if (held.get("milestone") or {}).get("title") == name and held["state"] == "OPEN"]

    def begin(self, *numbers):
        return coordinator.start_existing("orrerium-studios/StudioOperations", list(numbers), lambda *args: self.opened.append(args), lambda slug: self.steps, lambda number: self.issues.get(number, {}), self.lister)

    def group(self, labels, *numbers):
        # Issues under 1 group milestone, as open_steps.py claim marks a group of more than 1 issue (C28).
        for number in numbers:
            self.issues[number] = {"state": "OPEN", "title": f"Issue {number}", "labels": [{"name": name} for name in labels], "milestone": {"number": 3, "title": f"Group #{numbers[0]}"}}

    def test_an_issue_already_in_progress_starts_no_session_and_its_group_is_named(self):
        # Known bad (issue 146): Artemis started sessions for #74, #76 and #77 while they were in progress under Group #3, and each claim was refused.
        self.steps = {"progress": ["#74 Issue 74"], "next": [], "error": ""}
        self.group(["do", "found", "in progress"], 74, 76, 77, 92, 93)
        for number in (74, 76, 77):
            with self.assertRaisesRegex(RuntimeError, r"#74 of orrerium-studios/StudioOperations is already in progress in the group under milestone 3 Group #74 \(#74, #76, #77, #92, #93\)"):
                self.begin(number)
        self.issues[150] = {"state": "OPEN", "title": "Alone", "labels": [{"name": "do"}, {"name": "found"}, {"name": "in progress"}]}
        with self.assertRaisesRegex(RuntimeError, r"#150 .* already in progress in the group #150"):
            self.begin(150)
        self.assertEqual((self.made, self.opened, coordinator.read_ledger()["started"]), ([], [], []))

    def test_1_issue_of_a_group_milestone_starts_1_session_for_the_whole_group(self):
        self.group(["do"], 74, 76, 77)
        entry = self.begin(76)
        self.assertEqual((entry["issues"], entry["title"], entry["branch"]), ([74, 76, 77], "StudioOperations: Milestone 3 Group #74", "group-74"))
        self.assertIn("claim --repo orrerium-studios/StudioOperations --issue 74 76 77", self.opened[0][3])

    def test_the_issues_of_1_group_milestone_are_never_split_into_separate_sessions(self):
        self.group(["do", "found"], 74, 76, 77)
        self.begin(74)
        for number in (76, 77):
            with self.assertRaisesRegex(RuntimeError, r"held by the session StudioOperations: Milestone 3 Group #74"):
                self.begin(number)
        self.assertEqual((len(self.made), len(self.opened), len(coordinator.read_ledger()["started"])), (1, 1, 1))

    def test_known_bad_an_issue_a_session_holds_under_its_repository_in_another_case_starts_no_second_session(self):
        # Known bad (issue 212): #116 of orrerium-studios/Artemis started again while the ledger held its session under orrerium-studios/artemis.
        coordinator.write_ledger({"started": [{"session_id": "ef", "repo": "orrerium-studios/studiooperations", "issues": [181], "title": "StudioOperations: #181 Point the checks at Artemis", "sdk": True, "state": "running"}]})
        with self.assertRaisesRegex(RuntimeError, "held by the session StudioOperations: #181 Point the checks at Artemis"):
            self.begin(181)
        self.assertEqual((self.made, self.opened), ([], []))

    def test_issues_under_2_group_milestones_start_nothing(self):
        self.group(["do"], 74, 76)
        self.issues[80] = {"state": "OPEN", "title": "Other", "labels": [{"name": "do"}], "milestone": {"number": 4, "title": "Group #80"}}
        with self.assertRaisesRegex(RuntimeError, "2 group milestones"):
            self.begin(74, 80)
        self.assertEqual((self.made, self.opened), ([], []))

    def test_an_issue_that_exists_starts_its_session_which_claims_it_and_no_issue_is_opened(self):
        entry = self.begin(181)
        self.assertEqual((entry["issues"], entry["title"], entry["branch"]), ([181], "StudioOperations: #181 Point the checks at Artemis", "group-181"))
        self.assertEqual([call for call in self.calls if call[0][:3] == ["gh", "issue", "create"]], [])
        folder, name, session_id, prompt = self.opened[0]
        self.assertIn("claim --repo orrerium-studios/StudioOperations --issue 181", prompt)
        self.assertEqual(coordinator.read_ledger()["started"], [entry])

    def test_a_start_of_existing_issues_and_its_cleanup_are_journaled(self):
        self.steps = {"progress": [], "next": ["cleanup: removed the worktree C:/w/StudioOperationsGroup180 of group-180", "next: #181 (new work)"], "error": ""}
        entry = self.begin(181)
        self.assertEqual([one["kind"] for one in producer.journal_tail(10)], ["cleanup", "start"])
        self.assertEqual(producer.journal_tail(1)[0]["session_id"], entry["session_id"])

    def test_known_bad_a_start_for_an_archived_repository_is_refused_before_anything_is_made(self):
        # Known bad: Artemis started a session for FrappeStack, which GitHub had archived and refuses every write to (issue 251).
        self.archived = {"orrerium-studios/studiooperations"}
        with self.assertRaisesRegex(RuntimeError, "is archived on GitHub"):
            self.begin(181)
        with self.assertRaisesRegex(RuntimeError, "is archived on GitHub"):
            coordinator.start("C:/code/StudioOperations", "orrerium-studios/StudioOperations", [(181, "Work")])
        with self.assertRaisesRegex(RuntimeError, "is archived on GitHub"):
            coordinator.start_claimed("C:/code/StudioOperations", "orrerium-studios/StudioOperations", [(181, "Work")])
        with self.assertRaisesRegex(RuntimeError, "is archived on GitHub"):
            coordinator.new_issue_allowed("orrerium-studios/studiooperations", "New work", "Its body")
        self.assertEqual((self.made, self.opened, coordinator.read_ledger()["started"]), ([], [], []))
        self.assertEqual({one["kind"] for one in producer.journal_tail(10)}, {"start refused"})

    def test_the_archived_state_is_read_from_github_and_an_unread_one_decides_nothing(self):
        answers = iter([{"isArchived": True}, {"isArchived": False}, []])
        self.patch(coordinator, "archived", ARCHIVED)
        self.patch(producer, "gh_json", lambda *words: next(answers))
        self.assertEqual([coordinator.archived("orrerium-studios/FrappeStack") for _ in range(3)], [True, False, None])

    def test_an_issue_not_decided_do_closed_or_missing_starts_nothing(self):
        self.issues[182] = {"state": "OPEN", "title": "Undecided", "labels": []}
        self.issues[183] = {"state": "CLOSED", "title": "Done", "labels": [{"name": "do"}]}
        for number, word in ((182, "decided"), (183, "open"), (184, "open")):
            with self.assertRaisesRegex(RuntimeError, word):
                self.begin(number)
        self.steps = {"progress": ["#139 Work"], "next": [], "error": ""}
        with self.assertRaisesRegex(RuntimeError, "in progress"):
            self.begin(181)
        self.assertEqual((self.opened, coordinator.read_ledger()["started"]), ([], []))

    def test_found_issues_start_while_another_group_is_in_progress_and_others_do_not(self):
        # Issue 82: C28 lets a claim of issues that all carry found go ahead while another group is in progress, so their session starts too.
        self.steps = {"progress": ["#5 Group five"], "next": [], "error": ""}
        self.issues[190] = {"state": "OPEN", "title": "Handed off", "labels": [{"name": "do"}, {"name": "found"}, {"name": "handoff"}]}
        self.issues[191] = {"state": "OPEN", "title": "Also handed off", "labels": [{"name": "do"}, {"name": "found"}]}
        entry = self.begin(190, 191)
        self.assertEqual(entry["issues"], [190, 191])
        self.issues[192] = {"state": "OPEN", "title": "Found too", "labels": [{"name": "do"}, {"name": "found"}]}
        with self.assertRaisesRegex(RuntimeError, "in progress"):
            self.begin(192, 181)
        self.assertEqual(len(self.opened), 1)

    def test_the_command_line_takes_issue_numbers(self):
        seen = []
        self.patch(coordinator, "start_existing", lambda slug, numbers: seen.append((slug, numbers)) or {"title": "StudioPolicy: #181 A", "session_id": "id-2", "folder": "C:/w", "branch": "group-181"})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            producer.main(["start", "orrerium-studios/StudioPolicy", "#181", "#182"])
        self.assertEqual(seen, [("orrerium-studios/StudioPolicy", [181, 182])])
        self.assertEqual(out.getvalue().strip(), "Started: StudioPolicy: #181 A, session id-2, in C:/w on group-181.")


    def test_the_command_line_has_the_running_service_start_it_so_it_runs_in_the_window(self):
        # Issue 69: while the service answers, `start` hands the session to it, and no tab opens from the command line.
        sent = []
        self.patch(producer, "through_service", lambda path, fields, timeout=180: sent.append((path, fields)) or (200, json.dumps({"title": "StudioPolicy: #181 A", "session_id": "id-3", "folder": "C:/w", "branch": "group-181"})))
        self.patch(coordinator, "start_existing", lambda slug, numbers: self.fail("the command line started the session itself"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            producer.main(["start", "orrerium-studios/StudioPolicy", "#181", "#182"])
        self.assertEqual(sent, [("/sessions/start", {"slug": "orrerium-studios/StudioPolicy", "issues": "#181 #182"})])
        self.assertEqual(out.getvalue().strip(), "Started: StudioPolicy: #181 A, session id-3, in C:/w on group-181.")
        self.patch(producer, "through_service", lambda path, fields, timeout=180: (409, "Not started: a group of x is in progress."))
        with self.assertRaises(SystemExit) as refused:
            producer.main(["start", "orrerium-studios/StudioPolicy", "#181"])
        self.assertEqual(str(refused.exception), "Not started: a group of x is in progress.")
        # Issue 217: a start the service queues behind the pace prints the service's answer and ends well; the service starts it on a later pass.
        queued = "Queued: the PC's processors are 97% in use, at or over 85%, so it starts on a later pass."
        self.patch(producer, "through_service", lambda path, fields, timeout=180: (202, queued))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            producer.main(["start", "orrerium-studios/StudioPolicy", "#181"])
        self.assertEqual(out.getvalue().strip(), queued)


class ClaimedCase(Case):
    # Issue 163: a group already in progress that no session holds gets a session that keeps its claim and carries on its earlier work.
    def test_the_session_of_a_group_in_progress_claims_nothing_and_is_titled_with_its_milestone(self):
        self.patch(coordinator, "project_name", lambda slug: "StudioOperations")
        self.patch(coordinator, "worktree", lambda repo, branch: f"{repo}-{branch}")
        self.patch(coordinator, "work_left", lambda slug, numbers: ["group-76 (pull request #165)"])
        opened = []
        entry = coordinator.start_claimed("C:/s/Artemis", "orrerium-studios/Artemis", [(74, "Register"), (76, "Evaluation"), (92, "Marketing")], (9, "Group #3"), opener=lambda folder, name, session_id, prompt: opened.append((name, prompt)))
        self.assertEqual((entry["title"], entry["branch"], entry["adopted"]), ("StudioOperations: Milestone 9 Group #3", "group-74", True))
        name, prompt = opened[0]
        self.assertIn("do not run `open_steps.py claim`", prompt)
        self.assertNotIn("open_steps.py\" claim", prompt)
        self.assertIn("group-76 (pull request #165)", prompt)
        self.assertEqual([one["session_id"] for one in coordinator.read_ledger()["started"]], [entry["session_id"]])


class JournalCase(Case):
    # Issue 29 (JP's ruling of 2026-12-05, docs/DECISIONS.md:14): each action of the coordinator writes its journal
    # entry before it reports done, and a failed one writes its `_failed` entry before it raises, with stand-ins for git, GitHub and the terminal.
    def setUp(self):
        super().setUp()
        self.replies, self.calls = [], []
        self.patch(coordinator, "run_text", lambda args, cwd=None, data=None: self.calls.append((args, cwd)) or self.replies.pop(0))

    def last(self):
        return producer.journal_tail(1)[0]

    def test_a_worktree_made_and_one_that_fails_are_journaled(self):
        made = []
        self.patch(jobs, "git_ok", lambda repo, *args: made.append(args) or "")
        self.patch(jobs, "git", lambda repo, *args, **kwargs: (1, ""))
        folder = coordinator.worktree("C:/code/Beam", "group-7")
        self.assertEqual([args[:2] for args in made], [("fetch", "--quiet"), ("worktree", "prune"), ("worktree", "list"), ("worktree", "add")])
        self.assertEqual((self.last()["kind"], self.last()["branch"], self.last()["folder"]), ("worktree added", "group-7", folder))

        def refuse(repo, *args):
            raise RuntimeError("git worktree exited 128: already exists")
        self.patch(jobs, "git_ok", refuse)
        with self.assertRaises(RuntimeError):
            coordinator.worktree("C:/code/Beam", "group-7")
        self.assertEqual((self.last()["kind"], self.last()["error"]), ("worktree_add_failed", "RuntimeError: git worktree exited 128: already exists"))

    def test_a_terminal_tab_launched_and_one_that_fails_are_journaled(self):
        self.patch(jobs, "LOCAL", {"terminal": "wt.exe", "assistant": "tool.exe"})
        self.patch(subprocess, "Popen", lambda args, **kwargs: None)
        coordinator.launch("C:/w", "Beam: #7 Fix", "id-7", "Claim it.")
        self.assertEqual((self.last()["kind"], self.last()["session"]), ("launched", "id-7"))

        def missing(args, **kwargs):
            raise FileNotFoundError("wt.exe")
        self.patch(subprocess, "Popen", missing)
        with self.assertRaises(OSError):
            coordinator.launch("C:/w", "Beam: #7 Fix", "id-7", "Claim it.")
        self.assertEqual(self.last()["kind"], "launch_failed")

    def test_each_start_is_journaled_once_its_session_opens_and_a_failed_one_too(self):
        # Known bad: a start of the supervisor's pass was journaled only in the pass's entry, written after every repository.
        entry = coordinator.record_and_launch("orrerium-studios/Beam", [(7, "Fix")], "Beam: #7 Fix", "C:/w", "group-7", "Go.", lambda *args: None)
        self.assertEqual((self.last()["kind"], self.last()["session_id"]), ("start", entry["session_id"]))

        def broken(*args):
            raise RuntimeError("the SDK did not start")
        with self.assertRaises(RuntimeError):
            coordinator.record_and_launch("orrerium-studios/Beam", [(8, "Next")], "Beam: #8 Next", "C:/w", "group-8", "Go.", broken)
        self.assertEqual((self.last()["kind"], self.last()["issues"]), ("start_failed", [8]))

    def record(self, session_id, name=None):
        # Writes the session program's record of 1 live process, this test's own, as it writes 1 per process it runs.
        with open(os.path.join(sessions.RECORDS, f"{session_id}.json"), "w", encoding="utf-8") as f:
            json.dump({"pid": os.getpid(), "sessionId": session_id, **({"name": name} if name else {})}, f)

    def launch(self, slug="orrerium-studios/Artemis"):
        opened = []
        coordinator.record_and_launch(slug, [(116, "Stamp")], "Artemis: #116 Stamp", "C:/w", "group-116", "Go.", lambda *args: opened.append(args))
        return opened

    def test_known_bad_a_start_with_the_title_of_a_running_session_is_refused(self):
        # Known bad (issue 212): a second session titled `Artemis: #116 ...` started beside the one that ran, in the same worktree.
        self.patch(coordinator, "project_name", lambda slug: "Artemis")
        self.record("other", "Artemis: #116 Stamp")
        with self.assertRaisesRegex(RuntimeError, r"Not started: #116 of orrerium-studios/Artemis is held by the session Artemis: #116 Stamp, which runs"):
            self.launch()
        self.assertEqual((coordinator.read_ledger()["started"], self.last()["kind"]), ([], "start refused"))

    def test_a_start_whose_issue_a_running_session_of_the_ledger_holds_in_any_case_of_its_repository_is_refused(self):
        self.patch(coordinator, "project_name", lambda slug: "Artemis")
        coordinator.write_ledger({"started": [{"session_id": "ef", "repo": "orrerium-studios/artemis", "issues": [116], "title": "Artemis: #116 Old", "sdk": True, "state": "running"}]})
        self.record("ef")
        with self.assertRaisesRegex(RuntimeError, "held by the session Artemis: #116 Old"):
            self.launch()
        os.remove(os.path.join(sessions.RECORDS, "ef.json"))
        self.assertEqual(len(self.launch()), 1)

    def test_a_start_whose_issue_no_running_session_holds_goes_ahead(self):
        self.patch(coordinator, "project_name", lambda slug: "Artemis" if slug.endswith("/Artemis") else "Beam")
        self.record("a", "Artemis: #1160 Other")
        self.record("b", "Beam: #116 Other")
        self.assertEqual(len(self.launch()), 1)

    def test_the_supervisors_start_journals_its_worktree_and_its_start(self):
        self.patch(jobs, "git_ok", lambda repo, *args: "")
        self.patch(coordinator, "shared_milestone", lambda slug, issues: None)
        self.patch(coordinator, "project_name", lambda slug: "Beam")
        entry = coordinator.start("C:/code/Beam", "orrerium-studios/beam", [(7, "Fix")], lambda *args: None)
        self.assertEqual([one["kind"] for one in producer.journal_tail(5)], ["worktree added", "start"])
        self.assertEqual(self.last()["session_id"], entry["session_id"])

    def test_an_issue_opened_on_github_and_one_that_fails_are_journaled(self):
        self.replies = [(0, "https://github.com/orrerium-studios/Beam/issues/140"), (1, "HTTP 403")]
        self.assertEqual(coordinator.open_issue("orrerium-studios/Beam", "Build it", "What."), 140)
        self.assertEqual((self.last()["kind"], self.last()["issue"]), ("issue opened", 140))
        with self.assertRaises(RuntimeError):
            coordinator.open_issue("orrerium-studios/Beam", "Build it", "What.")
        self.assertEqual((self.last()["kind"], self.last()["title"]), ("issue_open_failed", "Build it"))

    def test_an_issue_closed_on_github_and_one_that_fails_are_journaled(self):
        # Known bad: the close of an issue whose session could not start left no entry.
        self.replies = [(0, ""), (1, "HTTP 404")]
        self.assertTrue(coordinator.close_issue("orrerium-studios/Beam", 140, "Closed: its session could not start."))
        self.assertEqual((self.last()["kind"], self.last()["issue"]), ("issue closed", 140))
        self.assertFalse(coordinator.close_issue("orrerium-studios/Beam", 140, "Closed: its session could not start."))
        self.assertEqual(self.last()["kind"], "issue_close_failed")
        self.assertIn("HTTP 404", self.last()["error"])

    def test_a_claim_and_one_that_fails_are_journaled(self):
        self.replies = [(0, "Claimed: #140 of orrerium-studios/Beam is in progress."), (1, "Not claimed: #139 in progress.")]
        coordinator.claim_issues("orrerium-studios/Beam", [140], "C:/w")
        self.assertEqual((self.last()["kind"], self.last()["issues"], self.calls[0][1]), ("claim", [140], "C:/w"))
        with self.assertRaisesRegex(RuntimeError, "the claim of #140 failed"):
            coordinator.claim_issues("orrerium-studios/Beam", [140], "C:/w")
        self.assertEqual(self.last()["kind"], "claim_failed")

    def test_the_cleanup_open_steps_next_names_is_journaled_and_no_cleanup_writes_nothing(self):
        self.assertEqual(coordinator.cleaned("orrerium-studios/Beam", ["cleanup: deleted the branch group-7", "next: none"]), ["cleanup: deleted the branch group-7"])
        self.assertEqual((self.last()["kind"], self.last()["notes"]), ("cleanup", ["cleanup: deleted the branch group-7"]))
        coordinator.cleaned("orrerium-studios/Beam", ["next: none"])
        self.assertEqual(len(producer.journal_tail(5)), 1)


class TitleCase(Case):
    def test_a_group_is_titled_by_its_first_issue_or_its_milestone(self):
        self.patch(coordinator, "project_name", lambda slug: "Beam")
        self.assertEqual(coordinator.title("o/projectbeam", [(7, "Fix it")]), "Beam: #7 Fix it")
        self.assertEqual(coordinator.title("o/projectbeam", [(7, "A"), (8, "B")], (3, "Group #7")), "Beam: Milestone 3 Group #7")

    def test_the_name_comes_from_the_session_titles_list(self):
        hooks = os.path.join(self.root, "policy", "git-hooks")
        os.makedirs(os.path.join(self.root, "policy", "hooks"))
        with open(os.path.join(self.root, "policy", "hooks", "session_titles.json"), "w", encoding="utf-8") as f:
            json.dump({"projects": {"Beam": ["Beam"], "ProtoZoa": ["ProtoZoa", "Glass Spear"]}}, f)
        self.patch(jobs, "HOOKS", hooks)
        self.assertEqual(coordinator.project_name("orrerium-studios/beam"), "Beam")
        with self.assertRaises(RuntimeError):
            coordinator.project_name("orrerium-studios/unlisted")

    def test_the_next_group_is_read_from_open_steps(self):
        self.assertEqual(coordinator.next_group(["next: #4 (new work)", "  #4 Build it", "passed over: #5 X, blocked by #4"]), [(4, "Build it")])
        self.assertEqual(coordinator.next_group(["next: none (no issue is waiting)"]), [])

    def test_the_session_opens_under_its_recorded_id_with_no_console_window(self):
        started = []
        self.patch(subprocess, "Popen", lambda args, **kwargs: started.append((args, kwargs)))
        self.patch(jobs, "LOCAL", {"terminal": "wt.exe", "assistant": "tool.exe"})
        args = coordinator.launch("C:/w", "StudioOperations: #1 A", "id-1", "Claim it.")
        self.assertEqual(args[args.index("--session-id") + 1], "id-1")
        self.assertEqual(args[args.index("--name") + 1], "StudioOperations: #1 A")
        self.assertEqual(started[0][1]["creationflags"], coordinator.NO_WINDOW)


class WorktreeCase(unittest.TestCase):
    # The worktree a start makes, on real git repositories in a folder of their own: an origin with the base branch and a checkout of it (issue 111).
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        # The journal entries the worktree writes (issue 29) go to a data folder of the test's own, never Artemis's real one.
        self.addCleanup(setattr, producer, "DATA", producer.DATA)
        producer.DATA = os.path.join(self.root, "data")
        os.makedirs(producer.DATA)
        self.base = coordinator.SPEC["base"]
        origin, seed = os.path.join(self.root, "origin.git"), os.path.join(self.root, "seed")
        self.repo = os.path.join(self.root, "Repo")
        self.git(self.root, "init", "--quiet", "--bare", f"--initial-branch={self.base}", origin)
        self.git(self.root, "clone", "--quiet", origin, seed)
        self.commit(seed, "first")
        self.git(seed, "push", "--quiet", "origin", f"HEAD:{self.base}")
        self.git(self.root, "clone", "--quiet", "--branch", self.base, origin, self.repo)
        self.seed = seed
        self.trees = os.path.join(self.root, "Worktrees")

    def git(self, folder, *args):
        done = subprocess.run(["git", "-C", folder, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def commit(self, folder, name):
        with open(os.path.join(folder, name + ".txt"), "w", encoding="utf-8") as handle:
            handle.write(name)
        self.git(folder, "add", name + ".txt")
        self.git(folder, "commit", "--quiet", "-m", name)
        return self.git(folder, "rev-parse", "HEAD")

    def advance_origin(self):
        # A merge into the base branch after the earlier start, so a branch with no commits of its own is behind it.
        tip = self.commit(self.seed, "later")
        self.git(self.seed, "push", "--quiet", "origin", f"HEAD:{self.base}")
        return tip

    def leftover(self, commit=None):
        # The worktree and branch an earlier start left, at another folder, as the old layout put it.
        folder = os.path.join(self.root, "old", "RepoGroup2")
        self.git(self.repo, "worktree", "add", "--quiet", "-b", "group-2", folder, f"origin/{self.base}")
        made = self.commit(folder, commit) if commit else None
        return folder, made

    def test_a_new_branch_is_cut_from_the_base(self):
        folder = coordinator.worktree(self.repo, "group-2", place=self.trees)
        self.assertEqual(folder, os.path.join(self.trees, "RepoGroup2"))
        self.assertEqual(self.git(folder, "rev-parse", "HEAD"), self.git(self.repo, "rev-parse", f"origin/{self.base}"))

    def test_known_bad_a_checkout_outside_the_roots_gets_its_worktree_under_its_repository_name(self):
        # Known bad (issue 169): the folder was named from the checkout's folder name, so UserFolder's checkout, whose folder starts with a
        # dot, got `Worktrees\.<folder name>Group2` in place of `Worktrees\UserFolderGroup2`.
        from studio_jobs import jobs
        self.addCleanup(setattr, jobs, "checkouts", jobs.checkouts)
        jobs.checkouts = lambda: {self.repo: "UserFolder"}
        folder = coordinator.worktree(self.repo, "group-2", place=self.trees)
        self.assertEqual(folder, os.path.join(self.trees, "UserFolderGroup2"))

    def test_a_branch_left_with_no_commits_of_its_own_is_cut_again_from_the_base(self):
        old, _ = self.leftover()
        tip = self.advance_origin()
        folder = coordinator.worktree(self.repo, "group-2", place=self.trees)
        self.assertFalse(os.path.exists(old))
        self.assertEqual(self.git(folder, "rev-parse", "--abbrev-ref", "HEAD"), "group-2")
        self.assertEqual(self.git(folder, "rev-parse", "HEAD"), tip)
        kinds = [entry["kind"] for entry in producer.journal_tail(2)]
        self.assertEqual(sorted(kinds), ["worktree added", "worktree removed"])

    def test_a_branch_left_with_a_commit_of_its_own_keeps_it(self):
        old, made = self.leftover("work")
        self.advance_origin()
        folder = coordinator.worktree(self.repo, "group-2", place=self.trees)
        self.assertFalse(os.path.exists(old))
        self.assertEqual(self.git(folder, "rev-parse", "HEAD"), made)

    def test_a_branch_already_at_the_folder_is_used_as_it_is(self):
        first = coordinator.worktree(self.repo, "group-2", place=self.trees)
        self.assertEqual(coordinator.worktree(self.repo, "group-2", place=self.trees), first)

    def test_known_bad_a_leftover_worktree_with_uncommitted_work_fails_the_start_and_stays(self):
        old, _ = self.leftover()
        with open(os.path.join(old, "unsaved.txt"), "w", encoding="utf-8") as handle:
            handle.write("not committed")
        with self.assertRaises(RuntimeError):
            coordinator.worktree(self.repo, "group-2", place=self.trees)
        self.assertTrue(os.path.isfile(os.path.join(old, "unsaved.txt")))
        self.assertEqual(producer.journal_tail(1)[0]["kind"], "worktree_add_failed")

    # Issue 156: a resume in a worktree that was removed failed with WinError 267; the worktree is made again from its branch on GitHub.
    def removed(self, branch):
        # A worktree a start made, its work pushed to GitHub, then its folder deleted, as a cleanup or JP's hand leaves it.
        folder = coordinator.worktree(self.repo, branch, place=self.trees)
        made = self.commit(folder, "work")
        self.git(folder, "push", "--quiet", "origin", f"HEAD:{branch}")
        shutil.rmtree(folder, onerror=lambda go, path, _: (os.chmod(path, stat.S_IWRITE), go(path)))
        self.addCleanup(setattr, coordinator, "repository_of", coordinator.repository_of)
        coordinator.repository_of = lambda slug: self.repo
        return folder, made

    def test_a_removed_worktree_is_made_again_at_its_branch_on_github(self):
        folder, _ = self.removed("group-3")
        self.git(self.seed, "fetch", "--quiet", "origin", "group-3")
        self.git(self.seed, "checkout", "--quiet", "-b", "group-3", "FETCH_HEAD")
        later = self.commit(self.seed, "pushed later")
        self.git(self.seed, "push", "--quiet", "origin", "HEAD:group-3")
        self.assertEqual(coordinator.rebuild("o/Repo", "group-3", folder, place=self.trees), (folder, None))
        self.assertEqual(self.git(folder, "rev-parse", "--abbrev-ref", "HEAD"), "group-3")
        self.assertEqual(self.git(folder, "rev-parse", "HEAD"), later)
        self.assertTrue(producer.journal_tail(1)[0]["rebuilt"])

    def test_a_removed_worktree_whose_local_branch_is_gone_is_made_from_github(self):
        folder, made = self.removed("group-4")
        self.git(self.repo, "worktree", "prune")
        self.git(self.repo, "branch", "--quiet", "-D", "group-4")
        self.assertEqual(coordinator.rebuild("o/Repo", "group-4", folder, place=self.trees), (folder, None))
        self.assertEqual(self.git(folder, "rev-parse", "HEAD"), made)
        self.assertEqual(self.git(folder, "rev-parse", "--abbrev-ref", "group-4@{upstream}"), "origin/group-4")

    def test_known_bad_a_removed_worktree_whose_branch_is_not_on_github_is_not_made(self):
        folder, _ = self.removed("group-5")
        self.git(self.seed, "push", "--quiet", "origin", "--delete", "group-5")
        made, reason = coordinator.rebuild("o/Repo", "group-5", folder, place=self.trees)
        self.assertIsNone(made)
        self.assertEqual(reason, f"its folder {folder} is gone and its branch group-5 is not on GitHub")
        self.assertFalse(os.path.exists(folder))

    # Issue 186: each worktree Artemis makes, new or rebuilt, goes to the folder the setting STUDIO_WORKTREES names, through StudioOperations.
    def setting(self, folder):
        # The setting as the machine holds it: set to folder, or not set when folder is None.
        held = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(held)))
        os.environ.pop("STUDIO_WORKTREES", None)
        if folder:
            os.environ["STUDIO_WORKTREES"] = folder

    def test_with_the_setting_unset_worktrees_go_to_the_first_company_roots_worktrees_folder(self):
        from studio_jobs import jobs
        self.setting(None)
        self.assertEqual(coordinator.worktrees_folder(), os.path.join(jobs.path(jobs.COMPANY["roots"][0]), "Worktrees"))

    def test_with_the_setting_set_a_new_worktree_goes_to_the_folder_it_names(self):
        self.setting(os.path.join(self.root, "DevDrive"))
        folder = coordinator.worktree(self.repo, "group-2")
        self.assertEqual(folder, os.path.join(self.root, "DevDrive", "RepoGroup2"))
        self.assertEqual(self.git(folder, "rev-parse", "--abbrev-ref", "HEAD"), "group-2")

    def test_with_the_setting_set_a_worktree_gone_from_the_old_folder_is_made_again_in_the_folder_it_names(self):
        old, made = self.removed("group-3")
        self.setting(os.path.join(self.root, "DevDrive"))
        folder, reason = coordinator.rebuild("o/Repo", "group-3", old)
        self.assertEqual((folder, reason), (os.path.join(self.root, "DevDrive", "RepoGroup3"), None))
        self.assertEqual(self.git(folder, "rev-parse", "HEAD"), made)
        self.assertFalse(os.path.exists(old))

    # Issue 203: a studio_jobs installed before StudioOperations had new_worktrees_folder and worktrees_folders failed every start with AttributeError.
    def older_studio_jobs(self):
        # studio_jobs.jobs as an install older than issue 186 holds it: without the 2 functions.
        for name in ("new_worktrees_folder", "worktrees_folders"):
            if hasattr(jobs, name):
                self.addCleanup(setattr, jobs, name, getattr(jobs, name))
                delattr(jobs, name)

    def test_with_an_older_studio_jobs_and_the_setting_unset_worktrees_go_to_the_first_company_roots_worktrees_folder(self):
        self.older_studio_jobs()
        self.setting(None)
        self.assertEqual(coordinator.worktrees_folder(), os.path.join(jobs.path(jobs.COMPANY["roots"][0]), "Worktrees"))
        self.assertEqual(coordinator.worktrees_folders(), [os.path.join(jobs.path(root), "Worktrees") for root in [jobs.COMPANY["roots"][0], *jobs.COMPANY["roots"]]])

    def test_with_an_older_studio_jobs_a_start_makes_its_worktree_in_the_folder_the_setting_names(self):
        self.older_studio_jobs()
        self.setting(os.path.join(self.root, "DevDrive"))
        folder = coordinator.worktree(self.repo, "group-2")
        self.assertEqual(folder, os.path.join(self.root, "DevDrive", "RepoGroup2"))
        self.assertEqual(self.git(folder, "rev-parse", "--abbrev-ref", "HEAD"), "group-2")
        self.assertEqual(coordinator.worktrees_folders()[0], os.path.join(self.root, "DevDrive"))

    def test_with_an_older_studio_jobs_a_removed_worktree_is_made_again_in_the_folder_the_setting_names(self):
        old, made = self.removed("group-3")
        self.older_studio_jobs()
        self.setting(os.path.join(self.root, "DevDrive"))
        folder, reason = coordinator.rebuild("o/Repo", "group-3", old)
        self.assertEqual((folder, reason), (os.path.join(self.root, "DevDrive", "RepoGroup3"), None))
        self.assertEqual(self.git(folder, "rev-parse", "HEAD"), made)


if __name__ == "__main__":
    unittest.main()
