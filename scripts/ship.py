#!/usr/bin/env python3
# Ships the repository's next release once working passes every check main requires: cuts the branch release/<version> from working at the commit whose checks passed (GitFlow, Driessen: a release branch freezes the release's content, project-template issue 77), opens or reuses its pull request into main, merges it, tags and publishes the release, and merges main back into working where the repository's checks need that.
# Usage: python scripts/ship.py [--repo <owner/name>] [--title <release title prefix>] [--release-issues <path>] [--output <GITHUB_OUTPUT file>]; the repository defaults to the run's GITHUB_REPOSITORY and the title to its name; a step that fails opens an issue labeled bug assigned to JP (studio-policy docs/DECISIONS.md:154), and a later run that completes its step closes it.
# Runs in the repository's checkout; each run takes the next step GitHub's state allows and ends, and the next finished check run starts it again (JP, 2026-11-30, studio-policy docs/DECISIONS.md:154). Tests: python -I scripts/test_ship.py.
import argparse
import base64
import json
import os
import re
import subprocess
import sys

VERSION = re.compile(r"^## \[(\d+\.\d+\.\d+)\]", re.M)
WAITING = ("queued", "in_progress", "pending", "waiting", "requested")
# The conclusions GitHub counts as passed for a required check: a skipped job reports its check as passed (GitHub documentation, "Handling skipped but required checks").
PASSED = ("success", "skipped", "neutral")
# The prefix of a release branch, cut from working for 1 version (project-template issue 77).
RELEASE = "release/"
RELEASE_ISSUES = os.path.join("scripts", "release_issues.py")
FAILED = "Failed ship"
# The texts GitHub answers a merge with while the base branch's rules refuse it.
REFUSED = ("Repository rule violations", "base branch policy prohibits", "is not mergeable")


def changelog(text):
    # The newest version heading of a Keep a Changelog file and the text under it, or (None, "").
    found = VERSION.search(text)
    if not found:
        return None, ""
    rest = text[found.end():]
    following = re.search(r"^## \[", rest, re.M)
    return found.group(1), rest[:following.start() if following else len(rest)].strip()


def unreleased(text):
    # True when the [Unreleased] section of a Keep a Changelog file lists a change, which studio-policy deploy/build_package.py refuses to package (issue 25).
    found = re.search(r"^## \[Unreleased\]", text, re.M)
    if not found:
        return False
    rest = text[found.end():]
    following = re.search(r"^## \[", rest, re.M)
    return bool(rest[:following.start() if following else len(rest)].strip())


def required(rules):
    # The check names a branch's rules require, from GitHub's answer for the branch's rules.
    return sorted({c["context"] for r in rules if r.get("type") == "required_status_checks" for c in r["parameters"]["required_status_checks"]})


def states(runs):
    # The newest state of each check run by name: its conclusion once finished, else its status.
    newest = {}
    for run in sorted(runs, key=lambda r: (r.get("started_at") or "", r.get("id") or 0)):
        newest[run["name"]] = run.get("conclusion") or run.get("status")
    return newest


def gate(needed, held):
    # Sorts the required checks of a commit: ("failed", names), ("missing", names), ("running", names) or ("passed", []).
    failed = [c for c in needed if c in held and held[c] not in WAITING and held[c] not in PASSED]
    missing = [c for c in needed if c not in held]
    running = [c for c in needed if c in held and held[c] in WAITING]
    return ("failed", failed) if failed else ("missing", missing) if missing else ("running", running) if running else ("passed", [])


def dispatchable(workflows, contexts):
    # The workflow file that defines each check name as a job and can be dispatched, from {file: text}; a name no such file defines maps to None.
    found = {}
    for context in contexts:
        found[context] = None
        for name, text in sorted(workflows.items()):
            jobs = text.split("\njobs:", 1)[1] if "\njobs:" in text else ""
            defined = set(re.findall(r"^  ([\w-]+):\s*$", jobs, re.M)) | set(re.findall(r"^    name:\s*['\"]?([^'\"\n]+?)['\"]?\s*$", jobs, re.M))
            if context in defined and re.search(r"^\s+workflow_dispatch:", text.split("\njobs:", 1)[0], re.M):
                found[context] = name
                break
    return found


class GitHub:
    # The calls ship makes, through the GitHub CLI and git in the checkout.

    def __init__(self, repo):
        self.repo = repo

    def gh(self, *args):
        done = subprocess.run(["gh", *args], capture_output=True, text=True, encoding="utf-8")
        if done.returncode != 0:
            raise RuntimeError(f"gh {' '.join(args[:2])} failed: {(done.stdout + done.stderr).strip()[-400:]}")
        return done.stdout

    def api(self, path):
        return json.loads(self.gh("api", "--paginate", "--slurp", path) or "[]")

    def head(self, branch):
        return self.gh("api", f"repos/{self.repo}/commits/{branch}", "--jq", ".sha").strip()

    def contains(self, older, newer):
        return self.gh("api", f"repos/{self.repo}/compare/{older}...{newer}", "--jq", ".status").strip() in ("ahead", "identical")

    def file_at(self, sha, path):
        return base64.b64decode(self.gh("api", f"repos/{self.repo}/contents/{path}?ref={sha}", "--jq", ".content")).decode("utf-8")

    def rules(self, branch):
        return [r for page in self.api(f"repos/{self.repo}/rules/branches/{branch}") for r in page]

    def checks(self, sha):
        # A branch is judged by its own runs: a pull request's run on the same commit (the release's own, which also checks open issues) is left out.
        pulls = {r["check_suite_id"] for page in self.api(f"repos/{self.repo}/actions/runs?head_sha={sha}&event=pull_request") for r in page["workflow_runs"]}
        return [r for page in self.api(f"repos/{self.repo}/commits/{sha}/check-runs?per_page=100") for r in page["check_runs"] if (r.get("check_suite") or {}).get("id") not in pulls]

    def release_branches(self):
        # {branch name: head commit} of each branch under release/.
        found = self.gh("api", f"repos/{self.repo}/git/matching-refs/heads/{RELEASE}", "--jq", ".[] | .ref + \" \" + .object.sha")
        return {ref[len("refs/heads/"):]: sha for ref, sha in (line.split() for line in found.splitlines() if line.strip())}

    def cut(self, branch, sha):
        self.gh("api", "-X", "POST", f"repos/{self.repo}/git/refs", "-f", f"ref=refs/heads/{branch}", "-f", f"sha={sha}")

    def delete_branch(self, branch):
        # A released branch goes (GitFlow, Driessen); a branch that cannot be deleted stays and is passed over, because its version is tagged.
        try:
            self.gh("api", "-X", "DELETE", f"repos/{self.repo}/git/refs/heads/{branch}")
        except RuntimeError:
            pass

    def failed_runs(self, sha, names):
        # (workflow run id, run attempt) of the run behind the newest check run of each name, or None for a check no workflow run of the commit made.
        newest = {}
        for run in sorted(self.checks(sha), key=lambda r: (r.get("started_at") or "", r.get("id") or 0)):
            newest[run["name"]] = run
        runs = {r["check_suite_id"]: (r["id"], r.get("run_attempt") or 1) for page in self.api(f"repos/{self.repo}/actions/runs?head_sha={sha}") for r in page["workflow_runs"]}
        return sorted({runs.get((newest[n].get("check_suite") or {}).get("id")) for n in names if n in newest}, key=str)

    def rerun_failed(self, run_id):
        self.gh("api", "-X", "POST", f"repos/{self.repo}/actions/runs/{run_id}/rerun-failed-jobs")

    def tag_exists(self, tag):
        found = subprocess.run(["gh", "api", f"repos/{self.repo}/git/matching-refs/tags/{tag}", "--jq", f'[.[] | select(.ref == "refs/tags/{tag}")] | length'], capture_output=True, text=True, encoding="utf-8")
        if found.returncode != 0:
            raise RuntimeError(f"the tags of {self.repo} could not be read: {(found.stdout + found.stderr).strip()[-300:]}")
        return found.stdout.strip() != "0"

    def workflows(self):
        folder = os.path.join(".github", "workflows")
        return {n: open(os.path.join(folder, n), encoding="utf-8").read() for n in os.listdir(folder) if n.endswith((".yml", ".yaml"))} if os.path.isdir(folder) else {}

    def dispatch(self, workflow, branch):
        self.gh("workflow", "run", workflow, "--repo", self.repo, "--ref", branch)

    def pull_request(self, base, head, title, body):
        found = json.loads(self.gh("pr", "list", "--repo", self.repo, "--base", base, "--head", head, "--state", "open", "--json", "number"))
        if found:
            return found[0]["number"]
        url = self.gh("pr", "create", "--repo", self.repo, "--base", base, "--head", head, "--title", title, "--body", body).strip()
        return int(url.rstrip("/").rsplit("/", 1)[1])

    def open_issues_hold(self, number):
        if not os.path.isfile(RELEASE_ISSUES):
            return ""
        done = subprocess.run([sys.executable, RELEASE_ISSUES, "--pull-request", str(number)], capture_output=True, text=True, encoding="utf-8")
        return "" if done.returncode == 0 else (done.stdout + done.stderr).strip()

    def merge(self, number, sha):
        # Returns False when the base branch's rules still refuse the merge (a required check not yet passed on the pull request), so the step waits instead of failing.
        try:
            self.gh("pr", "merge", str(number), "--repo", self.repo, "--merge", "--match-head-commit", sha)
        except RuntimeError as error:
            if any(words in str(error) for words in REFUSED):
                return False
            raise
        return True

    def rerun_waiting(self, sha):
        # Reruns each pull request run on the commit that waits for approval or failed; the step calls it only once the branch's own checks passed and no issue holds the merge, so such a run is stale. Returns how many.
        waiting = [r for page in self.api(f"repos/{self.repo}/actions/runs?head_sha={sha}&event=pull_request") for r in page["workflow_runs"] if r.get("status") == "completed" and r.get("conclusion") in ("action_required", "failure")]
        for run in waiting:
            self.gh("api", "-X", "POST", f"repos/{self.repo}/actions/runs/{run['id']}/rerun")
        return len(waiting)

    def failures(self):
        found = json.loads(self.gh("issue", "list", "--repo", self.repo, "--state", "open", "--search", f'"{FAILED}" in:title', "--json", "number,title"))
        return [i["number"] for i in found if i["title"] == FAILED]

    def close(self, number, comment):
        self.gh("issue", "close", str(number), "--repo", self.repo, "--reason", "completed", "--comment", comment)

    def issue(self, title, body):
        self.gh("issue", "create", "--repo", self.repo, "--title", title, "--label", "bug", "--assignee", "kindaginga", "--body", body)

    def release(self, tag, title, notes):
        self.gh("release", "create", tag, "--repo", self.repo, "--target", "main", "--title", title, "--notes", notes or title)


def checks_ready(hub, sha, branch, base):
    # Starts the checks base requires that never ran on the commit and reruns once a check that failed on its first attempt; returns None when all passed, else what the step waits on.
    state, names = gate(required(hub.rules(base)), states(hub.checks(sha)))
    if state == "failed":
        # Retry once, then alert (Google SRE workbook): a run on its first attempt has its failed jobs run again, and a failure on a later attempt, or of a check no workflow run made, stops the ship (project-template issue 78).
        runs = hub.failed_runs(sha, names)
        if runs and all(run is not None and run[1] == 1 for run in runs):
            for run_id, _ in runs:
                hub.rerun_failed(run_id)
            return f"reran the failed jobs of {len(runs)} run(s) for {', '.join(names)} on {branch} {sha[:10]}"
        raise RuntimeError(f"{branch} {sha[:10]} failed the check(s) {', '.join(names)} that {base} requires" + (" again after 1 rerun" if runs and None not in runs else ""))
    if state == "missing":
        files = dispatchable(hub.workflows(), names)
        lost = [c for c, f in files.items() if f is None]
        if lost:
            raise RuntimeError(f"no dispatchable workflow defines the check(s) {', '.join(lost)} that {base} requires")
        for workflow in sorted(set(files.values())):
            hub.dispatch(workflow, branch)
        return f"started {', '.join(sorted(set(files.values())))} on {branch} for {', '.join(names)}"
    if state == "running":
        return f"waiting on {', '.join(names)} for {branch} {sha[:10]}"
    return None


def step(hub, title):
    # Takes the next step toward a shipped release; returns (message, tag shipped or "").
    main, work = hub.head("main"), hub.head("working")
    merge_back = os.path.isfile(RELEASE_ISSUES)
    if merge_back and not hub.contains(main, work):
        waiting = checks_ready(hub, main, "main", "working")
        if waiting:
            return waiting, ""
        number = hub.pull_request("working", "main", "Merge main back into working", "Merges the release on main back into working (GitFlow, Driessen).")
        if not hub.merge(number, main):
            rerun = hub.rerun_waiting(main)
            return f"pull request {number} that merges main back waits on the checks working requires" + (f"; reran {rerun} of its run(s)" if rerun else ""), ""
        return f"merged main back into working through pull request {number}", ""
    # A release branch whose version is not yet tagged is the release in progress: merges into working after the cut leave it, and its pull request's head, unchanged (project-template issue 77).
    open_branches = {b: sha for b, sha in hub.release_branches().items() if not hub.tag_exists(f"v{b[len(RELEASE):]}")}
    if open_branches:
        branch = min(open_branches, key=lambda b: [int(part) if part.isdigit() else 0 for part in b[len(RELEASE):].split(".")])
        sha = open_branches[branch]
        version, notes = branch[len(RELEASE):], changelog(hub.file_at(sha, "CHANGELOG.md"))[1]
        tag = f"v{version}"
        waiting = checks_ready(hub, sha, branch, "main")
        if waiting:
            return waiting, ""
    else:
        log = hub.file_at(work, "CHANGELOG.md")
        if unreleased(log):
            return "CHANGELOG.md on working lists changes under [Unreleased]; move them under a new version heading to ship them", ""
        version, notes = changelog(log)
        if version is None:
            return "CHANGELOG.md on working names no version", ""
        tag = f"v{version}"
        if hub.tag_exists(tag):
            return f"{tag} is released; nothing new to ship", ""
        waiting = checks_ready(hub, work, "working", "main")
        if waiting:
            return waiting, ""
        branch, sha = f"{RELEASE}{version}", work
        hub.cut(branch, sha)
    number = hub.pull_request("main", branch, f"Release {title} {version}", notes)
    held = hub.open_issues_hold(number)
    if held:
        return f"{tag} is held by open issues it does not close (docs/DECISIONS.md, 2026-11-14):\n{held}", ""
    if not hub.merge(number, sha):
        rerun = hub.rerun_waiting(sha)
        return f"release pull request {number} waits on the checks main requires" + (f"; reran {rerun} of its run(s)" if rerun else ""), ""
    hub.release(tag, f"{title} {version}", notes)
    hub.delete_branch(branch)
    if merge_back:
        checks_ready(hub, hub.head("main"), "main", "working")
    return f"shipped {tag} through pull request {number}", tag


def main(argv=None, hub=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--title", default="")
    parser.add_argument("--release-issues", default=RELEASE_ISSUES)
    parser.add_argument("--output", default=os.environ.get("GITHUB_OUTPUT", ""))
    args = parser.parse_args(argv)
    if not args.repo:
        parser.error("--repo is needed outside a GitHub Actions run")
    globals()["RELEASE_ISSUES"] = args.release_issues
    hub = hub or GitHub(args.repo)
    # 1 step per run: the job never waits on a run it started, which would hold the runner that run needs (project-template issue 73); the merge or pull request a step makes with the ship App's token starts the next run.
    message, tag = one_step(hub, args)
    print(message)
    if args.output:
        with open(args.output, "a", encoding="utf-8") as handle:
            handle.write(f"tag={tag}\n")


def one_step(hub, args):
    # Takes 1 step; a failure opens the issue row 154 asks for unless 1 is open, and a completed step closes every open one.
    try:
        message, tag = step(hub, args.title or args.repo.split("/")[-1])
    except Exception as error:
        run = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{args.repo}/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}"
        if hub.failures():
            raise
        hub.issue(FAILED, f"The ship workflow stopped and nothing more was released: {error}\n\nIts log: {run}\n\nRuling: studio-policy DECISIONS.md:154.")
        raise
    # A run that completes its step clears the failure an earlier run reported, so that report no longer holds a release (an alert resolves when its condition clears: Prometheus alerting rules).
    for number in hub.failures():
        hub.close(number, f"A later ship run completed its step ({message}), so this failure no longer holds a release.")
    return message, tag


if __name__ == "__main__":
    main()
