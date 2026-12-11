import contextlib
import datetime
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

# Usage: py -3.13 tests/test_report.py
# Artemis's morning report (issue 90; docs/PLAN.md, part 5, tests T5 and T8) in a data folder of its own, with stand-ins for GitHub, open_steps.py,
# the studio's start of day and JP's login, so no test reads the network or the real records.
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from artemis import coordinator, producer, report, supervisor
from studio_jobs import jobs

REPOS = ["C:/s/StudioPolicy", "C:/s/Beam", "C:/s/ProtoZoa"]
# The build of the morning of 2026-12-10, after the night of 2026-12-09.
MORNING = datetime.datetime(2026, 12, 10, 8, 0).astimezone()
LAST_START = "2026-12-09T07:30:00"


def slug(name):
    return f"orrerium-studios/{name.lower()}"


def issue(number, *tags, title="Work", milestone=None, assignees=(), body="", created="2026-12-10T02:00:00Z"):
    return {"number": number, "title": title, "labels": [{"name": tag} for tag in tags], "milestone": {"title": milestone} if milestone else None, "assignees": [{"login": one} for one in assignees], "body": body, "createdAt": created, "state": "OPEN"}


def pull(number, title, branch, closing=(), merged=None, draft=False):
    return {"number": number, "title": title, "headRefName": branch, "isDraft": draft, "mergedAt": merged, "closingIssuesReferences": [{"number": n} for n in closing]}


class Case(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.patch(producer, "DATA", self.root)
        self.patch(producer, "POLL", os.path.join(self.root, "poll.json"))
        self.patch(jobs, "github_slug", lambda repo: slug(os.path.basename(repo)))
        self.patch(report, "studio_start", lambda: self.start)
        self.patch(report, "owner_login", lambda: "kindaginga")

        # The report is built from the records alone: a model run would fail the test (no cost to build).
        def no_model(*words, **given):
            raise AssertionError("the report ran a model")
        self.patch(producer, "run_agent", no_model)
        self.patch(producer, "run", no_model)
        self.start = LAST_START
        self.github = {slug(os.path.basename(repo)): {"issues": [], "open": [], "merged": [], "found": []} for repo in REPOS}
        self.ready, self.reads = {}, []
        self.poll(MORNING - datetime.timedelta(minutes=3))

    def patch(self, owner, name, value):
        self.addCleanup(setattr, owner, name, getattr(owner, name))
        setattr(owner, name, value)

    def poll(self, moment):
        with open(producer.POLL, "w", encoding="utf-8") as f:
            json.dump({"polled": producer.stamp(moment)}, f)

    def reader(self, repo_slug, start):
        self.reads.append((repo_slug, start))
        return self.github[repo_slug]

    def build(self, moment=MORNING):
        return report.build(moment=moment, repos=REPOS, reader=self.reader, ready=lambda repo, repo_slug: self.ready.get(repo_slug, []))

    def ledger(self, *entries, limit=None):
        # A ledger of these entries alone: a write keeps every entry the file already holds (issue 163), so the file goes first.
        with contextlib.suppress(FileNotFoundError):
            os.remove(coordinator.ledger_path())
        coordinator.write_ledger({"started": list(entries), "limit": limit or {"value": 2}})

    def section(self, text, name):
        # The lines of 1 project's section.
        part = text.split(f"# {name}\n", 1)[1]
        return part.split("\n# ", 1)[0]


class KnownBadCase(Case):
    def test_on_2026_12_10_jp_had_no_single_report_of_what_happened_overnight_across_the_studio(self):
        # The known-bad case of issue 90: the night's records were spread over GitHub, the ledger and the journal, and nothing put them in 1 report.
        # The report built from those records names, per active project and Beam first, each of them with its source.
        self.github[slug("Beam")]["merged"] = [pull(12, "Moth wings", "group-10", closing=[10, 11], merged="2026-12-10T03:00:00Z")]
        self.github[slug("Beam")]["issues"] = [issue(14, "in progress", title="Rig the Moth"), issue(30, title="Pick the palette", assignees=["kindaginga"])]
        self.github[slug("Beam")]["open"] = [pull(15, "Rig the Moth", "group-14", closing=[14], draft=True)]
        self.github[slug("StudioPolicy")]["found"] = [issue(260, "found", title="The guard misreads a title", body="## Found\r\n\r\nFound by the session titled: studio-policy: #254 Group company projects\r\n\r\nUnder ...")]
        self.ready[slug("ProtoZoa")] = [(5, "First screen"), (6, "Second screen")]
        self.ledger(
            {"session_id": "s-beam", "repo": slug("Beam"), "issues": [14], "title": "Beam: #14 Rig the Moth", "folder": "C:/w", "branch": "group-14", "sdk": True, "state": "running"},
            {"session_id": "s-policy", "repo": slug("StudioPolicy"), "issues": [258], "title": "StudioPolicy: #258 Titles", "folder": "C:/w2", "branch": "group-258", "sdk": True, "state": "blocked", "blocked": "3 attempts made no progress; the last: the checks failed"},
        )
        producer.journal([
            {"at": producer.stamp(MORNING - datetime.timedelta(hours=5)), "kind": "session turn", "session": "s-beam", "cost_usd": 1.25},
            {"at": producer.stamp(MORNING - datetime.timedelta(hours=4)), "kind": "session turn", "session": "s-beam", "cost_usd": 0.5},
            {"at": producer.stamp(MORNING - datetime.timedelta(hours=3)), "kind": "session turn", "session": "s-policy", "cost_usd": 2.0},
            {"at": producer.stamp(MORNING - datetime.timedelta(hours=2)), "kind": "usage limit", "text": "You have reached your usage limit; resets 3am"},
        ])
        text = self.build()
        self.assertTrue(text.startswith("# Morning report\n"))
        self.assertIn(f"It covers from {producer.stamp(datetime.datetime.fromisoformat(LAST_START).astimezone())}, the previous start of day", text)
        order = [text.index(f"# {name}\n") for name in ("Studio", "Beam", "StudioPolicy", "ProtoZoa")]
        self.assertEqual(order, sorted(order))
        beam = self.section(text, "Beam")
        self.assertIn('- **Merged:** pull request #12 "Moth wings" at 2026-12-10T03:00:00Z, closing #10, #11 (GitHub, pull request #12).', beam)
        self.assertIn('- **Running:** session "Beam: #14 Rig the Moth" (s-beam) on #14: no step recorded; pull request #15 (draft) (ledger coordinator.json; sessions/s-beam.jsonl).', beam)
        self.assertIn("- **Blocked:** 1 issue on JP, assigned to kindaginga: #30 (GitHub, issues assigned to kindaginga).", beam)
        self.assertIn("- **Usage:** 2 session turns since the previous start of day, 1.75 US dollars at API prices as the SDK counts them, not a charge on a subscription plan (journal, session turn).", beam)
        policy = self.section(text, "StudioPolicy")
        self.assertIn('- **Blocked:** session "StudioPolicy: #258 Titles" (s-policy) on JP: 3 attempts made no progress; the last: the checks failed (ledger coordinator.json).', policy)
        self.assertIn('- **Found:** issue #260 "The guard misreads a title", found by the session titled "studio-policy: #254 Group company projects" (GitHub, issue #260).', policy)
        zoa = self.section(text, "ProtoZoa")
        self.assertIn('- **Next:** #5 "First screen", #6 "Second screen" (open_steps.py next).', zoa)
        self.assertIn("- **Drift:** Ready group #5, #6 has no session while the limit has room (open_steps.py next; ledger coordinator.json, limit).", zoa)
        studio = self.section(text, "Studio")
        self.assertIn("- **Usage:** 3 session turns since the previous start of day, 3.75 US dollars at API prices as the SDK counts them, in every project, not a charge on a subscription plan (journal, session turn)", studio)
        self.assertIn("- **Usage limit:** reached 1 time; the last at", studio)
        # Every line of a project names its source in brackets at its end.
        for line in text.splitlines():
            if line.startswith("- **"):
                self.assertRegex(line, r"\(.+\)\.$", line)
        # Every project has each part of the report (T5).
        for name in ("Beam", "StudioPolicy", "ProtoZoa"):
            part = self.section(text, name)
            for topic in ("Merged", "Running", "Blocked", "Next", "Found", "Drift", "Usage"):
                self.assertIn(f"- **{topic}:**", part, (name, topic))


class StartOfDayCase(Case):
    def test_the_report_covers_from_the_previous_start_of_day(self):
        self.build()
        self.assertEqual(self.reads[0][1], datetime.datetime.fromisoformat(LAST_START).astimezone())

    def test_a_start_of_day_today_leaves_the_report_on_the_previous_one_which_artemis_kept(self):
        self.build(MORNING - datetime.timedelta(hours=10))
        self.start = "2026-12-10T07:45:00"
        self.build()
        self.assertEqual(self.reads[-1][1], datetime.datetime.fromisoformat(LAST_START).astimezone())
        self.assertEqual(producer.load("report_starts", []), [LAST_START, "2026-12-10T07:45:00"])

    def test_with_no_start_of_day_before_today_it_covers_the_24_hours_before(self):
        self.start = "2026-12-10T07:45:00"
        text = self.build()
        self.assertEqual(self.reads[0][1], MORNING - datetime.timedelta(hours=24))
        self.assertIn("the 24 hours before, as no start of day before today is recorded", text)

    def test_what_merged_or_was_found_before_the_start_is_left_out(self):
        self.github[slug("Beam")]["merged"] = [pull(8, "Old work", "group-7", closing=[7], merged="2026-12-08T22:00:00Z")]
        self.github[slug("Beam")]["found"] = [issue(9, "found", title="Old problem", created="2026-12-08T22:00:00Z")]
        beam = self.section(self.build(), "Beam")
        self.assertNotIn("Old work", beam)
        self.assertNotIn("Old problem", beam)
        self.assertIn("- **Merged:** no pull request into working (GitHub, pull requests into working).", beam)
        self.assertIn("- **Found:** no problem (GitHub, issues labeled found).", beam)


class RecordsCase(Case):
    def test_known_bad_a_list_longer_than_the_first_limit_is_read_whole(self):
        # Known bad (the master's review of draft 4, fix 5): ProtoZoa showed "100 merged; 100 found", GitHub's limit, not the number. A list that
        # fills the limit is read again larger, so 250 merged pull requests count as 250.
        asked = []

        def reader(*words):
            limit = int(words[words.index("--limit") + 1])
            asked.append(limit)
            return [{"number": n} for n in range(min(limit, 250))]
        found = report.read("o/zoa", datetime.datetime(2026, 12, 10, tzinfo=datetime.timezone.utc), reader)
        self.assertEqual({name: len(value) for name, value in found.items()}, {"issues": 250, "open": 250, "merged": 250, "found": 250})
        self.assertEqual(asked[:2], [report.SPEC["github_limit"], report.SPEC["github_limit"] * report.SPEC["github_growth"]])
        self.assertIsNone(report.every(lambda *words: None, "pr", "list"), "a list GitHub does not give stays unread, never empty")

    def test_github_that_cannot_be_read_is_named_and_nothing_is_made_up(self):
        self.github[slug("Beam")] = {"issues": None, "open": None, "merged": None, "found": None}
        beam = self.section(self.build(), "Beam")
        self.assertIn("- **Merged:** GitHub could not be read (gh pr list --base working --state merged).", beam)
        self.assertIn("- **Found:** GitHub could not be read (gh issue list --label found).", beam)
        self.assertIn("GitHub could not be read (gh issue list).", beam)
        self.assertNotIn("**Drift:** Ready", beam)

    def test_a_group_in_progress_with_no_open_pull_request_is_drift_and_one_with_its_pull_request_is_not(self):
        self.github[slug("Beam")]["issues"] = [issue(20, "in progress", milestone="Group #4"), issue(21, "in progress", milestone="Group #4")]
        self.github[slug("ProtoZoa")]["issues"] = [issue(3, "in progress")]
        self.github[slug("ProtoZoa")]["open"] = [pull(4, "Third", "group-3", closing=[3])]
        text = self.build()
        beam, zoa = self.section(text, "Beam"), self.section(text, "ProtoZoa")
        self.assertIn("- **Drift:** #20, #21 is in progress with no open pull request (GitHub, label in progress and open pull requests; C84).", beam)
        self.assertIn('- **Running:** #20, #21 of the milestone Group #4 in progress in a session Artemis did not start (GitHub, label in progress on #20, #21).', beam)
        self.assertNotIn("**Drift:** #3", zoa)
        self.assertIn("- **Drift:** none found", zoa)

    def test_ready_work_is_drift_only_while_the_limit_has_room(self):
        self.ready[slug("ProtoZoa")] = [(5, "First screen")]
        self.ledger({"session_id": "s1", "repo": slug("Beam"), "issues": [1], "title": "Beam: #1 Work", "branch": "group-1", "sdk": True, "state": "running"}, limit={"value": 1})
        self.assertNotIn("**Drift:** Ready", self.section(self.build(), "ProtoZoa"))
        self.ledger(limit={"value": 1, "hold_until": producer.stamp(MORNING + datetime.timedelta(hours=1))})
        self.assertNotIn("**Drift:** Ready", self.section(self.build(), "ProtoZoa"))
        self.ledger(limit={"value": 1})
        self.assertIn("**Drift:** Ready group #5", self.section(self.build(), "ProtoZoa"))

    def test_a_ready_group_that_cannot_be_read_is_named_and_the_other_projects_are_reported(self):
        # Issue 226: a run of open_steps.py next that timed out ended the whole build.
        def ready(repo, repo_slug):
            if repo_slug == slug("Beam"):
                raise subprocess.TimeoutExpired(["py", "open_steps.py", "next"], 120)
            return [(5, "First screen")] if repo_slug == slug("ProtoZoa") else []
        text = report.build(moment=MORNING, repos=REPOS, reader=self.reader, ready=ready)
        self.assertIn("- **Next:** it could not be read: TimeoutExpired: Command '['py', 'open_steps.py', 'next']' timed out after 120 seconds (open_steps.py next).", self.section(text, "Beam"))
        self.assertIn('- **Next:** #5 "First screen" (open_steps.py next).', self.section(text, "ProtoZoa"))

    def test_a_start_that_failed_overnight_and_a_blocker_on_another_issue_are_named(self):
        producer.journal([{"at": producer.stamp(MORNING - datetime.timedelta(hours=6)), "kind": "supervise", "repo": slug("Beam"), "did": "start failed", "issues": [40], "error": "RuntimeError: claim refused"}])
        self.ledger({"session_id": "s2", "repo": slug("Beam"), "issues": [41], "title": "Beam: #41 Work", "branch": "group-41", "sdk": True, "state": "blocked", "blocked": "needs the template fix", "blocked_on": ["orrerium-studios/projecttemplate", 77]})
        beam = self.section(self.build(), "Beam")
        self.assertIn("the start of #40 failed: RuntimeError: claim refused (journal, supervise).", beam)
        self.assertIn('- **Blocked:** session "Beam: #41 Work" (s2) on orrerium-studios/projecttemplate#77: needs the template fix (ledger coordinator.json).', beam)

    def test_a_session_blocked_on_several_issues_names_each_of_them(self):
        # The ledger since issue 107 holds 1 pair per issue the BLOCKED: line names; the report printed the first 2 pairs as 1 garbled pair (issue 123).
        said = "orrerium-studios/frappe-stack#1, orrerium-studios/studio-issues#1, orrerium-studios/studio-issues#8 and orrerium-studios/studio-issues#3"
        on = [["orrerium-studios/frappe-stack", 1], ["orrerium-studios/studio-issues", 1], ["orrerium-studios/studio-issues", 8], ["orrerium-studios/studio-issues", 3]]
        self.ledger({"session_id": "s4", "repo": slug("Beam"), "issues": [42], "title": "Beam: #42 Work", "branch": "group-42", "sdk": True, "state": "blocked", "blocked": said, "blocked_on": on})
        beam = self.section(self.build(), "Beam")
        self.assertIn(f'- **Blocked:** session "Beam: #42 Work" (s4) on {said.replace(" and ", ", ")}: {said} (ledger coordinator.json).', beam)

    def test_a_running_session_shows_its_last_step_and_its_merged_pull_request(self):
        self.ledger({"session_id": "s3", "repo": slug("Beam"), "issues": [50], "title": "Beam: #50 Work", "branch": "group-50", "sdk": True, "state": "running"})
        os.makedirs(producer.file("sessions"))
        with open(os.path.join(producer.file("sessions"), "s3.jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps({"at": "2026-12-10T06:00:00-06:00", "kind": "text", "text": "x"}) + "\n" + json.dumps({"at": "2026-12-10T06:10:00-06:00", "kind": "turn ended", "text": "done"}) + "\n")
        self.github[slug("Beam")]["merged"] = [pull(51, "Work", "group-50", closing=[50], merged="2026-12-10T05:00:00Z")]
        beam = self.section(self.build(), "Beam")
        self.assertIn("on #50: its last step turn ended at 2026-12-10T06:10:00-06:00; pull request #51 merged (ledger coordinator.json; sessions/s3.jsonl).", beam)

    def test_a_service_with_no_recent_pass_and_failed_passes_are_drift(self):
        self.poll(MORNING - datetime.timedelta(minutes=40))
        producer.journal([{"at": producer.stamp(MORNING - datetime.timedelta(hours=1)), "kind": "coordinate_failed", "error": "RuntimeError: GitHub gave no answer"}])
        studio = self.section(self.build(), "Studio")
        self.assertIn("more than 15 minutes ago, so no Ready work started in that time (poll.json; C29).", studio)
        self.assertIn("- **Drift:** 1 pass of the supervisor failed; the last at", studio)
        self.poll(MORNING - datetime.timedelta(minutes=3))
        self.assertIn("- **Service:** its last pass at", self.section(self.build(), "Studio"))

    def test_an_answer_to_a_session_that_no_decision_log_row_files_is_named(self):
        # Issue 75 and C121: the report shows JP's answers to sessions and those no row files yet; a permission request is not one.
        from artemis import producer_store
        store = producer.store()
        at = producer.stamp(MORNING - datetime.timedelta(hours=2))
        one = producer_store.ask_for_session(store, "s1", "Beam: #5 Releases", "Does a release wait for an approval?", ["Ship on green", "Wait"], at)
        producer_store.answer(store, one, "Ship on green", at)
        allowed = producer_store.ask_for_session(store, "s1", "Beam: #5 Releases", "Beam: #5 Releases asks to use Bash: rm x", producer_store.PERMISSION, at)
        producer_store.answer(store, allowed, "Allow", at)
        studio = self.section(self.build(), "Studio")
        self.assertIn(f"- **Rulings:** 0 of JP's 1 answers to sessions are filed as decision log rows; not yet filed: question {one} (From the session Beam: #5 Releases) (questions table, ruling; C121).", studio)
        store.set_ruling(one, "Beam docs/DECISIONS.md:6")
        self.assertIn("- **Rulings:** 1 of JP's 1 answers to sessions are filed as decision log rows (questions table, ruling; C121).", self.section(self.build(), "Studio"))

    def test_each_answer_artemis_gave_a_session_is_listed_with_its_source_and_is_no_answer_of_jps(self):
        # Issue 153 (JP, 2026-12-10, docs/DECISIONS.md:20): Artemis lists each answer it gave from a ruling or a standard, and JP overturning one.
        from artemis import producer_store
        store = producer.store()
        at = producer.stamp(MORNING - datetime.timedelta(hours=2))
        ruled = producer_store.ask_for_session(store, "s1", "Beam: #5 Releases", "Does a release wait for an approval?", ["Ship on green", "Wait"], at, status=producer_store.CHECKING)
        store.settle(ruled, "Ship on green (answered by Artemis)", "Beam docs/DECISIONS.md:5", at)
        standard = producer_store.ask_for_session(store, "s1", "Beam: #5 Releases", "Which version?", ["1.4.1", "1.5.0"], at, status=producer_store.CHECKING)
        store.settle(standard, "1.4.1 (answered by Artemis)", "Semantic Versioning 2.0.0, item 6", at)
        store.set_overturned(standard, "make it 1.5.0")
        studio = self.section(self.build(), "Studio")
        self.assertIn(f"- **Answered by Artemis:** 2 of the sessions' questions and requests, none of which reached JP: question {ruled} from Beam docs/DECISIONS.md:5; question {standard} from Semantic Versioning 2.0.0, item 6, overturned by JP: make it 1.5.0 (questions table, source).", studio)
        # The control: Artemis's answers are not counted as JP's answers waiting for a decision log row.
        self.assertNotIn("**Rulings:**", studio)

    def test_each_build_is_journaled(self):
        # T8: every action Artemis takes is in its journal.
        self.build()
        entry = [one for one in producer.journal_tail(5) if one["kind"] == "report"][-1]
        self.assertEqual(entry["projects"], 3)
        self.assertEqual(entry["since"], producer.stamp(datetime.datetime.fromisoformat(LAST_START).astimezone()))

    def test_each_day_is_kept_and_the_days_past_the_number_kept_are_dropped_and_journaled(self):
        # The Report place lists each day's last report (docs/WINDOW.md, Report); the oldest day beyond days_kept goes, and both are journaled.
        self.patch(report, "SPEC", dict(report.SPEC, days_kept=2))
        for day in (7, 8, 9):
            report.keep_day(f"# Morning report {day}\n", datetime.datetime(2026, 12, day, 6, tzinfo=datetime.timezone.utc))
        self.assertEqual(report.days(), ["2026-12-09", "2026-12-08"])
        self.assertEqual(report.of_day("2026-12-08"), "# Morning report 8\n")
        entry = [one for one in producer.journal_tail(5) if one["kind"] == "report kept"][-1]
        self.assertEqual((entry["day"], entry["dropped"]), ("2026-12-09", ["2026-12-07"]))


class ServedCase(Case):
    def setUp(self):
        super().setUp()
        self.patch(report, "read", self.reader)
        self.patch(supervisor, "next_ready", lambda repo, repo_slug: self.ready.get(repo_slug, []))
        self.patch(jobs, "routine_repositories", lambda: list(REPOS))

    def test_the_command_prints_the_report_and_writes_it_to_the_data_folder(self):
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            producer.main(["report"])
        self.assertTrue(printed.getvalue().startswith("# Morning report\n"))
        with open(os.path.join(self.root, "report.md"), encoding="utf-8") as f:
            self.assertEqual(f.read(), printed.getvalue())

    def within_summary(self, opening, text):
        # Whether the conversation's opening holds only a short summary of the report: within summary_chars and no line of the report itself.
        lines = [line[2:] for line in text.splitlines() if line.startswith("- ")]
        shown = re.sub(r"<[^>]+>", "", opening)
        return len(shown) <= report.SPEC["summary_chars"] and not any(re.sub(r"\*\*", "", line)[:60] in shown for line in lines)

    def test_known_bad_the_conversation_opens_with_a_short_summary_and_the_report_is_its_own_page(self):
        # Issue 127. Known bad: on 2026-12-10 the conversation opened with the whole report, 120,408 characters, above every turn (JP: "Why is the
        # entire "plan" pasted in the chat window?").
        self.assertIn("The morning report is not written yet", producer.view()["opening"])
        lines = ["# Morning report", "Built at 2026-12-10T08:00:00-08:00 from the records alone, with no model run.", "", "# Studio", "- **Drift:** none found (journal).", ""]
        for n in range(40):
            lines += [f"# Project{n}", f"- **Merged:** pull request #{n} \"Change {n} of a long night of work\" at 2026-12-10T01:00:00Z, closing #{n} (GitHub, pull request #{n}).",
                      "- **Blocked:** nothing (ledger coordinator.json).", f"- **Found:** issue #{100 + n} \"A problem {n}\", found by the session titled \"X\" (GitHub, issue #{100 + n}).", "- **Drift:** none found (journal).", ""]
        text = "\n".join(lines)
        producer.write_atomic(report.path(), text)
        opening = producer.view()["opening"]
        self.assertTrue(self.within_summary(opening, text), opening[:500])
        self.assertIn("40 merged, 40 found", opening)
        self.assertIn("and more in the report", opening)
        # The report itself, whole, is the Report view's.
        self.assertIn("Change 39 of a long night of work", producer.to_html(report.latest()))
        # The control: the opening as it was before issue 127, the whole report, fails the check.
        self.assertFalse(self.within_summary(producer.to_html(text), text))
        # A report with nothing changed says so in 1 line.
        quiet = "# Morning report\nBuilt at 2026-12-10T08:00:00-08:00.\n\n# Beam\n- **Merged:** no pull request into working (GitHub).\n- **Blocked:** nothing (ledger).\n"
        self.assertIn("nothing merged", report.summary(quiet))

    def test_the_service_rebuilds_the_report_once_it_is_older_than_its_interval(self):
        self.assertTrue(report.refresh(MORNING))
        later = datetime.datetime.fromtimestamp(os.path.getmtime(report.path())).astimezone()
        self.assertFalse(report.refresh(later + datetime.timedelta(minutes=report.SPEC["rebuild_minutes"] - 1)))
        self.assertTrue(report.refresh(later + datetime.timedelta(minutes=report.SPEC["rebuild_minutes"] + 1)))

    def test_a_build_that_fails_is_journaled_and_the_service_goes_on(self):
        def fail(repo_slug, start):
            raise RuntimeError("the records could not be read")
        self.patch(report, "read", fail)
        self.assertFalse(report.refresh(MORNING))
        failed = [one for one in producer.journal_tail(5) if one["kind"] == "report_failed"]
        self.assertIn("the records could not be read", failed[-1]["error"])


if __name__ == "__main__":
    unittest.main()
