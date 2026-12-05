"""Reruns a failed run of the workflow ci once, and names the flake when the second attempt passes (a test that fails and then passes on the same code is flaky, and is rerun and reported: Micco, "Flaky Tests at Google and How We Mitigate Them", Google Testing Blog, 2016).

The workflow rerun starts when a run of ci completes, and runs this file with no checkout. Its job reads the file from GitHub at the commit of the default branch and gives it to Python:
  gh api -H "Accept: application/vnd.github.raw" "repos/<owner>/<name>/contents/scripts/rerun.py?ref=<commit>" | python -I -
It reads the completed run from the event GitHub wrote (GITHUB_EVENT_PATH) and the repository (GITHUB_REPOSITORY), and prints 1 line:
  RERUN  the first attempt failed in the job test and no newer run of ci exists for its branch and event, so its failed jobs were started again, once. A newer run is left alone because a rerun would join the newer run's concurrency group and cancel it.
  FLAKE  the second attempt passed, so each job and step that failed in the first attempt is named. The line is also written as a warning on the run and into its summary, and the run of the workflow rerun is titled Flake, so `gh run list --workflow rerun.yml` lists every flake.
  NONE   anything else, with the reason: a second attempt that failed is a failure, not a flake, and is not run a third time.

This file is ASCII only, because Python reads it from standard input.
"""

import json
import os
import subprocess
import sys
import urllib.parse

# The job whose failure is rerun.
JOB = "test"


def gh(*args):
    # Runs the GitHub CLI and returns what it printed.
    done = subprocess.run(["gh", *args], capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL)
    if done.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args[:2])} failed: {(done.stdout + done.stderr).strip()[-300:]}")
    return done.stdout


def failed_jobs(repo, run, attempt, gh=gh):
    # The jobs that failed in an attempt of a run, each with its failed steps.
    listed = json.loads(gh("api", "--paginate", "--slurp", f"repos/{repo}/actions/runs/{run}/attempts/{attempt}/jobs?per_page=100") or "[]")
    return {job["name"]: [step["name"] for step in job.get("steps") or [] if step.get("conclusion") == "failure"] for page in listed for job in page["jobs"] if job.get("conclusion") == "failure"}


def newest(repo, run, gh=gh):
    # The newest run of the same workflow for the same branch and event.
    query = urllib.parse.urlencode({"branch": run.get("head_branch") or "", "event": run["event"], "per_page": 1})
    found = json.loads(gh("api", f"repos/{repo}/actions/workflows/{run['workflow_id']}/runs?{query}"))["workflow_runs"]
    return found[0]["id"] if found else None


def named(failed):
    return "; ".join(f"job {job}" + (f", step {', '.join(steps)}" if steps else "") for job, steps in sorted(failed.items()))


def act(repo, run, gh=gh):
    # Takes the step for a completed run and returns its line.
    number, attempt, conclusion = run["id"], run["run_attempt"], run["conclusion"]
    where = f"run {number} of {run['name']} on {run.get('head_branch') or run['head_sha'][:10]}"
    if conclusion == "failure" and attempt == 1:
        failed = failed_jobs(repo, number, 1, gh)
        if JOB not in failed:
            return f"NONE | {where} failed outside the job {JOB}: {named(failed) or 'no failed job listed'}"
        latest = newest(repo, run, gh)
        if latest != number:
            return f"NONE | {where} is not the newest run of its branch and event (run {latest} is)"
        gh("run", "rerun", str(number), "--failed", "--repo", repo)
        return f"RERUN | {where} | {named(failed)} | {run['html_url']}"
    if conclusion == "success" and attempt == 2:
        failed = failed_jobs(repo, number, 1, gh)
        if not failed:
            return f"NONE | {where} passed on attempt 2 and no job failed on attempt 1"
        return f"FLAKE | {where} failed on attempt 1 and passed on attempt 2 | {named(failed)} | {run['html_url']}"
    return f"NONE | {where} ended {conclusion} on attempt {attempt}"


def main(env=os.environ, gh=gh):
    with open(env["GITHUB_EVENT_PATH"], encoding="utf-8") as handle:
        run = json.load(handle)["workflow_run"]
    line = act(env["GITHUB_REPOSITORY"], run, gh)
    print(line)
    if line.startswith("FLAKE"):
        print(f"::warning title=Flaky run of {run['name']}::{line}")
        if env.get("GITHUB_STEP_SUMMARY"):
            with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
