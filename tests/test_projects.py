import os
import sys
import tempfile
import unittest

# Usage: py -3.13 tests/test_projects.py
# The catalog of the projects Artemis attends to and each project's own view (issues 4 and 16), with stand-ins for the routine's folders and GitHub.
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from artemis import coordinator, producer, projects

ROOT = "C:/Users/jp/Orrery"
REPOS = [ROOT + "/Studio/StudioPolicy", ROOT + "/Games/Beam", ROOT + "/Studio/Artemis", ROOT + "/Games/SlowLight", ROOT + "/Personal/Notes"]
COVERED = {"studiopolicy", "beam", "artemis"}
REPORT = "# Morning report\nBuilt from the records.\n\n# Studio\n- 2 sessions run.\n\n# Beam\n- **Merged:** #12 The moth (gh pr list).\n- **Next:** #14\n\n# StudioPolicy\n- **Merged:** nothing.\n"
ISSUES = {
    "o/beam": [{"number": 14, "title": "The moth flies", "labels": [{"name": "do"}]}, {"number": 15, "title": "A crash", "labels": [{"name": "bug"}, {"name": "in progress"}]}],
    "o/studiopolicy": [],
    "o/artemis": None,
}


class ProjectsCase(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(setattr, producer, "DATA", producer.DATA)
        producer.DATA = self.root
        from studio_jobs import jobs
        self.addCleanup(setattr, jobs, "routine_repositories", jobs.routine_repositories)
        self.routine = jobs.routine_repositories
        jobs.routine_repositories = lambda repos=None: [repo for repo in repos if os.path.basename(repo).lower() in COVERED]

    def view(self, name):
        return projects.view(name, repos=REPOS, parked=["SlowLight", "StudioSite"], lister=ISSUES.get, slug_of=lambda folder: "o/" + os.path.basename(folder).lower(), text=REPORT)

    def test_known_bad_the_catalog_lists_every_active_project_beam_first_then_the_parked_ones(self):
        # Known bad: before issues 4 and 16 Artemis had no catalog of its projects, so the window could not move from one to another.
        shown = projects.catalog(REPOS, ["SlowLight", "StudioSite"])
        self.assertEqual([(one["name"], one["active"]) for one in shown], [("Beam", True), ("StudioPolicy", True), ("Artemis", True), ("SlowLight", False), ("StudioSite", False)])
        self.assertEqual(shown[3]["folder"], ROOT + "/Games/SlowLight")
        self.assertIsNone(shown[4]["folder"])
        self.assertNotIn("Notes", [one["name"] for one in shown])

    def test_known_bad_a_covered_checkout_outside_the_roots_gets_its_lane_under_its_repository_name(self):
        # Known bad (issue 169): the catalog walked only the folders under the roots, so UserFolder, whose checkout is outside them in a folder
        # whose name starts with a dot, got no lane, and its name was read from that folder. The routine's own list and names are used here.
        from studio_jobs import jobs
        outside = "C:/Users/jp/.tool"
        for name, value in [("routine_repositories", self.routine), ("repositories", lambda: list(REPOS)), ("checkouts", lambda: {outside: "UserFolder"}), ("covered_names", lambda: COVERED | {"userfolder"})]:
            self.addCleanup(setattr, jobs, name, getattr(jobs, name))
            setattr(jobs, name, value)
        shown = projects.catalog(parked=["SlowLight"])
        self.assertIn({"name": "UserFolder", "folder": outside, "active": True}, shown)
        self.assertNotIn(".tool", [one["name"] for one in shown])
        self.assertEqual(projects.view("UserFolder", parked=["SlowLight"], lister=ISSUES.get, slug_of=lambda folder: "o/userfolder", text=REPORT)["folder"], outside)

    def test_each_project_has_its_own_state_sessions_issues_and_report_section(self):
        held = coordinator.read_ledger()
        held["started"] += [
            {"session_id": "s-1", "repo": "o/beam", "issues": [15], "title": "Beam: #15 A crash", "branch": "group-15", "sdk": True, "state": "running"},
            {"session_id": "s-2", "repo": "o/beam", "issues": [9], "title": "Beam: #9 Lights", "branch": "group-9", "sdk": True, "state": "blocked", "blocked": "it waits on #3"},
            {"session_id": "s-3", "repo": "o/studiopolicy", "issues": [4], "title": "StudioPolicy: #4 A rule", "sdk": True, "state": "done"},
        ]
        coordinator.write_ledger(held)
        beam = self.view("beam")
        self.assertEqual((beam["name"], beam["slug"], beam["active"]), ("Beam", "o/beam", True))
        self.assertEqual([one["id"] for one in beam["sessions"]], ["s-2", "s-1"])
        self.assertEqual(beam["state"], [
            "Group in progress: #15 (label `in progress`).",
            "Open issues: 2, of which 1 labeled `bug` and 1 decided \"do\" and waiting (gh issue list).",
            "Sessions of Artemis running: 1 (coordinator.json).",
            "Blocked: Beam: #9 Lights: it waits on #3 (coordinator.json).",
        ])
        self.assertEqual([(one["number"], one["labels"]) for one in beam["issues"]], [(14, ["do"]), (15, ["bug", "in progress"])])
        self.assertIn("The moth", beam["report"])
        self.assertNotIn("nothing", beam["report"])
        # Another project shows only its own: its sessions, its issues and its section of the report.
        policy = self.view("StudioPolicy")
        self.assertEqual(([one["id"] for one in policy["sessions"]], policy["issues"]), (["s-3"], []))
        self.assertIn("nothing", policy["report"])
        self.assertNotIn("moth", policy["report"])
        self.assertEqual(policy["state"][-1], "No session of Artemis runs here (coordinator.json).")
        # A project GitHub cannot be read for says so; one with no section in the report shows none.
        artemis = self.view("Artemis")
        self.assertEqual((artemis["state"][0], artemis["report"]), ("GitHub could not be read, so its issues are not shown (gh issue list).", ""))
        self.assertIsNone(self.view("Notes"))

    def test_known_bad_a_parked_projects_page_lists_the_handed_off_issues_that_wait_with_it_defects_first(self):
        # Known bad: on 2026-12-11 Artemis put the handed-off issues of Starscream and SlowLight to JP as questions; they wait with their project
        # instead, listed on its page, until he makes it active again (issue 194).
        self.addCleanup(ISSUES.pop, "o/slowlight")
        ISSUES["o/slowlight"] = [{"number": 4, "title": "Fix the sky", "labels": [{"name": "handed off"}, {"name": "found"}, {"name": "do"}]},
                                 {"number": 5, "title": "A crash", "labels": [{"name": "handed off"}, {"name": "bug"}, {"name": "do"}]},
                                 {"number": 6, "title": "Claimed", "labels": [{"name": "handed off"}, {"name": "in progress"}]},
                                 {"number": 7, "title": "An idea", "labels": []}]
        slowlight = self.view("SlowLight")
        self.assertFalse(slowlight["active"])
        self.assertEqual(slowlight["waiting"], [{"number": 5, "title": "A crash"}, {"number": 4, "title": "Fix the sky"}])
        self.assertIn("Handed off and not yet started: #5, #4 (label `handed off`).", slowlight["state"])
        self.assertEqual(self.view("Beam")["waiting"], [])

    def test_the_report_section_is_the_projects_own_heading_alone(self):
        self.assertEqual(projects.section("Beam", REPORT), "- **Merged:** #12 The moth (gh pr list).\n- **Next:** #14")
        self.assertEqual(projects.section("Studio", REPORT), "- 2 sessions run.")
        self.assertEqual(projects.section("Nothing", REPORT), "")

    def test_with_2_projects_active_the_morning_report_has_a_section_for_each(self):
        # Issue 4: "with 2 projects active, a wake reports on both"; the wake is the morning report since #102.
        from artemis import report
        from studio_jobs import jobs
        # No test reads Artemis's real poll record, the routine's state or GitHub: each has its stand-in.
        for owner, name, value in ((producer, "POLL", os.path.join(self.root, "poll.json")), (report, "studio_start", lambda: "2026-12-10T07:45:00Z"),
                                   (report, "owner_login", lambda: "kindaginga"), (jobs, "github_slug", lambda repo: "o/" + os.path.basename(repo).lower())):
            self.addCleanup(setattr, owner, name, getattr(owner, name))
            setattr(owner, name, value)
        built = report.build(repos=[ROOT + "/Studio/StudioPolicy", ROOT + "/Games/Beam"], reader=lambda slug, start: {"issues": [], "open": [], "merged": [], "found": []}, ready=lambda repo, slug: [])
        self.assertTrue(projects.section("Beam", built))
        self.assertTrue(projects.section("StudioPolicy", built))
        self.assertLess(built.index("# Beam"), built.index("# StudioPolicy"))



class ChangeCase(unittest.TestCase):
    setUp = ProjectsCase.setUp
    # The window's changes to the project list (issue 16): each is a session's pull request into StudioOperations, or its issue in the Ready queue
    # while a group there is in progress (docs/DECISIONS.md:36), with stand-ins for open_steps.py, the session start and GitHub.
    def change(self, action, name, progress=()):
        started, queued = [], []
        steps = lambda slug: {"error": "", "progress": list(progress)}
        starter = lambda slug, title, body, steps=None: started.append((slug, title, body)) or {"issues": [70], "title": "StudioOperations: #70 " + title}
        queuer = lambda slug, title, body: queued.append((slug, title, body)) or 71
        done = projects.request_change(action, name, repos=REPOS, parked=["SlowLight", "StudioSite"], steps=steps, starter=starter, queuer=queuer)
        return done, started, queued

    def test_each_change_starts_a_session_for_a_pull_request_into_studio_operations_and_is_journaled(self):
        for action, name, words in (("add", "Glass", "weekly.open_projects"), ("park", "Beam", "routine.parked"), ("activate", "SlowLight", "routine.parked"), ("remove", "StudioPolicy", "weekly.tracked_projects")):
            done, started, queued = self.change(action, name)
            self.assertEqual((done["queued"], done["issue"], done["repo"], queued), (False, 70, "orrerium-studios/StudioOperations", []), action)
            slug, title, body = started[0]
            self.assertEqual(slug, "orrerium-studios/StudioOperations")
            self.assertIn(name, title)
            self.assertIn(words, body)
            self.assertIn("docs/DECISIONS.md:36", body)
            self.assertEqual(producer.journal_tail(1)[0]["kind"], "project change")
            self.assertEqual(producer.journal_tail(1)[0]["action"], action)

    def test_while_a_group_of_studio_operations_is_in_progress_the_change_waits_in_the_ready_queue(self):
        done, started, queued = self.change("park", "Beam", progress=[{"number": 116}])
        self.assertEqual((done["queued"], done["issue"], done["session"], started), (True, 71, None, []))
        self.assertIn("Park the project Beam", queued[0][1])

    def test_known_bad_a_change_the_catalog_does_not_allow_is_refused_and_nothing_reaches_github(self):
        for action, name in (("add", "beam"), ("park", "SlowLight"), ("activate", "Beam"), ("remove", "Nothing"), ("rename", "Beam"), ("add", "../Up"), ("add", "")):
            with self.assertRaises(ValueError, msg=(action, name)):
                self.change(action, name)
        self.assertEqual(producer.journal_tail(5), [])

    def test_the_issue_names_the_project_as_the_catalog_spells_it(self):
        done, started, _ = self.change("park", "beam")
        self.assertEqual(done["name"], "Beam")
        self.assertIn("`Beam`", started[0][2])

    def test_queue_change_records_jps_do_with_open_steps_decide(self):
        ran = []
        self.addCleanup(setattr, coordinator, "open_issue", coordinator.open_issue)
        coordinator.open_issue = lambda slug, title, body: 72
        number = projects.queue_change("orrerium-studios/StudioOperations", "Park the project Beam", "body", runner=lambda args: ran.append(args) or (0, "Decided"))
        self.assertEqual(number, 72)
        self.assertEqual(ran[0][-6:], ["--repo", "orrerium-studios/StudioOperations", "--issue", "72", "--as", "do"])
        self.assertIn("decide", ran[0])
        self.assertEqual((producer.journal_tail(1)[0]["kind"], producer.journal_tail(1)[0]["issue"]), ("decided", 72))
        with self.assertRaises(RuntimeError):
            projects.queue_change("orrerium-studios/StudioOperations", "Park the project Beam", "body", runner=lambda args: (1, "refused"))
        self.assertEqual(producer.journal_tail(1)[0]["kind"], "decide_failed")


if __name__ == "__main__":
    unittest.main()
