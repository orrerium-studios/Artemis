import datetime
import os
import re
import sys
import tempfile
import unittest

# Usage: py -3.13 tests/test_supervisor.py
# Artemis's supervisor (issue 88) in a data folder of its own, with stand-ins for GitHub, open_steps.py, the sessions and the PC, so no test starts a session.
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from artemis import coordinator, knowledge, planner, producer, producer_store, sessions, supervisor
from studio_jobs import jobs

REPOS = ["C:/s/StudioPolicy", "C:/s/Beam", "C:/s/ProtoZoa"]
# The real hold on the PC's sleep, which every pass of these tests replaces with a stand-in.
KEEP_AWAKE = supervisor.keep_awake
# The real read of the starts other sessions recorded, which every pass of these tests replaces with a stand-in.
STARTED_ELSEWHERE = supervisor.started_elsewhere


def issue(number, *tags, title="Work"):
    return {"number": number, "title": title, "labels": [{"name": tag} for tag in tags], "milestone": None}


class Live:
    # A session as the supervisor reads it: its state and its steps.
    def __init__(self, state="working", said=None):
        self.state = state
        self.steps = [{"kind": "turn ended", "text": said}] if said is not None else []


class Running:
    # The sessions Artemis runs, as the supervisor uses them: the live ones, the usage limit and the resume of 1 session.
    def __init__(self):
        self.live, self.resumed, self.hit, self.sent, self.stopped = {}, [], None, [], []
        # The sessions a live process still runs, with the reason Sessions.held gives (issue 172).
        self.holding = {}

    def held(self, session_id):
        return self.holding.get(session_id)

    def send(self, session_id, text):
        self.sent.append((session_id, text))
        self.live[session_id].state = "working"

    def stop(self, session_id):
        self.stopped.append(session_id)
        self.live[session_id].state = "stopped"

    def limit_hit(self):
        hit, self.hit = self.hit, None
        return (True, hit) if hit is not None else (False, None)

    def resume(self, entry, why=None, words=None):
        self.resumed.append(entry["session_id"])
        self.why, self.words = why, words
        self.live[entry["session_id"]] = Live()

    def archive(self, session_id, why):
        # Archives a live session as Sessions.archive does; False when none runs by that id.
        if session_id not in self.live:
            return False
        self.live[session_id].state = "archived"
        self.live[session_id].held_as = "archived"
        return True


# Why a start waits behind the session started just before it in the same pass (issue 245).
SETTLING = "a session started or resumed 0 seconds ago, and the processors' average over 60 seconds does not show its load yet"


class Case(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.patch(producer, "DATA", self.root)
        self.patch(jobs, "github_slug", lambda repo: "orrerium-studios/" + os.path.basename(repo))
        self.patch(supervisor, "started_elsewhere", lambda since=None: set())
        # The parked repositories' names, which StudioOperations' studio_audit.json lists as routine.parked (issue 194).
        self.parked = set()
        self.patch(supervisor, "parked_names", lambda: self.parked)
        # The open handed-off issues of the organization as GitHub's search gives them, as (slug, number, title, labels) (issue 181).
        self.search = []
        # No test pass builds a real knowledge index, which reads GitHub.
        self.patch(knowledge, "start_if_due", lambda: None)
        # No test pass starts a real night of forward planning.
        self.patch(planner, "start_if_due", lambda moment=None: None)
        self.awake = []
        self.patch(supervisor, "keep_awake", self.awake.append)
        self.running, self.started, self.load = Running(), [], 10
        self.issues = {"orrerium-studios/" + os.path.basename(repo): [] for repo in REPOS}
        self.ready, self.pulls = {}, {}
        # GitHub's state of 1 issue or pull request: open when the open-issue list holds it or it is an open pull request of self.open_pulls, unread when its repository is.
        self.open_pulls = {}
        self.patch(supervisor, "item_state", lambda slug, number: None if self.issues.get(slug) is None else "open" if number in {one["number"] for one in self.issues[slug]} or number in self.open_pulls.get(slug, ()) else "closed")
        # The titles of the session program's live processes, the groups given a session under their claim, and the names StudioPolicy's settings
        # give a project and a group milestone (issue 163).
        self.names, self.adopted, self.cpu = [], [], 10
        # The supervisor's clock, which each pass of a case moves on by the 5 minutes between passes, so the session started in 1 pass
        # holds no start of the next; within 1 pass it stands still, as the 60 seconds after a start have not passed (issue 245).
        self.clock = 0.0
        self.patch(supervisor, "CLOCK", lambda: self.clock)
        self.patch(supervisor, "SETTLE", {"at": None})
        self.patch(supervisor, "memory_load", lambda: self.load)
        self.patch(coordinator, "project_name", lambda slug: slug.split("/")[-1])
        self.patch(coordinator, "group_pattern", lambda: re.compile(r"Group #\d+"))
        self.patch(sessions, "transcript", lambda folder, session_id: session_id in self.transcripts)
        self.transcripts = set()
        # The session program's records of its live processes: a folder of the case's own, empty, so no session running on this PC holds an issue here (issue 212).
        os.makedirs(os.path.join(self.root, "records"))
        self.patch(sessions, "RECORDS", os.path.join(self.root, "records"))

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

    def adopt(self, repo, slug, issues, milestone=None):
        # Records the session as coordinator.start_claimed does, titled as C129 sets, and makes it live.
        entry = {"session_id": f"new-{len(self.adopted) + 1}", "repo": slug, "issues": [number for number, _ in issues], "title": coordinator.title(slug, issues, milestone), "folder": repo, "branch": "b", "sdk": True, "state": "running", "adopted": True}
        held = coordinator.read_ledger()
        held["started"].append(entry)
        coordinator.write_ledger(held)
        self.running.live[entry["session_id"]] = Live()
        self.adopted.append((slug, entry["issues"], entry["title"]))
        return entry

    def supervise(self, repos=REPOS):
        self.clock += 300
        return supervisor.supervise(repos, self.running, lambda slug: self.issues.get(slug), self.next_of, self.start, lambda: self.load, self.pull,
                                    lambda owner: self.search, self.adopt, lambda: self.names, lambda: self.cpu)

    def next_of(self, repo, slug):
        # The Ready group open_steps.py next names for the repository, from self.ready; an exception kept there is raised, as a run that times out or fails raises (issue 226).
        found = self.ready.get(slug, [])
        if isinstance(found, Exception):
            raise found
        return found

    def pull(self, slug, branch, issues=()):
        # The pull request of the branch, or else 1 that closes an issue of the group, kept in self.pulls under "closes #<number>" (issue 121).
        return self.pulls.get(branch) or next((self.pulls[f"closes #{n}"] for n in issues if f"closes #{n}" in self.pulls), None)


class StartCase(Case):
    def test_known_bad_ready_work_starts_with_no_merge(self):
        # Known bad: from 2026-12-09 22:00 to 2026-12-10 10:00 the coordinator ran 16 passes and started 0 sessions, as it started one only after a merge.
        self.ready["orrerium-studios/StudioPolicy"] = [(311, "Fix the guard")]
        self.supervise()
        self.assertEqual(self.started, [("orrerium-studios/StudioPolicy", [311])])
        # Each repository's run of open_steps.py next is journaled with its time (issue 226), then the pass's entry.
        self.assertEqual([one["kind"] for one in producer.journal_tail(5)], ["next", "next", "next", "supervise"])

    def test_known_bad_beam_goes_first_and_1_session_starts_on_1_measurement(self):
        # Known bad (issue 245): every start of 1 pass ran on 1 measurement of the processors, taken before any of them, so 13 sessions ran at
        # once on 2026-12-11 and the PC stayed at 96.3% to 100%. The next start waits until the average shows the session started before it.
        for slug in self.issues:
            self.ready[slug] = [(1, "Work")]
        done = self.supervise()
        self.assertEqual(self.started, [("orrerium-studios/Beam", [1])])
        self.assertIn({"repo": "orrerium-studios/StudioPolicy", "did": "held", "why": SETTLING}, done)
        # No count of sessions is kept as a limit (StudioPolicy docs/DECISIONS.md:239).
        self.assertNotIn("value", coordinator.read_ledger()["limit"])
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
        # The sessions that hold them run in processes of the session program that Artemis did not start (issue 163).
        self.names = ["Beam: #5 Work", "StudioPolicy: #6 Work"]
        done = self.supervise()
        self.assertEqual(self.started, [("orrerium-studios/StudioPolicy", [8])])
        self.assertEqual(self.adopted, [])
        self.assertIn({"repo": "orrerium-studios/Beam", "did": "passed over", "why": "group #5 is in progress in another session (C27)"}, done)

    def test_a_handed_off_issue_starts_unless_a_session_started_it_in_the_grace_period(self):
        self.issues["orrerium-studios/Beam"] = [issue(9, "handed off", "found", "do")]
        self.issues["orrerium-studios/ProtoZoa"] = [issue(10, "handed off", "found", "do")]
        self.patch(supervisor, "started_elsewhere", lambda since=None: {("orrerium-studios/protozoa", 10)})
        coordinator.write_ledger({"limit": {"value": 3}})
        self.supervise()
        self.assertEqual(self.started, [("orrerium-studios/Beam", [9])])

    def test_only_a_start_recorded_in_the_grace_period_holds_a_handed_off_issue(self):
        # Issue 181: a start another session recorded whose session never claimed its issue held it from Artemis forever.
        folder = os.path.join(self.root, "local")
        os.makedirs(os.path.join(folder, "OrreriumStudios", "sessions"))
        with open(os.path.join(folder, "OrreriumStudios", "sessions", "started.jsonl"), "w", encoding="utf-8") as f:
            f.write('{"started": "2026-12-10T22:00:00+00:00", "repo": "orrerium-studios/Beam", "issue": 1}\n')
            f.write('{"started": "2026-12-10T23:00:00+00:00", "repo": "orrerium-studios/Beam", "issue": 2}\n')
            f.write('{"assigned": "2026-12-10T23:10:00+00:00", "repo": "orrerium-studios/Beam", "issue": 3}\nnot json\n')
        self.patch(os, "environ", {**os.environ, "LOCALAPPDATA": folder})
        since = datetime.datetime(2026, 12, 10, 22, 30, tzinfo=datetime.timezone.utc)
        self.assertEqual(STARTED_ELSEWHERE(since), {("orrerium-studios/beam", 2)})
        self.assertEqual(STARTED_ELSEWHERE(), {("orrerium-studios/beam", 1), ("orrerium-studios/beam", 2), ("orrerium-studios/beam", 3)})

    def test_known_bad_a_handed_off_blocker_starts_ahead_of_other_work_and_beside_a_group_in_progress(self):
        # Known bad: on 2026-12-10 Artemis #162 blocked the session of #74, which held Artemis's 1 group in progress, so #162 was never started
        # and the session waited forever (issue 181). The blocker starts first, then a defect, then the rest, then the Ready group.
        coordinator.write_ledger({"limit": {"value": 1}, "started": [{"session_id": "b", "repo": "orrerium-studios/Beam", "issues": [74], "title": "Beam: #74 Work", "folder": "C:/b",
                                                                      "branch": "group-74", "sdk": True, "state": "blocked", "blocked": "orrerium-studios/Beam#162", "blocked_on": [["orrerium-studios/Beam", 162]]}]})
        self.issues["orrerium-studios/Beam"] = [issue(74, "in progress", "do"), issue(162, "handed off", "found", "do")]
        self.issues["orrerium-studios/StudioPolicy"] = [issue(30, "handed off", "found", "do")]
        self.issues["orrerium-studios/ProtoZoa"] = [issue(20, "handed off", "found", "do", "bug")]
        self.ready["orrerium-studios/StudioPolicy"] = [(31, "Work")]
        done = self.supervise()
        self.assertEqual(self.started, [("orrerium-studios/Beam", [162])])
        # Each later one waits for the average to show the session before it, and starts 1 a pass in the same order (issue 245).
        self.assertIn({"repo": "orrerium-studios/ProtoZoa", "did": "held", "issues": [20], "why": SETTLING}, done)
        self.assertTrue(coordinator.read_ledger()["started"][1]["handed_off"])
        for _ in range(3):
            self.supervise()
        self.assertEqual(self.started, [("orrerium-studios/Beam", [162]), ("orrerium-studios/ProtoZoa", [20]), ("orrerium-studios/StudioPolicy", [30]), ("orrerium-studios/StudioPolicy", [31])])
        self.assertEqual(self.running.resumed, [])

    def test_a_ready_group_that_names_a_handed_off_issue_just_started_does_not_start_it_again(self):
        self.issues["orrerium-studios/Beam"] = [issue(9, "handed off", "found", "do")]
        self.ready["orrerium-studios/Beam"] = [(9, "Work")]
        coordinator.write_ledger({"limit": {"value": 3}})
        done = self.supervise()
        self.assertEqual(self.started, [("orrerium-studios/Beam", [9])])
        self.assertIn({"repo": "orrerium-studios/Beam", "did": "passed over", "why": "#9 of its Ready group is held by a session Artemis started"}, done)

    def test_known_bad_a_handed_off_issue_artemis_cannot_start_becomes_1_question_to_jp(self):
        # Known bad: an issue in a repository the routine does not cover, or whose start was refused, was passed over with no question (issue 181).
        self.issues["orrerium-studios/Beam"] = [issue(9, "handed off", "found", "do", title="Fix the loader")]
        self.search = [("orrerium-studios/Beam", 9, "Fix the loader", {"handed off", "found", "do"}), ("orrerium-studios/SlowLight", 4, "Fix the sky", {"handed off", "found", "do"}),
                       ("orrerium-studios/Starscream", 5, "Claimed", {"handed off", "found", "do", "in progress"})]

        def refused(repo, slug, group):
            raise RuntimeError("Beam is not in the session titles list (C129)")
        self.start = refused
        coordinator.write_ledger({"limit": {"value": 3}})
        first, second = self.supervise(), self.supervise()
        asked = sorted(one["question"] for one in producer.store().questions("open"))
        self.assertEqual(asked, ["Artemis cannot start orrerium-studios/Beam#9 Fix the loader, which a session handed off to it: its start was refused: RuntimeError: Beam is not in the session titles list (C129)",
                                 "Artemis cannot start orrerium-studios/SlowLight#4 Fix the sky, which a session handed off to it: its repository is not one the daily routine covers (C101), so Artemis starts no session for it"])
        self.assertIn({"repo": "orrerium-studios/SlowLight", "did": "asked JP", "issues": [4], "why": "its repository is not one the routine covers"}, first)
        self.assertNotIn("asked JP", [one["did"] for one in second])
        self.assertEqual([one["did"] for one in second if one["repo"].endswith("Beam")], ["start failed"])

    def test_known_bad_a_parked_repositorys_handed_off_issue_waits_with_its_project_and_is_no_question(self):
        # Known bad: on 2026-12-11 00:25 Artemis put questions 56 to 59 to JP, 1 for each of Starscream #3 and #4 and SlowLight #4 and #5, as their
        # repositories are not covered; a parked one's issues wait with its project instead (JP, 2026-12-11, issue 194). A repository neither covered
        # nor parked still raises its question, as the gap C101 names.
        coordinator.write_ledger({"limit": {"value": 3}})
        before = supervisor.ask_not_started("orrerium-studios/Starscream", 3, "Fly", "its repository is not one the daily routine covers (C101), so Artemis starts no session for it")
        self.parked = {"slowlight", "starscream"}
        self.search = [("orrerium-studios/SlowLight", 4, "Fix the sky", {"handed off", "found", "do"}), ("orrerium-studios/SlowLight", 5, "A crash", {"handed off", "found", "do", "bug"}),
                       ("orrerium-studios/Starscream", 3, "Fly", {"handed off", "found", "do"}), ("orrerium-studios/Starscream", 6, "Claimed", {"handed off", "found", "do", "in progress"}),
                       ("orrerium-studios/Elsewhere", 2, "Uncovered", {"handed off", "found", "do"})]
        done = self.supervise()
        self.assertEqual([one["question"] for one in producer.store().questions("open")],
                         ["Artemis cannot start orrerium-studios/Elsewhere#2 Uncovered, which a session handed off to it: its repository is not one the daily routine covers (C101), so Artemis starts no session for it"])
        self.assertEqual(producer_store.asked(producer.store(), before)["status"], "withdrawn")
        self.assertIn({"did": "withdrew", "question": before, "why": "its repository is parked, so its issue waits with its project"}, done)
        self.assertEqual(coordinator.read_ledger()["held"], [["orrerium-studios/slowlight", 4], ["orrerium-studios/slowlight", 5], ["orrerium-studios/starscream", 3]])
        self.assertEqual(self.started, [])
        # A later pass whose search GitHub could not answer keeps the record of the repositories still parked.
        self.search = []
        self.supervise()
        self.assertEqual(len(coordinator.read_ledger()["held"]), 3)

    def test_known_bad_once_a_project_is_active_again_its_held_issues_start_defects_first_at_the_pace_of_every_start(self):
        # Issue 194: when SlowLight leaves routine.parked, its held issues start on the next passes, the defect first, at most adoptions_per_pass in
        # 1 pass and none while the processors are busy; a handed-off issue that never waited with a parked project starts as before.
        coordinator.write_ledger({"limit": {"value": 5}, "held": [["orrerium-studios/slowlight", 4], ["orrerium-studios/slowlight", 5], ["orrerium-studios/starscream", 3]]})
        self.parked = {"starscream"}
        self.issues["orrerium-studios/SlowLight"] = [issue(4, "handed off", "found", "do"), issue(5, "handed off", "found", "do", "bug")]
        self.issues["orrerium-studios/Beam"] = [issue(9, "handed off", "found", "do")]
        repos = REPOS + ["C:/s/SlowLight"]
        self.cpu = 95
        done = self.supervise(repos)
        # Known bad (issue 245): Beam #9 started at 95%, as only a held issue asked the processors' load. The load holds every start.
        self.assertEqual(self.started, [])
        self.assertIn({"repo": "orrerium-studios/Beam", "did": "held", "issues": [9], "why": "the PC's processors are 95% in use, at or over 70%"}, done)
        self.assertIn({"repo": "orrerium-studios/SlowLight", "did": "held", "issues": [5], "why": "the PC's processors are 95% in use, at or over 70%"}, done)
        self.cpu = 10
        done = self.supervise(repos)
        self.assertEqual(self.started, [("orrerium-studios/SlowLight", [5])])
        self.assertEqual([one["did"] for one in done if one.get("issues") == [4]], ["waiting"])
        self.assertEqual(coordinator.read_ledger()["held"], [["orrerium-studios/slowlight", 4], ["orrerium-studios/starscream", 3]])
        self.supervise(repos)
        self.supervise(repos)
        self.assertEqual(sorted(self.started[1:]), [("orrerium-studios/Beam", [9]), ("orrerium-studios/SlowLight", [4])])
        self.assertEqual(coordinator.read_ledger()["held"], [["orrerium-studios/starscream", 3]])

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

    def test_known_bad_a_session_a_live_process_still_runs_is_not_resumed_and_spends_no_attempt(self):
        # Known bad (issue 172): session 5787df25 failed at 21:33:45 while its process 47360 ran on, and follow-through resumed it at 21:35:16 in
        # process 48920, so 1 session ran in 2 processes in 1 worktree.
        coordinator.write_ledger({"started": [
            {"session_id": "a", "repo": "orrerium-studios/Beam", "issues": [4], "title": "Beam: #4 Work", "folder": "C:/w", "sdk": True, "state": "running", "attempts": 1},
            {"session_id": "b", "repo": "orrerium-studios/ProtoZoa", "issues": [5], "title": "ProtoZoa: #5 Work", "folder": "C:/v", "sdk": True, "state": "running"},
        ]})
        self.issues["orrerium-studios/Beam"] = [issue(4, "in progress", "do")]
        self.issues["orrerium-studios/ProtoZoa"] = [issue(5, "in progress", "do")]
        self.running.live["a"] = Live("failed")
        self.running.holding = {"a": "process 47360 still runs it", "b": "process 48920 still runs it"}
        done = self.supervise()
        self.assertEqual(self.running.resumed, [])
        passed = {one["session"]: one["why"] for one in done if one.get("did") == "passed over" and one.get("session")}
        self.assertEqual(passed, {"a": "it is not resumed: process 47360 still runs it", "b": "it is not resumed: process 48920 still runs it"})
        self.assertEqual(coordinator.read_ledger()["started"][0]["attempts"], 1)
        # Once the process has ended, the next passes resume the sessions, 1 on each measurement (issue 245), and count the attempt; the pass
        # that held the failed one spent none.
        self.running.holding = {}
        self.supervise()
        self.assertEqual(self.running.resumed, ["b"])
        self.assertEqual(coordinator.read_ledger()["started"][0]["attempts"], 1)
        self.supervise()
        self.assertEqual(sorted(self.running.resumed), ["a", "b"])
        self.assertEqual(coordinator.read_ledger()["started"][0]["attempts"], 2)

    def test_a_stopped_session_of_its_own_holds_its_repository_for_follow_through(self):
        coordinator.write_ledger({"started": [{"session_id": "a", "repo": "orrerium-studios/Beam", "issues": [4], "title": "Beam: #4 Work", "folder": "C:/w", "sdk": True, "state": "running"}]})
        self.running.live["a"] = Live("failed")
        self.ready["orrerium-studios/Beam"] = [(7, "Work")]
        self.supervise()
        self.assertEqual(self.started, [])


class LimitCase(Case):
    def test_the_usage_limit_holds_every_start_until_its_reset(self):
        coordinator.write_ledger({"limit": {"value": 4}})
        reset = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=2)
        self.running.hit = reset
        self.ready["orrerium-studios/Beam"] = [(1, "Work")]
        done = self.supervise()
        limit = coordinator.read_ledger()["limit"]
        self.assertEqual(limit, {"hits": 1, "hold_until": supervisor.stamp(reset)})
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

    def test_memory_short_holds_every_start_until_it_has_room(self):
        self.load = supervisor.SPEC["memory_load_max"]
        self.ready["orrerium-studios/Beam"] = [(1, "Work")]
        done = self.supervise()
        self.assertEqual(self.started, [])
        self.assertIn({"repo": "orrerium-studios/Beam", "did": "held", "why": f"the PC's memory is {self.load}% in use, at or over {self.load}%"}, done)
        self.load = 10
        self.supervise()
        self.assertEqual(self.started, [("orrerium-studios/Beam", [1])])

    def test_no_count_of_sessions_is_the_limit(self):
        # StudioPolicy docs/DECISIONS.md:239 and issue 245: as many sessions run as keep the PC under the target, so the 13th starts as the 1st does.
        coordinator.write_ledger({"limit": {"value": 1}})
        for number in range(12):
            self.running.live[f"x{number}"] = Live("working")
        self.ready["orrerium-studios/Beam"] = [(1, "Work")]
        self.supervise()
        self.assertEqual(self.started, [("orrerium-studios/Beam", [1])])


class LoadCase(Case):
    # Issue 245: on 2026-12-11 from 03:00 to 08:10 the processors measured 96.3% to 100% at every check while Artemis ran as many sessions as its
    # count allowed. Every start and resume waits while the processors' average is at or over supervisor.cpu_target, and none is refused.
    BUSY = "the PC's processors are 97% in use, at or over 70%"

    def test_the_target_is_70_percent_of_the_processors_over_60_seconds(self):
        self.assertEqual((supervisor.SPEC["cpu_target"], supervisor.SPEC["cpu_average_seconds"], supervisor.SPEC["cpu_over_minutes"]), (70, 60, 5))
        self.assertNotIn("start_limit", supervisor.SPEC)

    def test_known_bad_a_ready_start_is_held_at_the_target_and_released_under_it(self):
        # Known bad: a Ready group started whatever the processors' load, as only a group in progress and a request on JP's word asked it.
        self.ready["orrerium-studios/Beam"] = [(1, "Work")]
        for self.cpu in (97, 70):
            done = self.supervise()
            self.assertEqual(self.started, [])
            self.assertIn({"repo": "orrerium-studios/Beam", "did": "held", "why": f"the PC's processors are {self.cpu}% in use, at or over 70%"}, done)
        self.cpu = 69
        done = self.supervise()
        self.assertEqual(self.started, [("orrerium-studios/Beam", [1])])
        self.assertEqual([one["did"] for one in done if one["repo"] == "orrerium-studios/Beam"], ["started"])

    def test_known_bad_a_restart_resumes_no_session_over_the_target_and_1_on_each_measurement_under_it(self):
        # Known bad: after a restart every session of the ledger resumed in 1 pass, 13 at once on 2026-12-11.
        names = ["a", "b", "c"]
        coordinator.write_ledger({"started": [{"session_id": name, "repo": "orrerium-studios/Beam", "issues": [number], "title": f"Beam: #{number} Work", "folder": f"C:/{name}", "sdk": True,
                                               "state": "running", "handed_off": True} for number, name in enumerate(names, 4)]})
        self.issues["orrerium-studios/Beam"] = [issue(4, "in progress", "do"), issue(5, "in progress", "do"), issue(6, "in progress", "do")]
        self.cpu = 97
        for _ in range(2):
            done = self.supervise()
            self.assertEqual(self.running.resumed, [])
            self.assertEqual([(one["session"], one["did"], one["why"]) for one in done if one.get("session")], [(name, "held", self.BUSY) for name in names])
        # None was refused: each is still the ledger's, running, and resumes in the ledger's order once the PC has room.
        self.assertEqual([entry["state"] for entry in coordinator.read_ledger()["started"]], ["running"] * 3)
        self.cpu = 20
        for count in (1, 2, 3):
            self.supervise()
            self.assertEqual(self.running.resumed, names[:count])

    def test_what_is_held_starts_in_its_order_defects_first_once_the_load_falls(self):
        self.issues["orrerium-studios/StudioPolicy"] = [issue(30, "handed off", "found", "do")]
        self.issues["orrerium-studios/ProtoZoa"] = [issue(20, "handed off", "found", "do", "bug")]
        self.ready["orrerium-studios/Beam"] = [(1, "Work")]
        self.cpu = 97
        for _ in range(3):
            done = self.supervise()
            self.assertEqual(self.started, [])
            self.assertEqual([(one["repo"].split("/")[1], one["did"], one["why"]) for one in done], [("ProtoZoa", "held", self.BUSY), ("StudioPolicy", "held", self.BUSY), ("Beam", "held", self.BUSY)])
        self.cpu = 20
        for _ in range(3):
            self.supervise()
        self.assertEqual(self.started, [("orrerium-studios/ProtoZoa", [20]), ("orrerium-studios/StudioPolicy", [30]), ("orrerium-studios/Beam", [1])])

    def test_no_start_follows_another_until_the_average_has_had_60_seconds_to_show_it(self):
        self.ready = {"orrerium-studios/Beam": [(1, "Work")], "orrerium-studios/StudioPolicy": [(2, "Work")]}
        self.supervise()
        self.assertEqual(self.started, [("orrerium-studios/Beam", [1])])
        passes = lambda: supervisor.supervise(REPOS, self.running, lambda slug: self.issues.get(slug), self.next_of, self.start, lambda: self.load, self.pull,
                                              lambda owner: self.search, self.adopt, lambda: self.names, lambda: self.cpu)
        self.clock += 59
        done = passes()
        self.assertEqual(len(self.started), 1)
        self.assertIn({"repo": "orrerium-studios/StudioPolicy", "did": "held", "why": SETTLING.replace(" 0 seconds", " 59 seconds")}, done)
        self.clock += 1
        passes()
        self.assertEqual(self.started[1:], [("orrerium-studios/StudioPolicy", [2])])

    def test_memory_at_its_limit_holds_a_resume_as_it_holds_a_start(self):
        coordinator.write_ledger({"started": [{"session_id": "a", "repo": "orrerium-studios/Beam", "issues": [4], "title": "Beam: #4 Work", "folder": "C:/a", "sdk": True, "state": "running"}]})
        self.issues["orrerium-studios/Beam"] = [issue(4, "in progress", "do")]
        self.load = 93
        done = self.supervise()
        self.assertEqual(self.running.resumed, [])
        self.assertIn({"repo": "orrerium-studios/Beam", "session": "a", "did": "held", "why": "the PC's memory is 93% in use, at or over 90%"}, done)
        self.load = 50
        self.supervise()
        self.assertEqual(self.running.resumed, ["a"])


class AwakeCase(Case):
    def test_the_pc_stays_awake_while_a_session_runs_and_may_sleep_when_none_does(self):
        self.supervise()
        self.ready["orrerium-studios/Beam"] = [(1, "Work")]
        self.supervise()
        self.assertEqual(self.awake, [False, True])


class FollowCase(Case):
    def setUp(self):
        super().setUp()
        coordinator.write_ledger({"limit": {"value": 3}, "started": [{"session_id": "a", "repo": "orrerium-studios/Beam", "issues": [4], "title": "Beam: #4 Work", "folder": "C:/w", "branch": "group-4", "sdk": True, "state": "running"}]})
        self.issues["orrerium-studios/Beam"] = [issue(4, "in progress", "do")]
        self.running.live["a"] = Live("idle", "I pushed the fix.")

    def entry(self):
        return coordinator.read_ledger()["started"][0]

    def test_a_failed_check_goes_back_to_its_session(self):
        self.pulls["group-4"] = {"number": 50, "state": "OPEN", "head": "h1", "checks": "fail", "failed": ["test"]}
        self.supervise()
        self.assertEqual(self.running.sent, [("a", "The checks of pull request #50 failed: test. Read them with `gh pr checks 50 --repo orrerium-studios/Beam`, fix them, and push.")])
        self.assertEqual(self.entry()["attempts"], 1)

    def test_a_session_that_stopped_with_no_pull_request_is_told_to_carry_on(self):
        self.supervise()
        self.assertIn("still open and its branch has no pull request", self.running.sent[0][1])

    def test_known_bad_follow_through_sends_and_resumes_nothing_over_the_target_and_spends_no_attempt(self):
        # Known bad (issue 245): follow-through set an idle session to work, and resumed a failed one, whatever the processors' load.
        self.cpu = 97
        for state in ("idle", "failed"):
            self.running.live["a"].state = state
            for _ in range(supervisor.SPEC["attempts"] + 1):
                done = self.supervise()
                self.assertIn({"repo": "orrerium-studios/Beam", "session": "a", "did": "held", "why": "the PC's processors are 97% in use, at or over 70%"}, done)
        self.assertEqual((self.running.sent, self.running.resumed, self.entry().get("attempts"), self.entry()["state"]), ([], [], None, "running"))
        self.cpu = 20
        self.supervise()
        self.assertEqual((self.running.resumed, self.entry()["attempts"]), (["a"], 1))

    def test_known_bad_a_group_whose_pull_request_is_on_another_branch_is_not_told_to_open_one(self):
        # Known bad (issue 121): StudioPolicy group 333 was told twice to open a pull request while #329, on another branch, closed it.
        self.pulls["closes #4"] = {"number": 329, "state": "OPEN", "head": "h1", "checks": "pending", "failed": []}
        self.supervise()
        self.assertEqual(self.running.sent, [])

    def test_known_bad_a_group_whose_issues_are_all_closed_gets_no_nudge(self):
        # Known bad (issue 121): the second nudge came after #329 merged and closed #333.
        self.issues["orrerium-studios/Beam"] = []
        self.supervise()
        self.assertEqual(self.running.sent, [])

    def test_a_group_github_cannot_read_gets_no_nudge(self):
        self.issues["orrerium-studios/Beam"] = None
        self.supervise()
        self.assertEqual(self.running.sent, [])

    def test_an_open_issue_past_the_list_limit_still_gets_its_nudge(self):
        # Missing from the open-issue list but open on GitHub, as when the list stops at its limit.
        self.issues["orrerium-studios/Beam"] = []
        self.patch(supervisor, "item_state", lambda slug, number: "open")
        self.supervise()
        self.assertIn("still open and its branch has no pull request", self.running.sent[0][1])

    def test_checks_running_or_passed_need_nothing(self):
        for state in ("pending", "pass"):
            self.pulls["group-4"] = {"number": 50, "state": "OPEN", "head": "h1", "checks": state, "failed": []}
            self.supervise()
        self.assertEqual(self.running.sent, [])

    def test_known_bad_after_3_attempts_with_no_progress_the_item_is_blocked_and_reaches_jp(self):
        # Known bad: nothing told JP when an item could not finish (T7).
        self.pulls["group-4"] = {"number": 50, "state": "OPEN", "head": "h1", "checks": "fail", "failed": ["test"]}
        for _ in range(4):
            self.running.live["a"].state = "idle"
            done = self.supervise()
        self.assertEqual(len(self.running.sent), 3)
        self.assertEqual(self.entry()["state"], "blocked")
        self.assertIn("blocked", [one["did"] for one in done])
        asked = producer_store.next_question(producer.store())
        self.assertTrue(asked["question"].startswith("Beam: #4 Work is blocked: 3 attempts made no progress"))
        self.assertEqual(self.running.stopped, ["a"])

    def test_a_new_head_counts_as_progress_and_starts_the_attempts_again(self):
        self.pulls["group-4"] = {"number": 50, "state": "OPEN", "head": "h1", "checks": "fail", "failed": ["test"]}
        for head in ("h1", "h1", "h2"):
            self.pulls["group-4"]["head"] = head
            self.running.live["a"].state = "idle"
            self.supervise()
        self.assertEqual(self.entry()["attempts"], 1)

    def test_a_failed_session_is_resumed_and_blocked_after_3(self):
        for _ in range(4):
            self.running.live["a"] = Live("failed")
            self.supervise()
        self.assertEqual(self.running.resumed, ["a", "a", "a"])
        self.assertEqual(self.entry()["state"], "blocked")

    def test_a_session_blocked_on_an_issue_waits_its_repository_goes_first_and_it_resumes_when_the_issue_closes(self):
        self.running.live["a"] = Live("idle", "Tests pass locally.\nBLOCKED: orrerium-studios/ProtoZoa#12 the loader crashes")
        self.issues["orrerium-studios/ProtoZoa"] = [issue(12, "handed off", "found", "do")]
        self.ready["orrerium-studios/StudioPolicy"] = [(2, "Work")]
        coordinator.write_ledger({**coordinator.read_ledger(), "limit": {"value": 1}})
        self.supervise()
        entry = self.entry()
        self.assertEqual((entry["state"], entry["blocked_on"]), ("blocked", [["orrerium-studios/ProtoZoa", 12]]))
        self.assertIsNone(producer_store.next_question(producer.store()))
        self.assertEqual(self.started, [("orrerium-studios/ProtoZoa", [12])])
        self.issues["orrerium-studios/ProtoZoa"] = []
        self.supervise()
        self.assertEqual(self.running.resumed, ["a"])
        self.assertEqual(self.running.why, "orrerium-studios/ProtoZoa#12, which blocked it, is closed")
        self.assertEqual(self.entry()["state"], "running")


# The BLOCKED: line of the session of StudioPolicy #212 on 2026-12-10, which Artemis resumed 13 times between 22:20 and 23:39 UTC (issue 107).
SAID_212 = ("BLOCKED: frappe-stack #1 (in progress), studio-issues #1 and studio-issues #3 (decided \"do\", not claimed) must give those repositories "
            "a `working` line with required checks before they can take `auto-merge.yml`.")
ON_212 = [["orrerium-studios/frappe-stack", 1], ["orrerium-studios/studio-issues", 1], ["orrerium-studios/studio-issues", 3]]
# The same session's line at 00:34 UTC on 2026-12-11, which the release before issue 107 recorded as StudioPolicy #1 (issue 119).
SAID_212_LATER = ("frappe-stack #1 (labeled in progress, unchanged since 2026-12-06) and studio-issues #1 (in progress, draft pull request #7 not merged, "
                  "default branch still `release`) must give those repositories a `working` line with required checks before they can take `auto-merge.yml`. "
                  "studio-issues #3 is decided \"do\" and not claimed.")
ON_212_LATER = [["orrerium-studios/frappe-stack", 1], ["orrerium-studios/studio-issues", 1], ["orrerium-studios/studio-issues", 7], ["orrerium-studios/studio-issues", 3]]


class BlockedCase(Case):
    # Issue 107: a session whose last turn ended BLOCKED: is not resumed, after a pass or a restart, until every issue its line names is closed (issue 181).
    def setUp(self):
        super().setUp()
        self.issues.update({"orrerium-studios/StudioPolicy": [issue(212, "in progress", "do")], "orrerium-studios/frappe-stack": [issue(1, "in progress")],
                            "orrerium-studios/studio-issues": [issue(1, "do"), issue(3, "do")]})

    def ledger(self, **fields):
        coordinator.write_ledger({"limit": {"value": 3}, "started": [{"session_id": "p", "repo": "orrerium-studios/StudioPolicy", "issues": [212], "title": "StudioPolicy: #212 Work",
                                                                      "folder": "C:/p", "branch": "group-212", "sdk": True, "state": "running", **fields}]})

    def entry(self):
        return coordinator.read_ledger()["started"][0]

    def test_each_issue_a_blocked_line_names_is_read_in_every_form(self):
        self.assertEqual(supervisor.blockers(SAID_212[len("BLOCKED: "):], "orrerium-studios/StudioPolicy"), ON_212)
        self.assertEqual(supervisor.blockers("orrerium-studios/Beam#4 and #5, then pull request #9 of ProtoZoa#2", "orrerium-studios/StudioPolicy"),
                         [["orrerium-studios/Beam", 4], ["orrerium-studios/Beam", 5], ["orrerium-studios/Beam", 9], ["orrerium-studios/ProtoZoa", 2]])
        self.assertEqual(supervisor.blockers("issue #7", "orrerium-studios/Beam"), [["orrerium-studios/Beam", 7]])
        self.assertEqual(supervisor.blockers("JP's answer", "orrerium-studios/Beam"), [])

    def test_known_bad_a_blocker_in_another_repository_is_not_read_as_the_sessions_own(self):
        # Known bad: "frappe-stack #1" was read as StudioPolicy#1, which is closed, so each pass resumed the session and it ended BLOCKED again.
        self.ledger()
        self.running.live["p"] = Live("idle", SAID_212)
        for _ in range(3):
            self.supervise()
        self.assertEqual(self.running.resumed, [])
        self.assertEqual((self.entry()["state"], self.entry()["blocked_on"]), ("blocked", ON_212))
        self.assertEqual(self.running.stopped, ["p"])

    def test_a_restart_with_a_blocked_session_does_not_resume_it(self):
        self.ledger(state="blocked", blocked="frappe-stack #1", blocked_on=ON_212)
        for _ in range(3):
            self.supervise()
        self.assertEqual(self.running.resumed, [])
        self.assertEqual(self.entry()["state"], "blocked")

    def test_a_restart_before_the_pass_saw_the_blocked_turn_blocks_the_session(self):
        # The turn ended BLOCKED and the service restarted before a pass read it: the journal, not the lost steps, tells the restart.
        self.ledger()
        producer.journal([{"at": producer.stamp(), "kind": "session resumed", "session": "p"}, {"at": producer.stamp(), "kind": "session turn", "session": "p", "blocked": SAID_212[len("BLOCKED: "):]}])
        self.supervise()
        self.assertEqual(self.running.resumed, [])
        self.assertEqual((self.entry()["state"], self.entry()["blocked_on"]), ("blocked", ON_212))
        self.assertIsNone(producer_store.next_question(producer.store()))

    def test_a_restart_after_a_resume_that_has_not_ended_a_turn_resumes_it(self):
        self.ledger()
        producer.journal([{"at": producer.stamp(), "kind": "session turn", "session": "p", "blocked": "frappe-stack #1"}, {"at": producer.stamp(), "kind": "session resumed", "session": "p"}])
        self.supervise()
        self.assertEqual((self.running.resumed, self.running.why), (["p"], "the PC or its service restarted"))

    def test_known_bad_a_blocked_session_resumes_once_every_blocker_is_closed_and_only_once(self):
        # Known bad: the session was resumed when 1 of the 3 issues its line named closed, and blocked again on the other 2 (issue 181).
        self.ledger(state="blocked", blocked="frappe-stack #1", blocked_on=ON_212)
        self.issues["orrerium-studios/studio-issues"] = [issue(1, "do")]
        self.supervise()
        self.assertEqual(self.running.resumed, [])
        self.issues["orrerium-studios/studio-issues"], self.issues["orrerium-studios/frappe-stack"] = [], []
        self.supervise()
        self.assertEqual((self.running.resumed, self.running.why), (["p"], "orrerium-studios/frappe-stack#1, orrerium-studios/studio-issues#1, orrerium-studios/studio-issues#3, which blocked it, are closed"))
        self.assertEqual(self.entry()["state"], "running")
        self.running.live["p"].state = "working"
        self.supervise()
        self.assertEqual(self.running.resumed, ["p"])

    def test_a_ledger_written_before_issue_107_still_waits_on_its_blocker(self):
        self.ledger(state="blocked", blocked="frappe-stack #1", blocked_on=["orrerium-studios/frappe-stack", 1])
        self.supervise()
        self.assertEqual(self.running.resumed, [])
        self.issues["orrerium-studios/frappe-stack"] = []
        self.supervise()
        self.assertEqual(self.running.resumed, ["p"])

    def test_a_blocker_github_cannot_read_counts_as_unchanged(self):
        self.ledger(state="blocked", blocked="Nowhere #1", blocked_on=[["orrerium-studios/Nowhere", 1]])
        self.supervise()
        self.assertEqual(self.running.resumed, [])

    def test_known_bad_issues_of_2_other_repositories_never_resume_on_the_closed_issue_of_the_same_number_in_its_own(self):
        # Issue 119: StudioPolicy #1 is a closed pull request; the line names #1 of frappe-stack and of studio-issues, both open.
        self.assertNotIn(1, {one["number"] for one in self.issues["orrerium-studios/StudioPolicy"]})
        self.assertEqual(supervisor.blockers(SAID_212_LATER, "orrerium-studios/StudioPolicy"), ON_212_LATER)
        self.assertEqual(supervisor.blockers("#1", "orrerium-studios/StudioPolicy"), [["orrerium-studios/StudioPolicy", 1]])
        self.ledger()
        self.running.live["p"] = Live("idle", "BLOCKED: " + SAID_212_LATER)
        self.open_pulls["orrerium-studios/studio-issues"] = [7]
        for _ in range(3):
            self.supervise()
        self.assertEqual(self.running.resumed, [])
        self.assertEqual((self.entry()["state"], self.entry()["blocked_on"]), ("blocked", ON_212_LATER))

    def test_known_bad_a_ledger_pair_written_before_issue_107_is_read_again_from_its_line(self):
        # Issue 119: the release before 107 recorded "frappe-stack #1 ..." as [studiopolicy, 1], which is closed, and the next pass resumed the session at once.
        self.ledger(state="blocked", blocked=SAID_212_LATER, blocked_on=["orrerium-studios/StudioPolicy", 1])
        self.open_pulls["orrerium-studios/studio-issues"] = [7]
        self.supervise()
        self.assertEqual(self.running.resumed, [])
        self.assertEqual(self.entry()["blocked_on"], ON_212_LATER)

    def test_known_bad_an_open_draft_pull_request_the_line_names_is_not_read_as_closed(self):
        # Issue 119: studio-issues #7 is an open draft pull request, which no open-issue list holds, and the session was resumed as if it had closed.
        self.ledger(state="blocked", blocked="orrerium-studios/studio-issues#7", blocked_on=[["orrerium-studios/studio-issues", 7]])
        self.open_pulls["orrerium-studios/studio-issues"] = [7]
        self.supervise()
        self.assertEqual(self.running.resumed, [])
        self.open_pulls["orrerium-studios/studio-issues"] = []
        self.supervise()
        self.assertEqual((self.running.resumed, self.running.why), (["p"], "orrerium-studios/studio-issues#7, which blocked it, is closed"))


def grouped(number, milestone=9, title="Work"):
    # An issue in progress under the group milestone Group #3, as open_steps.py claim marks a group of more than 1 issue (C28).
    return {**issue(number, "in progress", "do", title=title), "milestone": {"number": milestone, "title": "Group #3"}}


BEAM = "orrerium-studios/Beam"


class AdoptCase(Case):
    # Issue 163: a group in progress was left with no session able to work it.
    def split(self):
        # Group #3 of Artemis on 2026-12-10: 5 issues in progress as 1 group, and 3 sessions Artemis started for 1 issue each, each blocked.
        coordinator.write_ledger({"limit": {"value": 4}, "started": [
            {"session_id": "s74", "repo": BEAM, "issues": [74], "title": "Beam: #74 Work", "folder": "C:/w74", "branch": "group-74", "sdk": True, "state": "blocked", "blocked": "orrerium-studios/Beam#162", "blocked_on": [[BEAM, 162]]},
            {"session_id": "s76", "repo": BEAM, "issues": [76], "title": "Beam: #76 Work", "folder": "C:/w76", "branch": "group-76", "sdk": True, "state": "blocked", "blocked": "orrerium-studios/Beam#164", "blocked_on": [[BEAM, 164]]},
            {"session_id": "s77", "repo": BEAM, "issues": [77], "title": "Beam: #77 Work", "folder": "C:/w77", "branch": "group-77", "sdk": True, "state": "blocked", "blocked": "orrerium-studios/Beam#162", "blocked_on": [[BEAM, 162]]},
        ]})
        self.issues[BEAM] = [grouped(n) for n in (74, 76, 77, 92, 93)] + [issue(n, "in progress", "found", "do") for n in (162, 164)]
        self.names = ["Beam: #162 Work", "Beam: #164 Work"]
        self.transcripts = {"s74", "s76", "s77"}

    def states(self):
        return {entry["session_id"]: entry.get("state") for entry in coordinator.read_ledger()["started"]}

    def test_known_bad_a_session_whose_claim_the_group_refuses_is_not_resumed_when_its_blocker_closes(self):
        # Known bad: #146 closed and follow-through resumed the session for #77 alone, whose `open_steps.py claim` printed
        # "Not claimed: #74, #76, #77, #92, #93 is already in progress." and exited 1; 3 sessions went back to 1 group at once (C27).
        # While its sessions wait on their blockers, the group is held, and no second session starts for it.
        self.split()
        self.supervise()
        self.assertEqual((self.running.resumed, self.adopted), ([], []))
        # The blocker of #76 closes: its session is not resumed on #76 alone; it takes the whole group as its 1 session (issue 162), and no other starts.
        self.issues[BEAM] = [one for one in self.issues[BEAM] if one["number"] != 164]
        self.names = ["Beam: #162 Work"]
        self.supervise()
        self.assertEqual((self.running.resumed, self.adopted), (["s76"], []))
        self.assertEqual(self.states(), {"s74": "archived", "s76": "running", "s77": "archived"})
        self.assertEqual(coordinator.read_ledger()["started"][1]["title"], "Beam: Milestone 9 Group #3")
        self.supervise()
        self.assertEqual((self.running.resumed, self.adopted), (["s76"], []))

    def test_a_session_on_part_of_a_group_another_session_holds_is_set_aside(self):
        # A session's only issue has since joined a group that another session claimed and works: it is archived, never resumed.
        coordinator.write_ledger({"started": [{"session_id": "s77", "repo": BEAM, "issues": [77], "title": "Beam: #77 Work", "folder": "C:/w77", "sdk": True, "state": "running"}]})
        self.issues[BEAM] = [grouped(n) for n in (74, 77)]
        self.names = ["Beam: Milestone 9 Group #3"]
        done = self.supervise()
        self.assertEqual((self.running.resumed, self.adopted), ([], []))
        self.assertEqual(self.states()["s77"], "archived")
        self.assertIn("archived", [one["did"] for one in done if one.get("session") == "s77"])

    def test_known_bad_a_group_in_progress_with_no_session_gets_exactly_1(self):
        # Known bad: #92 and #93 were in progress in Group #3 with no session, and Artemis passed the repository over on every pass as held by another.
        self.issues[BEAM] = [grouped(92), grouped(93)]
        self.ready[BEAM] = [(5, "Next")]
        done = self.supervise()
        self.assertEqual(self.adopted, [(BEAM, [92, 93], "Beam: Milestone 9 Group #3")])
        self.assertEqual(self.started, [])
        self.assertIn("adopted", [one["did"] for one in done])
        self.supervise()
        self.assertEqual(len(self.adopted), 1)

    def test_a_group_a_live_process_runs_under_its_milestone_title_gets_none(self):
        self.issues[BEAM] = [grouped(92), grouped(93)]
        self.names = ["Beam: Milestone 9 Group #3"]
        done = self.supervise()
        self.assertEqual(self.adopted, [])
        self.assertIn({"repo": BEAM, "did": "passed over", "why": "group #92, #93 is in progress in another session (C27)"}, done)

    def test_known_bad_a_session_the_ledger_lost_is_resumed_from_its_conversation(self):
        # Known bad: a pass wrote back the ledger it read before bf721f9e for #173 was recorded, so the service restarted without it and
        # `artemis start #173` was refused as already in progress.
        producer.journal([{"at": producer.stamp(), "kind": "start", "session_id": "bf72", "repo": BEAM, "issues": [173], "title": "Beam: #173 Work", "folder": "C:/w173", "branch": "group-173", "sdk": True, "state": "running"}])
        self.issues[BEAM] = [issue(173, "in progress", "found", "do")]
        self.transcripts = {"bf72"}
        done = self.supervise()
        self.assertEqual(self.running.resumed, ["bf72"])
        self.assertIn("do not run open_steps.py claim", self.running.why)
        self.assertEqual(self.states(), {"bf72": "running"})
        self.assertEqual([one["did"] for one in done if one.get("session") == "bf72"], ["adopted"])
        self.assertEqual(self.adopted, [])

    def test_a_session_whose_conversation_is_gone_is_started_again_under_the_claim(self):
        producer.journal([{"at": producer.stamp(), "kind": "start", "session_id": "bf72", "repo": BEAM, "issues": [173], "title": "Beam: #173 Work", "folder": "C:/w173", "sdk": True}])
        self.issues[BEAM] = [issue(173, "in progress", "found", "do", title="Socket")]
        self.supervise()
        self.assertEqual(self.running.resumed, [])
        self.assertEqual(self.adopted, [(BEAM, [173], "Beam: #173 Socket")])

    def test_a_session_blocked_on_jps_word_is_resumed_once_and_then_left_for_him(self):
        coordinator.write_ledger({"limit": {"value": 4}, "started": [{"session_id": "e2ca", "repo": BEAM.lower(), "issues": [144], "title": "Beam: #144 Work", "folder": "C:/w144", "branch": "group-144", "sdk": True, "state": "blocked", "attempts": 4, "blocked": "3 attempts made no progress"}]})
        self.issues[BEAM] = [issue(144, "in progress", "found", "do")]
        self.transcripts = {"e2ca"}
        self.supervise()
        self.assertEqual(self.running.resumed, ["e2ca"])
        entry = coordinator.read_ledger()["started"][0]
        self.assertEqual((entry["state"], entry["attempts"], entry["adopted"], "blocked" in entry), ("running", 0, True, False))
        # It blocks on JP's word again: it is his, and no pass resumes or starts it again.
        self.running.live["e2ca"].state = "stopped"
        sessions.mark("e2ca", state="blocked", blocked="3 attempts made no progress")
        self.running.live.pop("e2ca")
        self.supervise()
        self.assertEqual(self.running.resumed, ["e2ca"])
        self.assertEqual(self.adopted, [])

    def test_a_group_is_given_its_session_whatever_the_number_running(self):
        # No count of sessions holds a group back (issue 245): the PC's load does.
        coordinator.write_ledger({"limit": {"value": 1}})
        self.running.live["x"] = Live("working")
        self.issues[BEAM] = [grouped(92), grouped(93)]
        self.supervise()
        self.assertEqual([issues for _, issues, _ in self.adopted], [[92, 93]])

    def test_known_bad_a_session_stopped_on_jps_word_is_held_and_not_adopted(self):
        # Known bad: on 2026-12-10 the master stopped 20 sessions with `artemis session stop` to bring the PC down from 97% of its processors;
        # a group whose session was stopped on JP's word is held, not left with no session.
        coordinator.write_ledger({"limit": {"value": 4}, "started": [{"session_id": "st", "repo": BEAM, "issues": [92, 93], "title": "Beam: Milestone 9 Group #3", "folder": "C:/w92", "sdk": True, "state": "stopped"}]})
        self.issues[BEAM] = [grouped(92), grouped(93)] + [issue(173, "in progress", "found", "do")]
        # The ledger lost the session of #173, and the journal says it was stopped on JP's word: it goes back into the ledger, stopped.
        producer.journal([{"at": producer.stamp(), "kind": "start", "session_id": "bf72", "repo": BEAM, "issues": [173], "title": "Beam: #173 Work", "folder": "C:/w173", "sdk": True, "state": "running"},
                          {"at": producer.stamp(), "kind": "session stopped", "session": "bf72", "title": "Beam: #173 Work", "held": True}])
        self.transcripts = {"st", "bf72"}
        done = self.supervise()
        self.assertEqual((self.running.resumed, self.adopted), ([], []))
        self.assertEqual(self.states(), {"st": "stopped", "bf72": "stopped"})
        self.assertIn({"repo": BEAM, "session": "bf72", "did": "held", "issues": [173], "why": "it was stopped on JP's word, so it stays stopped and holds its group"}, done)
        self.supervise()
        self.assertEqual((self.running.resumed, self.adopted), ([], []))

    def test_groups_are_given_sessions_1_per_pass_and_none_while_the_processors_are_busy(self):
        self.issues[BEAM] = [grouped(92), grouped(93), issue(144, "in progress", "found", "do"), issue(173, "in progress", "found", "do")]
        self.cpu = 97
        done = self.supervise()
        self.assertEqual(self.adopted, [])
        self.assertIn({"repo": BEAM, "did": "held", "issues": [92, 93], "why": "the PC's processors are 97% in use, at or over 70%"}, done)
        self.cpu = 40
        self.supervise()
        self.assertEqual([issues for _, issues, _ in self.adopted], [[92, 93]])
        self.supervise()
        self.assertEqual([issues for _, issues, _ in self.adopted], [[92, 93], [144]])


    def test_a_resume_jp_asked_for_runs_first_in_the_pass_and_takes_its_1_place(self):
        # Issue 193: a session stopped on JP's word resumes on his word, ahead of the groups the pass gives a session, and counts in the same pace.
        coordinator.write_ledger({"limit": {"value": 4}, "started": [{"session_id": "st", "repo": BEAM, "issues": [92, 93], "title": "Beam: Milestone 9 Group #3", "folder": self.root, "sdk": True, "state": "stopped"}]})
        self.issues[BEAM] = [grouped(92), grouped(93), issue(144, "in progress", "found", "do")]
        supervisor.ask_resume("st", "Carry on.")
        self.cpu = 97
        done = self.supervise()
        self.assertEqual((self.running.resumed, self.adopted), ([], []))
        self.assertIn({"repo": BEAM, "session": "st", "did": "queued", "why": "the PC's processors are 97% in use, at or over 70%"}, done)
        self.cpu = 40
        done = self.supervise()
        self.assertEqual((self.running.resumed, self.running.words, self.running.why), (["st"], "Carry on.", supervisor.ASKED_WHY))
        self.assertEqual(self.states()["st"], "running")
        self.assertEqual(self.adopted, [])
        self.assertIn({"repo": BEAM, "did": "waiting", "issues": [144], "why": "1 session was resumed, started or given a group in this pass, the most 1 pass gives"}, done)
        self.assertEqual(producer.load(supervisor.ASKED, []), [])
        self.supervise()
        self.assertEqual([issues for _, issues, _ in self.adopted], [[144]])


class QueueCase(Case):
    # Issue 217: on 2026-12-11 19 resumes on JP's word waited 1 hour 45 minutes behind processors at 60% to 96%, while `artemis start` started 9
    # sessions at once. Starts and resumes now share 1 queue and 1 pace, defects first, and none waits more than queue_max_passes passes.
    def setUp(self):
        super().setUp()
        coordinator.write_ledger({"limit": {"value": 4}, "started": [
            self.stopped("s1", 160), self.stopped("s2", 161), self.stopped("s3", 162),
        ]})
        self.issues[BEAM] = [issue(160, "in progress", "found", "do"), issue(161, "in progress", "found", "do", "bug"), issue(162, "in progress", "found", "do"),
                             issue(170, "handed off", "found", "do"), issue(171, "found", "do", "bug")]
        # A start on JP's word is checked when it is asked and again when it runs; here every issue may start, and it starts as self.start records it.
        self.patch(coordinator, "existing_issues", lambda slug, numbers: [(number, "Work", ["do"]) for number in numbers])
        self.patch(coordinator, "start_existing", lambda slug, numbers: self.start("C:/w", slug, [(number, "Work") for number in numbers]))
        supervisor.PACE["count"] = 0

    def stopped(self, session_id, number):
        return {"session_id": session_id, "repo": BEAM, "issues": [number], "title": f"Beam: #{number} Work", "folder": self.root, "sdk": True, "state": "stopped"}

    def start_now(self, *numbers):
        return supervisor.start_now(BEAM, list(numbers), running=self.running, lister=lambda slug: self.issues.get(slug), cpu=lambda: self.cpu)

    def test_known_bad_an_overdue_resume_still_waits_while_the_processors_are_busy(self):
        # Known bad (issue 245): a request that had waited queue_max_passes passes ran whatever the load, so on 2026-12-11 the queue kept the PC
        # at 96% to 100% from 04:24 to 08:10. The load holds every start; an overdue request goes ahead of the pace only.
        limit = producer.AUDIT["supervisor"]["queue_max_passes"]
        self.assertGreater(limit, 0)
        supervisor.ask_resume("s1")
        self.cpu = 97
        for _ in range(limit + 3):
            done = self.supervise()
            self.assertEqual(self.running.resumed, [])
            self.assertIn({"repo": BEAM, "session": "s1", "did": "queued", "why": "the PC's processors are 97% in use, at or over 70%"}, done)
        # Once the load falls under the limit, the overdue request runs.
        self.cpu = 20
        done = self.supervise()
        self.assertEqual(self.running.resumed, ["s1"])
        mine = next(one for one in done if one.get("session") == "s1")
        self.assertEqual(mine["did"], "resumed")
        self.assertIn("the pace did not hold it", mine["overdue"])
        self.assertEqual(producer.load(supervisor.ASKED, []), [])

    def test_a_request_between_passes_counts_no_pass(self):
        # Only a pass of the supervisor counts toward the limit, so requests made between passes do not run 1 another ahead of the pace.
        supervisor.ask_resume("s1")
        self.cpu = 97
        for _ in range(producer.AUDIT["supervisor"]["queue_max_passes"] + 1):
            self.assertEqual(supervisor.resume_now("s2", None, self.running, lambda slug: self.issues.get(slug), lambda: self.cpu)[0], 202)
        self.assertEqual([(one["id"], one["passes"]) for one in producer.load(supervisor.ASKED, [])], [("s1", 0), ("s2", 0)])

    def test_known_bad_a_start_waits_in_the_queue_and_takes_its_place_with_the_resumes(self):
        # Known bad: `artemis start` started sessions at once, whatever the load, while the resumes asked before them waited.
        supervisor.ask_resume("s1")
        self.cpu = 97
        code, text = self.start_now(170)
        self.assertEqual((code, self.started), (202, []))
        self.assertIn("97% in use", text)
        # While the start waits, no step of the pass starts its issue beside it, though #170 is handed off and the session limit has room.
        done = self.supervise()
        self.assertEqual((self.started, self.running.resumed), ([], []))
        self.assertIn({"repo": BEAM, "issues": [170], "title": None, "asked": f"start {BEAM} #170", "did": "queued", "why": "the PC's processors are 97% in use, at or over 70%"}, done)
        # The load falls: the resume asked first takes the pass's 1 place, and the start waits for the next pass.
        self.cpu = 40
        done = self.supervise()
        self.assertEqual((self.running.resumed, self.started), (["s1"], []))
        self.assertIn("the most 1 pass gives", next(one for one in done if one.get("asked") == f"start {BEAM} #170")["why"])
        self.supervise()
        self.assertEqual(self.started, [(BEAM, [170])])
        self.assertEqual(producer.load(supervisor.ASKED, []), [])

    def test_a_start_asked_before_a_resume_goes_first_and_the_resume_waits(self):
        self.cpu = 40
        supervisor.PACE["count"] = 1
        self.assertEqual(self.start_now(170)[0], 202)
        self.assertEqual(supervisor.resume_now("s1", None, self.running, lambda slug: self.issues.get(slug), lambda: self.cpu)[0], 202)
        self.supervise()
        self.assertEqual((self.started, self.running.resumed), ([(BEAM, [170])], []))
        self.supervise()
        self.assertEqual(self.running.resumed, ["s1"])

    def test_a_start_with_room_starts_at_once_and_answers_its_entry(self):
        self.cpu = 40
        code, entry = self.start_now(170)
        self.assertEqual((code, entry["issues"], self.started), (200, [170], [(BEAM, [170])]))

    def test_a_start_that_may_not_run_is_refused_at_once_and_never_queued(self):
        self.patch(coordinator, "existing_issues", lambda slug, numbers: (_ for _ in ()).throw(RuntimeError("Not started: #170 is not decided \"do\".")))
        self.assertEqual(self.start_now(170), (409, "Not started: #170 is not decided \"do\"."))
        self.assertEqual(producer.load(supervisor.ASKED, []), [])

    def test_known_bad_a_defect_goes_ahead_of_requests_asked_before_it(self):
        # Known bad: the queue ran first in, first out, so the fixes that would bring the load down waited behind 13 resumes asked before them.
        supervisor.ask_resume("s1")
        self.cpu = 97
        self.start_now(170)
        supervisor.ask_resume("s2")
        self.start_now(171)
        supervisor.ask_resume("s3")
        self.cpu = 40
        order = []
        for _ in range(5):
            before = (list(self.running.resumed), list(self.started))
            self.supervise()
            order += [one for one in self.running.resumed if one not in before[0]] + [f"#{issues[0]}" for _, issues in self.started if (BEAM, issues) not in before[1]]
        # The defects first, s2 (#161) then the start of #171, in the order asked; then the rest in the order asked.
        self.assertEqual(order, ["s2", "#171", "s1", "#170", "s3"])
        self.assertEqual(producer.load(supervisor.ASKED, []), [])

class LedgerCase(Case):
    def test_known_bad_a_pass_keeps_a_session_recorded_after_it_read_the_ledger(self):
        # Known bad: 7 sessions started on 2026-12-10 are missing from coordinator.json, #173's bf721f9e among them: a start on JP's word wrote
        # its entry while a pass ran, and the pass wrote back the ledger it had read before.
        held = coordinator.read_ledger()
        coordinator.record_and_launch(BEAM, [(173, "Work")], "Beam: #173 Work", "C:/w", "group-173", "go", opener=lambda *args: None)
        held["limit"] = {"value": 2}
        coordinator.write_ledger(held)
        self.assertEqual([entry["issues"] for entry in coordinator.read_ledger()["started"]], [[173]])
OPS = "orrerium-studios/StudioOperations"


class SplitCase(Case):
    # Issue 162: on 2026-12-10, before issue 146 was fixed, a split start left 3 sessions on 1 issue each of milestone 3 Group #74 (#74, #76, #77, #92, #93),
    # each blocked on orrerium-studios/Artemis#146; when it closed, follow-through resumed all 3, and 3 sessions worked 1 group (C27).
    def setUp(self):
        super().setUp()
        self.patch(coordinator, "group_pattern", lambda: coordinator.re.compile(r"Group #\d+"))
        group = {"number": 3, "title": "Group #74"}
        self.issues[OPS] = [{**issue(n, "in progress", "do", title=f"Issue {n}"), "milestone": group} for n in (74, 76, 77, 92, 93)] + [issue(99, "do")]
        self.issues["orrerium-studios/Artemis"] = [issue(146, "do")]

    def ledger(self, *entries):
        coordinator.write_ledger({"limit": {"value": 3}, "started": [{"repo": OPS, "title": f"StudioOperations: #{number} Issue {number}", "folder": f"C:/{name}",
                                                                      "branch": f"group-{number}", "sdk": True, "state": "running", "session_id": name, "issues": [number], **fields}
                                                                     for name, number, fields in entries]})

    def entries(self):
        return {entry["session_id"]: entry for entry in coordinator.read_ledger()["started"]}

    def test_known_bad_only_1_session_of_a_split_group_resumes_when_their_blocker_closes_and_it_takes_the_whole_group(self):
        blocked = {"state": "blocked", "blocked": "orrerium-studios/Artemis#146", "blocked_on": [["orrerium-studios/Artemis", 146]]}
        self.ledger(("a", 74, blocked), ("b", 76, blocked), ("c", 77, blocked))
        self.supervise()
        self.assertEqual(self.running.resumed, [])
        self.issues["orrerium-studios/Artemis"] = []
        done = self.supervise()
        self.assertEqual(self.running.resumed, ["a"])
        held = self.entries()
        self.assertEqual((held["a"]["state"], held["a"]["issues"], held["a"]["title"]), ("running", [74, 76, 77, 92, 93], "StudioOperations: Milestone 3 Group #74"))
        self.assertEqual((held["b"]["state"], held["c"]["state"]), ("archived", "archived"))
        self.assertNotIn("blocked_on", held["b"])
        self.assertIn("#74, #76, #77, #92, #93 in 1 pull request (C27)", self.running.why)
        self.assertEqual([(one["session"], one["did"]) for one in next(one for one in done if one.get("session") == "a")["archived"]], [("b", "archived"), ("c", "archived")])
        self.supervise()
        self.assertEqual(self.running.resumed, ["a"])

    def test_a_restart_resumes_1_session_of_a_split_group(self):
        self.ledger(("a", 74, {}), ("b", 76, {}))
        self.supervise()
        self.assertEqual(self.running.resumed, ["a"])
        self.assertEqual(self.entries()["b"]["state"], "archived")
        archived = [one for one in producer.journal_tail(10) if one["kind"] == "session archived"]
        self.assertEqual([(one["session"], one["issues"]) for one in archived], [("b", [76])])
        self.assertIn("StudioOperations: Milestone 3 Group #74 (C27)", archived[0]["why"])

    def test_a_failed_session_whose_group_another_session_works_is_archived_not_resumed(self):
        self.ledger(("a", 74, {}), ("b", 76, {}))
        self.running.live.update({"a": Live("working"), "b": Live("failed")})
        self.supervise()
        self.assertEqual(self.running.resumed, [])
        held = self.entries()
        self.assertEqual((held["a"]["state"], held["a"]["issues"], held["b"]["state"]), ("running", [74, 76], "archived"))

    def test_a_session_with_no_other_of_its_group_resumes_with_its_own_issues(self):
        self.ledger(("a", 99, {}), ("b", 76, {"state": "archived"}))
        self.supervise()
        self.assertEqual(self.running.resumed, ["a"])
        self.assertEqual(self.entries()["a"]["issues"], [99])


PT = "orrerium-studios/ProjectTemplate"
ON_111 = {"state": "blocked", "blocked": f"{PT}#111", "blocked_on": [[PT, 111]]}


class TwinCase(Case):
    # Issue 212: on 2026-12-11 at 02:30 PST, 2 sessions of Artemis #116, 1 the supervisor recorded under orrerium-studios/artemis and 1 a start on
    # JP's word recorded under orrerium-studios/Artemis, were both blocked on ProjectTemplate#111; when it closed, follow-through resumed both, and
    # they worked 1 worktree at once.
    def setUp(self):
        super().setUp()
        self.issues.update({"orrerium-studios/Artemis": [issue(116, "in progress", "do")], "orrerium-studios/artemis": [issue(116, "in progress", "do")], PT: [issue(111, "do")]})

    def ledger(self, *entries):
        coordinator.write_ledger({"limit": {"value": 3}, "started": [{"session_id": name, "repo": repo, "issues": [116], "title": "Artemis: #116 Stamp", "folder": "C:/w/ArtemisGroup116",
                                                                      "branch": "group-116", "sdk": True, "state": "running", **fields} for name, repo, fields in entries]})

    def states(self):
        return {entry["session_id"]: entry["state"] for entry in coordinator.read_ledger()["started"]}

    def working(self):
        return [name for name, live in self.running.live.items() if live.state in supervisor.ACTIVE]

    def test_known_bad_when_the_blocker_of_2_sessions_of_1_group_closes_1_session_works_it_the_resumed_one(self):
        self.ledger(("ef", "orrerium-studios/artemis", ON_111), ("b7", "orrerium-studios/Artemis", ON_111))
        self.supervise()
        self.assertEqual(self.running.resumed, [])
        self.issues[PT] = []
        # The second session is looked at on the pass after the first resumed (issue 245), and is archived then, never resumed beside it.
        done = self.supervise() + self.supervise()
        self.supervise()
        self.assertEqual((self.running.resumed, self.working()), (["ef"], ["ef"]))
        self.assertEqual(self.states(), {"ef": "running", "b7": "archived"})
        self.assertIn({"repo": "orrerium-studios/Artemis", "session": "b7", "did": "archived",
                       "why": "its issues are worked by the session Artemis: #116 Stamp, which runs, and 1 session works a group (C27)"}, done)

    def test_a_blocked_session_whose_group_another_session_runs_is_archived_when_its_blocker_closes(self):
        self.ledger(("b7", "orrerium-studios/Artemis", {}), ("ef", "orrerium-studios/artemis", ON_111))
        self.running.live["b7"] = Live()
        self.issues[PT] = []
        self.supervise()
        self.assertEqual((self.running.resumed, self.working()), ([], ["b7"]))
        self.assertEqual(self.states(), {"b7": "running", "ef": "archived"})

    def test_a_restart_resumes_1_of_2_sessions_of_1_group(self):
        self.ledger(("ef", "orrerium-studios/Artemis", {}), ("b7", "orrerium-studios/Artemis", {}))
        self.supervise()
        self.supervise()
        self.assertEqual((self.running.resumed, self.working()), (["ef"], ["ef"]))
        self.assertEqual(self.states(), {"ef": "running", "b7": "archived"})


class ItemStateCase(unittest.TestCase):
    # Issue 119: the state of an issue or pull request is GitHub's, from its issues API, which serves both.
    def test_the_state_is_read_from_the_issues_api_and_an_unread_item_has_none(self):
        asked, answers = [], iter([{"state": "open", "pull_request": {"merged_at": None}}, {"state": "closed"}, [], {"message": "Not Found"}])
        real = producer.gh_json
        producer.gh_json = lambda *words: asked.append(words) or next(answers)
        self.addCleanup(setattr, producer, "gh_json", real)
        self.assertEqual([supervisor.item_state("orrerium-studios/studio-issues", 7) for _ in range(4)], ["open", "closed", None, None])
        self.assertEqual(asked[0], ("api", "repos/orrerium-studios/studio-issues/issues/7"))


class PullOfCase(unittest.TestCase):
    # Issue 121: a group's pull request is found by its branch, or else by the issues an open pull request closes.
    def answer(self, *answers):
        asked, answers = [], iter(answers)
        real = producer.gh_json
        producer.gh_json = lambda *words: asked.append(words) or next(answers)
        self.addCleanup(setattr, producer, "gh_json", real)
        return asked

    def test_the_branch_pull_request_comes_first(self):
        asked = self.answer([{"number": 5, "state": "OPEN", "headRefOid": "h", "statusCheckRollup": []}])
        self.assertEqual(supervisor.pull_of("orrerium-studios/StudioPolicy", "group-333", [333])["number"], 5)
        self.assertEqual(len(asked), 1)

    def test_known_bad_with_no_branch_pull_request_the_one_that_closes_the_group_is_found(self):
        # Known bad: group 333's fix landed on the branch of #329, and the branch group-333 had no pull request.
        other = {"repository": {"name": "Beam", "owner": {"login": "orrerium-studios"}}, "number": 333}
        listed = [
            {"number": 330, "state": "OPEN", "headRefOid": "a", "statusCheckRollup": [], "closingIssuesReferences": [other]},
            {"number": 329, "state": "OPEN", "headRefOid": "b", "statusCheckRollup": [{"status": "IN_PROGRESS"}], "closingIssuesReferences": [{"number": 333, "repository": {"name": "StudioPolicy", "owner": {"login": "orrerium-studios"}}}]},
        ]
        asked = self.answer([], listed)
        pull = supervisor.pull_of("orrerium-studios/StudioPolicy", "group-333", [333])
        self.assertEqual((pull["number"], pull["head"], pull["checks"]), (329, "b", "pending"))
        self.assertIn("closingIssuesReferences", asked[1][-1])

    def test_none_when_no_pull_request_closes_the_group_or_github_cannot_be_read(self):
        self.answer([], [], None, None)
        self.assertIsNone(supervisor.pull_of("orrerium-studios/StudioPolicy", "group-333", [333]))
        self.assertIsNone(supervisor.pull_of("orrerium-studios/StudioPolicy", "group-333", [333]))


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


class NextCase(Case):
    # Issue 226: 1 repository's run of open_steps.py next that timed out failed the whole pass, so no later repository got its Ready group and no poll was recorded.
    def setUp(self):
        super().setUp()
        coordinator.write_ledger({"limit": {"value": 3}})
        self.patch(producer, "POLL", os.path.join(self.root, "Artemis", "poll.json"))
        self.late = supervisor.subprocess.TimeoutExpired(["py", "open_steps.py", "next"], 120)

    def asked(self):
        return [one["question"] for one in producer.store().questions("open")]

    def test_known_bad_a_timeout_in_the_middle_of_the_list_leaves_the_later_repositories_coordinated_and_the_poll_recorded(self):
        # Known bad: on 2026-12-11 at 04:28 and 04:33 Beam's run timed out and the journal recorded only coordinate_failed.
        self.ready["orrerium-studios/Beam"] = [(1, "Work")]
        self.ready["orrerium-studios/StudioPolicy"] = self.late
        self.ready["orrerium-studios/ProtoZoa"] = [(3, "Work")]
        self.patch(supervisor, "supervise", lambda: supervisor.one_pass(REPOS, self.running, lambda slug: self.issues.get(slug), self.next_of, self.start, lambda: self.load, self.pull,
                                                                        lambda owner: self.search, self.adopt, lambda: self.names, lambda: self.cpu))
        producer.look_over(None)
        # Beam starts, and ProtoZoa, read after the timeout, is held only until the average shows Beam's session (issue 245).
        self.assertEqual(self.started, [("orrerium-studios/Beam", [1])])
        held = [one for one in producer.journal_tail(20) if one["kind"] == "supervise" and one["repo"] == "orrerium-studios/ProtoZoa"]
        self.assertEqual([(one["did"], one["why"]) for one in held], [("held", SETTLING)])
        self.assertTrue(os.path.exists(producer.POLL))
        self.assertEqual(producer.journal_of("coordinate_failed", 5), [])
        times = [one for one in producer.journal_tail(20) if one["kind"] == "next"]
        self.assertEqual([(one["repo"], one["outcome"]) for one in times], [("orrerium-studios/Beam", "named"), ("orrerium-studios/StudioPolicy", "timed out"), ("orrerium-studios/ProtoZoa", "named")])
        self.assertTrue(all(isinstance(one["seconds"], float) for one in times))
        passed = [one for one in producer.journal_tail(20) if one["kind"] == "supervise" and one["repo"] == "orrerium-studios/StudioPolicy"]
        self.assertEqual(passed[0]["did"], "passed over")
        self.assertTrue(passed[0]["why"].startswith("open_steps.py next timed out after "), passed[0]["why"])

    def test_a_timed_out_repository_is_tried_again_each_pass_and_the_third_timeout_in_a_row_is_1_question(self):
        self.ready["orrerium-studios/Beam"] = self.late
        for count in (1, 2):
            self.supervise()
            self.assertEqual(len(coordinator.read_ledger()["next_timeouts"]["orrerium-studios/beam"]), count)
            self.assertEqual(self.asked(), [])
        self.supervise()
        asked = self.asked()
        self.assertEqual(len(asked), 1)
        self.assertIn("orrerium-studios/Beam timed out 3 passes in a row", asked[0])
        self.assertEqual(asked[0].count(" s, at ") + asked[0].count(" s)"), 3, asked[0])
        # A fourth timeout asks nothing more; a run that names the group ends the streak and the group starts.
        self.supervise()
        self.assertEqual(len(self.asked()), 1)
        self.ready["orrerium-studios/Beam"] = [(1, "Work")]
        self.supervise()
        self.assertEqual(self.started, [("orrerium-studios/Beam", [1])])
        self.assertNotIn("orrerium-studios/beam", coordinator.read_ledger()["next_timeouts"])

    def test_a_run_that_fails_is_recorded_for_its_repository_and_the_others_go_on(self):
        self.patch(coordinator, "run_text", lambda args, cwd=None, data=None: (1, "gh: HTTP 502") if "orrerium-studios/Beam" in args else (0, "next: #4 (defects)\n  #4 Fix it"))
        self.patch(coordinator, "cleaned", lambda slug, lines: None)
        done = supervisor.supervise(REPOS, self.running, lambda slug: self.issues.get(slug), supervisor.next_ready, self.start, lambda: self.load, self.pull,
                                    lambda owner: self.search, self.adopt, lambda: self.names, lambda: self.cpu)
        # StudioPolicy starts; ProtoZoa's run is read too, and its start waits for the average to show StudioPolicy's session (issue 245).
        self.assertEqual(self.started, [("orrerium-studios/StudioPolicy", [4])])
        self.assertIn({"repo": "orrerium-studios/ProtoZoa", "did": "held", "why": SETTLING}, done)
        beam = next(one for one in done if one["repo"] == "orrerium-studios/Beam")
        self.assertEqual(beam["did"], "passed over")
        self.assertIn("open_steps.py next failed after ", beam["why"])
        self.assertIn("exited 1: gh: HTTP 502", beam["why"])
        self.assertEqual(self.asked(), [])


class JournalCase(Case):
    # Issue 29: each action of a pass is journaled as it happens, not only in the pass's entry written at its end.
    def test_the_worktrees_and_branches_open_steps_next_removes_are_journaled(self):
        out = "cleanup: removed the worktree C:/w/BeamGroup7 of group-7\ncleanup: deleted the branch group-7\nnext: #9 (defects)\n  #9 Fix the loader"
        self.patch(coordinator, "run_text", lambda args, cwd=None, data=None: (0, out))
        self.assertEqual(supervisor.next_ready("C:/s/Beam", "orrerium-studios/Beam"), [(9, "Fix the loader")])
        entry = producer.journal_tail(1)[0]
        self.assertEqual((entry["kind"], entry["repo"]), ("cleanup", "orrerium-studios/Beam"))
        self.assertEqual(entry["notes"], ["cleanup: removed the worktree C:/w/BeamGroup7 of group-7", "cleanup: deleted the branch group-7"])
        self.patch(coordinator, "run_text", lambda args, cwd=None, data=None: (0, "next: none (no issue is waiting)"))
        supervisor.next_ready("C:/s/Beam", "orrerium-studios/Beam")
        self.assertEqual(len(producer.journal_tail(5)), 1)

    @unittest.skipUnless(sys.platform == "win32", "SetThreadExecutionState exists on Windows only")
    def test_each_change_of_the_hold_on_the_pcs_sleep_is_journaled(self):
        self.patch(supervisor, "AWAKE", None)
        KEEP_AWAKE(True)
        KEEP_AWAKE(True)
        KEEP_AWAKE(False)
        self.assertEqual([(one["kind"], one["on"]) for one in producer.journal_tail(5)], [("keep awake", True), ("keep awake", False)])


if __name__ == "__main__":
    unittest.main()
