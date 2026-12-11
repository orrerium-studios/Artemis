"""Says whether the build and the tests run for a pull request, from the files it changed (conditional jobs on a list of changed paths: GitHub docs, "Handling skipped but required checks").

The job `changes` of the workflows ci and build runs this file with no checkout, so a change of records alone is answered in seconds. The job reads the file from GitHub at the run's commit and gives it to Python:
  gh api -H "Accept: application/vnd.github.raw" "repos/<owner>/<name>/contents/scripts/changed_files.py?ref=<commit>" | python -I -
It reads the event GitHub wrote for the run (GITHUB_EVENT_NAME, GITHUB_EVENT_PATH), the repository (GITHUB_REPOSITORY) and the commit (GITHUB_SHA), and asks GitHub for the pull request's changed files and for scripts/changed_files.json at that commit. It prints 1 line per changed file, then RUN or SKIP with the count, and writes run=true or run=false to the file GITHUB_OUTPUT names.

The checks are skipped only when every changed file is a record: its path, and the path it had before a rename, match a pattern of `records` in scripts/changed_files.json. Every other file is code, content, a workflow or a build file, and runs them. A file under .github, this file and its settings are never records. A pull request that changes no file is skipped. Every other event runs the checks: a manual run, and a push to working, whose checks scripts/ship.py reads before it releases the merge, where a skipped check would count as passed. Whatever cannot be read runs the checks too (fail-safe defaults: Saltzer and Schroeder, 1975): a list at GitHub's limit, a call GitHub refuses, or settings that do not parse.

<<<<<<< before updating
When the environment names a check in REUSE_CHECK (the workflow build names `build`), a commit whose tree is the tree of a commit on working or main with a successful run of that check is skipped, whatever the event: the same files are not built twice ("only build your binaries once": Humble and Farley, Continuous Delivery, chapter 5; ProjectTemplate issue 79). Only the newest 100 commits of each branch are read, a skipped run of the check is no proof, and a tree that cannot be read falls through to the rules above. One byte changed is another tree, and runs the check.
=======
When the environment names a check in REUSE_CHECK (the workflow build names `build`), a commit whose tree is the tree of a commit on working, the only long-lived branch, with a successful run of that check is skipped, whatever the event: the same files are not built twice ("only build your binaries once": Humble and Farley, Continuous Delivery, chapter 5; ProjectTemplate issues 79 and 103). Only the newest 100 commits of working are read, a skipped run of the check is no proof, and a tree that cannot be read falls through to the rules above. One byte changed is another tree, and runs the check.
>>>>>>> after updating

This file is ASCII only, because Python reads it from standard input.
"""

import json
import os
import re
import subprocess
import sys

SETTINGS = "scripts/changed_files.json"
# The files that decide what is skipped: a change to one of them is never a record.
OWN = ("scripts/changed_files.py", SETTINGS)
# The folder of the workflows: a change under it is never a record.
GUARDED = ".github/"
# The most files GitHub lists for a pull request; a list that long may be cut short.
PULL_LIMIT = 3000
# The branch whose commits a tree's earlier passed check is looked for on: working, the only long-lived branch (GitHub Flow; ProjectTemplate issue 103).
LINE = "working"


def gh(*args):
    # Runs the GitHub CLI and returns what it printed.
    done = subprocess.run(["gh", *args], capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL)
    if done.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args[:2])} failed: {(done.stdout + done.stderr).strip()[-300:]}")
    return done.stdout


def pages(path):
    # Every page of a GitHub list, as a list of pages.
    return json.loads(gh("api", "--paginate", "--slurp", path) or "[]")


def one(path):
    # A single GitHub answer.
    return json.loads(gh("api", path))


def raw(path):
    # The text of a file GitHub holds.
    return gh("api", "-H", "Accept: application/vnd.github.raw", path)


def pattern(glob):
    # The regular expression of a pattern, as in a workflow's `paths` filter: ** is any run of characters, * any run without a slash, ? 1 character that is not a slash.
    parts = re.split(r"(\*\*|\*|\?)", glob)
    return re.compile("".join({"**": ".*", "*": "[^/]*", "?": "[^/]"}.get(part, re.escape(part)) for part in parts))


def is_record(path, patterns):
    return not (path in OWN or path.startswith(GUARDED)) and any(found.fullmatch(path) for found in patterns)


def changed(name, event, repo, pages=pages, one=one):
    # The changed files as (path, the path before a rename or None) pairs, or a sentence that says why the checks run without a list.
    if name != "pull_request":
        return f"the event {name} is no pull request"
    number = event["pull_request"]["number"]
    # The count GitHub holds now, which the list is held to: the count in the event is as old as the event.
    expected = one(f"repos/{repo}/pulls/{number}")["changed_files"]
    if expected >= PULL_LIMIT:
        return f"the pull request changes {expected} files, and GitHub lists {PULL_LIMIT} at most"
    files = [entry for page in pages(f"repos/{repo}/pulls/{number}/files?per_page=100") for entry in page]
    if len(files) != expected:
        return f"GitHub listed {len(files)} of the pull request's {expected} changed files"
    return [(entry["filename"], entry.get("previous_filename")) for entry in files]


def built(repo, commit, check, one=one):
    # The commit on working whose tree is the tree of commit and that holds a successful run of check, or None.
    tree = one(f"repos/{repo}/git/commits/{commit}")["tree"]["sha"]
    for entry in one(f"repos/{repo}/commits?sha={LINE}&per_page=100"):
        if entry["commit"]["tree"]["sha"] == tree and any(run.get("conclusion") == "success" for run in one(f"repos/{repo}/commits/{entry['sha']}/check-runs?check_name={check}&status=completed&per_page=100")["check_runs"]):
            return entry["sha"]
    return None


def decide(name, event, repo, commit, pages=pages, one=one, raw=raw, check=""):
    # Returns whether the checks run and the lines that say why.
    reused = []
    if check:
        try:
            source = built(repo, commit, check, one)
            if source:
                return False, [f"SKIP | the tree of {commit[:10]} already passed {check} on {source[:10]}"]
            reused = [f"no commit on {LINE} with this tree passed {check}"]
        except Exception as error:
            reused = [f"the earlier runs of {check} could not be read: {error}"]
    run, lines = files_decide(name, event, repo, commit, pages, one, raw)
    return run, reused + lines


def files_decide(name, event, repo, commit, pages, one, raw):
    # Returns whether the checks run and the lines that say why, from the changed files alone.
    try:
        listed = changed(name, event, repo, pages, one)
        if isinstance(listed, str):
            return True, [f"RUN | {listed}"]
        records = json.loads(raw(f"repos/{repo}/contents/{SETTINGS}?ref={commit}"))["records"]
        if not isinstance(records, list) or not all(isinstance(glob, str) and glob for glob in records):
            raise ValueError(f"`records` in {SETTINGS} is not a list of patterns")
        patterns = [pattern(glob) for glob in records]
    except Exception as error:
        return True, [f"RUN | the changed files could not be read: {error}"]
    lines, other = [], 0
    for path, earlier in listed:
        record = is_record(path, patterns) and (earlier is None or is_record(earlier, patterns))
        other += not record
        lines.append(f"{'record ' if record else 'CHECKED'} {path}" + (f" (was {earlier})" if earlier else ""))
    lines.append(f"{'RUN' if other else 'SKIP'} | {len(listed)} changed, {other} not a record")
    return bool(other), lines


def main(env=os.environ):
    try:
        with open(env["GITHUB_EVENT_PATH"], encoding="utf-8") as handle:
            event = json.load(handle)
        run, lines = decide(env["GITHUB_EVENT_NAME"], event, env["GITHUB_REPOSITORY"], env["GITHUB_SHA"], check=env.get("REUSE_CHECK", ""))
    except Exception as error:
        run, lines = True, [f"RUN | the event could not be read: {error!r}"]
    print("\n".join(lines))
    if env.get("GITHUB_OUTPUT"):
        with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as handle:
            handle.write(f"run={'true' if run else 'false'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
