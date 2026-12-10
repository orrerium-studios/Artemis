"""Refuses a release while the repository has an open release blocker the release does not close.

Usage:
  python scripts/release_issues.py --pull-request <number>

JP, 2026-12-01 (StudioPolicy `docs/DECISIONS.md:160`), changing his ruling of 2026-11-14: an open issue labeled `release-blocker` blocks a release, unless that release is required to solve the issue; the issues counted are the repository's own, and an issue without the label never holds a release (release triage practice: Chromium's ReleaseBlock label, Jira's Blocker priority). A release is a merge into `working` (GitHub Flow; StudioPolicy `docs/DECISIONS.md:214` and `:221`), and the issues it solves are the ones its text closes with one of GitHub's keywords (GitHub documentation, Linking a pull request to an issue): close, closes, closed, fix, fixes, fixed, resolve, resolves, resolved, each followed by #<number>. Exit 0 when every open issue is one of those, exit 1 with one line per other open issue. `scripts/ship.py` runs it for the pull request that made the merge it releases, with the GitHub CLI reading the repository the checkout belongs to, and tags nothing while it exits 1. Tests: python -I scripts/test_release_issues.py.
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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--pull-request", required=True)
    args = parser.parse_args()
    text = json.loads(gh("pr", "view", args.pull_request, "--json", "body"))["body"]
    open_issues = json.loads(gh("issue", "list", "--state", "open", "--label", "release-blocker", "--limit", "1000", "--json", "number,title"))
    left = blocking(open_issues, text)
    for issue in left:
        print(f"OPEN #{issue['number']} {issue['title']}")
    print(f"RELEASE {'REFUSED' if left else 'ALLOWED'} | {len(open_issues)} open release blockers, {len(open_issues) - len(left)} closed by pull request {args.pull_request}, {len(left)} left")
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main())
