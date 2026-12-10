import datetime
import os
import sys
import tempfile
import unittest

# Usage: py -3.13 tests/test_supervisor.py
# Artemis's supervisor (issue 88) in a data folder of its own, with stand-ins for GitHub, open_steps.py, the sessions and the PC, so no test starts a session.
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from artemis import coordinator, producer, sessions, supervisor
from studio_jobs import jobs

REPOS = ["C:/s/StudioPolicy", "C:/s/Beam", "C:/s/ProtoZoa"]


def issue(number, *tags, title="Work"):
    return {"number": number, "title": title, "labels": [{"name": tag} for tag in tags], "milestone": None}


class Live:
    # A session as the supervisor reads it: only its state.
    def __init__(self, state="working"):
        self.state = state


class Running:
    # The sessions Artemis runs, as the supervisor uses them: the live ones, the usage limit and the resume of 1 session.
    def __init__(self):
        self.live, self.resumed, self.hit = {}, [], None

    def limit_hit(self):
        hit, self.hit = self.hit, None
        return (True, hit) if hit is not None else (False, None)

    def resume(self, entry):
        self.resumed.append(entry["session_id"])
        self.live[entry["session_id"]] = Live()


class Case(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.patch(producer, "DATA", self.root)
        self.patch(jobs, "github_slug", lambda repo: "orrerium-studios/" + os.path.basename(repo))
        self.patch(supervisor, "started_elsewhere", lambda: set())
        self.awake = []
        self.patch(supervisor, "keep_awake", self.awake.append)
        self.running, self.started, self.load = Running(), [], 10
        self.issues = {"orrerium-studios/" + os.path.basename(repo): [] for repo in REPOS}
        self.ready = {}

    def patch(self, owner, name, value):
        self.addCleanup(setattr, owner, name, getattr(owner, name))
        setattr(owner, name, value)

    def start(self, repo, slug, group):
        # Records the session as coordinator.record_and_launch does, and makes it live.
        entry = {"session_id": f"id-{len(self.started) + 1}", "repo": slug, "issues": [number for number, _ in group], "title": f"{slug}: #{group[0][0]}", "folder": repo, "branch": "b", "sdk": True, "state": "running"}
        held = coordinator.read_ledger()
        held["started"].append(entry)
        coordinator.write_ledger(held)
        self.running.live[entry["session_id"]] = Live()
        self.started.append((slug, entry["issues"]))
        return entry

    def supervise(self):
        return supervisor.supervise(REPOS, self.running, lambda slug: self.issues.get(slug), lambda repo, slug: self.ready.get(slug, []), self.start, lambda: self.load)


class StartCase(Case):
    def test_known_bad_ready_work_starts_with_no_merge(self):
        # Known bad: from 2026-12-09 22:00 to 2026-12-10 10:00 the coordinator ran 16 passes and started 0 sessions, as it started one only after a merge.
        self.ready["orrerium-studios/StudioPolicy"] = [(311, "Fix the guard")]
        self.supervise()
        self.assertEqual(self.started, [("orrerium-studios/StudioPolicy", [311])])
        self.assertEqual([one["kind"] for one in producer.journal_tail(5)], ["supervise"])

    def test_beam_goes_first_and_the_limit_rises_by_1_while_ready_work_waits(self):
        for slug in self.issues:
            self.ready[slug] = [(1, "Work")]
        self.supervise()
        self.assertEqual(self.started, [("orrerium-studios/Beam", [1])])
        self.assertEqual(coordinator.read_ledger()["limit"]["value"], 2)
        self.supervise()
        self.assertEqual([slug for slug, _ in self.started], ["orrerium-studios/Beam", "orrerium-studios/StudioPolicy"])

    def test_a_repository_whose_group_runs_starts_no_second_group(self):
        self.ready["orrerium-studios/Beam"] = [(1, "Work")]
        self.supervise()
        self.ready["orrerium-studios/Beam"] = [(2, "Next")]
        self.supervise()
        self.assertEqual(self.started, [("orrerium-studios/Beam", [1])])

    def test_a_group_another_session_holds_is_passed_over_and_a_found_issue_is_not(self):
        self.issues["orrerium-studios/Beam"] = [issue(5, "in progress", "do")]
        self.issues["orrerium-studios/StudioPolicy"] = [issue(6, "in progress", "found")]
        self.ready["orrerium-studios/Beam"] = [(7, "Work")]
        self.ready["orrerium-studios/StudioPolicy"] = [(8, "Work")]
        done = self.supervise()
        self.assertEqual(self.started, [("orrerium-studios/StudioPolicy", [8])])
        self.assertIn({"repo": "orrerium-studios/Beam", "did": "passed over", "why": "group #5 is in progress in another session (C27)"}, done)

    def test_a_handed_off_issue_starts_when_no_group_is_ready_unless_a_session_started_it(self):
        self.issues["orrerium-studios/Beam"] = [issue(9, "handed off", "found", "do")]
        self.issues["orrerium-studios/ProtoZoa"] = [issue(10, "handed off", "found", "do")]
        self.patch(supervisor, "started_elsewhere", lambda: {("orrerium-studios/protozoa", 10)})
        coordinator.write_ledger({"limit": {"value": 3}})
        self.supervise()
        self.assertEqual(self.started, [("orrerium-studios/Beam", [9])])

    def test_a_start_that_fails_leaves_the_others_going(self):
        self.ready = {"orrerium-studios/Beam": [(1, "Work")], "orrerium-studios/StudioPolicy": [(2, "Work")]}
        coordinator.write_ledger({"limit": {"value": 3}})
        real = self.start

        def start(repo, slug, group):
            if slug.endswith("Beam"):
                raise RuntimeError("worktree add failed")
            return real(repo, slug, group)
        self.start = start
        done = self.supervise()
        self.assertEqual(self.started, [("orrerium-studios/StudioPolicy", [2])])
        self.assertEqual(done[0]["did"], "start failed")


class RestartCase(Case):
    def test_known_bad_a_session_a_restart_ended_resumes_under_its_id(self):
        # Known bad: Artemis kept its sessions in memory only, so a restart lost each one (T2).
        coordinator.write_ledger({"started": [
            {"session_id": "a", "repo": "orrerium-studios/Beam", "issues": [4], "title": "Beam: #4 Work", "folder": "C:/w", "sdk": True, "state": "running"},
            {"session_id": "b", "repo": "orrerium-studios/ProtoZoa", "issues": [5], "title": "ProtoZoa: #5 Work", "folder": "C:/v", "sdk": True, "state": "running"},
            {"session_id": "c", "repo": "orrerium-studios/StudioPolicy", "issues": [6], "title": "StudioPolicy: #6 Work", "folder": "C:/u"},
        ]})
        self.issues["orrerium-studios/Beam"] = [issue(4, "in progress", "do")]
        self.issues["orrerium-studios/ProtoZoa"] = []
        done = self.supervise()
        self.assertEqual(self.running.resumed, ["a"])
        states = {entry["session_id"]: entry.get("state") for entry in coordinator.read_ledger()["started"]}
        self.assertEqual(states, {"a": "running", "b": "done", "c": None})
        self.assertIn("resumed", [one["did"] for one in done])

    def test_a_stopped_session_of_its_own_holds_its_repository_for_follow_through(self):
        coordinator.write_ledger({"started": [{"session_id": "a", "repo": "orrerium-studios/Beam", "issues": [4], "title": "Beam: #4 Work", "folder": "C:/w", "sdk": True, "state": "running"}]})
        self.running.live["a"] = Live("failed")
        self.ready["orrerium-studios/Beam"] = [(7, "Work")]
        self.supervise()
        self.assertEqual(self.started, [])


class LimitCase(Case):
    def test_the_usage_limit_halves_the_limit_and_holds_every_start_until_its_reset(self):
        coordinator.write_ledger({"limit": {"value": 4}})
        reset = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=2)
        self.running.hit = reset
        self.ready["orrerium-studios/Beam"] = [(1, "Work")]
        done = self.supervise()
        limit = coordinator.read_ledger()["limit"]
        self.assertEqual((limit["value"], limit["hold_until"]), (2, supervisor.stamp(reset)))
        self.assertEqual(self.started, [])
        self.assertEqual(done[-1]["did"], "held")

    def test_with_no_reset_named_the_hold_follows_the_backoff(self):
        self.running.hit = None
        self.running.limited = None
        coordinator.write_ledger({"limit": {"value": 1, "hits": 1}})
        before = datetime.datetime.now(datetime.timezone.utc)
        self.running.hit = False
        self.running.limit_hit = lambda: (True, None)
        self.supervise()
        hold = datetime.datetime.strptime(coordinator.read_ledger()["limit"]["hold_until"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
        self.assertAlmostEqual((hold - before).total_seconds() / 60, supervisor.SPEC["backoff_minutes"][2], delta=1)

    def test_a_hold_whose_time_passed_ends(self):
        coordinator.write_ledger({"limit": {"value": 1, "hits": 2, "hold_until": "2000-01-01T00:00:00Z"}})
        self.ready["orrerium-studios/Beam"] = [(1, "Work")]
        self.supervise()
        self.assertEqual(self.started, [("orrerium-studios/Beam", [1])])

    def test_memory_short_halves_the_limit(self):
        coordinator.write_ledger({"limit": {"value": 4}})
        self.load = supervisor.SPEC["memory_load_max"]
        self.supervise()
        self.assertEqual(coordinator.read_ledger()["limit"]["value"], 2)

    def test_the_limit_never_falls_under_1_or_rises_over_the_repositories(self):
        self.assertEqual(supervisor.adapt({"value": 1}, "short", False, 3)["value"], 1)
        self.assertEqual(supervisor.adapt({"value": 3}, "", True, 3)["value"], 3)


class AwakeCase(Case):
    def test_the_pc_stays_awake_while_a_session_runs_and_may_sleep_when_none_does(self):
        self.supervise()
        self.ready["orrerium-studios/Beam"] = [(1, "Work")]
        self.supervise()
        self.assertEqual(self.awake, [False, True])


class ResetCase(unittest.TestCase):
    def test_the_reset_a_usage_limit_message_names_is_read_in_local_time(self):
        moment = sessions.reset_time("Usage limit reached. Your limit resets 3am (America/Denver).")
        local = moment.astimezone()
        self.assertEqual((local.hour, local.minute), (3, 0))
        self.assertGreater(moment, datetime.datetime.now(datetime.timezone.utc))
        self.assertEqual(sessions.reset_time("limit will reset at 3:30 pm").astimezone().strftime("%H:%M"), "15:30")
        self.assertIsNone(sessions.reset_time("The tests failed."))
        self.assertTrue(sessions.USAGE_LIMIT.search("You've hit your usage limit"))
        self.assertFalse(sessions.USAGE_LIMIT.search("2 tests failed"))


if __name__ == "__main__":
    unittest.main()
