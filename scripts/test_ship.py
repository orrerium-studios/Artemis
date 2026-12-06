#!/usr/bin/env python3
# Proves each step scripts/ship.py takes against a recorded GitHub state; it calls nothing on GitHub.
# Usage: python -I scripts/test_ship.py
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ship

RESULTS = []


def case(label, ok, detail=""):
    RESULTS.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + (f": {detail}" if detail and not ok else ""))


CI = "name: ci\non:\n  push:\n  workflow_dispatch:\njobs:\n  test:\n    runs-on: x\n"
BUILD = "name: build\non:\n  pull_request:\n  workflow_dispatch:\njobs:\n  build:\n    runs-on: x\n"
LOG = "# Changelog\n\n## [Unreleased]\n\n## [2.8.0] - 2026-11-30\n\n### Added\n\n- a check\n\n## [2.7.0] - 2026-11-30\n"


class Fake:
    # A recorded GitHub: branch heads, required checks per branch, check runs per commit, tags and open-issue holds; it records every call that changes something.

    def __init__(self, checks, need=("test",), work_need=("test",), tags=(), hold="", contained=True, workflows=None, refused=False, failed=(), waiting=0, branches=None, attempts=None, log=LOG):
        self.log = log
        self.heads = {"main": "m" * 40, "working": "w" * 40}
        self.need = {"main": list(need), "working": list(work_need)}
        self.runs = checks
        self.tags = set(tags)
        self.hold = hold
        self.contained = contained
        self.flows = workflows if workflows is not None else {"ci.yml": CI, "build.yml": BUILD}
        self.refused = refused
        self.failed = list(failed)
        self.waiting = waiting
        self.branches = dict(branches or {})
        # The run attempt of the workflow run behind each check name; a name it leaves out has no workflow run.
        self.attempts = attempts if attempts is not None else {}
        self.done = []

    def head(self, branch):
        return self.heads[branch]

    def contains(self, older, newer):
        return self.contained

    def file_at(self, sha, path):
        return self.log

    def rules(self, branch):
        return [{"type": "pull_request"}, {"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": c} for c in self.need[branch]]}}]

    def checks(self, sha):
        return [{"name": n, "status": "completed" if s not in ship.WAITING else s, "conclusion": None if s in ship.WAITING else s, "started_at": "2026-11-30T00:00:00Z", "id": 1} for n, s in self.runs.get(sha, {}).items()]

    def tag_exists(self, tag):
        return tag in self.tags

    def release_branches(self):
        return dict(self.branches)

    def cut(self, branch, sha):
        self.branches[branch] = sha
        self.done.append(("cut", branch, sha[:1]))

    def delete_branch(self, branch):
        self.branches.pop(branch, None)
        self.done.append(("delete", branch))

    def failed_runs(self, sha, names):
        return sorted({(100 + sorted(self.attempts).index(n), self.attempts[n]) if n in self.attempts else None for n in names}, key=str)

    def rerun_failed(self, run_id):
        self.done.append(("rerun failed", run_id))

    def workflows(self):
        return self.flows

    def dispatch(self, workflow, branch):
        self.done.append(("dispatch", workflow, branch))

    def pull_request(self, base, head, title, body):
        self.done.append(("pull request", base, head, title))
        return 112

    def open_issues_hold(self, number):
        return self.hold

    def merge(self, number, sha):
        if self.refused:
            return False
        self.done.append(("merge", number, sha[:1]))
        return True

    def rerun_waiting(self, sha):
        if self.waiting:
            self.done.append(("rerun", self.waiting, sha[:1]))
        return self.waiting

    def failures(self):
        return list(self.failed)

    def close(self, number, comment):
        self.failed.remove(number)
        self.done.append(("close", number))

    def release(self, tag, title, notes):
        self.done.append(("release", tag, title, "a check" in notes))

    def issue(self, title, body):
        self.done.append(("issue", title, "DECISIONS.md:154" in body))


def cases():
    del RESULTS[:]
    version, notes = ship.changelog(LOG)
    case("the newest version heading and its text are read, not Unreleased", version == "2.8.0" and "a check" in notes and "2.7.0" not in notes, str((version, notes)))
    case("a changelog with no version heading names none", ship.changelog("# Changelog\n\n## [Unreleased]\n") == (None, ""))
    pending = LOG.replace("## [Unreleased]\n\n", "## [Unreleased]\n\n### Fixed\n\n- a fix\n\n")
    case("an empty Unreleased section lists no change, and one with an entry does (issue 25)", not ship.unreleased(LOG) and ship.unreleased(pending))
    case("a commit whose required checks all passed is passed", ship.gate(["test", "build"], {"test": "success", "build": "success"}) == ("passed", []))
    case("a failed required check outranks a missing one", ship.gate(["test", "build"], {"test": "failure"}) == ("failed", ["test"]))
    case("a required check that never ran is missing", ship.gate(["test", "build"], {"test": "success"}) == ("missing", ["build"]))
    case("a required check still in progress is running", ship.gate(["test"], {"test": "in_progress"}) == ("running", ["test"]))
    case("a check is mapped to the dispatchable workflow that defines its job", ship.dispatchable({"ci.yml": CI, "build.yml": BUILD}, ["build"]) == {"build": "build.yml"})
    case("a job in a workflow with no manual dispatch maps to none", ship.dispatchable({"b.yml": BUILD.replace("  workflow_dispatch:\n", "")}, ["build"]) == {"build": None})
    w, m = "w" * 40, "m" * 40
    home = os.getcwd()
    # Holds the 2 checkouts the cases run in, and goes when the cases end.
    holder = tempfile.TemporaryDirectory(prefix="ship-")
    plain, templated = os.path.join(holder.name, "plain"), os.path.join(holder.name, "templated")
    os.makedirs(plain)
    os.makedirs(os.path.join(templated, "scripts"))
    open(os.path.join(templated, ship.RELEASE_ISSUES), "w").close()
    os.chdir(plain)
    try:
        hub = Fake({w: {"test": "success"}}, log=pending)
        case("working whose Unreleased lists a change cuts and tags nothing, as the package build would refuse it (issue 25)", ship.step(hub, "studio-policy") == ("CHANGELOG.md on working lists changes under [Unreleased]; move them under a new version heading to ship them", "") and hub.done == [], str(hub.done))
        hub = Fake({w: {"test": "success"}}, tags={"v2.8.0"})
        case("a version already tagged ships nothing", ship.step(hub, "studio-policy") == ("v2.8.0 is released; nothing new to ship", "") and hub.done == [], str(hub.done))
        hub = Fake({w: {"test": "success"}})
        message, tag = ship.step(hub, "studio-policy")
        case("working with every check main requires passed is cut to release/2.8.0, merged from it, tagged and released, and the branch goes", tag == "v2.8.0" and hub.done == [("cut", "release/2.8.0", "w"), ("pull request", "main", "release/2.8.0", "Release studio-policy 2.8.0"), ("merge", 112, "w"), ("release", "v2.8.0", "studio-policy 2.8.0", True), ("delete", "release/2.8.0")], str(hub.done))
        r = "r" * 40
        hub = Fake({w: {"test": "success"}, r: {"test": "success"}}, refused=True)
        ship.step(hub, "studio-policy")
        hub.heads["working"] = "x" * 40
        hub.done = []
        message, tag = ship.step(hub, "studio-policy")
        case("a merge into working after the cut leaves the release pull request's head unchanged", hub.branches == {"release/2.8.0": w} and hub.done == [("pull request", "main", "release/2.8.0", "Release studio-policy 2.8.0")] and "waits" in message, message + str(hub.done))
        hub = Fake({r: {"test": "success"}}, branches={"release/2.8.0": r, "release/2.7.0": "o" * 40}, tags={"v2.7.0"})
        hub.heads["working"] = "x" * 40
        message, tag = ship.step(hub, "studio-policy")
        case("an open release branch ships its own commit, not working's, and a tagged one is passed over", tag == "v2.8.0" and hub.done == [("pull request", "main", "release/2.8.0", "Release studio-policy 2.8.0"), ("merge", 112, "r"), ("release", "v2.8.0", "studio-policy 2.8.0", True), ("delete", "release/2.8.0")], str(hub.done))
        hub = Fake({w: {"test": "failure"}}, attempts={"test": 1})
        message, tag = ship.step(hub, "studio-policy")
        case("a required check that failed on its first attempt has its failed jobs rerun and the step waits", tag == "" and "reran" in message and hub.done == [("rerun failed", 100)], message + str(hub.done))
        hub = Fake({w: {"test": "failure"}}, attempts={"test": 2})
        try:
            ship.step(hub, "studio-policy")
            raised = False
        except RuntimeError as error:
            raised = "again after 1 rerun" in str(error)
        case("a required check that failed on attempt 2 stops the ship with an error and nothing reruns", raised and hub.done == [], str(hub.done))
        case("a skipped required check counts as passed, as GitHub counts it", ship.gate(["test", "build"], {"test": "success", "build": "skipped"}) == ("passed", []))
        hub = Fake({w: {"test": "success"}}, need=("test", "build"))
        message, tag = ship.step(hub, "ProjectBeam")
        case("a check main requires that never ran on working is started there and nothing merges", tag == "" and hub.done == [("dispatch", "build.yml", "working")], str(hub.done))
        hub = Fake({w: {"test": "success", "build": "in_progress"}}, need=("test", "build"))
        case("a required check still running holds the merge", ship.step(hub, "ProjectBeam")[1] == "" and hub.done == [], str(hub.done))
        hub = Fake({w: {"test": "failure"}})
        try:
            ship.step(hub, "studio-policy")
            raised = False
        except RuntimeError as error:
            raised = "failed the check(s) test" in str(error)
        case("a failed required check stops the ship with an error and nothing merges", raised and hub.done == [], str(hub.done))
        hub = Fake({w: {"test": "success"}}, need=("test", "lint"))
        try:
            ship.step(hub, "studio-policy")
            raised = False
        except RuntimeError as error:
            raised = "lint" in str(error)
        case("a required check no workflow can start stops the ship with an error", raised and hub.done == [], str(hub.done))
    finally:
        os.chdir(home)
    os.chdir(templated)
    try:
        hub = Fake({w: {"test": "success"}}, hold="#34 is open")
        message, tag = ship.step(hub, "project-template")
        case("an open issue the release does not close holds it after the pull request opens", tag == "" and "#34 is open" in message and hub.done == [("cut", "release/2.8.0", "w"), ("pull request", "main", "release/2.8.0", "Release project-template 2.8.0")], str(hub.done))
        hub = Fake({w: {"test": "success"}, m: {}})
        message, tag = ship.step(hub, "project-template")
        case("a shipped release starts the checks working requires on main's new commit", tag == "v2.8.0" and hub.done[-1] == ("dispatch", "ci.yml", "main"), str(hub.done))
        hub = Fake({m: {}}, contained=False)
        message, tag = ship.step(hub, "project-template")
        case("main not yet merged back starts working's checks on main first", hub.done == [("dispatch", "ci.yml", "main")] and tag == "", str(hub.done))
        hub = Fake({m: {"test": "success"}}, contained=False)
        message, tag = ship.step(hub, "project-template")
        case("main with its checks passed is merged back into working before any new release", hub.done == [("pull request", "working", "main", "Merge main back into working"), ("merge", 112, "m")], str(hub.done))
        hub = Fake({m: {"test": "success"}}, contained=False, refused=True, waiting=1)
        message, tag = ship.step(hub, "project-template")
        case("a merge back the rules still refuse waits, reruns the run waiting for approval and raises nothing", tag == "" and "waits" in message and hub.done == [("pull request", "working", "main", "Merge main back into working"), ("rerun", 1, "m")], message + str(hub.done))
        hub = Fake({w: {"test": "success"}}, refused=True)
        message, tag = ship.step(hub, "project-template")
        case("a release the rules still refuse waits and releases nothing", tag == "" and "waits" in message and not any(d[0] == "release" for d in hub.done), message + str(hub.done))
        hub = Fake({w: {"test": "success"}}, refused=True, waiting=1)
        message, tag = ship.step(hub, "project-template")
        case("a release the rules refuse after its hold cleared reruns its stale pull request run", tag == "" and ("rerun", 1, "w") in hub.done, message + str(hub.done))
        sent = []
        github = ship.GitHub("orrerium-studios/project-template")
        github.api = lambda path: [{"workflow_runs": [{"check_suite_id": 7}]}] if "event=pull_request" in path else [{"check_runs": [{"name": "test", "check_suite": {"id": 7}, "conclusion": "failure"}, {"name": "test", "check_suite": {"id": 8}, "conclusion": "success"}]}]
        kept = github.checks("w" * 40)
        github = ship.GitHub("orrerium-studios/project-template")
        github.checks = lambda sha: [{"name": "build", "check_suite": {"id": 9}, "conclusion": "failure", "started_at": "2026-12-04T06:36:00Z", "id": 3}, {"name": "test", "check_suite": {"id": 8}, "conclusion": "success", "started_at": "2026-12-04T06:30:00Z", "id": 2}]
        github.api = lambda path: [{"workflow_runs": [{"id": 41, "check_suite_id": 9, "run_attempt": 1}, {"id": 40, "check_suite_id": 8, "run_attempt": 1}]}]
        case("a failed check is traced to its workflow run and that run's attempt", github.failed_runs("m" * 40, ["build"]) == [(41, 1)] and github.failed_runs("m" * 40, ["lint"]) == [], str(github.failed_runs("m" * 40, ["build"])))
        case("a branch is judged without the release pull request's own run on the same commit", [r["check_suite"]["id"] for r in kept] == [8], str(kept))
    finally:
        os.chdir(home)
    os.chdir(plain)
    try:
        hub = Fake({w: {"test": "success"}}, contained=False)
        case("a repository with no open-issue check never merges main back", ship.step(hub, "studio-policy")[1] == "v2.8.0" and not any(d[0] == "dispatch" for d in hub.done), str(hub.done))
    finally:
        os.chdir(home)
    os.chdir(plain)
    try:
        hub = Fake({w: {"test": "failure"}})
        try:
            ship.main(["--repo", "orrerium-studios/studio-policy", "--output", ""], hub)
            raised = False
        except RuntimeError:
            raised = True
        case("a failed step opens 1 issue naming the ruling and the run still fails", raised and hub.done == [("issue", "Failed ship", True)], str(hub.done))
        hub = Fake({w: {"test": "failure"}}, failed=[60])
        try:
            ship.main(["--repo", "orrerium-studios/studio-policy", "--output", ""], hub)
        except RuntimeError:
            pass
        case("a failed step with a failure issue already open opens no second one", hub.done == [], str(hub.done))
        hub = Fake({w: {"test": "success"}}, failed=[60, 61])
        ship.main(["--repo", "orrerium-studios/studio-policy", "--output", ""], hub)
        case("a run that completes its step closes every open failure issue", ("close", 60) in hub.done and ("close", 61) in hub.done and hub.failed == [], str(hub.done))
        hub = Fake({w: {"test": "success"}}, failed=[60])
        sent = []
        hub_gh = ship.GitHub("orrerium-studios/studio-policy")
        hub_gh.gh = lambda *args: (_ for _ in ()).throw(RuntimeError("gh pr failed: GraphQL: Repository rule violations found Required status check \"test\" is expected."))
        case("a merge GitHub's rules refuse reads as not merged", hub_gh.merge(59, "m" * 40) is False)
        sent = []
        github = ship.GitHub("orrerium-studios/studio-policy")
        github.gh = lambda *args: sent.append(args) or ""
        github.issue("Failed ship", "body")
        labels = [sent[0][i + 1] for i, word in enumerate(sent[0]) if word == "--label"] if sent else []
        case("the failure issue carries the label bug and not release-blocker, so it cannot hold the release that would close it", labels == ["bug"], str(sent))
        out = os.path.join(plain, "output.txt")
        hub = Fake({w: {"test": "success"}})
        ship.main(["--repo", "orrerium-studios/studio-policy", "--output", out], hub)
        case("a shipped release writes its tag to the run's output and is titled by the repository's name", open(out, encoding="utf-8").read() == "tag=v2.8.0\n" and ("release", "v2.8.0", "studio-policy 2.8.0", True) in hub.done, str(hub.done))
    finally:
        os.chdir(home)
    saved = ship.step
    try:
        taken = []
        ship.step = lambda hub, title: taken.append(1) or ("started ci.yml on main for test", "")
        ship.main(["--repo", "orrerium-studios/project-template", "--output", ""], Fake({}))
        case("a run takes 1 step and never waits on the run it started", len(taken) == 1, f"{len(taken)} steps")
    finally:
        ship.step = saved
    print(f"ship: {sum(RESULTS)} of {len(RESULTS)} passed")
    holder.cleanup()
    return list(RESULTS)


class Ship(unittest.TestCase):
    def test_each_step_against_a_recorded_github(self):
        results = cases()
        self.assertTrue(results and all(results), f"{results.count(False)} of {len(results)} cases failed")


if __name__ == "__main__":
    unittest.main()
