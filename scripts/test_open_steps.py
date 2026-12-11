#!/usr/bin/env python3
# Proves scripts/open_steps.py against a stand-in for the GitHub CLI that it finds on the PATH and runs as a program; it calls nothing on GitHub.
# Usage: py -3.10 scripts/test_open_steps.py
import contextlib
import json
import os
import pathlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import uuid

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
CONFIG = json.loads((HERE / "open_steps.json").read_text(encoding="utf-8"))

RESULTS = []
OWNER = CONFIG["owner_login"]
# The in progress label a claim puts on an issue; the stand-in issues below take it in the place of an assignee.
SESSION = CONFIG["progress_label"]
DEFECT = CONFIG["defect_label"]
REPO = "owner/project"
LIST_CALL = ["issue", "list", "--repo", REPO, "--state", "open", "--limit", "1000", "--json", "number,title,assignees,labels,milestone"]
# The folder that holds each run's folder beside the lock file the run holds while it lives.
RUNS = pathlib.Path(tempfile.gettempdir()) / "test_open_steps"
OPEN_MARKS = ["api", "--method", "GET", f"repos/{REPO}/milestones", "-f", "state=open", "-f", "per_page=100", "--paginate", "--slurp"]

FAKE_GH = r'''
import json, os, sys
path = os.environ["FAKE_GH_STATE"]
state = json.load(open(path, encoding="utf-8"))
args = sys.argv[1:]
state["calls"].append(args)
save = lambda: json.dump(state, open(path, "w", encoding="utf-8"))
save()
if state.get("fail"):
    sys.stderr.write("stand-in failure")
    sys.exit(1)
by_number = {issue["number"]: issue for issue in state["issues"]}
marks = {mark["title"]: mark for mark in state["milestones"]}
flag = lambda name: args[args.index(name) + 1]
fields = lambda: dict(arg.split("=", 1) for place, arg in enumerate(args) if place and args[place - 1] == "-f")
event = lambda login, second: {"event": "assigned", "assignee": {"login": login}, "created_at": "2026-01-01T00:00:%02dZ" % second}
target = next((arg for arg in args if arg.startswith("repos/")), "")
if args[:2] == ["issue", "list"]:
    print(json.dumps([{"number": issue["number"], "title": issue["title"], "assignees": [{"login": login} for login in issue["assignees"]], "labels": [{"name": name} for name in issue["labels"]], "milestone": {"number": marks[issue["milestone"]]["number"], "title": issue["milestone"]} if issue["milestone"] else None} for issue in state["issues"] if issue["open"]]))
elif args[:2] == ["issue", "edit"]:
    edited = []
    for arg in args[2:]:
        if arg.startswith("--"):
            break
        edited.append(int(arg))
    for number in edited:
        if number == state.get("fail_on"):
            save()
            sys.stderr.write("stand-in failure on 1 issue")
            sys.exit(1)
        issue = by_number[number]
        if "--add-assignee" in args:
            state["clock"] += 1
            issue["assignees"].append(flag("--add-assignee"))
            issue["events"].append(event(flag("--add-assignee"), state["clock"]))
        if "--add-label" in args:
            state["clock"] += 1
            for name in flag("--add-label").split(","):
                issue["labels"].append(name)
                issue["events"].append({"event": "labeled", "label": {"name": name}, "created_at": "2026-01-01T00:00:%02dZ" % state["clock"]})
        if "--remove-label" in args:
            for name in flag("--remove-label").split(","):
                issue["labels"].remove(name)
        if "--milestone" in args:
            issue["milestone"] = flag("--milestone")
        if "--remove-assignee" in args:
            issue["assignees"].remove(flag("--remove-assignee"))
        if "--remove-milestone" in args:
            issue["milestone"] = None
    if "--add-label" in args and state.get("race"):
        other = by_number[state.pop("race")]
        other["labels"].append(flag("--add-label"))
        other["events"].append({"event": "labeled", "label": {"name": flag("--add-label")}, "created_at": "2026-01-01T00:00:00Z"})
elif args[:2] == ["label", "list"]:
    print(json.dumps([{"name": name} for name in state["labels"]]))
elif args[:2] == ["label", "create"]:
    state["labels"].append(args[2])
elif args[:2] == ["issue", "view"]:
    print(json.dumps({"body": by_number[int(args[2])].get("body", "")}))
elif args[:2] == ["issue", "comment"]:
    by_number[int(args[2])]["comments"].append(flag("--body"))
elif args[0] == "api" and "/dependencies/blocked_by" in target:
    print(json.dumps([by_number[int(target.split("/issues/")[1].split("/")[0])].get("blocked_by", [])]))
elif args[0] == "api" and "/events" in target:
    print(json.dumps([by_number[int(target.split("/issues/")[1].split("/")[0])]["events"]]))
elif args[0] == "api" and "/milestones" in target:
    if flag("--method") == "PATCH":
        next(mark for mark in state["milestones"] if mark["number"] == int(target.rsplit("/", 1)[1]))["state"] = fields()["state"]
    elif flag("--method") == "POST":
        state["milestones"].append({"number": 100 + len(state["milestones"]), "title": fields()["title"], "state": "open"})
    else:
        wanted = fields()["state"]
        print(json.dumps([[dict(mark, open_issues=len([issue for issue in state["issues"] if issue["open"] and issue["milestone"] == mark["title"]])) for mark in state["milestones"] if wanted in ("all", mark["state"])]]))
save()
'''


def hold(lock):
    # Takes the lock on the open lock file without waiting, and returns False when another open file holds it.
    try:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def sweep(base):
    # Removes the folder and lock file of each earlier run whose lock no process holds, and returns how many it removed.
    removed = 0
    for lock_path in sorted(base.glob("run-*.lock")) if base.is_dir() else []:
        try:
            lock = open(lock_path, "r+b")
        except OSError:
            continue
        with lock:
            free = hold(lock)
            if free:
                shutil.rmtree(lock_path.with_suffix(""), ignore_errors=True)
        if free:
            with contextlib.suppress(OSError):
                lock_path.unlink()
            removed += 1
    return removed


@contextlib.contextmanager
def run_folder(base):
    # A folder for this run beside a lock file it holds until the run ends; a run stopped before its end leaves both, and the next run's sweep removes them.
    base.mkdir(parents=True, exist_ok=True)
    sweep(base)
    name = f"run-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    lock = open(base / f"{name}.lock", "w+b")
    if not hold(lock):
        lock.close()
        sys.exit(f"could not lock {base / name}.lock")
    folder = base / name
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)
        lock.close()
        with contextlib.suppress(OSError):
            (base / f"{name}.lock").unlink()


def case(label, ok, detail=""):
    RESULTS.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + (f": {detail}" if detail and not ok else ""))


def assigned(login, second):
    # The event of a claim when the login is the in progress label, otherwise of an assignment.
    if login == SESSION:
        return {"event": "labeled", "label": {"name": SESSION}, "created_at": f"2026-01-01T00:00:{second:02d}Z"}
    return {"event": "assigned", "assignee": {"login": login}, "created_at": f"2026-01-01T00:00:{second:02d}Z"}


def issue(number, *assignees, is_open=True, events=None, labels=(), milestone=None, blocked_by=()):
    # An issue of the stand-in, assigned or claimed at the second its number names unless events are given; SESSION among the assignees is the in progress label.
    claimed = [SESSION] if SESSION in assignees else []
    return {"number": number, "title": f"Step {number}", "open": is_open, "assignees": [login for login in assignees if login != SESSION], "events": [assigned(login, number) for login in assignees] if events is None else events, "comments": [], "labels": list(labels) + claimed, "milestone": milestone, "blocked_by": list(blocked_by)}


def blocker(repo, number, state="open"):
    # An issue as GitHub's issue dependencies list it as blocking another.
    return {"number": number, "state": state, "repository_url": f"https://api.github.com/repos/{repo}"}


def mark(number, title, state="open"):
    return {"number": number, "title": title, "state": state}


def main():
    case("the settings name the owner's account, the in progress label, a limit of 1 in progress, the defect label and a group milestone title that holds the issue number", OWNER == "kindaginga" and SESSION == "in progress" and CONFIG["in_progress_limit"] == 1 and DEFECT == "bug" and "{number}" in CONFIG["group_milestone"] and CONFIG["due_label_prefix"] == "due ", str(CONFIG))

    with run_folder(RUNS) as folder:
        fake, empty, state_file = folder / "bin", folder / "empty", folder / "state.json"

        def checkout(name, repo, branch):
            # A checkout of repo on branch, where a session that has started work runs the program.
            path = folder / name
            path.mkdir()
            for args in (["init", "-q", "-b", branch], ["remote", "add", "origin", f"https://github.com/{repo}.git"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "base"]):
                subprocess.run(["git", *args], cwd=path, check=True, capture_output=True)
            return path

        started = checkout("started", REPO, "issue-3")
        fake.mkdir()
        empty.mkdir()
        (fake / "fake_gh.py").write_text(FAKE_GH, encoding="utf-8")
        if os.name == "nt":
            (fake / "gh.cmd").write_text(f'@"{sys.executable}" "{fake / "fake_gh.py"}" %*\r\n', encoding="utf-8")
        else:
            (fake / "gh").write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake / "fake_gh.py"}" "$@"\n', encoding="utf-8")
            (fake / "gh").chmod((fake / "gh").stat().st_mode | stat.S_IEXEC)

        def run(issues, *args, path=None, milestones=(), cwd=None, labels=(SESSION,), **extra):
            # Runs the program as a session does and returns its result with the stand-in's state afterwards.
            state_file.write_text(json.dumps({"issues": list(issues), "milestones": list(milestones), "labels": list(labels), "calls": [], "clock": 30, **extra}), encoding="utf-8")
            env = dict(os.environ, FAKE_GH_STATE=str(state_file), PATH=str(fake) + os.pathsep + os.environ["PATH"] if path is None else path)
            done = subprocess.run([sys.executable, str(HERE / "open_steps.py"), *args, "--repo", REPO], capture_output=True, text=True, encoding="utf-8", env=env, cwd=str(cwd or started))
            return done, json.loads(state_file.read_text(encoding="utf-8"))

        def holders(state):
            # Each issue's assignees, with SESSION last when it carries the in progress label.
            return {entry["number"]: entry["assignees"] + ([SESSION] if SESSION in entry["labels"] else []) for entry in state["issues"]}

        def marked(state):
            return {entry["number"]: entry["milestone"] for entry in state["issues"]}

        def edits(state):
            return [call for call in state["calls"] if call[:2] == ["issue", "edit"]]

        def writes(state):
            return [call for call in state["calls"] if call[:2] in (["issue", "edit"], ["issue", "comment"]) or ("--method" in call and call[call.index("--method") + 1] != "GET")]

        group_of_3 = CONFIG["group_milestone"].format(number=3)
        group_of_2 = CONFIG["group_milestone"].format(number=2)
        group_of_6 = CONFIG["group_milestone"].format(number=6)
        group_of_5 = CONFIG["group_milestone"].format(number=5)

        done, state = run([issue(1, OWNER), issue(2, SESSION), issue(3), issue(4, labels=[DEFECT]), issue(9, is_open=False)], "list")
        case("list prints the owner's issues, the ones in progress with their group count, the waiting defects and the waiting new work, and reads GitHub with 1 call of the GitHub CLI", done.returncode == 0 and done.stdout.splitlines() == [f"For {OWNER}: 1", "  #1 Step 1", "In progress: 1 issue in 1 group", "  #2 Step 2", "Waiting defects: 1", "  #4 Step 4", "Waiting new work: 1", "  #3 Step 3"] and state["calls"] == [LIST_CALL], done.stdout + done.stderr + str(state["calls"]))
        done, state = run([issue(1, OWNER.upper()), issue(2, labels=[SESSION.upper()]), issue(4, OWNER, SESSION), issue(5, "someone")], "list")
        case("list counts an issue as the owner's when both accounts hold it, whatever the letter case of the account, and an issue of any other account as waiting", done.stdout.splitlines() == [f"For {OWNER}: 2", "  #1 Step 1", "  #4 Step 4", "In progress: 1 issue in 1 group", "  #2 Step 2", "Waiting defects: 0", "Waiting new work: 1", "  #5 Step 5"], done.stdout + done.stderr)
        due = {stage: f"{CONFIG['due_label_prefix']}{stage}: {name}" for stage, name in ((1, "whole-game sheet"), (2, "slice"), (3, "store page"), (6, "after release"))}
        done, state = run([issue(1, OWNER, labels=[due[3]]), issue(2, OWNER, labels=[due[2]]), issue(3, OWNER, labels=["enhancement", due[2]]), issue(4, OWNER, labels=[due[6]]), issue(5, OWNER, labels=[due[3]]), issue(7, OWNER, labels=[due[1]], is_open=False), issue(8, labels=[due[1]])], "list")
        case("list shows the owner's issues of the lowest stage that still has an open one, passing over a closed issue of an earlier stage and an issue that is not the owner's", done.returncode == 0 and done.stdout.splitlines()[:3] == [f"For {OWNER}: 2 due now of 5 ({due[2]})", "  #2 Step 2", "  #3 Step 3"], done.stdout + done.stderr)
        case("list counts the owner's issues of each later stage on 1 line, in stage order", done.stdout.splitlines()[3:5] == [f"Later: 2 {due[3]}, 1 {due[6]}", "In progress: 0 issues in 0 groups"], done.stdout + done.stderr)
        done, state = run([issue(1, OWNER, labels=[due[2]]), issue(4, OWNER, labels=[due[1]]), issue(5, OWNER, labels=["enhancement"]), issue(6, OWNER)], "list")
        case("list always shows the owner's issues that carry no due label, beside the ones due now", done.stdout.splitlines()[:5] == [f"For {OWNER}: 3 due now of 4 ({due[1]}, 2 issues with no due label)", "  #4 Step 4", "  #5 Step 5", "  #6 Step 6", f"Later: 1 {due[2]}"], done.stdout + done.stderr)
        done, state = run([issue(1, OWNER, labels=["enhancement"]), issue(2, OWNER), issue(3, labels=[due[1]])], "list")
        case("list shows every issue of the owner, with no later line, in a repository whose owner's issues carry no due label", done.stdout.splitlines()[:4] == [f"For {OWNER}: 2", "  #1 Step 1", "  #2 Step 2", "In progress: 0 issues in 0 groups"], done.stdout + done.stderr)
        done, state = run([issue(2, SESSION, milestone=group_of_2), issue(3, SESSION, milestone=group_of_2), issue(5, SESSION)], "list", milestones=[mark(100, group_of_2)])
        case("list counts the issues under 1 group milestone as 1 group and an issue without one as a group of its own", done.stdout.splitlines()[1] == "In progress: 3 issues in 2 groups", done.stdout + done.stderr)

        done, state = run([issue(4), issue(7, labels=[DEFECT]), issue(9), issue(12, labels=[DEFECT])], "next")
        case("next names the waiting defects as the next group, ahead of new work with a lower number", done.returncode == 0 and done.stdout.splitlines() == ["next: #7, #12 (defects)", "  #7 Step 7", "  #12 Step 12"], done.stdout + done.stderr)
        done, state = run([issue(1, OWNER), issue(4), issue(9)], "next")
        case("next names the waiting new work, lowest number first, when no defect waits, and passes the owner's issue over", done.stdout.splitlines() == ["next: #4, #9 (new work)", "  #4 Step 4", "  #9 Step 9"], done.stdout + done.stderr)
        done, state = run([issue(4), issue(7, labels=[DEFECT.upper(), "other"])], "next")
        case("next reads the defect label whatever its letter case, beside other labels", done.stdout.splitlines()[0] == "next: #7 (defects)", done.stdout + done.stderr)
        done, state = run([issue(2, SESSION), issue(3, labels=[DEFECT])], "next")
        case("next names none while 1 group is in progress, and the reason names it", done.returncode == 0 and done.stdout.strip() == "next: none (#2 in progress, and the limit is 1 per repository, counted in groups)", done.stdout + done.stderr)
        done, state = run([issue(1, OWNER, labels=[DEFECT]), issue(2, OWNER, SESSION), issue(3)], "next")
        case("a step that waits on the owner holds no place: next names the waiting issue beside it", done.stdout.splitlines() == ["next: #3 (new work)", "  #3 Step 3"], done.stdout + done.stderr)
        done, state = run([issue(4), issue(7, labels=[DEFECT], blocked_by=[blocker("other/repo", 38)]), issue(9)], "next")
        case("next passes over a waiting defect with an open blocker in another repository, names the waiting new work and says which issue blocks it", done.returncode == 0 and done.stdout.splitlines() == ["next: #4, #9 (new work)", "  #4 Step 4", "  #9 Step 9", "passed over: #7 Step 7, blocked by other/repo#38"], done.stdout + done.stderr)
        done, state = run([issue(4), issue(7, labels=[DEFECT], blocked_by=[blocker("other/repo", 38, "closed")])], "next")
        case("next names a defect whose blockers are all closed, as it names any defect", done.stdout.splitlines() == ["next: #7 (defects)", "  #7 Step 7"], done.stdout + done.stderr)
        done, state = run([issue(4, blocked_by=[blocker(REPO, 9)]), issue(9, labels=[DEFECT])], "next")
        case("next reads the blockers of each waiting issue with 1 call of GitHub's issue dependencies each", [call for call in state["calls"] if "api" in call] == [["api", f"repos/{REPO}/issues/{number}/dependencies/blocked_by?per_page=100", "--paginate", "--slurp"] for number in (9, 4)] and done.stdout.splitlines()[0] == "next: #9 (defects)", done.stdout + done.stderr + str(state["calls"]))
        done, state = run([issue(4, blocked_by=[blocker("other/repo", 2), blocker(REPO, 1)])], "next")
        case("next names none when every waiting issue is blocked, and names each open blocker", done.returncode == 0 and done.stdout.splitlines() == ["next: none (every waiting issue is blocked: #4)", f"passed over: #4 Step 4, blocked by other/repo#2, {REPO}#1"], done.stdout + done.stderr)
        done, state = run([issue(1, OWNER)], "next")
        case("next names none when no issue waits", done.stdout.strip() == "next: none (no issue is waiting)", done.stdout + done.stderr)

        done, state = run([issue(1, OWNER), issue(3), issue(5)], "claim", "--issue", "3")
        case("a waiting issue is claimed when none is in progress: it gets the in progress label, with no milestone", done.returncode == 0 and holders(state) == {1: [OWNER], 3: [SESSION], 5: []} and writes(state) == [["issue", "edit", "3", "--repo", REPO, "--add-label", SESSION]] and "Claimed: #3 of owner/project is in progress." in done.stdout, done.stdout + done.stderr + str(state["calls"]))
        done, state = run([issue(1, OWNER), issue(3), issue(5, labels=[DEFECT]), issue(8), issue(9)], "claim", "--issue", "8", "3", "5", "3")
        case("a group is claimed with 1 call that labels each of its issues in progress under 1 milestone named after its lowest number", done.returncode == 0 and holders(state) == {1: [OWNER], 3: [SESSION], 5: [SESSION], 8: [SESSION], 9: []} and marked(state) == {1: None, 3: group_of_3, 5: group_of_3, 8: group_of_3, 9: None} and edits(state) == [["issue", "edit", "3", "5", "8", "--repo", REPO, "--add-label", SESSION, "--milestone", group_of_3]] and [entry["title"] for entry in state["milestones"]] == [group_of_3] and "Claimed: #3, #5, #8 of owner/project are 1 group in progress." in done.stdout, done.stdout + done.stderr + str(state["calls"]))
        done, state = run([issue(3), issue(5)], "claim", "--issue", "3", "5", milestones=[mark(100, group_of_3, "closed")])
        case("a group whose milestone exists closed opens it again and makes no second one", done.returncode == 0 and state["milestones"] == [mark(100, group_of_3)] and marked(state) == {3: group_of_3, 5: group_of_3}, done.stdout + done.stderr + str(state["milestones"]))
        done, state = run([issue(2, SESSION), issue(3), issue(5)], "claim", "--issue", "3", "5")
        case("a claim is refused while another group is in progress, and nothing is written", done.returncode == 1 and "#2 in progress" in done.stdout and writes(state) == [] and holders(state) == {2: [SESSION], 3: [], 5: []}, done.stdout + done.stderr)
        done, state = run([issue(1, OWNER), issue(3)], "claim", "--issue", "3", "1")
        case("a claim of a group that holds the owner's issue is refused, and nothing is written", done.returncode == 1 and OWNER in done.stdout and writes(state) == [], done.stdout + done.stderr)
        done, state = run([issue(3), issue(9, is_open=False)], "claim", "--issue", "3", "9")
        case("a claim of a group that holds an issue that is not open is refused, and nothing is written", done.returncode == 1 and "#9 is not an open issue" in done.stdout and writes(state) == [], done.stdout + done.stderr)
        done, state = run([issue(2, SESSION)], "claim", "--issue", "2")
        case("a claim of the issue already in progress is refused", done.returncode == 1 and "already in progress" in done.stdout and writes(state) == [], done.stdout + done.stderr)
        done, state = run([issue(3), issue(5)], "claim", "--issue", "3", race=5)
        case("a claim that another session's claim beat gives its in progress label back and is refused", done.returncode == 1 and holders(state) == {3: [], 5: [SESSION]} and "#5 was taken first" in done.stdout and len(state["issues"][0]["comments"]) == 1 and "#5" in state["issues"][0]["comments"][0], done.stdout + done.stderr + str(holders(state)))
        done, state = run([issue(3), issue(5), issue(8)], "claim", "--issue", "3", "5", race=8)
        case("a group claim that another session's claim beat gives every in progress label and its milestone back, closes the milestone and is refused", done.returncode == 1 and holders(state) == {3: [], 5: [], 8: [SESSION]} and marked(state) == {3: None, 5: None, 8: None} and state["milestones"] == [mark(100, group_of_3, "closed")] and "#8 was taken first" in done.stdout, done.stdout + done.stderr + str(holders(state)) + str(state["milestones"]))
        done, state = run([issue(3), issue(5)], "claim", "--issue", "3", "5", fail_on=5)
        case("a group claim that GitHub took only part of is given back whole, and no claim is reported", done.returncode != 0 and "Not read" in done.stderr and "Claimed" not in done.stdout and holders(state) == {3: [], 5: []} and marked(state) == {3: None, 5: None} and state["milestones"] == [mark(100, group_of_3, "closed")], done.stdout + done.stderr + str(holders(state)) + str(state["milestones"]))
        done, state = run([issue(2, SESSION, milestone=group_of_2), issue(3, SESSION, milestone=group_of_2), issue(10, labels=[DEFECT]), issue(11)], "claim", "--issue", "2", "3", "10", milestones=[mark(100, group_of_2)])
        case("a claim that names the group in progress with a waiting issue adds that issue to the group under its milestone with 1 call", done.returncode == 0 and holders(state) == {2: [SESSION], 3: [SESSION], 10: [SESSION], 11: []} and marked(state) == {2: group_of_2, 3: group_of_2, 10: group_of_2, 11: None} and writes(state) == [["issue", "edit", "10", "--repo", REPO, "--add-label", SESSION, "--milestone", group_of_2]] and "Claimed: #10 of owner/project joined the group in progress, now #2, #3, #10." in done.stdout, done.stdout + done.stderr + str(state["calls"]))
        done, state = run([issue(2, SESSION, milestone=group_of_2), issue(3, SESSION, milestone=group_of_2), issue(10), issue(11)], "claim", "--issue", "3", "10", "11", milestones=[mark(100, group_of_2)])
        case("1 issue of the group in progress is enough to add 2 waiting issues to it", done.returncode == 0 and holders(state) == {2: [SESSION], 3: [SESSION], 10: [SESSION], 11: [SESSION]} and marked(state) == {2: group_of_2, 3: group_of_2, 10: group_of_2, 11: group_of_2} and [entry["title"] for entry in state["milestones"]] == [group_of_2], done.stdout + done.stderr + str(state["calls"]))
        done, state = run([issue(5, SESSION), issue(8)], "claim", "--issue", "5", "8")
        case("adding to a group of 1 issue gives both issues a milestone named after the lowest number", done.returncode == 0 and holders(state) == {5: [SESSION], 8: [SESSION]} and marked(state) == {5: group_of_5, 8: group_of_5} and [entry["title"] for entry in state["milestones"]] == [group_of_5] and "now #5, #8" in done.stdout, done.stdout + done.stderr + str(state["calls"]))
        done, state = run([issue(2, SESSION, milestone=group_of_2), issue(3, SESSION, milestone=group_of_2), issue(10)], "claim", "--issue", "10", milestones=[mark(100, group_of_2)])
        case("a claim of waiting issues alone is a second group and is still refused, says how to add to the group, and writes nothing", done.returncode == 1 and "#2, #3 in progress" in done.stdout and "name one of its issues" in done.stdout and writes(state) == [] and holders(state) == {2: [SESSION], 3: [SESSION], 10: []}, done.stdout + done.stderr)
        done, state = run([issue(2, SESSION, events=[assigned(SESSION, 10)]), issue(6, SESSION, events=[assigned(SESSION, 20)]), issue(10)], "claim", "--issue", "2", "6", "10")
        case("a claim that names issues of 2 groups in progress is refused, and nothing is written", done.returncode == 1 and "different groups" in done.stdout and writes(state) == [], done.stdout + done.stderr)
        done, state = run([issue(2, SESSION, milestone=group_of_2), issue(3, SESSION, milestone=group_of_2), issue(10)], "claim", "--issue", "2", "10", milestones=[mark(100, group_of_2)], fail_on=10)
        case("an addition GitHub refused is reported, and the group in progress keeps its issues and its milestone", done.returncode != 0 and "Not read" in done.stderr and "Claimed" not in done.stdout and holders(state) == {2: [SESSION], 3: [SESSION], 10: []} and marked(state) == {2: group_of_2, 3: group_of_2, 10: None} and state["milestones"] == [mark(100, group_of_2)], done.stdout + done.stderr + str(holders(state)) + str(state["milestones"]))
        done, state = run([issue(3)], "claim")
        case("a claim without an issue number is refused before GitHub is read", done.returncode == 2 and state["calls"] == [], done.stderr)

        done, state = run([issue(2, SESSION, milestone=group_of_2), issue(3, SESSION, milestone=group_of_2), issue(4, SESSION, milestone=group_of_2), issue(7)], "enforce", milestones=[mark(100, group_of_2)])
        case("enforce counts the 3 issues of 1 group as 1 in progress and takes nothing back", done.returncode == 0 and holders(state) == {2: [SESSION], 3: [SESSION], 4: [SESSION], 7: []} and writes(state) == [] and "Within the limit: 1 in progress." in done.stdout, done.stdout + done.stderr + str(holders(state)))
        done, state = run([issue(2, SESSION, milestone=group_of_2), issue(3, SESSION, milestone=group_of_2), issue(5, SESSION), issue(7)], "enforce", milestones=[mark(100, group_of_2)])
        case("enforce takes the in progress label back from the issue claimed after a group and says so on it", done.returncode == 0 and holders(state) == {2: [SESSION], 3: [SESSION], 5: [], 7: []} and len(state["issues"][2]["comments"]) == 1 and "#2, #3" in state["issues"][2]["comments"][0] and state["issues"][0]["comments"] == [], done.stdout + done.stderr + str(holders(state)))
        done, state = run([issue(2, SESSION, events=[assigned(SESSION, 40)], milestone=group_of_2), issue(3, SESSION, events=[assigned(SESSION, 41)], milestone=group_of_2), issue(6, SESSION, events=[assigned(SESSION, 20)], milestone=group_of_6), issue(8, SESSION, events=[assigned(SESSION, 21)], milestone=group_of_6)], "enforce", milestones=[mark(100, group_of_2), mark(101, group_of_6)])
        case("enforce keeps the group claimed first even when its numbers are the higher ones, and the other group loses its in progress labels and its milestone, which is closed", done.returncode == 0 and holders(state) == {2: [], 3: [], 6: [SESSION], 8: [SESSION]} and marked(state) == {2: None, 3: None, 6: group_of_6, 8: group_of_6} and state["milestones"] == [mark(100, group_of_2, "closed"), mark(101, group_of_6)] and all(len(entry["comments"]) == 1 for entry in state["issues"][:2]), done.stdout + done.stderr + str(holders(state)) + str(state["milestones"]))
        done, state = run([issue(2, SESSION, events=[assigned(SESSION, 10), assigned(SESSION, 50)]), issue(5, SESSION, events=[assigned(SESSION, 30)])], "enforce")
        case("enforce counts an issue's newest in progress label, not an earlier one that was given back", done.returncode == 0 and holders(state) == {2: [], 5: [SESSION]}, done.stdout + done.stderr + str(holders(state)))
        done, state = run([issue(1, OWNER), issue(2, SESSION), issue(4, OWNER), issue(6, OWNER, SESSION)], "enforce")
        case("enforce changes nothing with 1 in progress, however many issues the owner holds", done.returncode == 0 and state["calls"] == [LIST_CALL, OPEN_MARKS] and "Within the limit: 1 in progress." in done.stdout, done.stdout + done.stderr + str(state["calls"]))
        done, state = run([issue(2, is_open=False, milestone=group_of_2), issue(6, milestone=group_of_6), issue(7, is_open=False, milestone="Release 3")], "enforce", milestones=[mark(100, group_of_2), mark(101, group_of_6), mark(102, "Release 3")])
        case("enforce closes a group milestone with no open issue left, and leaves a group with an open issue and a milestone that marks no group alone", done.returncode == 0 and state["milestones"] == [mark(100, group_of_2, "closed"), mark(101, group_of_6), mark(102, "Release 3")] and group_of_2 in done.stdout, done.stdout + done.stderr + str(state["milestones"]))

        logged = folder / "logged"
        (logged / "docs").mkdir(parents=True)
        (logged / "docs" / "DECISIONS.md").write_text("\n".join([
            "# Decision log",
            "",
            "| Date | JP's words | Ruling | Status |",
            "|---|---|---|---|",
            "| 2026-10-24 | \"orrerium-studios\" | StudioOperations and the other repositories are owned on GitHub by orrerium-studios | COMPLETE |",
            "| 2026-11-12 | \"Private\" | The GitHub repository of StudioOperations is private | COMPLETE |",
            "| 2026-11-13 | \"Yes\" | StudioOperations runs its checks on GitHub | COMPLETE |",
        ]) + "\n", encoding="utf-8")
        asked = "Decide whether StudioOperations gets a repository on GitHub"
        views = lambda state: [call for call in state["calls"] if call[:2] == ["issue", "view"]]
        done, state = run([dict(issue(5, OWNER), title=asked, body="The log holds DECISIONS.md:5.")], "enforce", cwd=logged)
        case("enforce takes the owner's assignment back from an issue that does not name each decision log row holding every word of its title, and names the missing row on it", done.returncode == 0 and holders(state) == {5: []} and len(state["issues"][0]["comments"]) == 1 and "DECISIONS.md:6" in state["issues"][0]["comments"][0] and "DECISIONS.md:5" not in state["issues"][0]["comments"][0] and "DECISIONS.md:7" not in state["issues"][0]["comments"][0], done.stdout + done.stderr + str(state["issues"][0]))
        done, state = run([dict(issue(5, OWNER), title=asked, body="Read first: DECISIONS.md:5 and DECISIONS.md:6.")], "enforce", cwd=logged)
        case("enforce keeps the owner's assignment on an issue that names each matching row", done.returncode == 0 and holders(state) == {5: [OWNER]} and writes(state) == [] and len(views(state)) == 1, done.stdout + done.stderr + str(state["calls"]))
        done, state = run([dict(issue(5, OWNER), title="Rename the audit folder", body="")], "enforce", cwd=logged)
        case("enforce keeps the owner's assignment on an issue whose title no row holds, and reads no body", done.returncode == 0 and holders(state) == {5: [OWNER]} and writes(state) == [] and views(state) == [], done.stdout + done.stderr + str(state["calls"]))
        done, state = run([dict(issue(5, SESSION), title=asked, body="")], "enforce", cwd=logged)
        case("enforce does not check an issue that carries only the in progress label", done.returncode == 0 and holders(state) == {5: [SESSION]} and views(state) == [], done.stdout + done.stderr + str(state["calls"]))

        for label, where in (("a folder that is not a checkout", empty), ("a checkout on working", checkout("on-working", REPO, "working")), ("a checkout of another repository", checkout("elsewhere", "owner/other", "issue-3"))):
            done, state = run([issue(3)], "claim", "--issue", "3", cwd=where)
            case(f"known bad: a claim from {label} is refused and assigns nothing, so no issue is claimed that its session has not started (C130)", done.returncode == 1 and "Not claimed:" in done.stdout and "(C130)" in done.stdout and holders(state) == {3: []}, done.stdout + done.stderr + str(state["calls"]))
        done, state = run([issue(3)], "next", path=str(empty))
        case("control: without the GitHub CLI on the PATH the program stops, so the cases above ran the stand-in", done.returncode != 0 and "Not read" in done.stderr and state["calls"] == [], done.stdout + done.stderr)
        done, state = run([issue(3)], "claim", "--issue", "3", fail=True)
        case("a failed read of GitHub stops the program, and no claim is reported", done.returncode != 0 and "Not read" in done.stderr and "Claimed" not in done.stdout and holders(state) == {3: []}, done.stdout + done.stderr)

        base = folder / "runs"
        # Starts the holder with the base interpreter, not a virtual environment's launcher.
        holder = subprocess.Popen([getattr(sys, "_base_executable", sys.executable), str(pathlib.Path(__file__).resolve()), "--hold", str(base)], stdout=subprocess.PIPE, text=True, encoding="utf-8")
        held = pathlib.Path(holder.stdout.readline().strip())
        case("control: while a run lives, the next run's sweep leaves its folder", held.is_dir() and sweep(base) == 0 and held.is_dir(), str(held))
        holder.kill()
        holder.wait()
        holder.stdout.close()
        left = sorted(child.name for child in base.iterdir())
        removed = sweep(base)
        case("a run stopped before its end leaves its folder, and the next run's sweep removes it and its lock file", held.name in left and removed == 1 and list(base.iterdir()) == [], f"left after the stop {left}, removed {removed}, still there {sorted(child.name for child in base.iterdir())}")

    workflow = (ROOT / ".github" / "workflows" / "open-steps.yml").read_text(encoding="utf-8")
<<<<<<< before updating
    case("the workflow runs enforce on GitHub each time an issue is assigned or closed, with a token that may write issues and nothing else", re.search(r"^on:\n  issues:\n    types: \[assigned, closed\]\n", workflow, re.M) is not None and re.search(r"^permissions: \{\}$", workflow, re.M) is not None and re.search(r"^    permissions:\n      contents: read\n      issues: write\n", workflow, re.M) is not None and "python scripts/open_steps.py enforce --repo" in workflow, workflow)
=======
    case("the workflow runs enforce on GitHub each time an issue is assigned, labeled or closed, with a token that may write issues and nothing else", re.search(r"^on:\n  issues:\n    types: \[assigned, labeled, closed\]\n", workflow, re.M) is not None and re.search(r"^permissions: \{\}$", workflow, re.M) is not None and re.search(r"^    permissions:\n      contents: read\n      issues: write\n", workflow, re.M) is not None and "python scripts/open_steps.py enforce --repo" in workflow, workflow)
>>>>>>> after updating
    # The cases on StudioPolicy's release package and standards run where that repository's standards file is.
    if not (ROOT / "standards.template.md").is_file():
        print(f"open steps: {sum(RESULTS)} of {len(RESULTS)} passed")
        sys.exit(0 if all(RESULTS) else 1)
    package = json.loads((ROOT / "deploy" / "package.json").read_text(encoding="utf-8"))
    case("the release package carries the program and its settings to the PC", {"scripts/open_steps.py", "scripts/open_steps.json"} <= set(package["files"]), str(package["files"]))
    standards = (ROOT / "standards.template.md").read_text(encoding="utf-8")
    rules = "\n".join(line for line in standards.splitlines() if re.search(r"\(C(27|28|103)\)$", line))
    controls = (ROOT / "docs" / "CONTROLS.md").read_text(encoding="utf-8")
    row = next((line for line in controls.splitlines() if line.startswith("| C27 |")), "")
    case("the studio standards carry the rules of the groups, the defect label, the claim, the milestone and the owner's account under their control numbers, the register's row names the program, its tests, its workflow and its 4 standards, and the standards no longer ask before the next task", all(text in rules for text in ("groups", f"`{DEFECT}`", "open_steps.py claim", "milestone", f"`{OWNER}`")) and all(text in row for text in ("open_steps.py", "test_open_steps.py", "open-steps.yml", "Scrum Guide 2020, Product Backlog", "work in progress limit", "Lean, stop the line", "Linking a pull request to an issue")) and "ask before starting the next task" not in standards, rules + "\n" + row)
    print(f"open steps: {sum(RESULTS)} of {len(RESULTS)} passed")
    sys.exit(0 if all(RESULTS) else 1)


def hold_and_wait(base):
    # Holds a run folder and waits to be stopped, as a run that is stopped before its end.
    with run_folder(base) as folder:
        print(folder, flush=True)
        time.sleep(120)


if __name__ == "__main__":
    hold_and_wait(pathlib.Path(sys.argv[2])) if sys.argv[1:2] == ["--hold"] else main()
