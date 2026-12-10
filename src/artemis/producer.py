import asyncio
import contextvars
import dataclasses
import datetime
import html
import importlib
import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

# Usage: py -3.13 -m artemis service | wake [--reason <text>] | event [<kind>] | brief | ask <question> | ask-jp --session <id> [--title <session title>] [--choice <text>]... [--no-wait] <question> | wait-jp <id> [<id>...] | coordinate | start <owner>/<name> <issue title> <issue body> | start <owner>/<name> #<number> [#<number> ...] | message <session id> <text> | status | report | setup | window
# The associate producer as a program (docs/DECISIONS.md, 2026-12-02): a service that starts with the PC, takes in what every session does
# as events, wakes the agent on them, on a timer and for the nightly check, keeps the agent's standing picture of the studio, hands each
# session its brief, and serves the page JP opens. The agent itself is the definition `associate-producer`, run unattended inside this program by run_agent.
from artemis import producer_store, tool_guard

HERE = os.path.dirname(os.path.abspath(__file__))
# The studio's settings come from the installed StudioOperations package; Artemis's own, `producer` and `coordinator`, from artemis.json beside this file.
AUDIT = {**json.load(open(os.path.join(os.path.dirname(importlib.util.find_spec("studio_jobs").origin), "studio_audit.json"), encoding="utf-8")), **json.load(open(os.path.join(HERE, "artemis.json"), encoding="utf-8"))}
CONFIG = AUDIT["producer"]
# The type folders a studio root holds its projects in, and its worktrees folder, lowercased (JP, 2026-12-09, StudioPolicy docs/DECISIONS.md; issue 254).
TYPE_FOLDERS = ("games", "apps", "studio", "tools")
WORKTREES_FOLDER = "worktrees"
# Artemis's data folder, 1 folder per app under the company folder (JP, 2026-12-04, Artemis `docs/DECISIONS.md`); the folder of StudioOperations 1.26.0 and earlier is moved here once.
OLD_DATA = os.path.join(os.environ.get("LOCALAPPDATA", ""), "OrreriumStudios", "StudioOperations", "producer")
NEW_DATA = os.path.join(os.environ.get("LOCALAPPDATA", ""), "OrreriumStudios", "Artemis")
# Artemis's poll record: the service rewrites it at the end of each coordinator poll that did not fail, and StudioPolicy's guard counts Artemis as not functioning when its time of change is more than 15 minutes old (JP, 2026-12-09, StudioPolicy docs/DECISIONS.md:210: "Not running or no poll"; issue 31). It is written only once the data folder is the new one, so it never makes the new folder before the old one is moved there.
POLL = os.path.join(NEW_DATA, "poll.json")


def data_folder(old=None, new=None):
    # Moves the old data folder to the new place when only the old one exists, and keeps using the old one while a running program holds a file in it.
    old, new = old or OLD_DATA, new or NEW_DATA
    if os.path.isdir(old) and not os.path.exists(new):
        try:
            os.makedirs(os.path.dirname(new), exist_ok=True)
            os.replace(old, new)
        except OSError:
            return old
    return new


# Loading this module never moves a folder: until the service's first start has moved the old folder, every program keeps using it.
DATA = NEW_DATA if os.path.isdir(NEW_DATA) or not os.path.isdir(OLD_DATA) else OLD_DATA
# The hook events that are worth a line of the journal, and the text a session's brief opens with.
# A console program started without this flag opens a console window of its own when the parent has none, as the service under pythonw.exe has none (Microsoft, Process Creation Flags; issue 107).
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
KINDS = ("SessionStart", "Stop", "SessionEnd", "commit", "note")
BRIEF_CAP = 10000
# The environment variable that marks the agent's own run, whose hook events are not queued.
RUN_MARK = "STUDIO_PRODUCER_RUN"


def now():
    return datetime.datetime.now().astimezone()


def stamp(moment=None):
    return (moment or now()).isoformat(timespec="seconds")


def file(name):
    return os.path.join(DATA, name)


def store():
    # Opens the store beside the picture. The first open in a data folder brings in what the program kept in loose files before version 1.19.0.
    path = file("artemis.db")
    fresh = not os.path.isfile(path)
    held = producer_store.Store(path)
    if fresh:
        import_files(held)
    return held


def import_files(held):
    # Moves the loose files of the earlier versions into the store, once: the queued events, the journal, the wake state and the conversation. Each file is kept beside the store with `.imported` on its name.
    folder = file("events")
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        if name.endswith(".json"):
            try:
                with open(os.path.join(folder, name), encoding="utf-8") as f:
                    held.add_event(json.load(f))
            except (OSError, ValueError):
                continue
            os.replace(os.path.join(folder, name), os.path.join(folder, name + ".imported"))
    try:
        with open(file("journal.jsonl"), encoding="utf-8") as f:
            entries = [json.loads(line) for line in f if line.strip()]
        held.journal(entries)
        os.replace(file("journal.jsonl"), file("journal.jsonl.imported"))
    except (OSError, ValueError):
        pass
    for name, key in (("state.json", "state"), ("chat.json", "chat")):
        try:
            with open(file(name), encoding="utf-8") as f:
                held.put(key, json.load(f))
            os.replace(file(name), file(name + ".imported"))
        except (OSError, ValueError):
            pass


def load(key, default):
    return store().get(key, default)


def save(key, value):
    store().put(key, value)


def read_picture():
    # Returns the picture the agent last wrote, or "" before its first wake.
    try:
        with open(file("picture.md"), encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def write_atomic(path, text):
    # Writes a file whole or not at all, so a reader never meets half of it.
    os.makedirs(os.path.dirname(path), exist_ok=True)
    part = f"{path}.{uuid.uuid4().hex}.part"
    with open(part, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(part, path)


def post_event(kind, fields):
    # Puts 1 event in the queue and returns its id; it costs no model run.
    event = {"at": stamp(), "kind": kind, "machine": os.environ.get("COMPUTERNAME", ""), **fields}
    return store().add_event(event)


def hook_event(text, kind=""):
    # Turns the JSON a session hook receives on its input into an event; a hook event the journal does not keep, or one from a folder outside the studio, returns None.
    try:
        given = json.loads(text) if text.strip() else {}
    except ValueError:
        given = {}
    kind = kind or given.get("hook_event_name", "")
    if kind not in KINDS or os.environ.get(RUN_MARK):
        return None
    # A session outside the studio's folders, such as a personal project, is not the associate producer's to track and must not wake it.
    if not project_of(given.get("cwd") or ""):
        return None
    keep = {key: given[key] for key in ("session_id", "cwd", "transcript_path", "reason", "source") if given.get(key)}
    return post_event(kind, keep)


def pending():
    # Returns the queued events, oldest first, each with its id.
    return store().events()


def journal(entries):
    store().journal(entries)


def journal_tail(count):
    return store().journal_tail(count)


def digest(events):
    # Folds a batch of events into 1 line per session: its folder, how many turns it finished and whether it ended.
    sessions = {}
    for event in events:
        key = event.get("session_id") or event.get("cwd") or event["kind"]
        row = sessions.setdefault(key, {"cwd": event.get("cwd", ""), "machine": event.get("machine", ""), "first": event["at"], "last": event["at"], "kinds": {}, "notes": [], "transcript": event.get("transcript_path", "")})
        row["last"] = event["at"]
        row["kinds"][event["kind"]] = row["kinds"].get(event["kind"], 0) + 1
        if event.get("text"):
            row["notes"].append(event["text"])
    lines = []
    for key, row in sessions.items():
        kinds = ", ".join(f"{kind} {n}" for kind, n in row["kinds"].items())
        note = f" Notes: {' | '.join(row['notes'])}" if row["notes"] else ""
        lines.append(f"- {row['machine']} {row['cwd'] or key}: {kinds}; {row['first']} to {row['last']}; transcript {row['transcript'] or 'not given'}.{note}")
    return "\n".join(lines)


def due(state, queued, moment):
    # Returns why the agent should wake now, or "": the nightly check once past its hour, queued events once the pause since the last wake has passed, the timer once its interval has; nothing while the pause after a failed wake runs.
    last = datetime.datetime.fromisoformat(state["last_wake"]) if state.get("last_wake") else None
    since = (moment - last).total_seconds() / 60 if last else None
    set_ = settings()
    # A wake that failed is not tried again until the pause between wakes has passed, whatever the reason, so a nightly check that cannot run does not start again at every look.
    failed = datetime.datetime.fromisoformat(state["last_failed"]) if state.get("last_failed") else None
    if failed and (moment - failed).total_seconds() / 60 < set_["event_pause_minutes"]:
        return ""
    if moment.hour >= set_["nightly_hour"] and state.get("last_nightly") != moment.date().isoformat():
        return "nightly"
    if queued and (since is None or since >= set_["event_pause_minutes"]):
        return "events"
    if set_["timer_minutes"] and (since is None or since >= set_["timer_minutes"]):
        return "timer"
    return ""


def git_out(folder, *words):
    # 1 git command's output in a folder, or nothing when it fails.
    try:
        done = subprocess.run(["git", "-C", folder, *words], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def project_folder(name):
    # The main checkout of a company project: in a type folder of the first studio root (Games, Apps, Studio, Tools), else directly under it (StudioPolicy issue 254).
    root = os.path.join(os.path.expanduser("~"), CONFIG["roots"][0])
    for kind in TYPE_FOLDERS:
        for folder in (os.listdir(root) if os.path.isdir(root) else []):
            if folder.lower() == kind and os.path.isdir(os.path.join(root, folder, name)):
                return os.path.join(root, folder, name)
    return os.path.join(root, name)


def places(project, folder=None):
    # Measures every place that holds a project's work beside `working`: each lane worktree with its newest commit, its size, how it stands against `origin/working`, against GitHub and against the other lanes, and the rows of the decision log that name it. The agent reads which place is which from this and does not ask JP.
    folder = folder or project_folder(project)
    names = [name.lower() for name, owner in CONFIG["lanes"].items() if owner == project]
    lanes, path = [], ""
    for line in git_out(folder, "worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            path = line[9:]
        elif line.startswith("branch refs/heads/") and any(part.startswith(name) for part in re.split(r"[\\/]+", path.lower()) for name in names):
            lanes.append((line[18:], path))
    if not lanes:
        return ""
    log = git_out(folder, "show", "origin/working:docs/DECISIONS.md").splitlines()
    out = [f"`working` (origin): newest commit {git_out(folder, 'log', '-1', '--format=%cs', 'origin/working')}, {len(git_out(folder, 'ls-tree', '-r', '--name-only', 'origin/working').splitlines())} files. It is the reviewed line: work reaches it only through a pull request."]
    for branch, path in lanes:
        others = [other for other, _ in lanes if other != branch]
        ahead, _, behind = git_out(folder, "rev-list", "--left-right", "--count", f"{branch}...origin/working").partition("\t")
        rows = [f"{number} ({line.split('|')[1].strip()})" for number, line in enumerate(log, 1) if re.search(r"(?<![\w-])" + re.escape(branch) + r"(?![\w-])", line) and line.startswith("|")]
        out.append(
            f"`{branch}` ({path}): newest commit {git_out(folder, 'log', '-1', '--format=%cs %s', branch)[:110]}; {len(git_out(folder, 'ls-tree', '-r', '--name-only', branch).splitlines())} files; "
            f"{ahead or '?'} commits not on `working` and {behind or '?'} of `working` not in it; {git_out(folder, 'rev-list', '--count', branch, '--not', '--remotes=origin') or '?'} commits not on GitHub; "
            f"{len(git_out(path, 'status', '--porcelain').splitlines())} uncommitted files; {git_out(folder, 'rev-list', '--count', branch, '--not', *others, 'origin/working') or '?'} commits in no other lane; "
            f"decision log rows naming it: {', '.join(rows[-6:]) or 'none'}"
        )
    return "\n".join(out)


def places_text():
    # The measurement of every project that has lanes, as the wake hands it to the agent.
    found = [(project, places(project)) for project in sorted(set(CONFIG["lanes"].values()))]
    return "\n\n".join(f"The places that hold {project}'s work, measured from git just now (decision log rows are lines of `docs/DECISIONS.md` on `origin/working`; read a row before you lean on it):\n{text}" for project, text in found if text)


DEDUCE = (
    "Settle what the records can settle before you name a need. A later row of a decision log outranks an earlier row and any older line of any file, your own instructions included. A measurement settles what exists where: git, the book, the places measured above. "
    "When the records and the measurements point to 1 answer, state it in the picture as your reading, with the rows and the numbers it rests on, and work from it; JP corrects a reading he disagrees with. A reading closes the question: never keep or raise a question to have him confirm what you have already read, and never hand him a question whose likeliest answer you can name with its basis. "
    "A need is only a choice that is JP's to make or something that exists only in his head: a preference, a ruling, what he did away from the PC. Which branch is newest, which holds more, what a later row replaced and what a file says are never needs. Before you call something unrecorded, search for it with Grep in every decision log and its archive under `docs`, in the design document, the roadmap and the ledger, under more than 1 wording. How the book or your picture is organized is never his question either: when the book's item list lacks what a record names, say so in the picture as a defect of the book for a session to fix."
)
COMMANDS = (
    "Commands in this run: there is no one to approve a command, so only a single command in one of these forms runs, and anything else is refused whole. A command that holds `cd`, `&&`, `;`, a pipe, a loop, a redirect or a script is refused, and so is PowerShell for anything but the 2 jobs. "
    "The forms: `git -C \"<folder>\" <subcommand> ...` (read with it: log, show, rev-list, merge-base, status, branch to list branches, worktree list, ls-tree, diff, fetch with no refspec that writes a local branch; commit, push and worktree add only to file a ruling, in exactly the forms below; never merge, reset, switch, make, delete or change another branch, and never put an option between the folder and the subcommand), `gh pr list --repo <owner>/<name> ...`, `gh pr view`, `gh issue list`, `gh issue view` (each with `--repo`), `py -3.13 -m studio_jobs record` and `py -3.13 -m studio_jobs book ...`. "
    "Read a file or a part of one with the Read tool by offset and limit, a transcript included, and search with Grep and Glob. When a command is refused, write it again in one of these forms; do not report that you could not reach git or GitHub before you have tried the form. "
    "To tell a working session something, use `py -3.13 -m artemis message <session id> <text>`; it reaches the session when its turn ends."
)
# What Artemis does on JP's word in the chat (issue 113): it starts the session for a piece of work he names, files a ruling he states, and reads the pictures and videos he drops.
ON_HIS_WORD = (
    "On JP's word in the chat, and only then: "
    "to start the session for a piece of work he names, run `py -3.13 -m artemis start <owner>/<name> \"<issue title>\" \"<issue body>\"`, which opens its issue, cuts its worktree, claims the issue from it at once and opens the session titled as C129 sets, in 1 command (C29, C130); for issues that already exist and that he decided \"do\", run `py -3.13 -m artemis start <owner>/<name> #<number> [#<number> ...]`, which starts their session and has it claim them at once (C27, C28), and opens no issue. You start a session no other way, and you never stop one. "
    "To file a ruling he states, in the `docs/DECISIONS.md` of the repository it governs (StudioPolicy for a studio-wide ruling): `git -C \"<checkout>\" fetch origin working`, then `git -C \"<checkout>\" worktree add -b ruling-<yyyy-mm-dd>-<word> \"<studio root>\\Worktrees\\<checkout folder name>Ruling<yyyymmdd><Word>\" origin/working`, then an Edit of that worktree's `docs/DECISIONS.md` that adds the row with his words quoted exactly, then `git -C \"<worktree>\" commit -am \"<message>\"`, `git -C \"<worktree>\" push -u origin <branch>` and `gh pr create --repo <owner>/<name> --base working --head <branch> --title \"<title>\" --body \"<text>\"`; give him the pull request's address. "
    "A path in his message is a file he dropped or pasted: Read a picture by its path. For a video, `ffprobe \"<path>\"` gives its length; `ffmpeg -i \"<path>\" -vf fps=1/<seconds> -frames:v 12 \"<name>-%03d.png\"` cuts it into at most 12 stills in your work folder, and you Read each still."
)
# The rule every recommendation of Artemis is held to (C16; StudioPolicy docs/DECISIONS.md:176; issue 110). coordinator.refused is the check that enforces it.
RECOMMEND = (
    "Every recommendation you give, each sentence with \"I would\" or \"recommend\" in it, names in that same sentence the industry standard it comes from, as a named standard or an (Author, Title, Year) citation, and the decision log row it rests on, as `DECISIONS.md:<line>` or \"row <number>\". "
    "A recommendation that names either one alone, or neither, is refused and taken out of what you wrote. Where no standard applies, state the facts and leave the decision to JP."
)


def held_to_standard(text, kind):
    # The text with each recommendation that names no industry standard and no decision log row taken out, journaled with the run's kind (issue 110).
    from artemis import coordinator
    kept, gone = coordinator.strip_refused(text)
    if gone:
        journal([{"at": stamp(), "kind": "refused", "of": kind, "sentences": gone}])
        kept += f"\n\n({len(gone)} recommendation{'' if len(gone) == 1 else 's'} refused: each names its industry standard and its decision log row in the same sentence, C16.)"
    return kept


def attended():
    # The projects the associate producer gives its attention to: the project in focus, then the studio's own repositories, which are the open projects of the weekly audit and the folders the routine also covers. Empty when the settings name no focus.
    project = CONFIG.get("focus")
    return [project] + [os.path.basename(one) for one in AUDIT["weekly"]["open_projects"]] + list(AUDIT["routine"]["also_covered"]) if project else []


def focus_text():
    # Where the associate producer's attention goes, as every run is told it: JP's 2 rulings of 2026-12-03 in `docs/DECISIONS.md`. Empty when the settings name no focus.
    names = attended()
    if not names:
        return ""
    project, own = names[0], ", ".join(names[1:])
    return (
        f"Your full attention is on {project}, by JP's rulings of 2026-12-03 in the `docs/DECISIONS.md` of StudioOperations, and this outranks any line of your instructions that says otherwise. "
        f"{project} gets a section named `# {project}` in your picture, with where it stands, what is stuck, the drift, what you would do and your needs. "
        f"The studio's own repositories stay in your attention, because {project} runs on them: {own}. Each one that is active gets its own section in the same shape, and you may name a need about one. "
        f"Every other company project is a product other than {project}: it is named under `# Studio` as active or parked, and its progress is logged in 1 section named `# Log of the other projects`, 1 dated line for each thing finished, started, decided or broken, with the record that proves it. "
        f"About such a project you state no drift, recommend nothing and never name a need, and time JP spends on one is never drift of {project}. "
        f"A key of a fact or a need starts with the name of its project in lower case with nothing but letters and digits, then a dot."
    )


def gh_json(*words):
    # What 1 gh command prints as JSON, or an empty list when gh fails or prints none.
    try:
        done = subprocess.run(["gh", *words], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, creationflags=NO_WINDOW)
        return json.loads(done.stdout) if done.returncode == 0 and done.stdout.strip() else []
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return []


def days_since(when, moment):
    # Whole days from an ISO time to the moment.
    return (moment - datetime.datetime.fromisoformat(when.replace("Z", "+00:00"))).days


def stale(moment=None):
    # What sits unfinished in the projects the associate producer attends to, measured from GitHub and git: an open pull request whose checks all passed and that has not changed for the set days, an issue the session account holds that has not changed for the set days, and a clean worktree whose branch is wholly in `working` and has no commit for a day.
    moment, out = moment or now(), []
    for name in attended():
        repo = f"{AUDIT['github_accounts'][0]}/{name}"
        for pull in gh_json("pr", "list", "--repo", repo, "--state", "open", "--json", "number,title,updatedAt,isDraft,statusCheckRollup"):
            checks = [check.get("conclusion") for check in pull.get("statusCheckRollup") or []]
            days = days_since(pull["updatedAt"], moment)
            if not pull.get("isDraft") and checks and all(check == "SUCCESS" for check in checks) and days >= CONFIG["stale_pull_days"]:
                out.append(f"{name}: pull request {pull['number']}, \"{pull['title']}\", passed its checks and has not changed for {days} days")
        for issue in gh_json("issue", "list", "--repo", repo, "--assignee", "@me", "--state", "open", "--json", "number,title,updatedAt"):
            days = days_since(issue["updatedAt"], moment)
            if days >= CONFIG["stale_issue_days"]:
                out.append(f"{name}: issue {issue['number']}, \"{issue['title']}\", is claimed and has not changed for {days} days")
        folder, path, seen = project_folder(name), "", 0
        for line in git_out(folder, "worktree", "list", "--porcelain").splitlines():
            if line.startswith("worktree "):
                path, seen = line[9:], seen + 1
            elif line.startswith("branch refs/heads/") and seen > 1:  # The first entry is the project's own checkout.
                branch = line[18:]
                last = git_out(folder, "log", "-1", "--format=%cI", branch)
                if last and days_since(last, moment) >= 1 and git_out(folder, "rev-list", "--count", f"origin/working..{branch}") == "0" and os.path.isdir(path) and not git_out(path, "status", "--porcelain"):
                    out.append(f"{name}: the worktree {path} is clean and its branch `{branch}` is wholly in `working`")
    return out


def plans():
    # Each plan in progress: a row of an attended project's decision log on `origin/working` that sets out stages and stands IN PROGRESS, as (project, line number, row).
    out = []
    for name in attended():
        folder = project_folder(name)
        for number, line in enumerate(git_out(folder, "show", "origin/working:docs/DECISIONS.md").splitlines(), 1):
            if "Stage 1" in line and line.rstrip().endswith("| IN PROGRESS |"):
                out.append((name, number, line.strip()))
    return out


def track_text():
    # The plans in progress and the stale work, as the wake hands them to the agent with what to write from them.
    held, old = plans(), stale()
    return "\n\n".join([
        "Plans in progress, read from the decision logs just now:\n" + ("\n".join(f"{name} `docs/DECISIONS.md:{number}`: {row}" for name, number, row in held) or "None."),
        "Stale work, measured from GitHub and git just now:\n" + ("\n".join(old) or "None."),
        "Right after `# Studio`, write `# Plans` and then `# Stale`. "
        "Under `# Plans`, for each plan above: its record, then 1 line per stage with its status (COMPLETE, IN PROGRESS, NOT STARTED or BLOCKED) and the record that proves it (the issue a session claimed for it, its pull request, the measured result of what the stage is done by), then under the words `Ready to start` each stage whose earlier stages are COMPLETE and that no session has claimed an issue for, with the folder its session starts in and an opening text JP can paste into a new session there: the plan's record, what the stage builds and what it is done by. A stage that has been ready for more than 1 day is named as stuck. With no plan above, the section holds `No plan is in progress.` "
        "Under `# Stale`, write each stale line above word for word, 1 per line, and for each what would clear it; with none, `Nothing is stale.` These 2 sections are measured: state no plan and no stale item the lists above do not hold.",
    ])


def wake_prompt(reason, events, picture):
    # The message a wake hands the agent: why it woke, what the sessions did, the picture it wrote last time and the shape of the answer.
    asked = {
        "nightly": "This is the nightly check. Read the studio record and the whole book, bring the book in the site up to the files with the book job, check every line of your picture against the records, and correct what drifted.",
        "events": "Sessions have worked since your last wake. Read what each one did, from its transcript's last turns and from git, and update only the parts of your picture those sessions touched.",
        "timer": "This is the timed look. Read the studio record and look for what no session reports: work gone quiet, work that is only on this PC, issues and pull requests waiting.",
        "first": "This is your first wake. Read the studio record and the whole book and write your picture from them.",
    }[reason]
    measured = places_text()
    return "\n\n".join([
        f"You are woken by the associate producer service, with no one present. Reason: {reason}. {asked}",
        "What the sessions did since your last wake:\n" + (digest(events) or "No session event is queued."),
        "Your picture as you last wrote it:\n" + (picture or "You have not written one yet."),
        *([measured] if measured else []),
        DEDUCE,
        *([focus_text()] if focus_text() else []),
        track_text(),
        "Answer with your whole picture, rewritten, as markdown and nothing else, in these sections in this order: `# Studio` (every company project as active or parked, 1 line each), then `# Plans` and `# Stale` as told above, then 1 section per active project named `# <project>` holding `## Where it stands`, `## What changed`, `## Stuck and waiting`, `## Drift from the plan` (with what you would do about each point) and `## In flight`, and nothing after them. Every line names the record that proves it, or the fact JP gave as `fact:<key>`. File nothing in this run.",
        producer_store.facts_text(store()) + "You never ask JP in the picture. After the picture, end your answer with 2 blocks, in this order. First 1 block fenced as ```settled that holds a JSON array, empty when it has nothing: 1 entry for each question waiting on him above that the records and the measurements answer, with `key` (the waiting key), `answer` (your reading, in a sentence) and `basis` (the rows and numbers it rests on); go through every waiting question for this, search the records again for each, settle each one for which your picture states a reading, and say the reading in the picture too. Then 1 block fenced as ```needs that holds a JSON array, empty when you need nothing. Each entry names 1 fact that no record, no measurement and no fact above holds and that only JP can give: `key` (a short name starting with the project, such as `beam.game_place`; never a key held or waiting above), `question` (about exactly 1 thing, answerable in a sentence), `choices` (2 to 4 short likely answers read from the records; he can always write his own), `why` (why you ask), `searched` (each record you searched for the answer with the words you searched for, and it must cover every decision log with its archive, the design document, the roadmap, the ledger and the files of the lanes; a need that names no search is set aside), and `decisions` (each thing you would state or recommend differently once you know). Leave out a need that changes nothing.",
    ])


def closing_block(text, name):
    # Parts an answer into what comes before its closing block fenced under the given name and the JSON array that block holds; an answer without the block, or with one that does not parse, holds nothing.
    found = re.search(r"\n```" + name + r"[ \t]*\n(.*?)\n?```\s*$", text, re.S)
    if not found:
        return text.strip(), []
    try:
        held = json.loads(found.group(1) or "[]")
    except ValueError:
        held = []
    return text[:found.start()].strip(), held if isinstance(held, list) else []


def split_needs(text):
    # Parts the agent's answer into its picture and the facts it needs from JP, read from the closing block fenced as needs.
    return closing_block(text, "needs")


def assistant():
    # The assistant's name, which is also its command and the name of its settings folder, from the studio's names helper beside the git hooks; the helper reads it from a file that stays out of git.
    read = lambda key: subprocess.run(["git", "config", "--global", "--get", key], capture_output=True, text=True, creationflags=NO_WINDOW).stdout.strip()
    found = re.search(r'"([^"]+)/git_check\.py"', read("hook.studio-check.command"))
    folder = found.group(1) if found else read("core.hooksPath")
    if folder not in sys.path:
        sys.path.insert(0, folder)
    import names
    return names.ASSISTANT


def role():
    # The agent's role, from the body of its definition file in the assistant's settings folder: the 1 file that says who the associate producer is.
    path = os.path.join(os.path.expanduser("~"), "." + assistant(), "agents", CONFIG["agent"] + ".md")
    with open(path, encoding="utf-8") as source:
        text = source.read()
    return re.sub(r"\A---\n.*?\n---\n", "", text.replace("\r\n", "\n"), flags=re.S).strip()


def agent_options():
    # The settings of 1 unattended agent run: the role on top of the assistant's own tool instructions, a fixed list of allowed tools and folders, and a permission mode that refuses what the list does not allow instead of asking.
    work = file("work")
    os.makedirs(work, exist_ok=True)
    options = {
        "system_prompt": {"type": "preset", "preset": assistant() + "_code", "append": "\n\n".join(part for part in (role(), DEDUCE, focus_text(), COMMANDS, ON_HIS_WORD, RECOMMEND) if part)},
        "allowed_tools": list(CONFIG["allowed_tools"]),
        "permission_mode": "dontAsk",
        "max_turns": CONFIG["max_turns"],
        "cwd": work,
        "add_dirs": [os.path.expandvars(os.path.expanduser(folder.replace("{assistant}", assistant()))) for folder in CONFIG["add_dirs"]],
        # The agent's own run fires the same hooks as any session; this mark keeps its events out of the queue, or each wake would cause the next.
        "env": {RUN_MARK: "1"},
    }
    set_ = settings()
    if set_["model"]:
        options["model"] = set_["model"]
    if set_["effort"]:
        options["effort"] = set_["effort"]
    return options


def windowless(open_process):
    # Wraps anyio's open_process, which the Agent SDK starts its bundled command line with and passes no creation flags to, so that program and every program it starts run with no console window (issue 107).
    if getattr(open_process, "windowless", False):
        return open_process

    async def start(*args, creationflags=0, **kwargs):
        return await open_process(*args, creationflags=creationflags | NO_WINDOW, **kwargs)

    start.windowless = True
    return start


def sdk():
    # The maker's Agent SDK, which runs the model inside this program under the sign-in of the plan on this PC (JP, 2026-12-02: "Under plan sign-in"). `setup` installs it.
    try:
        kit = importlib.import_module(assistant() + "_agent_sdk")
        anyio = importlib.import_module("anyio")
        anyio.open_process = windowless(anyio.open_process)
        return kit
    except ImportError:
        raise RuntimeError("the Agent SDK is not installed; run: py -3.13 -m artemis setup") from None


def setup():
    # Installs the Agent SDK at the version this program was tested with, into the Python that runs it.
    package = f"{assistant()}-agent-sdk=={CONFIG['sdk_version']}"
    done = subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--quiet", package], capture_output=True, text=True, creationflags=NO_WINDOW)
    if done.returncode:
        raise RuntimeError(f"the Agent SDK did not install: {(done.stderr or done.stdout)[-300:]}")
    return f"Agent SDK {sdk().__version__} is installed."


# The file the run in progress writes each of the SDK's messages to, and the function that takes the answer's text as it is written; a run sets both.
TRACE = contextvars.ContextVar("producer_trace", default=None)
STREAM = contextvars.ContextVar("producer_stream", default=None)


def trace(message):
    # Appends 1 message of the SDK to the run's record: the model's turns, its tool calls and their results, and the result with its token counts (OpenTelemetry's conventions for generative AI name the same parts of a call).
    path = TRACE.get()
    if not path:
        return
    body = dataclasses.asdict(message) if dataclasses.is_dataclass(message) else vars(message)
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps({"at": stamp(), "type": type(message).__name__, **body}, ensure_ascii=False, default=str) + "\n")


def run_agent(prompt, resume=None):
    # Runs the agent once through the SDK and returns its text, its cost in US dollars, its token counts, its turns and the run's id; `resume` continues the run with that id, which is how a conversation keeps what was said.
    kit = sdk()
    heard = STREAM.get()
    # Every tool call passes the tool guard first, which refuses a command the allowed tools' text patterns would let through and the instructions forbid (issue 44).
    guard = {"PreToolUse": [kit.HookMatcher(matcher=None, hooks=[tool_guard.hook])]}
    options = getattr(kit, assistant().capitalize() + "AgentOptions")(**agent_options(), hooks=guard, **({"resume": resume} if resume else {}), **({"include_partial_messages": True} if heard else {}))

    async def run():
        result = None
        async for message in kit.query(prompt=prompt, options=options):
            kind = type(message).__name__
            if kind == "StreamEvent":
                # The answer's text as the model writes it, from the agent itself and not from a helper it started.
                event = getattr(message, "event", None) or {}
                delta = event.get("delta") or {}
                if heard and not getattr(message, "parent_tool_use_id", None) and event.get("type") == "content_block_delta" and delta.get("type") == "text_delta":
                    heard(delta.get("text") or "")
                elif heard and not getattr(message, "parent_tool_use_id", None) and event.get("type") == "message_start":
                    heard(None)
                continue
            trace(message)
            if kind == "ResultMessage":
                result = message
        return result

    try:
        result = asyncio.run(asyncio.wait_for(run(), CONFIG["timeout_minutes"] * 60))
    except asyncio.TimeoutError:
        raise RuntimeError(f"the agent run passed {CONFIG['timeout_minutes']} minutes and was stopped") from None
    if result is None:
        raise RuntimeError("the agent run ended with no result")
    if result.is_error:
        raise RuntimeError(f"the agent run ended in an error: {str(result.result)[:300]}")
    return {"text": result.result or "", "cost_usd": result.total_cost_usd, "usage": result.usage, "turns": result.num_turns, "session": result.session_id}


def run(kind, prompt, runner=None, resume=None, heard=None):
    # 1 run of the agent in a folder of its own (the run folders of ProtoZoa): the prompt, every message of the SDK, the answer, and a record with the seconds, the cost in US dollars and the token counts. A run that fails keeps its folder and its error.
    runner = runner or run_agent
    started = now()
    run_id = f"{started.strftime('%Y%m%dT%H%M%S')}-{kind}-{uuid.uuid4().hex[:6]}"
    folder = os.path.join(file("runs"), run_id)
    os.makedirs(folder)
    write_atomic(os.path.join(folder, "prompt.md"), prompt)
    record = {"id": run_id, "at": stamp(started), "kind": kind, "resumed": resume}
    marks = TRACE.set(os.path.join(folder, "messages.jsonl")), STREAM.set(heard)
    try:
        answer = runner(prompt, resume=resume) if resume else runner(prompt)
    except Exception as error:
        record.update(seconds=round((now() - started).total_seconds(), 1), error=f"{type(error).__name__}: {error}"[:500])
        write_atomic(os.path.join(folder, "run.json"), json.dumps(record, indent=1, default=str))
        store().add_run(record)
        raise
    finally:
        TRACE.reset(marks[0])
        STREAM.reset(marks[1])
    record.update(seconds=round((now() - started).total_seconds(), 1), cost_usd=answer.get("cost_usd"), turns=answer.get("turns"), usage=answer.get("usage"), session=answer.get("session"))
    write_atomic(os.path.join(folder, "answer.md"), answer.get("text") or "")
    write_atomic(os.path.join(folder, "run.json"), json.dumps(record, indent=1, default=str))
    store().add_run(record)
    return {**answer, "run": run_id}


def review_prompt(questions):
    # The message of the run that checks the questions waiting for JP against the records, so none reaches him that the records answer.
    asked = [{"key": question["fact_key"], "question": question["question"], "why": question["why"]} for question in questions]
    measured = places_text()
    return "\n\n".join([
        "You are run by the associate producer service, with no one present, for 1 job: these questions wait for JP, and none may reach him that the records or a look at this PC can answer. Write no picture in this run.",
        "The questions:\n" + json.dumps(asked, ensure_ascii=False),
        *([measured] if measured else []),
        producer_store.facts_text(store()) + DEDUCE,
        "For each question, look for the answer before you judge it. Search with Grep, under more than 1 wording, in `docs/DECISIONS.md` and every file under `docs/archive` of the project it concerns, in its design document, roadmap and ledger, and in the files of its lanes. A question about what is installed or present on this PC is answered by looking, with Glob and Read. A question that came from how the book lists its items is answered from the record that names the items.",
        "Answer with 1 block fenced as ```settled and nothing else: a JSON array with 1 entry per question, each holding `key`, `answer` (your reading in a sentence, or empty when only JP can say) and `basis` (the rows, files and numbers the answer rests on, or for an empty answer the records you searched and the words you searched for).",
    ])


def review(runner=None):
    # Checks each question that waits for JP and was not checked before against the records, in 1 run: one the records answer is closed with the reading, and the rest are marked checked so each is searched for once. Returns the keys settled.
    state = load("state", {})
    checked = set(state.get("reviewed") or [])
    fresh = [question for question in store().questions("open") if question["id"] not in checked and not producer_store.from_session(question["fact_key"])]
    if not fresh:
        return []
    answer = run("review", review_prompt(fresh), runner)
    _, settled = closing_block(chr(10) + (answer.get("text") or "").strip(), "settled")
    done = producer_store.settle(store(), settled, stamp())
    state = load("state", {})
    state["reviewed"] = sorted(checked | {question["id"] for question in fresh})
    save("state", state)
    kept = [{"key": one.get("key"), "searched": one.get("basis")} for one in settled if isinstance(one, dict) and not str(one.get("answer") or "").strip()]
    journal([{"at": stamp(), "kind": "review", "questions": len(fresh), "deduced": done, "kept": kept, "run": answer.get("run"), "cost_usd": answer.get("cost_usd")}])
    return done


def wake(reason, runner=None):
    # Wakes the agent once: hands it the queued events, its last picture and the facts JP gave, keeps the picture it answers with, puts what it needs from JP to the question broker, and moves the events to the journal.
    queued = pending()
    events = [event for _, event in queued]
    state = load("state", {})
    picture = read_picture()
    reason = "first" if not picture and reason != "nightly" else reason
    started = now()
    released = producer_store.release(store(), attended(), stamp())
    answer = run("wake", wake_prompt(reason, events, picture), runner)
    text, needs = split_needs((answer.get("text") or "").strip())
    text, settled = closing_block(text, "settled")
    kept = text.startswith("# Studio")
    text = held_to_standard(text, "wake") if kept else text
    deduced = producer_store.settle(store(), settled, stamp()) if kept else []
    asked, aside = producer_store.submit(store(), needs, stamp(), attended()) if kept else ([], [])
    if kept:
        write_atomic(file("picture.md"), text + "\n")
    store().drop_events([one for one, _ in queued])
    state["last_wake"] = stamp()
    if reason == "nightly":
        state["last_nightly"] = started.date().isoformat()
    save("state", state)
    journal(events + [{"at": stamp(), "kind": "wake", "reason": reason, "events": len(events), "kept": kept, "asked": len(asked), "deduced": deduced, "set_aside": aside, "released": released, "run": answer.get("run"), "seconds": round((now() - started).total_seconds()), "cost_usd": answer.get("cost_usd"), "usage": answer.get("usage"), "turns": answer.get("turns")}])
    try:
        deduced = deduced + review(runner)
    except Exception as problem:  # A failed check of the questions leaves them waiting and the wake done.
        journal([{"at": stamp(), "kind": "review", "error": f"{type(problem).__name__}: {problem}"}])
    return {"reason": reason, "events": len(events), "kept": kept, "asked": len(asked), "deduced": len(deduced), "cost_usd": answer.get("cost_usd")}


def project_of(cwd):
    # Names the company project a folder belongs to: the folder under a type folder of a studio root (Games, Apps, Studio, Tools), the project a
    # worktree in the root's Worktrees folder is named after (<Repository><Branch>), the folder directly under a studio root, or the project a lane folder is named after (StudioPolicy issue 254).
    parts = re.split(r"[\\/]+", os.path.normpath(cwd))
    lowered = [part.lower() for part in parts]
    for root in CONFIG["roots"]:
        if root.lower() in lowered and lowered.index(root.lower()) + 1 < len(parts):
            at = lowered.index(root.lower()) + 1
            if lowered[at] in TYPE_FOLDERS and at + 1 < len(parts):
                return parts[at + 1]
            if lowered[at] == WORKTREES_FOLDER and at + 1 < len(parts):
                base = os.sep.join(parts[:at])
                known = sorted((n for t in TYPE_FOLDERS for n in (os.listdir(os.path.join(base, t)) if os.path.isdir(os.path.join(base, t)) else [])), key=len, reverse=True)
                return next((name for name in known if lowered[at + 1].startswith(name.lower())), parts[at + 1])
            return parts[at]
    for part in parts:
        for name in CONFIG["lanes"]:
            if part.lower().startswith(name.lower()):
                return CONFIG["lanes"][name]
    return ""


def section(picture, title):
    # Returns the top-level section of the picture with this title, heading included, or "".
    found = re.search(rf"^# {re.escape(title)}[ \t]*\n.*?(?=^# |\Z)", picture, re.M | re.S)
    return found.group(0).strip() if found else ""


def brief(cwd):
    # The text a session is handed at its start: the associate producer's section for its project, within the cap a hook's text is held to.
    picture = read_picture()
    folder = project_of(cwd)
    # A worktree folder beside a project carries the project's name and a suffix, so the longest section title the folder's name starts with is its project.
    titles = [title.strip() for title in re.findall(r"^# (.+)$", picture, re.M) if folder.lower().startswith(title.strip().lower())]
    project = max(titles, key=len) if folder and titles else ""
    part = section(picture, project) if project else ""
    if not part:
        return ""
    written = load("state", {}).get("last_wake", "an unknown time")
    head = f"Brief from the associate producer, written {written}, for {project}. It is a report of the records as they stood then: check a line against its record before you act on it, and rulings stay JP's.\n\n"
    text = head + part
    return text if len(text) <= BRIEF_CAP else text[:BRIEF_CAP - 60].rsplit("\n", 1)[0] + "\n(The brief is cut here at the limit of a hook's text.)"


def to_html(markdown):
    # Renders the agent's markdown as plain HTML: headings, list lines, tables, bold and code spans.
    out, block = [], ""

    def close(kind=""):
        nonlocal block
        if block and block != kind:
            out.append(f"</{block}>")
            block = ""

    for line in markdown.splitlines():
        text = html.escape(line)
        text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
        text = re.sub(r"`(.+?)`", r"<code>\1</code>", text)
        item = re.match(r"\s*(?:[-*]|\d+\.) (.*)", text)
        row = re.match(r"\s*\|(.+)\|\s*$", text)
        head = re.match(r"(#{1,3}) (.*)", text)
        if row:
            if re.fullmatch(r"[\s|:-]+", row.group(1)):
                continue
            close("table")
            cell = "td" if block else "th"
            out.append(("" if block else "<table>") + "<tr>" + "".join(f"<{cell}>{part.strip()}</{cell}>" for part in row.group(1).split("|")) + "</tr>")
            block = "table"
        elif item:
            close("ul")
            out.append(("" if block else "<ul>") + f"<li>{item.group(1)}</li>")
            block = "ul"
        else:
            close()
            if head:
                out.append(f"<h{len(head.group(1))}>{head.group(2)}</h{len(head.group(1))}>")
            elif text.strip():
                out.append(f"<p>{text}</p>")
    close()
    return "\n".join(out)


def opening(picture):
    # The report the window opens with, taken from the picture with no model run: the plans in progress, the stale work, what changed, what is stuck and where the work drifted from the plan. The question for JP comes from the broker, beside it.
    if not picture:
        return "I have not written my picture of the studio yet. My first wake writes it."
    apart = ("Studio", "Questions for JP", "Plans", "Stale", "Log of the other projects")
    projects = [title.strip() for title in re.findall(r"^# (.+)$", picture, re.M) if title.strip() not in apart]
    # The plans and the stale work lead the report, since they are what JP acts on first.
    out = [part for part in (section(picture, "Plans"), section(picture, "Stale")) if part]
    for theme in ("What changed", "Stuck and waiting", "Drift from the plan"):
        parts = []
        for project in projects:
            found = re.search(rf"^## {re.escape(theme)}[ \t]*\n(.*?)(?=^##? |\Z)", section(picture, project), re.M | re.S)
            if found and found.group(1).strip():
                parts.append(f"## {project}\n{found.group(1).strip()}")
        if parts:
            out.append(f"# {theme}\n" + "\n".join(parts))
    return "\n".join(out) or "My picture holds no change, nothing stuck and no drift."


def spend_today():
    # Adds up what today's runs cost, every kind of run in the runs table (issue 46).
    runs = store().runs_of_day(now().date().isoformat())
    return len(runs), round(sum(run["cost_usd"] or 0 for run in runs), 2)


# The name JP gave the associate producer (docs/DECISIONS.md, 2026-12-02), shown on its page; the window app carries the same name as its program's name, and a test holds the 2 together.
TITLE = CONFIG["name"]
# The question the agent is answering now, for the page to show; empty when it is idle.
WORKING = {}
LOCK = threading.Lock()


UI = os.path.join(HERE, "producer_ui")
# What JP sets in the window's settings view, each with its bounds; a value he has not set is the one in artemis.json.
SETTINGS = {"model": None, "effort": ("", *CONFIG["efforts"]), "event_pause_minutes": (1, 1440), "timer_minutes": (0, 1440), "nightly_hour": (0, 23)}


def page():
    with open(os.path.join(UI, "index.html"), encoding="utf-8") as f:
        return f.read().replace("{name}", html.escape(TITLE))


def settings():
    held = load("settings", {})
    return {name: held.get(name, CONFIG.get(name, "")) for name in SETTINGS}


def set_settings(given):
    # Checks and keeps what JP set; returns the reason when a value is out of its bounds, and nothing is kept then.
    kept = {}
    for name, bounds in SETTINGS.items():
        value = str(given.get(name, "")).strip()
        if bounds is None:
            if not re.fullmatch(r"[A-Za-z0-9._\[\]-]{0,80}", value):
                return f"{name} holds a character a model's name cannot."
            kept[name] = value
        elif isinstance(bounds[0], str):
            if value not in bounds:
                return f"{name} is 1 of: {', '.join(one or 'the default' for one in bounds)}."
            kept[name] = value
        else:
            if not value.isdigit() or not bounds[0] <= int(value) <= bounds[1]:
                return f"{name} is a whole number from {bounds[0]} to {bounds[1]}."
            kept[name] = int(value)
    before = settings()
    save("settings", kept)
    journal([{"at": stamp(), "kind": "settings", "changed": {name: [before[name], kept[name]] for name in kept if before[name] != kept[name]}}])
    return ""


def activity():
    # The runs with their cost, newest first, and the cost of each of the last 7 days.
    today = now().date()
    days = []
    for back in range(7):
        day = (today - datetime.timedelta(days=back)).isoformat()
        runs = store().runs_of_day(day)
        days.append({"day": day, "runs": len(runs), "cost_usd": round(sum(run["cost_usd"] or 0 for run in runs), 2)})
    return {"days": days, "runs": [{name: run[name] for name in ("id", "at", "kind", "seconds", "turns", "cost_usd", "error")} for run in store().runs(CONFIG["activity_runs"])]}


def view():
    # What the page shows, as 1 JSON object: the status line, the opening report, the question the broker hands JP, the picture, the conversation, and the question in flight with the answer as far as it is written.
    # The opening is the newest morning report (issue 90), and the picture's opening only until the service has written the first report.
    from artemis import report
    picture = read_picture()
    runs, cost = spend_today()
    written = load("state", {}).get("last_wake", "not yet")
    sweep_questions()
    asked = producer_store.next_question(store())
    listed = producer_store.ranked(store())
    return {
        "questions": [{"id": one["id"], "question": one["question"], "choices": one["choices"], "why": one["why"]} for one in listed],
        "meta": f"Picture written {written}. Today: {runs} runs, {cost} US dollars. Events waiting: {len(pending())}.",
        "written": written,
        "opening": to_html(report.latest() or opening(picture)),
        "question": {"id": asked["id"], "question": asked["question"], "choices": asked["choices"], "why": asked["why"], "decisions": asked["decisions"], "waiting": len(store().questions("open"))} if asked else None,
        "picture": to_html(picture),
        "turns": [{"q": html.escape(turn["q"]), "a": to_html(turn["a"])} for turn in load("chat", {}).get("turns", [])],
        "working": html.escape(WORKING["question"]) if WORKING else None,
        "partial": to_html(WORKING.get("text") or "") if WORKING else "",
    }


def sweep_questions(moment=None):
    # Withdraws each open question of a working session that nothing waits on any more, and journals each (issue 84).
    from artemis import sessions
    live = [one["id"] for one in sessions.RUNNING.view() if one["state"] not in ("stopped", "failed", "archived")] if sessions.RUNNING else []
    gone = producer_store.stale(store(), live, CONFIG["question_wait_seconds"], moment or now())
    for one in gone:
        if producer_store.withdraw(store(), one, "nothing waits on it any more", stamp()):
            journal([{"at": stamp(), "kind": "question withdrawn", "id": one}])
    return gone


def session_marks():
    # Each running session's id, state and step count, so the page and the window app see a change in any session at once (issue 69).
    from artemis import sessions
    return [[one["id"], one["state"], len(one["steps"])] for one in sessions.running().view()] if sessions.RUNNING else []


def pulse():
    # The few values the page watches for change, sent on the event stream: the question in flight, how far its answer is written, and the counts that tell the page to read its state again.
    return {"working": WORKING.get("question"), "written": len(WORKING.get("text") or ""), "partial": WORKING.get("text") or "", "partial_html": to_html(WORKING.get("text") or ""), "turns": len(load("chat", {}).get("turns", [])), "wake": load("state", {}).get("last_wake"), "questions": len(store().questions("open")), "sessions": session_marks()}


def chat(question, runner=None, heard=None):
    # 1 turn of JP's conversation with the agent in its window. The first turn hands it its picture and the facts he gave; a later turn resumes the same run of the SDK, so the agent keeps what was said. The turn is kept for the page and journaled with its cost.
    talk = load("chat", {})
    answer = None
    if talk.get("session"):
        try:
            answer = run("chat", f"JP says: {question}", runner, resume=talk["session"], heard=heard)
        except Exception as error:  # A conversation the SDK can no longer resume starts again below with the picture in hand.
            journal([{"at": stamp(), "kind": "chat_resume_failed", "error": f"{type(error).__name__}: {error}"[:300]}])
    if answer is None:
        answer = run("chat", f"JP is talking with you in your own window, where he calls you {TITLE}, and this conversation goes on over several messages. He says: {question}\n\nYour picture as you last wrote it, to check against the records before you answer:\n{read_picture() or 'You have not written one yet.'}\n\n{producer_store.facts_text(store())}\nAnswer him as his associate producer, in short plain paragraphs and lists, with the record behind each statement. File nothing unless he tells you to.", runner, heard=heard)
    text = held_to_standard((answer.get("text") or "").strip(), "chat")
    talk = {"session": answer.get("session") or talk.get("session"), "turns": (talk.get("turns", []) + [{"at": stamp(), "q": question, "a": text, "run": answer.get("run")}])[-CONFIG["chat_turns"]:]}
    save("chat", talk)
    journal([{"at": stamp(), "kind": "ask", "question": question, "run": answer.get("run"), "cost_usd": answer.get("cost_usd"), "usage": answer.get("usage"), "turns": answer.get("turns")}])
    return text


def start_chat(question, runner=None):
    # Starts 1 turn on a thread of its own, so the page stays live while the agent reads and shows the answer as it is written; returns False while an earlier turn is still running.
    with LOCK:
        if WORKING:
            return False
        WORKING.update(question=question, text="")

    def heard(text):
        # A new turn of the model starts its text again, so what shows is the turn being written, and at the end the final answer.
        WORKING["text"] = "" if text is None else WORKING.get("text", "") + text

    def turn():
        try:
            chat(question, runner, heard)
        except Exception as error:  # A failed turn is shown to JP as the answer, with its cause, and the window stays usable.
            talk = load("chat", {})
            talk["turns"] = (talk.get("turns", []) + [{"at": stamp(), "q": question, "a": f"I could not answer: the run failed. {type(error).__name__}: {error}"[:600]}])[-CONFIG["chat_turns"]:]
            save("chat", talk)
        finally:
            WORKING.clear()

    threading.Thread(target=turn, daemon=True).start()
    return True


def take_answer(one, words, skip=False):
    # Takes JP's answer to the broker's question from the window and holds it as a fact with its source, so it is asked once; the next wake reads it.
    key = producer_store.answer(store(), one, words, f"JP in the {TITLE} window, {stamp()}", stamp(), skip)
    if key:
        journal([{"at": stamp(), "kind": "fact", "key": key, "skipped": bool(skip)}])
    return key


def ask_jp(session, title, question, choices, wait=True, poll=2.0):
    # Puts a working session's question to JP in this window, ahead of Artemis's own, and with wait returns his words once he answers there, or None when he skipped it (issue 51). A session runs it in the background, so it keeps working and is told when the command ends.
    one = producer_store.ask_for_session(store(), session, title, question, choices, stamp())
    journal([{"at": stamp(), "kind": "session question", "id": one, "session": session, "title": title, "question": question, "choices": choices}])
    if not wait:
        return one, None
    return one, wait_jp(one, poll)


def wait_jp(one, poll=2.0):
    # Waits for JP's answer to a question already in the broker, such as one StudioPolicy's guard put there for a session, and returns his words, or None when he skipped it (issue 55). A question the broker does not hold raises KeyError.
    while True:
        found = producer_store.asked(store(), one)
        if not found:
            raise KeyError(one)
        # Each look marks that something still waits on the question; with no look for the settings' seconds it is withdrawn (issue 84).
        store().put(f"waiting.{one}", stamp())
        if found["status"] != "open":
            journal([{"at": stamp(), "kind": "session answer", "id": one, "key": found["fact_key"], "status": found["status"]}])
            return found["answer"]
        time.sleep(poll)


def next_asked():
    # The question the broker hands JP next, as the window app reads it to tell him a new one arrived: its id, its words and where it came from, or None (issue 55).
    asked = producer_store.next_question(store())
    return {"id": asked["id"], "question": asked["question"], "why": asked["why"]} if asked else None


def ask(question, runner=None):
    # Puts JP's question to the agent with its picture in hand and returns the answer; the run is journaled with its cost.
    picture = read_picture()
    answer = run("ask", f"JP asks you, through your page: {question}\n\nYour picture as you last wrote it, to check against the records before you answer:\n{picture or 'You have not written one yet.'}\n\n{producer_store.facts_text(store())}\nAnswer him as his associate producer, with the record behind each statement. File nothing in this run.", runner)
    journal([{"at": stamp(), "kind": "ask", "question": question, "run": answer.get("run"), "cost_usd": answer.get("cost_usd"), "usage": answer.get("usage"), "turns": answer.get("turns")}])
    return held_to_standard((answer.get("text") or "").strip(), "ask")


# The pictures the window takes from a paste (issue 113), by the type the page sends, with the file extension each is saved under, and the largest it takes.
PASTE_TYPES = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp"}
PASTE_BYTES = 20 * 1024 * 1024


def save_pasted(kind, data):
    # Saves a pasted picture to the work folder under a name of its own and returns (its full path, ""), or ("", why it was not saved).
    if kind not in PASTE_TYPES:
        return "", f"A pasted picture is 1 of {', '.join(sorted(PASTE_TYPES))}; this is {kind or 'of no type'}."
    if not data or len(data) > PASTE_BYTES:
        return "", f"A pasted picture holds 1 to {PASTE_BYTES} bytes; this holds {len(data)}."
    work = file("work")
    os.makedirs(work, exist_ok=True)
    path = os.path.join(work, f"pasted-{now().strftime('%Y%m%d-%H%M%S')}-{os.urandom(3).hex()}.{PASTE_TYPES[kind]}")
    with open(path, "wb") as f:
        f.write(data)
    journal([{"at": stamp(), "kind": "pasted", "path": path, "bytes": len(data)}])
    return path, ""


class OwnPageOnly:
    # Refuses with 403 every request not meant for this page (issue 43). Binding to 127.0.0.1 does not stop a browser from sending to it, so:
    # - a Host other than 127.0.0.1:<port> or localhost:<port> is refused, which stops DNS rebinding (OWASP, DNS rebinding); Starlette's TrustedHostMiddleware is not used, since it drops the port and answers 400;
    # - an Origin that is present and is not the page's own is refused, on every method, so a foreign page cannot send a form to /chat with no preflight (OWASP CSRF Prevention Cheat Sheet, "Verifying Origin With Standard Headers").
    # The page, the window app and the command line send no Origin or the page's own, and pass.
    def __init__(self, app, port):
        self.app, self.hosts = app, {f"127.0.0.1:{port}", f"localhost:{port}"}

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {name.decode("latin-1").lower(): value.decode("latin-1") for name, value in scope["headers"]}
        host, origin = headers.get("host", ""), headers.get("origin")
        if host not in self.hosts:
            problem = "Refused: this page answers only requests addressed to 127.0.0.1 or localhost at its own port."
        elif origin is not None and origin != f"http://{host}":
            problem = "Refused: this page answers only requests from its own page."
        else:
            return await self.app(scope, receive, send)
        # The request is read before the answer, as /new does, so Windows does not reset the connection in place of the 403 (issue 36).
        message = {"more_body": True}
        while message.get("more_body") and message.get("type") != "http.disconnect":
            message = await receive()
        body = problem.encode("utf-8")
        await send({"type": "http.response.start", "status": 403, "headers": [(b"content-type", b"text/plain; charset=utf-8"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


def site(runner=None, port=None):
    # The service's web application, on Starlette (ASGI): the page, its state, the event stream the page listens to, and the 4 things JP can send: a message, an answer to the broker's question, a new conversation, and a question from the command line. It answers only at the port it is served on: CONFIG's, unless the caller names the one it bound.
    from starlette.applications import Starlette
    from starlette.middleware import Middleware
    from starlette.concurrency import run_in_threadpool
    from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, StreamingResponse
    from starlette.routing import Route
    fresh = {"Cache-Control": "no-store"}

    async def form(request):
        return {key: values[0] for key, values in urllib.parse.parse_qs((await request.body()).decode("utf-8")).items()}

    async def home(request):
        return HTMLResponse(page(), headers=fresh)

    async def state(request):
        return JSONResponse(await run_in_threadpool(view), headers=fresh)

    async def question(request):
        return JSONResponse(await run_in_threadpool(next_asked), headers=fresh)

    async def sessions_view(request):
        # Every session Artemis runs, with its state and its steps (issue 69).
        from artemis import sessions
        return JSONResponse(sessions.running().view() if sessions.RUNNING else [], headers=fresh)

    async def session_message(request):
        # JP's message to 1 session, sent as its next turn.
        from artemis import sessions
        given = await form(request)
        if not (given.get("id") or "").strip() or not (given.get("words") or "").strip():
            return PlainTextResponse("A message names the session's id and holds words.", 400)
        done = sessions.RUNNING and await run_in_threadpool(sessions.RUNNING.send, given["id"], given["words"].strip())
        return PlainTextResponse("Sent.") if done else PlainTextResponse("Artemis runs no session by that id.", 404)

    async def session_start(request):
        # Starts a session from the command line's `start`, in this program, so it runs in the window (issue 69): existing issues by number, or a new issue by its title and body.
        from artemis import coordinator
        given = await form(request)
        slug = (given.get("slug") or "").strip()
        numbers = re.findall(r"#(\d+)", given.get("issues") or "")
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", slug) or not (numbers or (given.get("title") or "").strip()):
            return PlainTextResponse("A start names the repository as <owner>/<name> and its issue numbers, or a new issue's title and body.", 400)
        try:
            if numbers:
                entry = await run_in_threadpool(coordinator.start_existing, slug, [int(one) for one in numbers])
            else:
                entry = await run_in_threadpool(coordinator.open_and_start, slug, given["title"].strip(), (given.get("body") or "").strip())
        except (RuntimeError, ValueError) as error:
            return PlainTextResponse(str(error), 409)
        return JSONResponse(entry, headers=fresh)

    async def session_stop(request):
        # Stops 1 session at JP's word.
        from artemis import sessions
        given = await form(request)
        done = sessions.RUNNING and await run_in_threadpool(sessions.RUNNING.stop, (given.get("id") or "").strip())
        return PlainTextResponse("Stopped.") if done else PlainTextResponse("Artemis runs no session by that id.", 404)

    async def asset(request):
        # The page's own 2 files, and no other file of the folder.
        name = request.path_params["name"]
        if name not in ("app.css", "app.js"):
            return PlainTextResponse("Not found", 404)
        with open(os.path.join(UI, name), encoding="utf-8") as f:
            return PlainTextResponse(f.read(), media_type="text/css; charset=utf-8" if name.endswith(".css") else "text/javascript; charset=utf-8", headers=fresh)

    async def acts(request):
        return JSONResponse(await run_in_threadpool(activity), headers=fresh)

    async def set_(request):
        if request.method == "GET":
            # The page builds its lists from the choices: the models by their exact IDs and the effort levels, from artemis.json.
            return JSONResponse({**await run_in_threadpool(settings), "choices": {"models": CONFIG["models"], "efforts": CONFIG["efforts"]}}, headers=fresh)
        problem = await run_in_threadpool(set_settings, await form(request))
        return PlainTextResponse(problem, 400) if problem else PlainTextResponse("Saved. It holds from the next wake and the next message.")

    async def picture(request):
        return PlainTextResponse(read_picture(), media_type="text/markdown; charset=utf-8", headers=fresh)

    async def events(request):
        async def stream():
            last, quiet = None, 0
            while not await request.is_disconnected():
                now_ = json.dumps(await run_in_threadpool(pulse))
                if now_ != last:
                    last, quiet = now_, 0
                    yield f"data: {now_}\n\n"
                else:
                    quiet += 1
                    if quiet % 60 == 0:
                        yield ": still here\n\n"
                await asyncio.sleep(0.25)
        return StreamingResponse(stream(), media_type="text/event-stream", headers={**fresh, "X-Accel-Buffering": "no"})

    async def new(request):
        # The request is read before any answer: a server that closes a connection with request data unread makes Windows reset it, and the client gets WinError 10053 in place of the 409 (issue 36, as StudioOperations issue 134 fixed in its copy).
        await request.body()
        if WORKING:
            return PlainTextResponse("A turn is still running.", 409)
        save("chat", {})
        return PlainTextResponse("A new conversation is started.")

    async def message(request):
        question = ((await form(request)).get("q") or "").strip()
        if not question:
            return PlainTextResponse("No question was given.", 400)
        if request.url.path == "/ask":
            return PlainTextResponse(await run_in_threadpool(ask, question, runner))
        if not start_chat(question, runner):
            return PlainTextResponse("An earlier question is still being answered.", 409)
        return PlainTextResponse("Started.", 202)

    async def pasted(request):
        # A picture JP pastes into the message box, saved to the work folder; the reply is its full path, which the page puts in his message.
        kind = request.headers.get("content-type", "").split(";")[0].strip().lower()
        data = await request.body()
        path, problem = await run_in_threadpool(save_pasted, kind, data)
        return PlainTextResponse(problem, 400) if problem else PlainTextResponse(path)

    async def answered(request):
        given = await form(request)
        skip = given.get("skip") == "1"
        if not (given.get("id") or "").isdigit() or not (skip or (given.get("words") or "").strip()):
            return PlainTextResponse("An answer names the question's id and holds words, or skips.", 400)
        key = await run_in_threadpool(take_answer, int(given["id"]), given.get("words") or "", skip)
        return PlainTextResponse(f"Held as {key}.") if key else PlainTextResponse("That question is not waiting.", 404)

    return Starlette(routes=[
        Route("/", home), Route("/ui/{name}", asset), Route("/state", state), Route("/question", question), Route("/sessions", sessions_view), Route("/sessions/message", session_message, methods=["POST"]), Route("/sessions/start", session_start, methods=["POST"]), Route("/sessions/stop", session_stop, methods=["POST"]), Route("/picture.md", picture), Route("/events", events), Route("/activity", acts), Route("/settings", set_, methods=["GET", "POST"]),
        Route("/new", new, methods=["POST"]), Route("/chat", message, methods=["POST"]), Route("/ask", message, methods=["POST"]), Route("/answer", answered, methods=["POST"]),
        Route("/paste", pasted, methods=["POST"]),
    ], middleware=[Middleware(OwnPageOnly, port=CONFIG["port"] if port is None else port)])


class Served:
    # The page on this PC only, on uvicorn; it offers the 4 calls the service and the tests use: the address, run, stop and close.
    def __init__(self, runner=None, port=None):
        import uvicorn
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.socket.bind(("127.0.0.1", CONFIG["port"] if port is None else port))
        self.server_address = self.socket.getsockname()
        self.server = uvicorn.Server(uvicorn.Config(site(runner, self.server_address[1]), log_config=None, lifespan="off", timeout_graceful_shutdown=1))
        self.running, self.ended = threading.Event(), threading.Event()

    def serve_forever(self):
        self.running.set()
        try:
            self.server.run(sockets=[self.socket])
        finally:
            self.ended.set()

    def shutdown(self):
        # Asks the server to stop and waits for it, so the socket is closed only once nothing is using it.
        self.server.should_exit = True
        if self.running.is_set():
            self.ended.wait(10)

    def server_close(self):
        try:
            self.socket.close()
        except OSError:
            pass


def serve(runner=None, port=None):
    # Starts the page on this PC only and returns the server; the caller runs or stops it.
    return Served(runner, port)


def service(runner=None, rounds=None, pause=None):
    # The service: serves the page and, every pause, wakes the agent when a wake is due. A wake that fails is journaled and the service goes on.
    server = serve(runner)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    # Every session the coordinator starts runs inside this program, through the Agent SDK, in the window (issue 69).
    from artemis import coordinator, sessions
    before, coordinator.OPENER = coordinator.OPENER, sessions.running().open
    print(f"Associate producer service: page at http://127.0.0.1:{server.server_address[1]}/", flush=True)
    done, looked = 0, None
    try:
        while rounds is None or done < rounds:
            last, looked = looked, look_over(looked)
            if looked != last:
                # After a pass, the morning report is built again from the records once it is older than its interval (issue 90).
                from artemis import report
                report.refresh()
            if looked != last and sessions.RUNNING:
                # After each look over the repositories, the sessions whose issues are all closed are archived (issue 69).
                try:
                    sessions.RUNNING.tidy()
                except Exception as error:  # A failed tidy is journaled and the service goes on.
                    journal([{"at": stamp(), "kind": "session_tidy_failed", "error": f"{type(error).__name__}: {error}"[:500]}])
            reason = due(load("state", {}), pending(), now())
            if reason:
                try:
                    print(f"{stamp()} wake: {wake(reason, runner)}", flush=True)
                except Exception as error:  # A failed run must not stop the service that every later wake depends on.
                    journal([{"at": stamp(), "kind": "wake_failed", "reason": reason, "error": f"{type(error).__name__}: {error}"[:500]}])
                    state = load("state", {})
                    state["last_wake"] = state["last_failed"] = stamp()
                    save("state", state)
                    print(f"{stamp()} wake failed: {type(error).__name__}: {error}", flush=True)
            done += 1
            time.sleep(CONFIG["poll_seconds"] if pause is None else pause)
    finally:
        coordinator.OPENER = before
        if sessions.RUNNING:
            sessions.RUNNING.close()
            sessions.RUNNING = None
        server.shutdown()
        server.server_close()


def look_over(looked, moment=None):
    # Runs the supervisor's pass over the repositories once its interval has passed since the last, and returns when it last looked; a pass that fails is journaled and the service goes on. A pass that did not fail is recorded in POLL, whether or not it changed anything.
    from artemis import coordinator, supervisor
    moment = moment or now()
    if looked and (moment - looked).total_seconds() < coordinator.SPEC["poll_minutes"] * 60:
        return looked
    try:
        supervisor.supervise()
    except Exception as error:  # The coordinator's look must not stop the service.
        journal([{"at": stamp(), "kind": "coordinate_failed", "error": f"{type(error).__name__}: {error}"[:500]}])
        return moment
    if os.path.normcase(DATA) == os.path.normcase(OLD_DATA):
        return moment
    try:
        write_atomic(POLL, json.dumps({"polled": stamp(moment), "recorded": stamp()}) + "\n")
    except OSError as error:  # A poll record that cannot be written must not stop the service.
        journal([{"at": stamp(), "kind": "poll_record_failed", "error": f"{type(error).__name__}: {error}"[:500]}])
    return moment


def status():
    state = load("state", {})
    runs, cost = spend_today()
    return f"Last wake: {state.get('last_wake', 'none')}. Last nightly check: {state.get('last_nightly', 'none')}. Events waiting: {len(pending())}. Today: {runs} runs, {cost} US dollars. Picture: {'written' if os.path.isfile(file('picture.md')) else 'not written'}."




def window():
    # Opens the associate producer's window: the app each release installs under the user's programs, started through the folder that always names the newest version.
    exe = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", TITLE, "current", TITLE + ".exe")
    if not os.path.isfile(exe):
        sys.exit(f"{exe} is missing: the window app is installed by a release of Artemis.")
    subprocess.Popen([exe], close_fds=True, creationflags=getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))


def stop_message(text):
    # What the Stop hook prints for a session Artemis messaged: the decision that keeps the session going with the messages as its reason, delivered once; "" for any other hook event or session.
    from artemis import coordinator
    try:
        given = json.loads(text) if text.strip() else {}
    except ValueError:
        return ""
    if given.get("hook_event_name") != "Stop":
        return ""
    waiting = coordinator.deliver(given.get("session_id") or "")
    return json.dumps({"decision": "block", "reason": waiting}) if waiting else ""


def said(one, answer):
    # The line a session reads when JP has answered its question, or skipped it.
    return f"JP answered question {one}: {answer}" if answer is not None else f"JP skipped question {one}; work without it."


def through_service(path, fields, timeout=180):
    # Sends 1 request to the service running on this PC and returns its status and text, or None when no service answers there.
    request = urllib.request.Request(f"http://127.0.0.1:{CONFIG['port']}{path}", data=urllib.parse.urlencode(fields).encode())
    try:
        with urllib.request.urlopen(request, timeout=timeout) as answer:
            return answer.status, answer.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8", "replace")
    except OSError:
        return None


def started_by_service(fields):
    # Has the running service start the session, so it runs in the window through the Agent SDK (StudioPolicy docs/DECISIONS.md:220; issue 69). Returns the ledger entry, or None when no service answers, and the command then opens a terminal tab as before. A refusal ends the command with the service's reason.
    answered = through_service("/sessions/start", fields)
    if answered is None:
        return None
    code, text = answered
    if code != 200:
        sys.exit(text)
    return json.loads(text)


def main(args=None):
    args = sys.argv[1:] if args is None else args
    job = args[0] if args else ""
    if job == "event":
        given = sys.stdin.read() if not sys.stdin.isatty() else ""
        hook_event(given, args[1] if len(args) > 1 else "")
        handed = stop_message(given)
        if handed:
            print(handed)
    elif job == "coordinate":
        from artemis import supervisor
        print(json.dumps(supervisor.supervise(), indent=1, default=str))
    elif job == "start" and len(args) > 2 and all(re.fullmatch(r"#\d+", one) for one in args[2:]):
        # Issues that already exist, by their numbers: `start <owner>/<name> #<number> [#<number> ...]`.
        from artemis import coordinator
        entry = started_by_service({"slug": args[1], "issues": " ".join(args[2:])})
        if entry is None:
            try:
                entry = coordinator.start_existing(args[1], [int(one[1:]) for one in args[2:]])
            except (RuntimeError, ValueError) as error:
                sys.exit(str(error))
        print(f"Started: {entry['title']}, session {entry['session_id']}, in {entry['folder']} on {entry['branch']}.")
    elif job == "start" and len(args) > 3:
        from artemis import coordinator
        entry = started_by_service({"slug": args[1], "title": args[2], "body": " ".join(args[3:])})
        if entry is None:
            try:
                entry = coordinator.open_and_start(args[1], args[2], " ".join(args[3:]))
            except (RuntimeError, ValueError) as error:
                sys.exit(str(error))
        print(f"Started: {entry['title']}, session {entry['session_id']}, in {entry['folder']} on {entry['branch']}.")
    elif job == "message" and len(args) > 2:
        from artemis import coordinator
        try:
            print(f"Queued: {coordinator.message(args[1], ' '.join(args[2:]))} waiting for {args[1]}.")
        except ValueError as error:
            sys.exit(str(error))
    elif job == "brief":
        try:
            given = json.loads(sys.stdin.read()) if not sys.stdin.isatty() else {}
        except ValueError:
            given = {}
        hook_event(json.dumps(given), "SessionStart")
        text = brief(given.get("cwd") or os.getcwd())
        if text:
            print(text)
    elif job == "wake":
        print(wake(args[args.index("--reason") + 1] if "--reason" in args else "events"))
    elif job == "ask-jp":
        # `ask-jp --session <id> [--title <session title>] [--choice <text>]... [--no-wait] <question>`: a working session's question to JP, answered in this window (issue 51).
        given, choices, words, rest = {}, [], [], iter(args[1:])
        for word in rest:
            if word in ("--session", "--title"):
                given[word[2:]] = next(rest, "")
            elif word == "--choice":
                choices.append(next(rest, ""))
            elif word == "--no-wait":
                given["no_wait"] = True
            else:
                words.append(word)
        if not given.get("session") or not words:
            sys.exit("Usage: py -3.13 -m artemis ask-jp --session <id> [--title <session title>] [--choice <text>]... [--no-wait] <question>")
        one, answer = ask_jp(given["session"], given.get("title", ""), " ".join(words), choices, wait=not given.get("no_wait"))
        print(f"Asked JP as question {one} in the {TITLE} window." if given.get("no_wait") else said(one, answer))
    elif job == "wait-jp":
        # `wait-jp <id> [<id>...]`: waits for JP's answer to each question named, in turn, and prints it (issue 55).
        ids = [word.lstrip("#") for word in args[1:]]
        if not ids or not all(word.isdigit() for word in ids):
            sys.exit("Usage: py -3.13 -m artemis wait-jp <id> [<id>...]")
        for one in ids:
            try:
                print(said(int(one), wait_jp(int(one))), flush=True)
            except KeyError:
                print(f"No question {one} waits in the {TITLE} window.", flush=True)
    elif job == "ask":
        print(ask(" ".join(args[1:])))
    elif job == "service":
        # Only the service moves the data folder, at its start, once the install has stopped the service of StudioOperations.
        global DATA
        DATA = data_folder()
        service()
    elif job == "status":
        print(status())
    elif job == "report":
        # The morning report, built from the records, written to report.md in the data folder and printed for the start of day (issue 90).
        from artemis import report
        report.show()
    elif job == "setup":
        print(setup())
    elif job == "window":
        window()
    else:
        sys.exit("Usage: py -3.13 -m artemis service | wake [--reason <text>] | event [<kind>] | brief | ask <question> | ask-jp --session <id> [--title <session title>] [--choice <text>]... [--no-wait] <question> | wait-jp <id> [<id>...] | coordinate | start <owner>/<name> <issue title> <issue body> | start <owner>/<name> #<number> [#<number> ...] | message <session id> <text> | status | report | setup | window")


if __name__ == "__main__":
    main()
