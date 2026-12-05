"""Refuses a release while the repository has an open release blocker the release does not close.

Usage:
  python scripts/release_issues.py --pull-request <number>
  python scripts/release_issues.py --merged-back <commit> [--production <branch>]

JP, 2026-12-01 (studio-policy `docs/DECISIONS.md:160`), changing his ruling of 2026-11-14: an open issue labeled `release-blocker` blocks a release, unless that release is required to solve the issue; the issues counted are the repository's own, and an issue without the label never holds a release (release triage practice: Chromium's ReleaseBlock label, Jira's Blocker priority). A release is a pull request into the production line, and the issues it solves are the ones its text closes with one of GitHub's keywords (GitHub documentation, Linking a pull request to an issue): close, closes, closed, fix, fixes, fixed, resolve, resolves, resolved, each followed by #<number>. Exit 0 when every open issue is one of those, exit 1 with one line per other open issue. The workflow's job `test` runs it for a pull request into `main`, with the GitHub CLI reading the repository the checkout belongs to. The second form refuses a pull request into the development line while the production line holds a commit its head commit lacks (GitFlow, Driessen: a release is merged back into the development line). A release is a merge commit on the production line, and until it is merged back no version tag reaches the development line, so `git describe` names no version there and Copier refuses an update to such a commit. Exit 0 when the commit holds every commit of the production line, exit 1 with the count it lacks; the pull request that merges the production line back passes, because its head holds it. The job `test` runs it for a pull request into `working`. Tests: python -I scripts/test_release_issues.py.
"""
import argparse
import json
import re
import subprocess
import sys

# GitHub's closing keywords before an issue of this repository.
CLOSES = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+#(\d+)\b", re.IGNORECASE)


def closed_by(text):
    # The numbers of the issues a pull request's text closes.
    return {int(number) for number in CLOSES.findall(text or "")}


def blocking(open_issues, text):
    # The open issues the pull request's text does not close, lowest number first.
    solved = closed_by(text)
    return sorted((issue for issue in open_issues if issue["number"] not in solved), key=lambda issue: issue["number"])


def gh(*args):
    # Runs the GitHub CLI and returns what it printed; ends with its words when it fails.
    out = subprocess.run(["gh", *args], capture_output=True, text=True, encoding="utf-8")
    if out.returncode:
        sys.exit(f"FAILED: gh {' '.join(args[:2])}: {(out.stderr or out.stdout).strip()}")
    return out.stdout


def lacking(commit, production):
    # The count of commits the production line holds that the commit lacks, read from GitHub's comparison of the 2.
    return int(json.loads(gh("api", "repos/{owner}/{repo}/compare/" + f"{commit}...{production}"))["ahead_by"])


def merged_back(commit, production):
    # Prints whether the commit holds the production line and returns the exit code.
    count = lacking(commit, production)
    if count:
        print(f"MERGE BACK NEEDED | {production} holds {count} commits this branch lacks; a pull request that merges {production} into the development line comes first")
        return 1
    print(f"MERGED BACK | this branch holds every commit of {production}")
    return 0


def main():
    parser = argparse.ArgumentParser()
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--pull-request")
    which.add_argument("--merged-back")
    parser.add_argument("--production", default="main")
    args = parser.parse_args()
    if args.merged_back:
        return merged_back(args.merged_back, args.production)
    text = json.loads(gh("pr", "view", args.pull_request, "--json", "body"))["body"]
    open_issues = json.loads(gh("issue", "list", "--state", "open", "--label", "release-blocker", "--limit", "1000", "--json", "number,title"))
    left = blocking(open_issues, text)
    for issue in left:
        print(f"OPEN #{issue['number']} {issue['title']}")
    print(f"RELEASE {'REFUSED' if left else 'ALLOWED'} | {len(open_issues)} open release blockers, {len(open_issues) - len(left)} closed by pull request {args.pull_request}, {len(left)} left")
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main())
