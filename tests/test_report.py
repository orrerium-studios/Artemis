import contextlib
import datetime
import io
import json
import os
import sys
import tempfile
import unittest

# Usage: py -3.13 tests/test_report.py
# Artemis's morning report (issue 90; docs/PLAN.md, part 5, tests T5 and T8) in a data folder of its own, with stand-ins for GitHub, open_steps.py,
# the studio's start of day and JP's login, so no test reads the network or the real records.
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from artemis import coordinator, domains, producer, report, supervisor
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
        # The domain register's records on GitHub, by domain name (issue 74).
        self.domain_records = {}
        self.patch(report, "read_domain", lambda entry: self.domain_records.get(entry["name"], {}))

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
        self.assertIn("- **Usage:** 2 session turns, 1.75 US dollars as the SDK counts them (journal, session turn).", beam)
        policy = self.section(text, "StudioPolicy")
        self.assertIn('- **Blocked:** session "StudioPolicy: #258 Titles" (s-policy) on JP: 3 attempts made no progress; the last: the checks failed (ledger coordinator.json).', policy)
        self.assertIn('- **Found:** issue #260 "The guard misreads a title", found by the session titled "studio-policy: #254 Group company projects" (GitHub, issue #260).', policy)
        zoa = self.section(text, "ProtoZoa")
        self.assertIn('- **Next:** #5 "First screen", #6 "Second screen" (open_steps.py next).', zoa)
        self.assertIn("- **Drift:** Ready group #5, #6 has no session while the limit has room (open_steps.py next; ledger coordinator.json, limit).", zoa)
        studio = self.section(text, "Studio")
        self.assertIn("- **Usage:** 3 session turns, 3.75 US dollars as the SDK counts them, in every project (journal, session turn)", studio)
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


class DomainCase(Case):
    # The picture has 1 section per domain of the register, in the shape of a project's section (issue 74).
    def test_each_domain_of_the_register_has_its_own_section_before_the_projects(self):
        text = self.build()
        headings = [line[2:] for line in text.splitlines() if line.startswith("# ")]
        named = [one["name"] for one in domains.REGISTER["domains"]]
        self.assertEqual([heading.lower() for heading in headings[2:2 + len(named)]], named)
        self.assertEqual(headings[2 + len(named):], [os.path.basename(repo) for repo in supervisor.ordered(REPOS)])
        for name in named:
            section = projects_section(text, name)
            self.assertTrue(section and all(line.startswith("- **") and line.endswith(").") for line in section), (name, section))

    def test_a_record_home_shows_its_last_change_and_one_github_could_not_read_says_so(self):
        self.domain_records["studio policy"] = {"homes": {"orrerium-studios/StudioPolicy docs/DECISIONS.md": {"sha": "066b47a0", "commit": {"committer": {"date": "2026-12-10T20:00:00Z"}, "message": "File a ruling\n\nbody"}}}}
        section = projects_section(self.build(), "studio policy")
        self.assertIn("- **Record home:** orrerium-studios/StudioPolicy docs/DECISIONS.md, last changed 2026-12-10T20:00:00Z by 066b47a \"File a ruling\" (GitHub, commits of docs/DECISIONS.md on working).", section)
        self.assertIn("- **Record home:** orrerium-studios/StudioPolicy docs/CONTROLS.md; GitHub could not be read (gh api repos/orrerium-studios/StudioPolicy/commits).", section)

    def test_a_domain_with_no_record_home_names_the_issue_that_gives_it_one_and_invents_none(self):
        self.domain_records["finance"] = {"pending": {"orrerium-studios/FrappeStack#9": {"state": "OPEN", "title": "Finance records in ERPNext"}}}
        section = projects_section(self.build(), "finance")
        self.assertFalse([line for line in section if line.startswith("- **Record home:**")])
        self.assertTrue([line for line in section if line.startswith("- **No record home yet:**") and "orrerium-studios/FrappeStack#9 gives it one (open, \"Finance records in ERPNext\")" in line], section)
        self.assertTrue([line for line in projects_section(self.build(), "marketing and distribution") if "orrerium-studios/Artemis#92 gives it one (GitHub could not be read)" in line])


def projects_section(text, name):
    from artemis import projects
    return [line for line in projects.section(name, text).splitlines() if line.strip()]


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

    def test_the_window_opens_with_the_newest_report_and_says_so_until_one_is_written(self):
        self.assertIn("The morning report is not written yet", producer.view()["opening"])
        report.make(moment=MORNING)
        opening = producer.view()["opening"]
        self.assertIn("<h1>Morning report</h1>", opening)
        self.assertIn("<h1>Beam</h1>", opening)
        self.assertIn("<strong>Next:</strong>", opening)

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
