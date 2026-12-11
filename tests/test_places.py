import datetime
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

# Usage: py -3.13 tests/test_places.py
# Portfolio, Studio and a project's page (issue 140; JP, 2026-12-10, docs/DECISIONS.md:51): no view waits on GitHub. The last merge is read from
# the local checkout, what lives only on GitHub from the snapshot, and a stale snapshot is refreshed in the background (RFC 5861).
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from artemis import company, coordinator, places, producer, projects, report, supervisor, workspace

LEDGER = {"started": [{"session_id": "s-1", "repo": "o/beam", "issues": [15], "title": "Beam: #15 A crash", "branch": "group-15", "state": "running"},
                      {"session_id": "s-2", "repo": "o/user-folder", "issues": [3], "title": "UserFolder: #3 Hooks", "branch": "group-3", "state": "blocked", "blocked": "waits"}]}
# The snapshot as the service's refresh keeps it: what GitHub alone holds of each repository.
HELD = {"o/beam": {"issues": [{"number": 15, "title": "A crash", "labels": ["bug", "in progress"]}, {"number": 16, "title": "Moths", "labels": ["do"]}],
                   "pulls": [{"number": 20, "title": "Fix the crash", "isDraft": True, "url": "u"}], "check": {"conclusion": "success", "status": "completed", "workflowName": "CI"},
                   "release": {"tagName": "v0.4.0", "publishedAt": "2026-12-09T10:00:00Z"}},
        "o/artemis": {"issues": [], "pulls": [], "check": None, "release": None}}


def git(folder, *words):
    subprocess.run(["git", "-C", folder, *words], check=True, capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


class Case(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.patch(producer, "DATA", self.root)
        self.patch(producer, "POLL", os.path.join(self.root, "poll.json"))
        self.orrery = os.path.join(self.root, "Orrery")
        self.beam, self.artemis = os.path.join(self.orrery, "Games", "Beam"), os.path.join(self.orrery, "Studio", "Artemis")
        for folder, title in ((self.beam, "Light the moth (#19)"), (self.artemis, "Window draft 4 (#134)")):
            os.makedirs(folder)
            git(folder, "init", "-q", "-b", report.BASE)
            git(folder, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--allow-empty", "-m", title)
        catalog = [{"name": "Beam", "folder": self.beam, "active": True}, {"name": "Artemis", "folder": self.artemis, "active": True}]
        self.patch(projects, "catalog", lambda repos=None, parked=None: [dict(one) for one in catalog])
        self.patch(workspace, "slug_of", lambda folder: "o/" + os.path.basename(folder).lower() if folder else None)
        self.patch(coordinator, "read_ledger", lambda: json.loads(json.dumps(LEDGER)))
        self.patch(projects, "section", lambda name, text=None: "")
        places.MERGES.clear()
        # Every way to GitHub records the call: a view that makes 1 fails the test.
        self.github = []
        self.patch(producer, "gh_json", lambda *words, **given: self.github.append(("gh_json",) + words))
        self.patch(supervisor, "open_issues", lambda slug, *rest, **given: self.github.append(("open_issues", slug)))
        self.patch(company, "waiting", lambda *words, **given: self.github.append(("waiting",)) or {"issues": []})
        real_run = subprocess.run

        def run(command, *words, **given):
            if command and os.path.basename(str(command[0])).lower() in ("gh", "gh.exe"):
                self.github.append(("gh",) + tuple(command[1:]))
            return real_run(command, *words, **given)
        self.patch(subprocess, "run", run)
        self.started = []

    def patch(self, owner, name, value):
        self.addCleanup(setattr, owner, name, getattr(owner, name))
        setattr(owner, name, value)

    def keep(self, age_minutes=0):
        producer.save(places.SNAPSHOT, {"at": producer.stamp(producer.now() - datetime.timedelta(minutes=age_minutes)), "repos": HELD, "decisions": {"o/beam": 2}})

    def timed(self, view, *words):
        started = time.monotonic()
        found = view(*words, starter=lambda: self.started.append(view.__name__))
        return found, time.monotonic() - started


class PlacesCase(Case):
    def test_known_bad_no_view_calls_github_while_it_opens_and_each_opens_in_under_a_second(self):
        # Known bad: until issue 140 the Company view read GitHub for every repository while JP waited (29 seconds for Portfolio on his records).
        self.keep()
        shown, took = self.timed(places.portfolio)
        self.assertLess(took, 1.0)
        beam = shown["projects"][0]
        self.assertEqual((beam["name"], beam["type"], beam["merged"]["title"]), ("Beam", "Game", "Light the moth (#19)"))
        self.assertEqual((beam["progress"], beam["ready"], beam["decisions"], beam["working"]), ([{"number": 15, "title": "A crash"}], 1, 2, 1))
        self.assertEqual(beam["check"]["conclusion"], "success")
        studio, took = self.timed(places.studio)
        self.assertLess(took, 1.0)
        page, took = self.timed(places.page, "Beam")
        self.assertLess(took, 1.0)
        self.assertEqual((page["place"], page["sessions"], page["release"]["tagName"]), ("Portfolio", 1, "v0.4.0"))
        self.assertEqual(self.github, [], "a view called GitHub while it opened")
        self.assertEqual(self.started, [], "a fresh snapshot was refreshed again")

    def test_a_stale_or_missing_snapshot_is_refreshed_in_the_background_and_the_view_opens_with_what_it_has(self):
        # RFC 5861, stale-while-revalidate: the view answers at once and asks for a refresh it does not wait on.
        shown, took = self.timed(places.portfolio)
        self.assertLess(took, 1.0)
        self.assertEqual((shown["read_at"], shown["projects"][0]["progress"], shown["projects"][0]["merged"]["title"]), (None, None, "Light the moth (#19)"))
        self.keep(age_minutes=places.SPEC["refresh_minutes"] + 1)
        self.timed(places.studio)
        self.assertEqual(self.started, ["portfolio", "studio"])
        self.assertEqual(self.github, [])

    def test_studio_repositories_stay_apart_from_the_portfolio(self):
        # JP, 2026-12-10, docs/DECISIONS.md:46: the studio's own repositories have their own place, apart from his portfolio; a studio repository
        # outside the project roots, which only the ledger names, is placed by its name.
        self.keep()
        self.assertEqual([one["name"] for one in places.portfolio(starter=lambda: None)["projects"]], ["Beam"])
        studio = places.studio(starter=lambda: None)["repositories"]
        self.assertEqual([(one["name"], one["blocked"]) for one in studio], [("Artemis", 0), ("user-folder", 1)])
        self.assertIsNone(places.page("Nowhere", starter=lambda: None))

    def test_known_bad_a_checkouts_last_merge_past_its_keep_time_is_shown_as_read_and_read_again_in_the_background(self):
        # Known bad: until this change a view that found a last merge older than git_keep_seconds ran git for every checkout while JP waited.
        first = places.last_merge(self.beam)
        self.assertEqual(first["title"], "Light the moth (#19)")
        git(self.beam, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--allow-empty", "-m", "Bake once (#20)")
        moment, held = places.MERGES[self.beam]
        places.MERGES[self.beam] = (moment - places.SPEC["git_keep_seconds"] - 1, held)
        asked = []
        self.assertEqual(places.last_merge(self.beam, starter=lambda: asked.append(1))["title"], "Light the moth (#19)", "the view waited on git")
        self.assertEqual(asked, [1])
        self.assertEqual(places.last_merge(self.beam, starter=lambda: asked.append(2))["title"], "Light the moth (#19)")
        self.assertEqual(asked, [1], "a 2nd read is asked for while the 1st runs")
        places.merge_again(self.beam)
        self.assertEqual(places.last_merge(self.beam)["title"], "Bake once (#20)")

    def test_known_bad_a_merge_shows_its_pull_requests_title_and_number(self):
        # Known bad: on JP's records the last merge read "Merge pull request #234 from orrerium-studios/group-229", git's subject of GitHub's merge.
        who = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
        git(self.beam, "checkout", "-q", "-b", "group-229")
        git(self.beam, *who, "commit", "-q", "--allow-empty", "-m", "Bake once")
        git(self.beam, "checkout", "-q", report.BASE)
        git(self.beam, *who, "merge", "-q", "--no-ff", "group-229", "-m", "Merge pull request #234 from orrerium-studios/group-229", "-m", "Bake each light once")
        self.assertEqual(places.read_merge(self.beam)["title"], "Bake each light once (#234)")
        # The control: a commit that is not GitHub's merge keeps its own subject.
        self.assertEqual(places.read_merge(self.artemis)["title"], "Window draft 4 (#134)")

    def test_the_warm_up_reads_each_checkout_so_the_first_view_does_not_wait_on_git(self):
        places.warm()
        self.assertEqual(sorted(places.MERGES), sorted([self.beam, self.artemis]))
        self.keep()
        reads = []
        self.patch(places, "read_merge", lambda folder: reads.append(folder))
        places.portfolio(starter=lambda: None)
        self.assertEqual(reads, [])

    def test_known_bad_the_refresh_runs_in_a_process_of_its_own_one_at_a_time_and_is_journaled(self):
        # Known bad: on a thread of the service the refresh held its interpreter lock, and a view opened during it on JP's records took 2.3 seconds.
        class Child:
            pid, done = 4242, None

            def poll(self):
                return self.done
        started = []

        def opener(command, **given):
            started.append((command, given["creationflags"]))
            return Child()
        self.addCleanup(places.CHILD.clear)
        self.assertTrue(places.refresh_apart(opener))
        self.assertEqual(started, [([sys.executable, "-m", "artemis", "places"], getattr(subprocess, "CREATE_NO_WINDOW", 0))])
        self.assertFalse(places.refresh_apart(opener), "a 2nd refresh started while the 1st runs")
        places.CHILD["process"].done = 0
        self.assertTrue(places.refresh_apart(opener))
        self.assertEqual([entry["pid"] for entry in producer.journal_tail(10) if entry["kind"] == "places refresh started"], [4242, 4242])
        # A view that finds the snapshot stale asks for it by the same way, and opens at once.
        self.keep(age_minutes=places.SPEC["refresh_minutes"] + 1)
        places.CHILD["process"].done = 0
        asked = []
        self.patch(places, "refresh_apart", lambda: asked.append(1))
        places.portfolio()
        self.assertEqual(asked, [1])

    def test_the_places_command_refreshes_the_snapshot(self):
        producer.main(["places"])
        self.assertEqual(sorted(places.snapshot()["repos"]), ["o/artemis", "o/beam", "o/user-folder"])

    def test_a_refresh_reads_github_once_per_repository_and_keeps_the_snapshot(self):
        # The service's poll, not a view, reads GitHub; what it reads is the snapshot the views open with, and when it was read.
        found = places.refresh()
        self.assertEqual(sorted(found["repos"]), ["o/artemis", "o/beam", "o/user-folder"])
        self.assertEqual(sum(1 for call in self.github if call[0] == "open_issues"), 3)
        self.assertEqual(places.snapshot()["at"], producer.load(places.READ_AT, None))


if __name__ == "__main__":
    unittest.main()
