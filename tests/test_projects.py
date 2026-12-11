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



class BoardCase(unittest.TestCase):
    setUp = ProjectsCase.setUp
    # The portfolio board (issue 133): every project of the catalog at once, each card's fields read from GitHub, the ledger and open_steps.py next.
    GITHUB = {
        "o/beam": {
            "issues": [{"number": 14, "title": "The moth flies", "labels": [{"name": "do"}]},
                       {"number": 15, "title": "A crash", "labels": [{"name": "bug"}, {"name": "in progress"}]},
                       {"number": 16, "title": "Which rig", "labels": [], "assignees": [{"login": "kindaginga"}]}],
            "open": [{"number": 30, "title": "Bump a tool", "isDraft": False, "closingIssuesReferences": []},
                     {"number": 31, "title": "Fix the crash", "isDraft": True, "closingIssuesReferences": [{"number": 15}]}],
        },
        "o/studiopolicy": {"issues": [{"number": 4, "title": "A rule", "labels": [{"name": "do"}]}], "open": []},
        "o/artemis": {"issues": None, "open": None},
        "o/slowlight": {"issues": [], "open": []},
    }

    def board(self):
        held = {"started": [{"session_id": "s-2", "repo": "o/beam", "issues": [9], "title": "Beam: #9 Lights", "state": "blocked", "blocked": "it waits on #3", "blocked_on": [["o/beam", 3]]},
                            {"session_id": "s-3", "repo": "o/studiopolicy", "issues": [2], "title": "StudioPolicy: #2 Old", "state": "done"}]}
        read = []
        reader = lambda slug: read.append(slug) or self.GITHUB[slug]
        cards = projects.board(repos=REPOS, parked=["SlowLight", "StudioSite"], reader=reader, slug_of=lambda folder: "o/" + os.path.basename(folder).lower(), held=held, login="kindaginga")
        return {one["name"]: one for one in cards}, read

    def test_known_bad_every_project_shows_at_once_with_each_field_of_its_card(self):
        # Known bad: before issue 133 the Projects page showed 1 project at a time, with no view of the whole portfolio.
        cards, read = self.board()
        self.assertEqual(list(cards), ["Beam", "StudioPolicy", "Artemis", "SlowLight", "StudioSite"])
        self.assertEqual(sorted(read), ["o/artemis", "o/beam", "o/slowlight", "o/studiopolicy"])
        beam = cards["Beam"]
        self.assertEqual((beam["type"], beam["state"], beam["slug"]), ("Games", "Active", "o/beam"))
        self.assertEqual(beam["progress"], ["#15 A crash"])
        # The group's own pull request comes first.
        self.assertEqual(beam["pulls"], ["#31 Fix the crash (draft), closing #15", "#30 Bump a tool"])
        self.assertEqual(beam["blocked"], ["Beam: #9 Lights, on o/beam#3: it waits on #3", "1 issue on JP, assigned to kindaginga: #16"])
        self.assertIsNone(beam["next"])
        policy = cards["StudioPolicy"]
        self.assertEqual((policy["type"], policy["progress"], policy["pulls"], policy["blocked"]), ("Studio", ["None."], ["None."], ["Nothing."]))
        self.assertEqual((cards["SlowLight"]["state"], cards["SlowLight"]["next"]), ("Parked", ["Parked, so Artemis starts no group here."]))
        site = cards["StudioSite"]
        self.assertEqual((site["type"], site["state"], site["progress"], site["next"]), ("Not on this PC", "Parked", ["This PC has no folder for it."], ["This PC has no folder for it."]))

    def test_known_bad_a_record_that_could_not_be_read_says_so_and_never_shows_as_none(self):
        # Known bad: a failed read of GitHub shown as "None." would tell JP the project is idle when its records were never read.
        artemis = self.board()[0]["Artemis"]
        self.assertEqual((artemis["progress"], artemis["pulls"], artemis["blocked"], artemis["next"]), ([projects.UNREAD], [projects.UNREAD], [projects.UNREAD], [projects.UNREAD]))
        for key in ("progress", "pulls", "blocked", "next"):
            self.assertNotIn("None.", artemis[key])
            self.assertNotIn("Nothing.", artemis[key])

    def test_each_cards_next_group_is_what_open_steps_next_names_or_why_there_is_none(self):
        asked = []

        def next_of(name, issues, group):
            ready = lambda folder, slug: asked.append((folder, slug)) or group
            return projects.next_of(name, repos=REPOS, parked=["SlowLight", "StudioSite"], lister=lambda slug: issues, ready=ready, slug_of=lambda folder: "o/" + os.path.basename(folder).lower())
        self.assertEqual(next_of("beam", self.GITHUB["o/beam"]["issues"], [(14, "The moth flies")]), ["#14 The moth flies"])
        self.assertEqual(asked, [(ROOT + "/Games/Beam", "o/beam")])
        self.assertEqual(next_of("Beam", self.GITHUB["o/beam"]["issues"], []), ["None while #15 is in progress."])
        self.assertEqual(next_of("StudioPolicy", [], []), ["No Ready group."])
        # A parked project and one with no folder run no open_steps.py next.
        self.assertEqual(next_of("SlowLight", [], [(1, "x")]), ["Parked, so Artemis starts no group here."])
        self.assertEqual(next_of("StudioSite", [], [(1, "x")]), ["This PC has no folder for it."])
        self.assertEqual(len(asked), 3)
        self.assertIsNone(next_of("Notes", [], []))

    def test_a_projects_type_is_the_folder_the_studio_groups_it_under(self):
        self.assertEqual(projects.kind_of(ROOT + "/Apps/ProtoZoa"), "Apps")
        self.assertEqual(projects.kind_of("C:\\Users\\jp\\Orrery\\Tools\\MediaScraper"), "Tools")
        self.assertIsNone(projects.kind_of(None))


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
