import datetime
import json
import os
import sys
import tempfile
import unittest

# Usage: py -3.13 tests/test_workspace.py
# The Workspace's list and a session's pane (issues 139 and 140) and the Company view's studio overview (issue 128), with stand-ins for the
# routine's folders, the ledger and GitHub.
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from artemis import company, coordinator, folders, producer, producer_store, projects, workspace

ROOT = "C:/Users/jp/Orrery"
REPOS = [ROOT + "/Studio/StudioPolicy", ROOT + "/Games/Beam", ROOT + "/Studio/Artemis", ROOT + "/Games/SlowLight"]
PARKED = ["SlowLight"]
ISSUES = {"o/beam": [{"number": 14, "title": "The moth flies", "labels": [{"name": "do"}]}, {"number": 15, "title": "A crash", "labels": [{"name": "bug"}, {"name": "in progress"}]}],
          "o/studiopolicy": [], "o/artemis": None, "o/slowlight": []}
LEDGER = {"started": [
    {"session_id": "s-1", "repo": "o/beam", "issues": [15], "title": "Beam: #15 A crash", "branch": "group-15", "state": "running"},
    {"session_id": "s-2", "repo": "o/beam", "issues": [12], "title": "Beam: #12 Old work", "branch": "group-12", "state": "done"},
    {"session_id": "s-3", "repo": "o/artemis", "issues": [7], "title": "Artemis: #7 Window", "branch": "group-7", "state": "blocked", "blocked": "waits on o/artemis#6"},
    {"session_id": "s-4", "repo": "o/beam", "issues": [16], "title": "Beam: #16 A question", "branch": "group-16", "state": "running"},
]}


class Case(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(setattr, producer, "DATA", producer.DATA)
        producer.DATA = self.root
        self.addCleanup(setattr, producer, "POLL", producer.POLL)
        producer.POLL = os.path.join(self.root, "poll.json")
        from studio_jobs import jobs
        real = projects.catalog
        for owner, name, value in ((jobs, "routine_repositories", lambda repos=None: [repo for repo in (repos or REPOS) if "SlowLight" not in repo]),
                                   (projects, "catalog", lambda repos=None, parked=None: real(REPOS, PARKED)),
                                   (workspace, "slug_of", lambda folder: "o/" + os.path.basename(folder).lower() if folder else None),
                                   # The user's checkouts and the parked projects (C10, folders.py), as stand-ins.
                                   (folders, "checkouts", lambda folders=None, owned=None: [("o/" + os.path.basename(repo).lower(), repo) for repo in REPOS]),
                                   (folders, "parked", lambda: {one.lower() for one in PARKED}),
                                   (coordinator, "read_ledger", lambda: json.loads(json.dumps(LEDGER)))):
            self.addCleanup(setattr, owner, name, getattr(owner, name))
            setattr(owner, name, value)


class WorkspaceCase(Case):
    def test_known_bad_the_list_groups_every_conversation_and_session_by_project_with_its_state(self):
        # Issue 139. Known bad: until issue 139 the conversation and the sessions were separate views, and the sessions 1 long column of cards in
        # the order the service listed them, with no project and no state mark.
        producer.chat("Where is Beam?", lambda prompt, resume=None: {"text": "Here.", "session": "r-1"}, project="Beam")
        producer.new_conversation("Beam")
        producer_store.ask_for_session(producer.store(), "s-4", "Beam: #16 A question", "Which lane?", ["A"], producer.stamp())
        groups = workspace.tree()
        self.assertEqual([(g["title"], g["active"]) for g in groups], [("Studio", True), ("Beam", True), ("Artemis", True), ("StudioPolicy", True), ("SlowLight", False)])
        beam = groups[1]
        self.assertEqual([c["title"] for c in beam["conversations"]][1], "Where is Beam?")
        self.assertEqual(len(beam["conversations"]), 2)
        self.assertEqual([(s["title"], s["mark"]) for s in beam["sessions"]], [("Beam: #16 A question", "asks"), ("Beam: #15 A crash", "running")])
        self.assertEqual([(s["title"], s["mark"]) for s in beam["done"]], [("Beam: #12 Old work", "done")])
        self.assertEqual([(s["title"], s["mark"]) for s in groups[2]["sessions"]], [("Artemis: #7 Window", "blocked")])
        self.assertEqual(groups[0]["sessions"], [])
        # The control: every session of the ledger is in the list once, under its own project.
        placed = [s["id"] for g in groups for s in g["sessions"] + g["done"]]
        self.assertEqual(sorted(placed), ["s-1", "s-2", "s-3", "s-4"])

    def test_a_sessions_pane_reads_its_record_when_it_no_longer_runs(self):
        os.makedirs(producer.file("sessions"), exist_ok=True)
        with open(os.path.join(producer.file("sessions"), "s-2.jsonl"), "w", encoding="utf-8") as f:
            for kind, text in (("started", "Go."), ("text", "I read the bake."), ("tool", "Read: src/bake.py"), ("message", "Why twice?"), ("text", "**2 passes** call <it>.")):
                f.write(json.dumps({"at": producer.stamp(), "kind": kind, "text": text}) + "\n")
        # No pane waits on GitHub (docs/DECISIONS.md:51): the pull request is read in the background, and the pane says it is not read yet.
        workspace.PULLS.clear()
        reader = lambda *words: [{"number": 30, "isDraft": False, "state": "MERGED", "url": "https://github.com/o/beam/pull/30"}]
        later = []
        pane = workspace.session("s-2", reader=reader, starter=later.append)
        self.assertEqual((pane["title"], pane["project"], pane["branch"], pane["mark"], pane["live"]), ("Beam: #12 Old work", "Beam", "group-12", "done", False))
        self.assertEqual((pane["pull"], pane["pull_read"], len(later)), (None, False, 1))
        later[0]()
        pane = workspace.session("s-2", reader=reader, starter=later.append)
        self.assertEqual((pane["pull"]["number"], pane["pull_read"], len(later)), (30, True, 1))
        self.assertEqual([step["kind"] for step in pane["steps"]], ["started", "text", "tool", "message", "text"])
        # Known bad: until this change a session's words showed their markdown as typed, **asterisks** and all, beside the master chat's rendered
        # answers. What the session wrote is rendered, its own markup escaped; JP's message and the tool steps stay plain.
        self.assertIn("<strong>2 passes</strong> call &lt;it&gt;.", pane["steps"][4]["html"])
        self.assertNotIn("html", pane["steps"][3])
        self.assertIsNone(workspace.session("no-such-id"))


class CompanyCase(Case):
    def test_known_bad_the_company_view_shows_the_studio_overview_jp_chose(self):
        # Issue 128 (JP, 2026-12-10, docs/DECISIONS.md, "Studio overview (Recommended)"). Known bad: until issue 128 the window had no view of the
        # company itself.
        def gh(*words):
            if words[:2] == ("api", "orgs/orrerium-studios"):
                return {"login": "orrerium-studios", "name": "Orrerium Studios"}
            if words[:2] == ("search", "issues"):
                return [{"number": 4, "title": "Decide the moth", "repository": {"nameWithOwner": "o/beam"}}]
            return None
        producer_store.ask_for_session(producer.store(), "s-4", "Beam: #16 A question", "Which lane?", ["A"], producer.stamp())
        producer.write_atomic(producer.POLL, json.dumps({"polled": producer.stamp()}))
        self.addCleanup(setattr, company.report, "owner_login", company.report.owner_login)
        company.report.owner_login = lambda: "kindaginga"
        seen = company.overview(lister=ISSUES.get, slug_of=lambda folder: "o/" + os.path.basename(folder).lower(), reader=gh)
        self.assertEqual(seen["organization"], {"login": "orrerium-studios", "name": "Orrerium Studios", "read": True})
        types = {t["type"]: [(p["name"], p["active"]) for p in t["projects"]] for t in seen["types"]}
        self.assertEqual(types, {"Games": [("Beam", True), ("SlowLight", False)], "Studio": [("StudioPolicy", True), ("Artemis", True)]})
        beam = next(p for t in seen["types"] for p in t["projects"] if p["name"] == "Beam")
        self.assertEqual((beam["open"], beam["bugs"], beam["progress"], beam["ready"]), (2, 1, [15], 1))
        artemis = next(p for t in seen["types"] for p in t["projects"] if p["name"] == "Artemis")
        self.assertFalse(artemis["read"], "a project GitHub could not be read for says so")
        self.assertEqual([q["question"] for q in seen["waiting"]["questions"]], ["Which lane?"])
        self.assertEqual(seen["waiting"]["issues"], [{"repo": "o/beam", "number": 4, "title": "Decide the moth"}])
        self.assertTrue(seen["health"]["functioning"])
        self.assertEqual(set(seen["usage"]), {"runs", "runs_usd", "session_turns", "session_usd"})
        # The control: a pass older than the age at which the service counts as not functioning is shown as not functioning.
        old = producer.now() - datetime.timedelta(minutes=company.report.SPEC["poll_stale_minutes"] + 1)
        producer.write_atomic(producer.POLL, json.dumps({"polled": producer.stamp(old)}))
        self.assertFalse(company.health(producer.now())["functioning"])
        # GitHub unreadable: the organization's login stands for its name, and nothing is made up.
        self.assertEqual(company.organization(lambda *words: None), {"login": "orrerium-studios", "name": "orrerium-studios", "read": False})


if __name__ == "__main__":
    unittest.main(verbosity=1)
