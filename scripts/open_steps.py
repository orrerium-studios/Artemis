#!/usr/bin/env python3
# Reads a repository's open GitHub issues as its open steps, defects before new work, passes over a blocked issue, and keeps the groups in progress within the limit in open_steps.json.
# Usage: python scripts/open_steps.py list --repo <owner/name>   (of the owner's issues, shows those due now, every issue with no due label, and a count of the rest per later stage)
#        python scripts/open_steps.py next --repo <owner/name>
#        python scripts/open_steps.py claim --repo <owner/name> --issue <number> [<number> ...]   (naming an issue of the group in progress adds the others to it)
#        python scripts/open_steps.py enforce --repo <owner/name>   (also takes the owner's assignment back from an issue that does not name each decision log row its title's words find)
import argparse
import json
import pathlib
import re
import shutil
import subprocess
import sys

CONFIG = json.loads((pathlib.Path(__file__).resolve().parent / "open_steps.json").read_text(encoding="utf-8"))
OWNER = CONFIG["owner_login"].lower()
# The label a claim puts on each issue of its group: GitHub does not let an App's bot be an assignee (JP, 2026-12-05, studio-policy docs/DECISIONS.md; C28).
PROGRESS = CONFIG["progress_label"]
PROGRESS_COLOR = "fbca04"
LIMIT = CONFIG["in_progress_limit"]
DEFECT = CONFIG["defect_label"].lower()
# A milestone title that marks a group, with the group's lowest issue number in it.
GROUP = re.compile(re.escape(CONFIG["group_milestone"]).replace(re.escape("{number}"), r"\d+"))
# A label that says at which stage the owner's decision is due, with the stage number in it.
DUE = re.compile(re.escape(CONFIG["due_label_prefix"]) + r"(\d+):", re.I)
FIELDS = "number,title,assignees,labels,milestone"
# The repository's decision log, read from the folder the program runs in.
LOG = pathlib.Path("docs") / "DECISIONS.md"
# Words of an issue title too common to find a ruling by.
COMMON = set("about after again against also because before being between could decide decides does doing during each from gets have here into issue issues made make makes more most must needs only other over same session sessions should some step steps than that their them then there these they this those through under until were what when where whether which while will with would your".split())


class GitHubError(Exception):
    pass


def gh(args):
    # Runs the GitHub CLI with these arguments and returns what it printed.
    program = shutil.which("gh")
    if not program:
        raise GitHubError("the GitHub CLI `gh` is not on the PATH.")
    run = subprocess.run([program] + args, capture_output=True, text=True, encoding="utf-8", timeout=120)
    if run.returncode != 0:
        raise GitHubError(f"gh {' '.join(args)} exited {run.returncode}: {run.stderr.strip()}")
    return run.stdout


def open_issues(repo):
    # The repository's open issues, lowest number first.
    listed = json.loads(gh(["issue", "list", "--repo", repo, "--state", "open", "--limit", "1000", "--json", FIELDS]))
    return sorted(listed, key=lambda issue: issue["number"])


def logins(issue):
    return {assignee["login"].lower() for assignee in issue["assignees"]}


def in_progress(issue):
    return PROGRESS.lower() in {label["name"].lower() for label in issue.get("labels") or []}


def is_defect(issue):
    return DEFECT in {label["name"].lower() for label in issue.get("labels") or []}


def split(issues):
    # Splits open issues into the owner's, the ones in progress and the ones waiting, the waiting defects ahead of the waiting new work.
    owner = [issue for issue in issues if OWNER in logins(issue)]
    progress = [issue for issue in issues if OWNER not in logins(issue) and in_progress(issue)]
    waiting = [issue for issue in issues if OWNER not in logins(issue) and not in_progress(issue)]
    return owner, progress, sorted(waiting, key=lambda issue: (not is_defect(issue), issue["number"]))


def group_milestone(issue):
    # The issue's milestone when it marks a group, or None.
    milestone = issue.get("milestone") or {}
    return milestone if GROUP.fullmatch(milestone.get("title") or "") else None


def claimed_groups(progress):
    # The issues in progress as the groups that were claimed: the issues under 1 group milestone are 1 group, and every other issue is a group of its own.
    found = {}
    for issue in progress:
        milestone = group_milestone(issue)
        found.setdefault(("milestone", milestone["number"]) if milestone else ("issue", issue["number"]), []).append(issue)
    return list(found.values())


def numbers(issues):
    return ", ".join(f"#{issue['number']}" for issue in issues)


def count(items, word):
    return f"{len(items)} {word}{'' if len(items) == 1 else 's'}"


def open_blockers(repo, number):
    # The open issues GitHub's issue dependencies list as blocking this issue, as owner/name#number.
    pages = json.loads(gh(["api", f"repos/{repo}/issues/{number}/dependencies/blocked_by?per_page=100", "--paginate", "--slurp"]))
    return [f"{blocker['repository_url'].split('/repos/', 1)[1]}#{blocker['number']}" for page in pages for blocker in page if blocker.get("state") == "open"]


def next_group(issues, blockers=lambda number: []):
    # The waiting issues a session may take as 1 group, the waiting issues passed over as blocked with their open blockers, and the reason when no issue may be taken.
    _, progress, waiting = split(issues)
    if len(claimed_groups(progress)) >= LIMIT:
        return [], [], f"{numbers(progress)} in progress, and the limit is {LIMIT} per repository, counted in groups"
    if not waiting:
        return [], [], "no issue is waiting"
    blocked = [(issue, found) for issue in waiting for found in [blockers(issue["number"])] if found]
    free = [issue for issue in waiting if issue["number"] not in {entry["number"] for entry, _ in blocked}]
    if not free:
        return [], blocked, f"every waiting issue is blocked: {numbers([entry for entry, _ in blocked])}"
    return [issue for issue in free if is_defect(issue)] or free, blocked, ""


def claimed_at(repo, number):
    # When the in progress label was last put on the issue, as GitHub's event time.
    pages = json.loads(gh(["api", f"repos/{repo}/issues/{number}/events?per_page=100", "--paginate", "--slurp"]))
    times = [event["created_at"] for page in pages for event in page if event.get("event") == "labeled" and ((event.get("label") or {}).get("name") or "").lower() == PROGRESS.lower()]
    return max(times) if times else ""


def milestones(repo, state):
    pages = json.loads(gh(["api", "--method", "GET", f"repos/{repo}/milestones", "-f", f"state={state}", "-f", "per_page=100", "--paginate", "--slurp"]))
    return [milestone for page in pages for milestone in page]


def mark_group(repo, number):
    # The title of the milestone that marks the group whose lowest issue has this number, created or opened again on GitHub.
    title = CONFIG["group_milestone"].format(number=number)
    existing = [milestone for milestone in milestones(repo, "all") if milestone["title"] == title]
    if not existing:
        gh(["api", "--method", "POST", f"repos/{repo}/milestones", "-f", f"title={title}", "-f", f"description={CONFIG['group_description']}"])
    elif existing[0]["state"] != "open":
        gh(["api", "--method", "PATCH", f"repos/{repo}/milestones/{existing[0]['number']}", "-f", "state=open"])
    return title


def give_back(repo, issue):
    # Takes the in progress label and the group milestone off the issue.
    gh(["issue", "edit", str(issue["number"]), "--repo", repo, "--remove-label", PROGRESS] + (["--remove-milestone"] if group_milestone(issue) else []))


def trim(repo, issues=None):
    # Takes the in progress label back from every group in progress beyond the limit, keeping the groups claimed first.
    _, progress, _ = split(open_issues(repo) if issues is None else issues)
    taken = claimed_groups(progress)
    if len(taken) <= LIMIT:
        return [], progress
    ordered = sorted(taken, key=lambda group: (min(claimed_at(repo, issue["number"]) for issue in group), group[0]["number"]))
    kept = [issue for group in ordered[:LIMIT] for issue in group]
    over = [issue for group in ordered[LIMIT:] for issue in group]
    for issue in over:
        give_back(repo, issue)
        gh(["issue", "comment", str(issue["number"]), "--repo", repo, "--body", f"The work in progress limit of this repository is {LIMIT}, counted in groups, and {numbers(kept)} holds it, taken first. This issue waits until a place is free."])
    return over, kept


def close_finished(repo):
    # Closes each group milestone that has no open issue left, and returns their titles.
    done = [milestone for milestone in milestones(repo, "open") if GROUP.fullmatch(milestone["title"]) and milestone["open_issues"] == 0]
    for milestone in done:
        gh(["api", "--method", "PATCH", f"repos/{repo}/milestones/{milestone['number']}", "-f", "state=closed"])
    return [milestone["title"] for milestone in done]


def due_stage(issue):
    # The lowest stage number and its label among the issue's due labels, or None when it has none.
    found = sorted((int(match.group(1)), label["name"]) for label in issue.get("labels") or [] for match in [DUE.match(label["name"])] if match)
    return found[0] if found else None


def due_now(owner):
    # The owner's issues of the lowest stage that has an open one together with every issue that has no due label, the heading that counts them, and the line that counts the rest per later stage.
    stages = {issue["number"]: due_stage(issue) for issue in owner}
    labeled = [stage for stage in stages.values() if stage]
    if not labeled:
        return owner, f"For {CONFIG['owner_login']}: {len(owner)}", ""
    lowest = min(number for number, _ in labeled)
    shown = [issue for issue in owner if not stages[issue["number"]] or stages[issue["number"]][0] == lowest]
    later = {}
    for number, name in sorted(stage for stage in labeled if stage[0] != lowest):
        later.setdefault(number, [name, 0])[1] += 1
    unlabeled = [issue for issue in owner if not stages[issue["number"]]]
    heading = f"For {CONFIG['owner_login']}: {len(shown)} due now of {len(owner)} ({min(name for number, name in labeled if number == lowest)}" + (f", {count(unlabeled, 'issue')} with no due label)" if unlabeled else ")")
    return shown, heading, "Later: " + ", ".join(f"{total} {name}" for name, total in later.values()) if later else ""


def show(repo):
    owner, progress, waiting = split(open_issues(repo))
    defects = [issue for issue in waiting if is_defect(issue)]
    work = [issue for issue in waiting if not is_defect(issue)]
    shown, heading, later = due_now(owner)
    print(heading)
    for issue in shown:
        print(f"  #{issue['number']} {issue['title']}")
    if later:
        print(later)
    for label, group in ((f"In progress: {count(progress, 'issue')} in {count(claimed_groups(progress), 'group')}", progress), (f"Waiting defects: {len(defects)}", defects), (f"Waiting new work: {len(work)}", work)):
        print(label)
        for issue in group:
            print(f"  #{issue['number']} {issue['title']}")
    return 0


def show_next(repo):
    group, blocked, reason = next_group(open_issues(repo), lambda number: open_blockers(repo, number))
    print(f"next: {numbers(group)} ({'defects' if is_defect(group[0]) else 'new work'})" if group else f"next: none ({reason})")
    for issue in group:
        print(f"  #{issue['number']} {issue['title']}")
    for issue, found in blocked:
        print(f"passed over: #{issue['number']} {issue['title']}, blocked by {', '.join(found)}")
    return 0


def started_here(repo):
    # Returns why the folder the program runs in shows no start of work on the repository: a session claims only what it has started, in a checkout of that repository on a branch of its own (JP, 2026-12-03, docs/DECISIONS.md:172; C130).
    def git(*args):
        out = subprocess.run(["git", *args], capture_output=True, text=True, encoding="utf-8")
        return out.stdout.strip() if out.returncode == 0 else ""
    origin = git("remote", "get-url", "origin")
    found = re.search(r"github\.com[/:]([^/]+/[^/]+?)(?:\.git)?/?$", origin)
    if not found or found.group(1).lower() != repo.lower():
        return f"this folder is not a checkout of {repo}; claim from the worktree where the work starts"
    branch = git("rev-parse", "--abbrev-ref", "HEAD")
    if branch in ("", "HEAD", "working", "main", "master"):
        return f"this checkout of {repo} is on {branch or 'no branch'}; claim from the branch the work starts on"
    return ""


def ensure_label(repo):
    # Makes the in progress label when the repository lacks it, so the claim that adds it finds it.
    present = {label["name"].lower() for label in json.loads(gh(["label", "list", "--repo", repo, "--limit", "1000", "--json", "name"]))}
    if PROGRESS.lower() not in present:
        gh(["label", "create", PROGRESS, "--repo", repo, "--color", PROGRESS_COLOR])


def claim(repo, wanted):
    wanted = sorted(set(wanted))
    not_started = started_here(repo)
    if not_started:
        print(f"Not claimed: {not_started} (C130).")
        return 1
    issues = open_issues(repo)
    owner, progress, _ = split(issues)
    for number in wanted:
        if number not in [issue["number"] for issue in issues]:
            print(f"Not claimed: #{number} is not an open issue of {repo}.")
            return 1
        if number in [issue["number"] for issue in owner]:
            print(f"Not claimed: #{number} is assigned to {CONFIG['owner_login']}, and only he can do it.")
            return 1
    held = [group for group in claimed_groups(progress) if {issue["number"] for issue in group} & set(wanted)]
    if len(held) > 1:
        print(f"Not claimed: {' and '.join(numbers(group) for group in held)} are different groups in progress.")
        return 1
    if held:
        return join(repo, held[0], [issue for issue in issues if issue["number"] in wanted and issue not in held[0]])
    if len(claimed_groups(progress)) >= LIMIT:
        print(f"Not claimed: {numbers(progress)} in progress, and the limit is {LIMIT} per repository, counted in groups. To add issues to that group, name one of its issues with them.")
        return 1
    group = [issue for issue in issues if issue["number"] in wanted]
    marked = ["--milestone", mark_group(repo, wanted[0])] if len(wanted) > 1 else []
    ensure_label(repo)
    try:
        gh(["issue", "edit", *[str(number) for number in wanted], "--repo", repo, "--add-label", PROGRESS] + marked)
    except GitHubError:
        # A claim that GitHub took only part of is given back whole before the failure is reported.
        for issue in open_issues(repo):
            if issue["number"] in wanted and (in_progress(issue) or group_milestone(issue)):
                give_back(repo, issue)
        close_finished(repo)
        raise
    over, kept = trim(repo)
    if set(wanted) & {issue["number"] for issue in over}:
        close_finished(repo)
        print(f"Not claimed: {numbers(kept)} was taken first, and the limit is {LIMIT} per repository, counted in groups.")
        return 1
    print(f"Claimed: {numbers(group)} of {repo} {'is' if len(group) == 1 else 'are 1 group'} in progress.")
    return 0


def join(repo, group, added):
    # Adds waiting issues to the group in progress, under the group's milestone, which a group of 1 issue gets now.
    if not added:
        print(f"Not claimed: {numbers(group)} is already in progress.")
        return 1
    milestone = next((group_milestone(issue) for issue in group if group_milestone(issue)), None)
    title = milestone["title"] if milestone else mark_group(repo, min(issue["number"] for issue in group + added))
    unmarked = [] if milestone else [issue["number"] for issue in group]
    ensure_label(repo)
    try:
        gh(["issue", "edit", *[str(issue["number"]) for issue in added], "--repo", repo, "--add-label", PROGRESS, "--milestone", title])
        if unmarked:
            gh(["issue", "edit", *[str(number) for number in unmarked], "--repo", repo, "--milestone", title])
    except GitHubError:
        # An addition that GitHub took only part of is given back before the failure is reported; the group keeps its own issues.
        for issue in open_issues(repo):
            if issue["number"] in {entry["number"] for entry in added} and (in_progress(issue) or group_milestone(issue)):
                give_back(repo, issue)
            elif issue["number"] in unmarked and group_milestone(issue):
                gh(["issue", "edit", str(issue["number"]), "--repo", repo, "--remove-milestone"])
        close_finished(repo)
        raise
    print(f"Claimed: {numbers(added)} of {repo} joined the group in progress, now {numbers(sorted(group + added, key=lambda issue: issue['number']))}.")
    return 0


def words(text):
    # The words of a text that can find a ruling: 4 letters or more, hyphenated words whole, a plural folded, common words left out.
    found = set()
    for word in re.findall(r"[a-z0-9][a-z0-9-]*", text.lower()):
        if len(word) >= 4 and word not in COMMON:
            found.add(word[:-3] + "y" if word.endswith("ies") else word[:-1] if word.endswith("s") and not word.endswith("ss") else word)
    return found


def matching_rows(title):
    # The line numbers of the decision log rows that hold every word of the title that can find a ruling.
    wanted = words(title)
    if not wanted or not LOG.is_file():
        return []
    rows = enumerate(LOG.read_text(encoding="utf-8").splitlines(), 1)
    return [number for number, row in rows if row.startswith("| ") and not re.match(r"\|\s*(?:ID|Date)\s*\|", row) and wanted <= words(row)]


def check_owner(repo, issues):
    # Takes the owner's assignment back from each issue that does not name every decision log row its title finds, and says which rows on it.
    refused = []
    for issue in [issue for issue in issues if OWNER in logins(issue)]:
        rows = matching_rows(issue["title"])
        if not rows:
            continue
        body = json.loads(gh(["issue", "view", str(issue["number"]), "--repo", repo, "--json", "body"]))["body"] or ""
        missing = [row for row in rows if not re.search(rf"DECISIONS\.md:{row}\b", body)]
        if missing:
            gh(["issue", "edit", str(issue["number"]), "--repo", repo, "--remove-assignee", CONFIG["owner_login"]])
            gh(["issue", "comment", str(issue["number"]), "--repo", repo, "--body", f"The decision log may already hold this decision: {', '.join(f'DECISIONS.md:{row}' for row in missing)} {'holds' if len(missing) == 1 else 'hold'} every word of the title. Name each of them in this issue, with what it rules, before the issue is assigned to {CONFIG['owner_login']} again."])
            refused.append(issue)
    return refused


def enforce(repo):
    issues = open_issues(repo)
    over, kept = trim(repo, issues)
    print(f"Over the limit, claim taken back: {numbers(over)}; kept: {numbers(kept)}." if over else f"Within the limit: {len(claimed_groups(kept))} in progress.")
    closed = close_finished(repo)
    if closed:
        print(f"Closed, with no open issue left: {', '.join(closed)}.")
    refused = check_owner(repo, issues)
    if refused:
        print(f"Assignment to {CONFIG['owner_login']} taken back, a matching decision log row not named: {numbers(refused)}.")
    return 0


def main():
    parser = argparse.ArgumentParser(description="The open steps of a repository, read from its open GitHub issues.")
    parser.add_argument("command", choices=["list", "next", "claim", "enforce"])
    parser.add_argument("--repo", required=True)
    parser.add_argument("--issue", type=int, nargs="+")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if args.command == "claim" and args.issue is None:
        parser.error("claim needs --issue <number> [<number> ...]")
    try:
        sys.exit({"list": show, "next": show_next, "enforce": enforce}[args.command](args.repo) if args.command != "claim" else claim(args.repo, args.issue))
    except GitHubError as error:
        sys.exit(f"Not read: {error}")


if __name__ == "__main__":
    main()
