# Artemis's supervisor (docs/PLAN.md, part 2; issue 88): every pass it looks at every active project, Beam first, resumes each session of its own
# that a restart ended, and starts the Ready work of each repository with no group in progress, defects first, while the number of sessions running
# is under its adaptive limit. The limit follows additive increase and multiplicative decrease (TCP congestion control; JP, 2026-12-10,
# docs/DECISIONS.md, "Limit on sessions adaptive"): 1 more while Ready work waits and the plan's usage limit and the PC have room, half as many when
# either runs short. It keeps the PC awake while a session runs (docs/DECISIONS.md, 2026-12-10) and records each action in the journal (issue 29).
import ctypes
import datetime
import json
import os
import re
import subprocess

from artemis import coordinator, producer

SPEC = producer.AUDIT["supervisor"]
NO_WINDOW = producer.NO_WINDOW
# The labels that put an issue in a state: open_steps.json of StudioPolicy names them, and the supervisor reads the same names.
PROGRESS, FOUND, HANDED_OFF = "in progress", "found", "handed off"
# The states of a session the ledger records: a session is "running" until its issues close ("done") or follow-through blocks it ("blocked").
ACTIVE = ("starting", "working", "waiting on JP", "idle")


def now():
    return datetime.datetime.now(datetime.timezone.utc)


def stamp(moment=None):
    return (moment or now()).strftime("%Y-%m-%dT%H:%M:%SZ")


def ordered(repos):
    # The repositories in the order Artemis attends to them: the first one the settings name (Beam), then the others as the routine lists them.
    first = SPEC["first"].lower()
    return sorted(repos, key=lambda repo: os.path.basename(os.path.normpath(repo)).lower() != first)


def labels(issue):
    return {label.get("name", "").lower() for label in issue.get("labels") or []}


def open_issues(slug):
    # The open issues of the repository with their labels, as GitHub gives them; None when GitHub cannot be read, so nothing is decided on a failed look.
    found = producer.gh_json("issue", "list", "--repo", slug, "--state", "open", "--limit", str(SPEC["issue_limit"]), "--json", "number,title,labels,milestone")
    return found if isinstance(found, list) else None


def held_by_another(issues, mine):
    # The issues of a group in progress that no session of Artemis holds: a found issue is outside the limit (C27, C130) and counts for nothing here.
    return sorted(issue["number"] for issue in issues if PROGRESS in labels(issue) and FOUND not in labels(issue) and issue["number"] not in mine)


def started_elsewhere():
    # The issues a session started for an issue it handed off, from the record the guard writes (StudioPolicy issue 259), as (repository, number).
    path = os.path.join(os.environ.get("LOCALAPPDATA", ""), "OrreriumStudios", "sessions", "started.jsonl")
    seen = set()
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if entry.get("repo") and entry.get("issue"):
                    seen.add((entry["repo"].lower(), int(entry["issue"])))
    except OSError:
        pass
    return seen


def next_ready(repo, slug):
    # The Ready group StudioPolicy's open_steps.py names next for the repository, defects first and blocked groups passed over, as (number, title).
    from studio_jobs import jobs
    code, out = coordinator.run_text(["py", "-3.13", "-I", jobs.open_steps_script(), "next", "--repo", slug], cwd=repo)
    lines = [line for line in out.splitlines() if line.strip()]
    start = next((i for i, line in enumerate(lines) if line.startswith("next: #")), None)
    return [] if code or start is None else coordinator.next_group(lines[start:])


def handed_off(slug, issues, elsewhere, mine):
    # A handed-off issue no session claimed or started, as a group of 1: Artemis starts it (JP, 2026-12-10, docs/DECISIONS.md, what Artemis starts).
    for issue in sorted(issues, key=lambda one: one["number"]):
        tags = labels(issue)
        if HANDED_OFF in tags and PROGRESS not in tags and (slug.lower(), issue["number"]) not in elsewhere and issue["number"] not in mine:
            return [(issue["number"], issue["title"])]
    return []


def memory_load():
    # The share of the PC's memory in use, in percent, as Windows reports it; 0 when it cannot be read.
    class Status(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong), ("page_total", ctypes.c_ulonglong), ("page_free", ctypes.c_ulonglong), ("virtual_total", ctypes.c_ulonglong), ("virtual_free", ctypes.c_ulonglong), ("extended", ctypes.c_ulonglong)]
    try:
        status = Status(length=ctypes.sizeof(Status))
        return int(status.load) if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)) else 0
    except (AttributeError, OSError):
        return 0


def keep_awake(on):
    # Holds the PC awake while a session runs and lets it sleep again when none does (SetThreadExecutionState; JP, 2026-12-10, docs/DECISIONS.md).
    try:
        flags = 0x80000000 | (0x00000001 if on else 0)
        ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(flags))
    except (AttributeError, OSError):
        pass


def adapt(limit, short, waited, most):
    # 1 step of additive increase and multiplicative decrease: half as many sessions when the plan's usage limit or the PC ran short, 1 more when Ready work waited for a free place, never under 1 or over the number of repositories.
    value = int(limit.get("value") or SPEC["start_limit"])
    if short:
        value = max(1, value // 2)
    elif waited:
        value = min(most, value + 1)
    return {"value": value, "changed": stamp(), "why": short or ("Ready work waited" if waited else limit.get("why", ""))}


def backoff_until(limit, reset):
    # When sessions may start again after the plan's usage limit was hit: its reset when the message named one, else after the next step of the backoff, which doubles from the first step to the last (exponential backoff).
    if reset:
        return stamp(reset)
    steps = SPEC["backoff_minutes"]
    count = min(int(limit.get("hits") or 0), len(steps) - 1)
    return stamp(now() + datetime.timedelta(minutes=steps[count]))


def supervise(repos=None, running=None, lister=None, ready=None, starter=None, memory=None):
    # 1 pass. Returns what it did, 1 entry per repository it acted on or passed over, and journals each.
    from artemis import sessions as session_module
    from studio_jobs import jobs
    running = running or session_module.running()
    lister, ready, starter, memory = lister or open_issues, ready or next_ready, starter or coordinator.start, memory or memory_load
    held = coordinator.read_ledger()
    limit = held.get("limit") or {"value": SPEC["start_limit"]}
    done, elsewhere = [], started_elsewhere()
    repos = ordered(jobs.routine_repositories() if repos is None else repos)
    slugs = {repo: jobs.github_slug(repo) for repo in repos}

    # The plan's usage limit or the PC running short halves the limit; a usage limit also holds every start until its reset.
    hit, reset = running.limit_hit()
    load = memory()
    short = "the plan's usage limit was reached" if hit else (f"the PC's memory is {load}% in use" if load >= SPEC["memory_load_max"] else "")
    if hit:
        limit["hits"] = int(limit.get("hits") or 0) + 1
        limit["hold_until"] = backoff_until(limit, reset)
    elif limit.get("hold_until") and limit["hold_until"] <= stamp():
        limit["hits"], limit["hold_until"] = 0, None

    # A session of Artemis whose program a restart ended resumes under its own id (T2).
    live = running.live
    for entry in held["started"]:
        if entry.get("sdk") and entry.get("state", "running") == "running" and entry["session_id"] not in live:
            issues = lister(entry["repo"])
            if issues is None:
                continue
            open_numbers = {issue["number"] for issue in issues}
            if not any(number in open_numbers for number in entry["issues"]):
                entry["state"] = "done"
                done.append({"repo": entry["repo"], "session": entry["session_id"], "did": "done", "why": "its issues are closed"})
                continue
            running.resume(entry)
            done.append({"repo": entry["repo"], "session": entry["session_id"], "did": "resumed", "title": entry["title"]})

    coordinator.write_ledger(held)
    busy = sum(1 for session in running.live.values() if session.state in ACTIVE)
    waited = False
    for repo in repos:
        slug = slugs[repo]
        if not slug:
            continue
        ours = [entry for entry in held["started"] if entry.get("repo") == slug and entry.get("sdk") and entry.get("state", "running") == "running"]
        if any(getattr(running.live.get(entry["session_id"]), "state", None) in ACTIVE for entry in ours):
            continue
        if ours:
            done.append({"repo": slug, "did": "passed over", "why": f"its session for {', '.join('#' + str(n) for entry in ours for n in entry['issues'])} stopped, and follow-through takes it up"})
            continue
        issues = lister(slug)
        if issues is None:
            done.append({"repo": slug, "did": "passed over", "why": "GitHub could not be read"})
            continue
        mine = set()
        others = held_by_another(issues, mine)
        group = [] if others else ready(repo, slug)
        if not others and not group:
            group = handed_off(slug, issues, elsewhere, mine)
        if not group:
            if others:
                done.append({"repo": slug, "did": "passed over", "why": f"group {', '.join('#' + str(n) for n in others)} is in progress in another session (C27)"})
            continue
        if limit.get("hold_until"):
            done.append({"repo": slug, "did": "held", "why": f"the plan's usage limit holds every start until {limit['hold_until']}"})
            continue
        if busy >= int(limit.get("value") or SPEC["start_limit"]):
            waited = True
            done.append({"repo": slug, "did": "waiting", "why": f"{busy} sessions run and the limit is {limit.get('value')}"})
            continue
        coordinator.write_ledger(held)
        try:
            entry = starter(repo, slug, group)
        except Exception as error:  # 1 repository that cannot start leaves the others going.
            done.append({"repo": slug, "did": "start failed", "issues": [number for number, _ in group], "error": f"{type(error).__name__}: {error}"[:500]})
            continue
        held = coordinator.read_ledger()
        busy += 1
        done.append({"repo": slug, "did": "started", "issues": [number for number, _ in group], "session": entry["session_id"], "title": entry["title"]})

    limit.update(adapt(limit, short, waited and not short, max(1, len(repos))))
    held["limit"] = limit
    coordinator.write_ledger(held)
    keep_awake(any(session.state in ACTIVE for session in running.live.values()))
    if done:
        producer.journal([{"at": producer.stamp(), "kind": "supervise", **one} for one in done])
    return done
