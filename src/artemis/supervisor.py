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
import threading
import time

from artemis import coordinator, producer

SPEC = producer.AUDIT["supervisor"]
NO_WINDOW = producer.NO_WINDOW
# The labels that put an issue in a state: open_steps.json of StudioPolicy names them, and the supervisor reads the same names.
PROGRESS, FOUND, HANDED_OFF, BUG = "in progress", "found", "handed off", "bug"
# The states of a session the ledger records: a session is "running" until its issues close ("done") or follow-through blocks it ("blocked").
ACTIVE = ("starting", "working", "waiting on JP", "idle")


def now():
    return datetime.datetime.now(datetime.timezone.utc)


def stamp(moment=None):
    return (moment or now()).strftime("%Y-%m-%dT%H:%M:%SZ")


def ordered(repos):
    # The repositories in the order Artemis attends to them: the first one the settings name (Beam), then the others as the routine lists them.
    first = SPEC["first"].lower()
    return sorted(repos, key=lambda repo: producer.project_of(repo).lower() != first)


def labels(issue):
    return {label.get("name", "").lower() for label in issue.get("labels") or []}


def open_issues(slug):
    # The open issues of the repository with their labels, as GitHub gives them; None when GitHub cannot be read, so nothing is decided on a failed look.
    found = producer.gh_json("issue", "list", "--repo", slug, "--state", "open", "--limit", str(SPEC["issue_limit"]), "--json", "number,title,labels,milestone")
    return found if isinstance(found, list) else None


def held_by_another(issues, mine):
    # The issues of a group in progress that no session of Artemis holds: a found issue is outside the limit (C27, C130) and counts for nothing here.
    return sorted(issue["number"] for issue in issues if PROGRESS in labels(issue) and FOUND not in labels(issue) and issue["number"] not in mine)


def started_elsewhere(since=None):
    # The issues a session started for an issue it handed off, from the record the guard writes (StudioPolicy issue 259), as (repository, number),
    # each started at or after `since` when it is given. A start older than that whose issue is still not in progress never claimed it, so Artemis
    # starts it (issue 181: 37 handed-off issues waited on starts that never claimed them).
    path = os.path.join(os.environ.get("LOCALAPPDATA", ""), "OrreriumStudios", "sessions", "started.jsonl")
    seen = set()
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    entry = json.loads(line)
                    recent = since is None or datetime.datetime.fromisoformat(str(entry.get("started")).replace("Z", "+00:00")) >= since
                except (ValueError, TypeError):
                    continue
                if entry.get("repo") and entry.get("issue") and recent:
                    seen.add((entry["repo"].lower(), int(entry["issue"])))
    except OSError:
        pass
    return seen


def next_ready(repo, slug):
    # The Ready group StudioPolicy's open_steps.py names next for the repository, defects first and blocked groups passed over, as (number, title).
    # Its run first removes the checkout's finished worktrees and branches (C29), and each 1 it names is journaled (issue 29).
    from studio_jobs import jobs
    code, out = coordinator.run_text(["py", "-3.13", "-I", jobs.open_steps_script(), "next", "--repo", slug], cwd=repo)
    coordinator.cleaned(slug, out.splitlines())
    # A run that fails raises, as 1 that times out does, so the failure is recorded for its repository and not read as an empty queue (issue 226).
    if code:
        raise RuntimeError(f"open_steps.py next exited {code}: {out[-300:]}")
    lines = [line for line in out.splitlines() if line.strip()]
    start = next((i for i, line in enumerate(lines) if line.startswith("next: #")), None)
    return [] if start is None else coordinator.next_group(lines[start:])


def ready_of(ready, repo, slug, held):
    # The Ready group of 1 repository, with the time its run of `open_steps.py next` took journaled for each repository, so a slow one can be
    # found. A timeout or failure of 1 repository's run is recorded for that repository and leaves the pass going, and the repository is tried
    # again on the next pass; next_timeouts_ask timeouts in a row become 1 question to JP naming the repository and the time each call took
    # (issue 226: on 2026-12-11 1 timeout of Beam's run failed 2 whole passes, and no poll was recorded for 24 minutes). Returns (the group, why
    # it could not be read), the group None when it could not.
    began = time.monotonic()
    group, error = None, None
    try:
        group = ready(repo, slug)
    except Exception as failed:  # 1 repository's run that fails or times out leaves the others going.
        error = failed
    seconds = round(time.monotonic() - began, 1)
    late = isinstance(error, subprocess.TimeoutExpired)
    entry = {"at": producer.stamp(), "kind": "next", "repo": slug, "seconds": seconds, "outcome": "timed out" if late else "failed" if error else "named" if group else "none"}
    if error:
        entry["error"] = f"{type(error).__name__}: {error}"[:500]
    producer.journal([entry])
    streaks = held.setdefault("next_timeouts", {})
    if not late:
        streaks.pop(slug.lower(), None)
        return (group, None) if error is None else (None, f"open_steps.py next failed after {seconds} s: {entry['error']}; it is tried again on the next pass")
    streak = streaks.setdefault(slug.lower(), [])
    streak.append({"at": entry["at"], "seconds": seconds})
    if len(streak) == SPEC["next_timeouts_ask"]:
        ask_next_timeouts(slug, streak)
    return None, f"open_steps.py next timed out after {seconds} s, {len(streak)} in a row; it is tried again on the next pass"


def ask_next_timeouts(slug, streak):
    # Puts 1 question to JP about a repository whose `open_steps.py next` timed out next_timeouts_ask passes in a row, naming the time each call
    # took, once per run of timeouts, and journals it (issue 226). Returns the question's id, or None when it was already asked.
    from artemis import producer_store
    store = producer.store()
    key = f"supervisor.next_timeouts.{producer_store.norm_key(slug)}.{producer_store.norm_key(streak[0]['at'])}"
    if store.rows("select id from questions where fact_key = ?", (key,)):
        return None
    calls = ", ".join(f"at {one['at']} after {one['seconds']} s" for one in streak)
    question = f"open_steps.py next for {slug} timed out {len(streak)} passes in a row ({calls}), so Artemis named no Ready group for it; it tries again each pass."
    one = store.ask({"fact_key": key, "question": question, "choices": ["Seen"], "why": "A repository whose Ready group cannot be read (issue 226)", "decisions": [slug], "score": producer_store.SESSION_SCORE, "status": "open"}, producer.stamp())
    producer.journal([{"at": producer.stamp(), "kind": "question", "id": one, "repo": slug, "question": question, "choices": ["Seen"]}])
    return one


def handed_off(held, repos, slugs, lister, elsewhere):
    # Every open handed-off issue in a repository the routine covers that no session claimed, started or holds, as (repo, slug, number, title):
    # Artemis starts each as its own session, outside the 1-group limit (C130), the blockers of a blocked session first, then defects, then the
    # rest (JP, 2026-12-10, docs/DECISIONS.md, compartments and what Artemis starts; Kanban, the expedite class; issue 181: only 1 was ever
    # tried, and only in a repository with no group in progress and an empty Ready queue, so the blockers of 5 blocked sessions waited forever).
    blocking = {(slug.lower(), number) for entry in held["started"] if entry.get("state") == "blocked" for slug, number in blocked_on(entry)}
    holding = {(entry["repo"].lower(), number) for entry in held["started"] if entry.get("state", "running") in ("running", "blocked") for number in entry.get("issues") or []}
    found = []
    for rank, repo in enumerate(repos):
        slug = slugs[repo]
        for issue in (lister(slug) or []) if slug else []:
            tags, key = labels(issue), (slug.lower(), issue["number"])
            if HANDED_OFF in tags and PROGRESS not in tags and key not in elsewhere and key not in holding:
                found.append((key not in blocking, BUG not in tags, rank, issue["number"], repo, slug, issue["title"]))
    return [(repo, slug, number, title) for *_, number, repo, slug, title in sorted(found)]


def handed_off_everywhere(owner):
    # The open handed-off issues of every repository of the owner on GitHub, as (slug, number, title, labels); [] when GitHub cannot be read.
    found = producer.gh_json("search", "issues", "--owner", owner, "--label", HANDED_OFF, "--state", "open", "--limit", str(SPEC["issue_limit"]), "--json", "repository,number,title,labels")
    return [((one.get("repository") or {}).get("nameWithOwner") or "", one["number"], one.get("title") or "", labels(one)) for one in found] if isinstance(found, list) else []


def parked_names():
    # The names of the parked repositories, lower case, from `routine.parked` of StudioOperations' studio_audit.json, which this only reads (C78).
    from studio_jobs import jobs
    return {name.lower() for name in jobs.CONFIG["routine"].get("parked") or []}


def is_parked(slug, parked):
    # Whether the repository is a parked one: its issues wait with its project until JP makes it active again (JP, 2026-12-11, issue 194).
    return bool(slug) and slug.split("/")[-1].lower() in parked


def withdraw_parked(parked):
    # Withdraws each open question Artemis put to JP about a handed-off issue of a parked repository, so no list he sees as active names it
    # (issue 194: questions 56 to 59 named Starscream #3 and #4 and SlowLight #4 and #5). Returns the ids it withdrew.
    from artemis import producer_store
    store, gone = producer.store(), []
    for question in store.questions("open"):
        named = (question.get("decisions") or [""])[0].split("#")[0]
        if str(question.get("fact_key") or "").startswith("supervisor.not_started.") and is_parked(named, parked):
            why = f"{named} is parked, so its issue waits with its project until it is active again (issue 194)"
            if producer_store.withdraw(store, question["id"], why, producer.stamp()):
                gone.append(question["id"])
    return gone


def ask_not_started(slug, number, title, why):
    # Puts 1 question to JP about a handed-off issue Artemis cannot start, with the reason, once per issue, and journals it (issue 181: such an
    # issue was passed over with no error and no question). Returns the question's id, or None when it was already asked.
    from artemis import producer_store
    store = producer.store()
    key = f"supervisor.not_started.{producer_store.norm_key(slug)}.{number}"
    if store.rows("select id from questions where fact_key = ?", (key,)):
        return None
    question = f"Artemis cannot start {slug}#{number} {title}, which a session handed off to it: {why}"
    one = store.ask({"fact_key": key, "question": question, "choices": ["Seen"], "why": "A handed-off issue Artemis cannot start (C130; issue 181)", "decisions": [f"{slug}#{number}"], "score": producer_store.SESSION_SCORE, "status": "open"}, producer.stamp())
    producer.journal([{"at": producer.stamp(), "kind": "question", "id": one, "repo": slug, "issue": number, "question": question, "choices": ["Seen"]}])
    return one


def no_room(limit, busy):
    # Why no session may start now, as (what was done, why): the plan's usage limit holds every start, or the adaptive limit is reached; None when 1 may.
    if limit.get("hold_until"):
        return "held", f"the plan's usage limit holds every start until {limit['hold_until']}"
    if busy >= int(limit.get("value") or SPEC["start_limit"]):
        return "waiting", f"{busy} sessions run and the limit is {limit.get('value')}"
    return None


def memory_load():
    # The share of the PC's memory in use, in percent, as Windows reports it; 0 when it cannot be read.
    class Status(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong), ("page_total", ctypes.c_ulonglong), ("page_free", ctypes.c_ulonglong), ("virtual_total", ctypes.c_ulonglong), ("virtual_free", ctypes.c_ulonglong), ("extended", ctypes.c_ulonglong)]
    try:
        status = Status(length=ctypes.sizeof(Status))
        return int(status.load) if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)) else 0
    except (AttributeError, OSError):
        return 0


def cpu_load(seconds=1.0):
    # The share of the processors in use over 1 second, in percent, from 2 readings of Windows' system times (GetSystemTimes, whose kernel time
    # holds the idle time); 0 when it cannot be read (issue 163).
    import time
    from ctypes import wintypes

    def times():
        idle, kernel, user = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
        if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            raise OSError("GetSystemTimes failed")
        return [one.dwHighDateTime << 32 | one.dwLowDateTime for one in (idle, kernel, user)]
    try:
        first = times()
        time.sleep(seconds)
        idle, kernel, user = [later - earlier for later, earlier in zip(times(), first)]
    except (AttributeError, OSError):
        return 0
    total = kernel + user
    return round(100 * (total - idle) / total) if total > 0 else 0


# Whether the last pass held the PC awake, so the journal records each change and not each pass (issue 29); None before the first pass.
AWAKE = None


def keep_awake(on):
    # Holds the PC awake while a session runs and lets it sleep again when none does (SetThreadExecutionState; JP, 2026-12-10, docs/DECISIONS.md).
    # Each change is journaled (issue 29).
    global AWAKE
    try:
        flags = 0x80000000 | (0x00000001 if on else 0)
        ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(flags))
    except (AttributeError, OSError):
        return
    if on != AWAKE:
        AWAKE = on
        producer.journal([{"at": producer.stamp(), "kind": "keep awake", "on": on}])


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


# Follow-through (docs/PLAN.md, part 3; issue 89): a session of Artemis whose turn ended with its issues open is sent what remains, a failed check
# goes back to it, a session that stopped or failed is resumed, and after the attempts the settings allow with no progress the item is blocked with
# its reason and reaches JP (Google SRE: retry with a limit, then escalate; JP, 2026-12-10, docs/DECISIONS.md, retries). A session that ends its
# turn with a line starting BLOCKED: waits on what it names, and resumes when that issue closes; the repository of that issue goes first (Kanban,
# the expedite class).
BLOCKED = re.compile(r"^\s*BLOCKED:\s*(.+)$", re.M)
# Each issue a BLOCKED: line names, as "owner/repo#12", "repo #12" or "#12" (issue 107: "frappe-stack #1" was read as #1 of the session's own repository,
# which was closed, so the session was resumed every pass with nothing changed). A bare "#12" belongs to the repository named last on the line, or the session's own.
BLOCKER = re.compile(r"(?:\b([\w.-]+/[\w.-]+)|\b([A-Za-z][\w.-]*))?\s?#(\d+)")
# Words before "#12" that name no repository.
NOT_REPO = {"issue", "issues", "pr", "prs", "pull", "request", "requests", "and", "or", "group", "groups", "number", "item", "on", "of", "by", "in", "see", "milestone"}
FAILED = ("FAILURE", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE")


def blockers(reason, repo):
    # The issues a BLOCKED: line names, as [repository, number] pairs in the order named, each once.
    owner = repo.split("/")[0] if "/" in repo else ""
    found, last = [], repo
    for slug, name, number in BLOCKER.findall(reason):
        if slug:
            last = slug
        elif name and name.lower() not in NOT_REPO and owner:
            last = f"{owner}/{name}"
        pair = [last, int(number)]
        if pair not in found:
            found.append(pair)
    return found


def blocked_on(entry):
    # The issues a blocked entry waits on. A ledger written before issue 107 holds 1 pair, which that release read with the session's own repository
    # for "frappe-stack #1", so the pair is read again from the BLOCKED: line it keeps (issue 119: [studiopolicy, 1], closed, resumed the session at once).
    on = entry.get("blocked_on") or []
    if on and isinstance(on[0], str):
        return blockers(entry.get("blocked") or "", entry["repo"]) or [list(on)]
    return [list(pair) for pair in on]


def item_state(slug, number):
    # "open" or "closed" for 1 issue or pull request, as GitHub's issues API gives both; None when GitHub cannot be read or has no such item.
    # The open-issue list holds no pull request, so an open draft pull request a BLOCKED: line names was read as closed (issue 119).
    found = producer.gh_json("api", f"repos/{slug}/issues/{number}")
    state = found.get("state") if isinstance(found, dict) else None
    return state if state in ("open", "closed") else None


def group_open(entry, lister):
    # True when 1 issue of the session's group is open; False when every one is closed or GitHub cannot be read, so no nudge is sent on a failed look.
    # One missing from the open-issue list is closed only when GitHub says so, as the list stops at its limit (issue 121).
    issues = lister(entry["repo"])
    if issues is None:
        return False
    listed = {issue["number"] for issue in issues}
    return any(number in listed or item_state(entry["repo"], number) == "open" for number in entry.get("issues") or [])


def ended_blocked(session_id):
    # The BLOCKED: line of the session's last turn, from the journal, when no resume or start came after that turn; None otherwise.
    # A restart loses the live session and its steps, so this is how a restart tells a blocked session from one that was working (issue 107).
    last = producer.store().journal_last(session_id, ("session turn", "session resumed", "session started"))
    return (last or {}).get("blocked") if (last or {}).get("kind") == "session turn" else None


def pull_of(slug, branch, issues=()):
    # The pull request of the session's branch, or else the open one that closes 1 of the group's issues (closingIssuesReferences), since a group's fix
    # may land on another branch (issue 121), as its number, state, head and checks ("pass", "fail" or "pending", with the names that failed);
    # None when it has none or GitHub cannot be read.
    from artemis import report
    fields = "number,state,headRefOid,statusCheckRollup"
    found = producer.gh_json("pr", "list", "--repo", slug, "--head", branch, "--state", "all", "--json", fields) if branch else None
    if (not isinstance(found, list) or not found) and issues:
        listed = producer.gh_json("pr", "list", "--repo", slug, "--state", "open", "--limit", str(SPEC["issue_limit"]), "--json", fields + ",closingIssuesReferences")
        found = [pull for pull in listed if report.closed_numbers(pull, slug) & set(issues)] if isinstance(listed, list) else None
    if not isinstance(found, list) or not found:
        return None
    pull = found[0]
    checks = pull.get("statusCheckRollup") or []
    failed = sorted({check.get("name") or check.get("context") or "" for check in checks if (check.get("conclusion") or check.get("state") or "").upper() in FAILED})
    pending = any((check.get("status") or "COMPLETED").upper() != "COMPLETED" or (check.get("state") or "").upper() in ("PENDING", "EXPECTED") for check in checks)
    state = "fail" if failed else "pending" if pending or not checks else "pass"
    return {"number": pull["number"], "state": pull.get("state"), "head": pull.get("headRefOid"), "checks": state, "failed": failed}


def last_turn(session):
    # The text of the session's last turn, from its steps.
    for step in reversed(getattr(session, "steps", []) or []):
        if step.get("kind") == "turn ended":
            return step.get("text") or ""
    return ""


def block(entry, running, reason, on=None):
    # Marks the item blocked with its reason, stops its session, and puts the reason in JP's window at once (T7).
    entry["state"], entry["blocked"] = "blocked", reason
    if on:
        entry["blocked_on"] = on
    session = running.live.get(entry["session_id"])
    if session is not None and getattr(session, "state", None) in ACTIVE and hasattr(running, "stop"):
        try:
            running.stop(entry["session_id"])
        except Exception as error:  # A session that cannot stop is still marked blocked.
            producer.journal([{"at": producer.stamp(), "kind": "session failed", "session": entry["session_id"], "error": f"stop: {type(error).__name__}: {error}"[:500]}])
    if not on:
        # The reason put to JP is journaled as every question to him is (issue 29).
        question = f"{entry['title']} is blocked: {reason}"
        producer.put_question(entry["session_id"], entry["title"], question, ["Seen"])
    return {"repo": entry["repo"], "session": entry["session_id"], "did": "blocked", "why": reason}


def block_named(entry, running, reason, expedite):
    # Blocks the item on the issues its BLOCKED: line names, whose repositories go first; with none named, the reason goes to JP.
    on = blockers(reason, entry["repo"]) or None
    expedite += [slug for slug, _ in on or []]
    return block(entry, running, reason, on)


def nudge(entry, running, text):
    # 1 attempt: sends the session what remains, or blocks the item once the attempts are spent.
    entry["attempts"] = int(entry.get("attempts") or 0) + 1
    if entry["attempts"] > SPEC["attempts"]:
        return block(entry, running, f"{SPEC['attempts']} attempts made no progress; the last: {text}")
    running.send(entry["session_id"], text)
    return {"repo": entry["repo"], "session": entry["session_id"], "did": "sent", "attempt": entry["attempts"], "text": text}


def group_of(entry, issues):
    # The group milestone the session's open issues are under and every open issue under it, as (milestone, [(number, title)]), or (None, []).
    mine = set(entry.get("issues") or [])
    for one in issues:
        marked = coordinator.group_milestone(one) if one["number"] in mine else None
        if marked:
            return marked, sorted((other["number"], other["title"]) for other in issues if (other.get("milestone") or {}).get("number") == marked["number"])
    return None, []


def retire(entry, running, why):
    # Archives 1 session of Artemis's (C29): the live one through Sessions.archive, one no process runs in the ledger and the journal, as a resume archives one whose issues are closed.
    entry["state"] = "archived"
    entry.pop("blocked", None), entry.pop("blocked_on", None)
    if not running.archive(entry["session_id"], why):
        producer.journal([{"at": producer.stamp(), "kind": "session archived", "session": entry["session_id"], "title": entry.get("title"), "repo": entry["repo"], "issues": entry.get("issues"), "why": why}])
    return {"repo": entry["repo"], "session": entry["session_id"], "did": "archived", "why": why}


def join(entry, held, running, lister):
    # Issue 162: sessions a split start left on 1 issue each of 1 group milestone are joined before 1 of them resumes, so 1 session works the group (C27, C28).
    # A session of the group that still runs keeps it, and this one is archived; else this one takes every open issue of the group, under the group's title,
    # and the others are archived. Returns the result for this session when it is archived, else None, and it resumes, with the sessions archived for it.
    issues = lister(entry["repo"]) if held else None
    marked, group = group_of(entry, issues or [])
    if not marked:
        return None, []
    numbers = {number for number, _ in group}
    others = [one for one in held["started"] if one is not entry and one.get("sdk") and same_repo(one, entry["repo"])
              and one.get("state", "running") not in ("archived", "done") and numbers & set(one.get("issues") or [])]
    live = [one for one in others if getattr(running.live.get(one["session_id"]), "state", None) in ACTIVE or running.held(one["session_id"])]
    if live:
        keeper = live[0]
        keeper["issues"] = sorted(set(keeper.get("issues") or []) | set(entry.get("issues") or []))
        return retire(entry, running, f"its group, milestone {coordinator.number_of(marked)}, is worked by the session {keeper.get('title') or keeper['session_id']} (C27)"), []
    entry["issues"] = [number for number, _ in group]
    entry["title"] = coordinator.title(entry["repo"], group, (marked["number"], marked["title"]))
    return None, [retire(one, running, f"its group, milestone {coordinator.number_of(marked)}, is worked by the session {entry['title']} (C27)") for one in others]


def twin(entry, held, running):
    # Another session of Artemis's that holds 1 of this session's issues and runs now, or None. The ledger records a repository's name in the
    # case its start used, so it is read in any case (issue 212: orrerium-studios/artemis and orrerium-studios/Artemis).
    mine = set(entry.get("issues") or [])
    return next((one for one in (held or {}).get("started") or [] if one is not entry and one.get("sdk") and same_repo(one, entry["repo"])
                 and mine & set(one.get("issues") or []) and one.get("state", "running") not in ("archived", "done") and runs(one, running)), None)


def resumed(entry, running, why, held=None, lister=None, words=None, **more):
    # Resumes 1 session and reports what came of it: resumed, archived as its issues are closed, or blocked as its folder could not be made again (issue 156).
    # A session a live process still runs is passed over and not resumed, so it never runs in 2 processes at once (issue 172).
    still = running.held(entry["session_id"])
    if still:
        return {"repo": entry["repo"], "session": entry["session_id"], "did": "passed over", "why": f"it is not resumed: {still}"}
    # A session of a repository GitHub reports as archived is archived, never resumed: GitHub refuses every write there, so it could only end
    # blocked again (issue 251).
    if coordinator.archived(entry["repo"]):
        return retire(entry, running, coordinator.archived_why(entry["repo"]))
    # A session whose issues another session of Artemis's works now is archived, never resumed beside it (issue 212: 2 sessions for #116, blocked
    # on 1 issue, were both resumed in 1 pass when it closed, and worked 1 worktree at once).
    other = twin(entry, held, running)
    if other:
        return retire(entry, running, f"its issues are worked by the session {other.get('title') or other['session_id']}, which runs, and 1 session works a group (C27)")
    # A session whose group in progress another session runs is set aside, never resumed beside it (issue 163: the session for #77 alone
    # resumed into Group #3 of Artemis). One whose group no other session runs is joined into the group's 1 session (issue 162).
    taken = taken_elsewhere(entry, lister) if held is not None else None
    if taken:
        return set_aside(entry, running, taken)
    before = list(entry.get("issues") or [])
    joined, archived = join(entry, held, running, lister)
    if joined:
        return joined
    if archived:
        more["archived"] = archived
    if entry.get("issues") != before:
        why += f", and the sessions of its group are joined in this one, which works {', '.join('#' + str(n) for n in entry['issues'])} in 1 pull request (C27)"
    running.resume(entry, why, **({"words": words} if words else {}))
    did = entry.get("state") if entry.get("state") in ("archived", "blocked") else "resumed"
    return {"repo": entry["repo"], "session": entry["session_id"], "did": did, "why": entry.get("blocked") if did == "blocked" else why, **more}


def follow(held, running, lister, puller):
    # 1 pass of follow-through over Artemis's own sessions; returns what it did and the repositories whose issues block a session, to go first.
    done, expedite = [], []
    for entry in held["started"]:
        if not entry.get("sdk"):
            continue
        if entry.get("state") == "blocked" and entry.get("blocked_on"):
            # It waits until every issue or pull request its BLOCKED: line names is closed (issue 181: it was resumed when 1 of them closed, only to
            # block again on the rest); 1 GitHub cannot be read about counts as unchanged (issue 107). One missing from the open-issue list is closed
            # only when GitHub says so: it may be an open pull request (issue 119).
            closed, still = [], []
            entry["blocked_on"] = blocked_on(entry)
            for slug, number in entry["blocked_on"]:
                issues = lister(slug)
                if issues is None:
                    continue
                if number in {issue["number"] for issue in issues}:
                    still.append(slug)
                    continue
                state = item_state(slug, number)
                if state == "open":
                    still.append(slug)
                elif state == "closed":
                    closed.append(f"{slug}#{number}")
            if closed and len(closed) == len(entry["blocked_on"]):
                entry["state"], entry["attempts"] = "running", 0
                entry.pop("blocked", None), entry.pop("blocked_on", None)
                done.append(resumed(entry, running, f"{', '.join(closed)}, which blocked it, {'is' if len(closed) == 1 else 'are'} closed", held, lister))
            else:
                expedite += still
            continue
        session = running.live.get(entry["session_id"])
        # What JP or the archive set on the live session holds in the ledger, whatever an older copy of it said: a stop on his word is never resumed, and a new title is kept (issue 3).
        if getattr(session, "held_as", None):
            entry["state"] = session.held_as
        if session is not None and getattr(session, "name", None):
            entry["title"] = session.name
        if entry.get("state", "running") != "running":
            continue
        state = getattr(session, "state", None)
        if state in ("failed", "stopped"):
            # A pass that finds a live process still running the session spends no attempt on it (issue 172).
            attempts = int(entry.get("attempts") or 0) + 1
            if attempts > SPEC["attempts"]:
                entry["attempts"] = attempts
                done.append(block(entry, running, f"its session {state} {SPEC['attempts']} times"))
                continue
            one = resumed(entry, running, f"its session {state}", held, lister, attempt=attempts)
            if one["did"] != "passed over":
                entry["attempts"] = attempts
            done.append(one)
            continue
        if state != "idle":
            continue
        said = BLOCKED.search(last_turn(session))
        if said:
            done.append(block_named(entry, running, said.group(1).strip(), expedite))
            continue
        if not group_open(entry, lister):
            # Every issue of the group is closed, or GitHub cannot say: a nudge would only open a second pull request (issue 121).
            continue
        pull = puller(entry["repo"], entry.get("branch") or "", entry.get("issues") or [])
        if pull and pull["state"] == "MERGED":
            continue
        mark = [pull["head"], pull["checks"]] if pull else None
        if mark != entry.get("seen"):
            entry["seen"], entry["attempts"] = mark, 0
        if pull and pull["checks"] in ("pending", "pass"):
            continue
        if pull:
            text = f"The checks of pull request #{pull['number']} failed: {', '.join(pull['failed']) or 'see gh pr checks'}. Read them with `gh pr checks {pull['number']} --repo {entry['repo']}`, fix them, and push."
        else:
            text = f"Your group {', '.join('#' + str(n) for n in entry['issues'])} of {entry['repo']} is still open and its branch has no pull request. Carry on, push, and open the pull request into working that closes it."
        done.append(nudge(entry, running, text))
    return done, expedite


# Issue 163: a group in progress was left with no session able to work it. Group #3 of Artemis (#74, #76, #77, #92 and #93) was split into
# sessions of 1 issue each, whose own claims the group refuses, and #173 and #144 lost their sessions to a ledger write and a removed worktree.
# Each pass now sets aside the split sessions and gives each group in progress that no session holds exactly 1 session, under its claim.
def groups_in_progress(issues):
    # The groups in progress of 1 repository from its open issues: the issues under 1 group milestone together, each other 1 alone (C28), as
    # (milestone or None, [issue, ..]).
    groups = {}
    for one in sorted(issues, key=lambda one: one["number"]):
        if PROGRESS in labels(one):
            marked = coordinator.group_milestone(one)
            groups.setdefault(("milestone", marked["number"]) if marked else ("issue", one["number"]), (marked, []))[1].append(one)
    return list(groups.values())


def names_group(name, project, numbers, marked):
    # Whether a session's title names the group as C129 titles one: `<Project>: #<issue> ` for 1 of its issues, or `<Project>: Milestone <number> `.
    heads = [f"{project}: #{number} " for number in numbers] + ([f"{project}: Milestone {marked['number']} "] if marked else [])
    return any((name + " ").lower().startswith(head.lower()) for head in heads)


def runs(entry, running):
    # Whether the session runs now, in Artemis or in a live process of the session program (issue 172).
    return getattr(running.live.get(entry["session_id"]), "state", None) in ACTIVE or bool(running.held(entry["session_id"]))


def holds(entry, running):
    # Whether a session Artemis started holds its issues: it runs, waits for a resume, is blocked on an issue, or was stopped or archived on JP's
    # word. One adopted once and blocked on JP's word is left for him, so no group is started again on every pass.
    state = entry.get("state", "running")
    if state == "stopped":
        return True
    if state == "blocked":
        return bool(entry.get("blocked_on") or entry.get("adopted"))
    if state == "archived":
        return not entry.get("set_aside")
    return state == "running" or runs(entry, running)


def same_repo(entry, slug):
    return (entry.get("repo") or "").lower() == slug.lower()


def retire_archived(held, running, gone):
    # Archives each session of Artemis's that runs or is blocked in a repository GitHub reports as archived, so follow-through neither resumes
    # it nor tells it to carry on (issue 251). `gone` answers whether a repository is archived. Returns what it did.
    return [retire(entry, running, coordinator.archived_why(entry["repo"])) for entry in held["started"]
            if entry.get("sdk") and entry.get("state", "running") in ("running", "blocked") and entry.get("repo") and gone(entry["repo"])]


def set_aside(entry, running, why):
    # Archives 1 session of a split group (C29): through Sessions.archive when Artemis runs it, else in the ledger and the journal.
    entry["state"], entry["set_aside"] = "archived", True
    entry.pop("blocked", None), entry.pop("blocked_on", None)
    if not running.archive(entry["session_id"], why):
        producer.journal([{"at": producer.stamp(), "kind": "session archived", "session": entry["session_id"], "title": entry.get("title"), "repo": entry["repo"], "issues": entry.get("issues"), "why": why}])
    return {"repo": entry["repo"], "session": entry["session_id"], "did": "archived", "why": why}


# The titles of the session program's live processes in this pass, which supervise sets (issue 163); a test names its own.
TITLES = None


def taken_elsewhere(entry, lister):
    # Why the session may not be resumed, or None: its issues are part of a group in progress that a live process of the session program runs
    # under the group's title, a session outside Artemis's ledger, so resumed it would work the group beside that session (C27, C28).
    from artemis import sessions as session_module
    mine = set(entry.get("issues") or [])
    groups = [(marked, group) for marked, group in groups_in_progress((lister(entry["repo"]) if lister else None) or []) if mine & {one["number"] for one in group}]
    if not groups:
        return None
    titles = [name for name in (TITLES or session_module.live_names)() if name != entry.get("title")]
    project = coordinator.project_name(entry["repo"])
    for marked, group in groups:
        numbers = {one["number"] for one in group}
        holder = next((name for name in titles if names_group(name, project, numbers, marked)), None)
        if holder:
            return f"its group {', '.join('#' + str(n) for n in sorted(numbers))} of {entry['repo']} is in progress in the session {holder}, so its own claim is refused (C27, C28)"
    return None


def orphans(slug, issues, held, running, names):
    # The groups in progress of the repository that no session holds: none Artemis runs, waits to resume, holds blocked or archived on JP's word,
    # and none a live process of the session program runs under a title that names it (C129).
    project = coordinator.project_name(slug)
    found = []
    for marked, group in groups_in_progress(issues):
        numbers = {one["number"] for one in group}
        if any(entry.get("sdk") and same_repo(entry, slug) and numbers & set(entry.get("issues") or []) and holds(entry, running) for entry in held["started"]):
            continue
        if any(names_group(name, project, numbers, marked) for name in names):
            continue
        found.append((marked, group))
    return found


def recorded(slug, numbers, held):
    # The newest session Artemis started for exactly these issues and has not archived or finished: from the ledger, else from the journal's
    # record of its start, for a session a ledger write lost (issue 163: #173's bf721f9e). None when there is none.
    wanted, known = sorted(numbers), {entry.get("session_id") for entry in held["started"]}
    mine = [entry for entry in held["started"] if entry.get("sdk") and same_repo(entry, slug) and sorted(entry.get("issues") or []) == wanted and entry.get("state") not in ("archived", "done")]
    if mine:
        return mine[-1]
    for one in producer.journal_of("start", 500):
        if one.get("sdk") and same_repo(one, slug) and sorted(one.get("issues") or []) == wanted and one.get("session_id") not in known:
            return {key: value for key, value in one.items() if key != "kind"}
    return None


def adopt(repo, slug, marked, group, held, running, starter=None):
    # Gives 1 group in progress that no session holds exactly 1 session under its claim (C28): the session Artemis last started for it, resumed
    # from its conversation in its worktree (made again from its branch when it is gone), or else a new session, titled with the milestone of a
    # group (C129), told the claim stands. Returns what came of it.
    from artemis import sessions as session_module
    numbers = sorted(one["number"] for one in group)
    named = ", ".join("#" + str(n) for n in numbers)
    why = f"its group {named} of {slug} is in progress and no session worked it any more; the claim stands, so do not run open_steps.py claim for it again (C28)"
    entry = recorded(slug, numbers, held)
    if entry and entry not in held["started"]:
        # A session the ledger lost goes back into it; one JP stopped, as its journal's last stop on his word says, stays stopped and holds its group.
        held["started"].append(entry)
        last = producer.store().journal_last(entry["session_id"], ("session stopped", "session resumed", "session started"))
        if last and last.get("kind") == "session stopped" and last.get("held"):
            entry["state"] = "stopped"
            return {"repo": slug, "session": entry["session_id"], "did": "held", "issues": numbers, "why": "it was stopped on JP's word, so it stays stopped and holds its group"}
    if entry and session_module.transcript(entry.get("folder"), entry["session_id"]):
        entry.update(state="running", attempts=0, adopted=True)
        entry.pop("blocked", None), entry.pop("blocked_on", None)
        one = resumed(entry, running, why)
        return {**one, "did": "adopted" if one["did"] == "resumed" else one["did"], "issues": numbers}
    issues = [(one["number"], one["title"]) for one in sorted(group, key=lambda one: one["number"])]
    entry = (starter or coordinator.start_claimed)(repo, slug, issues, (marked["number"], marked["title"]) if marked else None)
    return {"repo": slug, "did": "adopted", "issues": numbers, "session": entry["session_id"], "title": entry["title"], "why": f"its group {named} is in progress and no session worked it, so a new session works it under its claim (C28)"}


# Issue 193: a session stopped on JP's word resumes on his word, through `session resume`, a message to it or the window's Resume, at the pace
# adoptions keep (issue 163). Issue 217: a start on JP's word, from `artemis start`, waits in the same queue under the same pace, so neither
# goes ahead of the other because of how it was asked for. Each pass, and each request between passes, runs them defects (`bug`) first, then in
# the order asked, while fewer than adoptions_per_pass sessions were resumed, started or given a group since the pass began and the processors
# are under cpu_load_max; a request that has waited queue_max_passes passes runs whatever the load and the pace (aging, so no request waits
# forever). The store keeps the key it had before starts joined it, so the requests queued before stay queued.
ASKED = "resume_asked"
QUEUE = threading.Lock()
# Held through each pass, so a request between passes never writes the ledger beside the older copy a pass holds.
PASS = threading.Lock()
# The sessions resumed, started or given a group since the last pass began.
PACE = {"count": 0}
# The reason a request on JP's word gives the session, and the answer for a session Artemis never started.
ASKED_WHY, UNKNOWN = "JP asked for it", "Artemis started no session by that id"


def pace(cpu=None, measured=None):
    # Why a request waits now, or None, with the processors' load measured for it, which 1 drain of the queue measures once.
    if PACE["count"] >= SPEC["adoptions_per_pass"]:
        return f"{PACE['count']} session was resumed, started or given a group since this pass began, the most 1 pass gives", measured
    measured = (cpu or cpu_load)() if measured is None else measured
    if measured >= SPEC["cpu_load_max"]:
        return f"the PC's processors are {measured}% in use, at or over {SPEC['cpu_load_max']}%", measured
    return None, measured


def found_again(session_id, held):
    # The session's ledger entry, or, for 1 a ledger write lost (issue 163: 5 sessions of ProjectTemplate stopped on 2026-12-10 23:00 were in no
    # ledger), the journal's record of its start, put back into held: archived when its journal's last word archived it, else stopped. None
    # when Artemis never started it.
    entry = next((one for one in held["started"] if one.get("session_id") == session_id), None)
    if entry is not None:
        return entry
    start = next((one for one in producer.journal_of("start", 5000) if one.get("session_id") == session_id and one.get("sdk")), None)
    if start is None:
        return None
    last = producer.store().journal_last(session_id, ("session stopped", "session resumed", "session started", "session archived"))
    entry = {**{key: value for key, value in start.items() if key != "kind"}, "state": "archived" if last and last.get("kind") == "session archived" else "stopped"}
    held["started"].append(entry)
    return entry


def refused(entry, running):
    # Why the session may not be resumed on JP's word, or None: Artemis never started it, it is archived or done, or it runs.
    if entry is None or not entry.get("sdk"):
        return UNKNOWN
    if entry.get("state") in ("archived", "done"):
        return f"it is {entry['state']}"
    if getattr(running.live.get(entry["session_id"]), "state", None) in ACTIVE:
        return "it runs in Artemis; send it a message"
    return running.held(entry["session_id"])


def is_start(one):
    # A request in the queue is a start when it says so, and a resume otherwise, as every request queued before issue 217 is.
    return one.get("kind") == "start"


def ask(one):
    # Queues 1 request on JP's word; a second request for the same session or the same start adds its words to the first one's.
    with QUEUE:
        asked = producer.load(ASKED, [])
        mine = next((each for each in asked if each["id"] == one["id"]), None)
        if mine:
            mine["words"] = "\n\n".join(part for part in (mine.get("words"), one.get("words")) if part) or None
        else:
            asked.append({**one, "words": one.get("words") or None, "at": producer.stamp(), "passes": 0})
        producer.save(ASKED, asked)


def ask_resume(session_id, words=None):
    # Queues 1 resume on JP's word.
    ask({"id": session_id, "words": words})
    producer.journal([{"at": producer.stamp(), "kind": "session resume asked", "session": session_id, "words": (words or "")[:2000]}])


def queued_starts():
    # The issues the starts in the queue name, as (repository, number): no step of a pass starts them beside the queued start (issue 217).
    return {(one["slug"].lower(), number) for one in producer.load(ASKED, []) if is_start(one) for number in one.get("issues") or []}


def defect(one, entry, issues_of):
    # Whether the request is for a defect: 1 of the issues of its start, or of the session it resumes, is open and labeled bug (issue 217).
    slug, numbers = (one.get("slug"), one.get("issues")) if is_start(one) else ((entry or {}).get("repo"), (entry or {}).get("issues"))
    if not slug or not numbers:
        return False
    return any(issue["number"] in numbers and BUG in labels(issue) for issue in issues_of(slug) or [])


def started_asked(one, held):
    # Runs 1 start on JP's word from the queue, checked again now, and reads the ledger it wrote back into held. Returns what came of it.
    numbers = one.get("issues") or []
    coordinator.write_ledger(held)
    try:
        entry = coordinator.start_existing(one["slug"], numbers) if numbers else coordinator.open_and_start(one["slug"], one["title"], one.get("body") or "")
        result = {"repo": one["slug"], "did": "started", "issues": entry.get("issues") or numbers, "session": entry["session_id"], "title": entry["title"], "why": ASKED_WHY}
    except Exception as error:  # 1 start that fails now leaves the queue going, and the command or the journal gives its reason.
        result = {"repo": one["slug"], "did": "start failed", "issues": numbers, "error": f"{type(error).__name__}: {error}"[:500]}
    held.clear()
    held.update(coordinator.read_ledger())
    return result


def resume_asked(held, running, lister=None, cpu=None, passed=False):
    # Runs the starts and resumes JP asked for, defects first, then in the order asked, while the pace allows, clearing the stop his word held,
    # and keeps the rest queued. On a pass (`passed`) each request it keeps has waited 1 pass more, and 1 that has waited queue_max_passes runs
    # whatever the load and the pace (issue 217). Returns what came of each request, a start's with its request's id as `asked`.
    done, measured, read = [], None, {}

    def issues_of(slug):
        if slug.lower() not in read:
            read[slug.lower()] = lister(slug) if lister else None
        return read[slug.lower()]
    with QUEUE:
        asked = producer.load(ASKED, [])
        first = [defect(one, None if is_start(one) else found_again(one["id"], held), issues_of) for one in asked]
        left = []
        for index in sorted(range(len(asked)), key=lambda index: (not first[index], index)):
            one = asked[index]
            # Found again on each request, as a start before it reads the ledger back into held.
            entry = None if is_start(one) else found_again(one["id"], held)
            why = None if is_start(one) else refused(entry, running)
            if why:
                done.append({"repo": (entry or {}).get("repo"), "session": one["id"], "did": "not resumed", "why": why})
                continue
            waited = int(one.get("passes") or 0)
            overdue = waited >= SPEC["queue_max_passes"]
            wait, measured = (None, measured) if overdue else pace(cpu, measured)
            if wait:
                one["passes"] = waited + (1 if passed else 0)
                left.append(index)
                named = {"issues": one.get("issues") or [], "title": one.get("title"), "asked": one["id"]} if is_start(one) else {"session": one["id"]}
                done.append({"repo": one["slug"] if is_start(one) else entry["repo"], **named, "did": "queued", "why": wait})
                continue
            if is_start(one):
                result = started_asked(one, held)
            else:
                before = dict(entry)
                entry.update(state="running", attempts=0)
                entry.pop("blocked", None), entry.pop("blocked_on", None)
                result = resumed(entry, running, ASKED_WHY, held, lister, words=one.get("words"))
                if result["did"] == "passed over":
                    entry.clear(), entry.update(before)
            if result["did"] in ("resumed", "started"):
                PACE["count"] += 1
                if overdue:
                    result["overdue"] = f"it waited {waited} passes, the most a request waits (queue_max_passes), so neither the load nor the pace held it"
            done.append({**result, "asked": one["id"]} if is_start(one) else result)
        producer.save(ASKED, [asked[index] for index in sorted(left)])
    return done


def drain_now(key, running, lister=None, cpu=None):
    # Runs the queue between passes for 1 request just asked, and returns what came of it; it stays queued while a pass runs, which runs it.
    if not PASS.acquire(blocking=False):
        return {"did": "queued", "why": "a pass of the supervisor runs now"}
    try:
        held = coordinator.read_ledger()
        done = resume_asked(held, running, lister or open_issues, cpu)
        coordinator.write_ledger(held)
    finally:
        PASS.release()
    if done:
        producer.journal([{"at": producer.stamp(), "kind": "supervise", **one} for one in done])
    return next((one for one in done if one.get("asked", one.get("session")) == key), None) or {"did": "queued", "why": "the pace holds it"}


def start_now(slug, numbers=None, title=None, body=None, running=None, lister=None, cpu=None):
    # JP's start of a session from `artemis start`, of existing issues by number or of a new issue by its title and body (issue 217). It is
    # checked at once, so a start that may not run is refused at once, then waits in the queue with the resumes under the same pace. Returns the
    # HTTP status and the answer: 200 with the ledger entry of the session started, 202 queued for a later pass, 409 with why it did not start.
    from artemis import sessions as session_module
    try:
        if numbers:
            coordinator.existing_issues(slug, numbers)
        else:
            coordinator.new_issue_allowed(slug, title, body or "")
    except (RuntimeError, ValueError) as error:
        return 409, str(error)
    numbers = sorted(dict.fromkeys(numbers or []))
    key = f"start {slug} " + (" ".join(f"#{number}" for number in numbers) if numbers else title)
    ask({"id": key, "kind": "start", "slug": slug, **({"issues": numbers} if numbers else {"title": title, "body": body or ""})})
    producer.journal([{"at": producer.stamp(), "kind": "session start asked", "repo": slug, "issues": numbers, "title": title or ""}])
    mine = drain_now(key, running or session_module.running(), lister, cpu)
    if mine["did"] == "started":
        entry = next((one for one in coordinator.read_ledger()["started"] if one.get("session_id") == mine["session"]), None)
        return 200, entry or {"session_id": mine["session"], "title": mine["title"]}
    if mine["did"] == "queued":
        return 202, f"Queued: {mine['why']}, so it starts on a later pass."
    return 409, mine.get("error") or f"It did not start: it was {mine['did']}."


def resume_now(session_id, words=None, running=None, lister=None, cpu=None):
    # JP's resume of 1 session, from `session resume`, a message to a session no process runs, or the window's Resume (issue 193). Returns the
    # HTTP status and the answer: 200 resumed, 202 queued for a later pass, 404 for a session Artemis never started, 409 with the reason it is not resumed.
    from artemis import sessions as session_module
    running = running or session_module.running()
    entry = found_again(session_id, coordinator.read_ledger())
    why = refused(entry, running)
    if why:
        return (404, f"{UNKNOWN}.") if why == UNKNOWN else (409, f"It is not resumed: {why}.")
    ask_resume(session_id, words)
    mine = drain_now(session_id, running, lister, cpu)
    if mine["did"] == "resumed":
        return 200, "Resumed."
    if mine["did"] == "queued":
        return 202, f"Queued: {mine['why']}, so it is resumed on a later pass."
    said = "" if mine.get("why") == ASKED_WHY else f": {mine['why']}"
    return 409, f"It is not resumed: it was {mine['did']}{said}."


def supervise(*given, **named):
    # 1 pass, holding PASS so a resume on JP's word waits for it (issue 193).
    with PASS:
        return one_pass(*given, **named)


def one_pass(repos=None, running=None, lister=None, ready=None, starter=None, memory=None, puller=None, searcher=None, adopter=None, names=None, cpu=None):
    # 1 pass. Returns what it did, 1 entry per repository it acted on or passed over, and journals each.
    from artemis import sessions as session_module
    from studio_jobs import jobs
    running = running or session_module.running()
    lister, ready, starter, memory, puller, searcher = lister or open_issues, ready or next_ready, starter or coordinator.start, memory or memory_load, puller or pull_of, searcher or handed_off_everywhere
    # Each repository's open issues are read once a pass, however many steps of the pass use them.
    read, listed = lister, {}
    lister = lambda slug: listed[slug] if slug in listed else listed.setdefault(slug, read(slug))
    # The knowledge index is brought up to the records on each pass (issue 122), and each ended turn of a session is checked against the rules (issues 71 and 75).
    try:
        from artemis import knowledge, review
        knowledge.start_if_due()
        if hasattr(running, "review") and running.review is None:
            running.review = review.start(running)
    except Exception as error:  # Neither stops the pass.
        producer.journal([{"at": producer.stamp(), "kind": "knowledge_failed", "error": f"{type(error).__name__}: {error}"[:500]}])
    # Tonight's forward planning starts on its own thread once the nightly hour comes (issue 91).
    try:
        from artemis import planner
        planner.start_if_due()
    except Exception as error:  # Planning that cannot start leaves the pass going.
        producer.journal([{"at": producer.stamp(), "kind": "plan_failed", "error": f"{type(error).__name__}: {error}"[:500]}])
    held = coordinator.read_ledger()
    limit = held.get("limit") or {"value": SPEC["start_limit"]}
    done, elsewhere = [], started_elsewhere(now() - datetime.timedelta(minutes=SPEC["handoff_grace_minutes"]))
    repos = ordered(jobs.routine_repositories() if repos is None else repos)
    slugs = {repo: jobs.github_slug(repo) for repo in repos}
    # A repository GitHub reports as archived is left out of the pass, read once in it: no Ready group, group in progress or handed-off issue
    # of it gets a session, and a session Artemis holds for it is archived before any step resumes it (issue 251).
    read_archived = {}

    def shut(slug):
        if slug.lower() not in read_archived:
            read_archived[slug.lower()] = bool(coordinator.archived(slug))
        return read_archived[slug.lower()]
    for repo in [repo for repo in repos if slugs[repo] and shut(slugs[repo])]:
        repos.remove(repo)
        done.append({"repo": slugs[repo], "did": "passed over", "why": coordinator.archived_why(slugs[repo])})
    done += retire_archived(held, running, shut)

    # The plan's usage limit or the PC running short halves the limit; a usage limit also holds every start until its reset.
    hit, reset = running.limit_hit()
    load = memory()
    short = "the plan's usage limit was reached" if hit else (f"the PC's memory is {load}% in use" if load >= SPEC["memory_load_max"] else "")
    if hit:
        limit["hits"] = int(limit.get("hits") or 0) + 1
        limit["hold_until"] = backoff_until(limit, reset)
    elif limit.get("hold_until") and limit["hold_until"] <= stamp():
        limit["hits"], limit["hold_until"] = 0, None

    global TITLES
    TITLES = names
    looked = {}

    def look(slug):
        # The repository's open issues, read once in this pass for each check of a resume's claim and the groups no session holds (issue 163).
        if slug.lower() not in looked:
            looked[slug.lower()] = lister(slug)
        return looked[slug.lower()]

    # The sessions JP asked to start or resume go first, and count toward this pass's pace with the groups given a session below (issues 193 and 217).
    PACE["count"] = 0
    done += resume_asked(held, running, look, cpu, passed=True)
    # A start still queued holds its issues, so no step below starts them beside it (issue 217).
    elsewhere |= queued_starts()

    # A session of Artemis whose program a restart ended resumes under its own id (T2), unless its last turn ended BLOCKED: then it is blocked on
    # what that line names, and follow-through resumes it once every one of those issues is closed (issues 107 and 181).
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
            reason = ended_blocked(entry["session_id"])
            if reason:
                done.append(block_named(entry, running, reason, []))
                continue
            done.append(resumed(entry, running, "the PC or its service restarted", held, look, title=entry["title"]))

    followed, expedite = follow(held, running, lister, puller)
    done += followed
    # The repositories whose issues block a session go first (expedite).
    repos = sorted(repos, key=lambda repo: (slugs[repo] or "").lower() not in {slug.lower() for slug in expedite})
    coordinator.write_ledger(held)
    busy = sum(1 for session in running.live.values() if session.state in ACTIVE)
    waited = False
    # Each group in progress that no session holds gets exactly 1 session under its claim, before any new group starts (issue 163). Its group is
    # in progress already, so the 1 group per repository of C27 does not hold it back; the limit on sessions and a held start do.
    titles, adopted, busy_cpu = None, PACE["count"], None
    for repo in repos:
        slug = slugs[repo]
        issues = look(slug) if slug else None
        if not issues:
            continue
        if titles is None:
            from artemis import sessions as session_module
            titles = (names or session_module.live_names)()
        try:
            lost = orphans(slug, issues, held, running, titles)
        except Exception as error:  # A repository whose sessions cannot be titled leaves the others going.
            done.append({"repo": slug, "did": "adopt failed", "error": f"{type(error).__name__}: {error}"[:500]})
            continue
        for marked, group in lost:
            numbers = sorted(one["number"] for one in group)
            if limit.get("hold_until"):
                done.append({"repo": slug, "did": "held", "issues": numbers, "why": f"the plan's usage limit holds every start until {limit['hold_until']}"})
                continue
            if busy >= int(limit.get("value") or SPEC["start_limit"]):
                waited = True
                done.append({"repo": slug, "did": "waiting", "issues": numbers, "why": f"{busy} sessions run and the limit is {limit.get('value')}"})
                continue
            # They start at a pace the PC allows: at most adoptions_per_pass in 1 pass, and none while its processors are busy (issue 163).
            if adopted >= SPEC["adoptions_per_pass"]:
                done.append({"repo": slug, "did": "waiting", "issues": numbers, "why": f"{adopted} session was resumed, started or given a group in this pass, the most 1 pass gives"})
                continue
            busy_cpu = (cpu or cpu_load)() if busy_cpu is None else busy_cpu
            if busy_cpu >= SPEC["cpu_load_max"]:
                done.append({"repo": slug, "did": "held", "issues": numbers, "why": f"the PC's processors are {busy_cpu}% in use, at or over {SPEC['cpu_load_max']}%"})
                continue
            coordinator.write_ledger(held)
            try:
                one = adopt(repo, slug, marked, group, held, running, adopter)
            except Exception as error:  # 1 group that cannot be adopted leaves the others going.
                done.append({"repo": slug, "did": "adopt failed", "issues": numbers, "error": f"{type(error).__name__}: {error}"[:500]})
                continue
            coordinator.write_ledger(held)
            held = coordinator.read_ledger()
            if one["did"] in ("adopted", "resumed"):
                busy, adopted = busy + 1, adopted + 1
                PACE["count"] = adopted
            done.append(one)

    # Each handed-off issue starts as its own session before any Ready group, outside the 1-group limit (C130), the blockers of a blocked session
    # first (issue 181). One that cannot start, as its repository is not one the routine covers or its start was refused, goes to JP as 1 question.
    # An issue held with its parked project (issue 194) starts once the project is active again, paced as a group in progress is given a session.
    parked = parked_names()
    kept = {(slug, number) for slug, number in held.get("held") or []}
    waiting = handed_off(held, repos, slugs, lister, elsewhere)
    began = set()
    for repo, slug, number, name in waiting:
        full = no_room(limit, busy)
        if full:
            waited = waited or full[0] == "waiting"
            done.append({"repo": slug, "did": full[0], "issues": [number], "why": full[1]})
            continue
        if (slug.lower(), number) in kept:
            if adopted >= SPEC["adoptions_per_pass"]:
                done.append({"repo": slug, "did": "waiting", "issues": [number], "why": f"{adopted} session was resumed, started or given a group in this pass, the most 1 pass gives"})
                continue
            busy_cpu = (cpu or cpu_load)() if busy_cpu is None else busy_cpu
            if busy_cpu >= SPEC["cpu_load_max"]:
                done.append({"repo": slug, "did": "held", "issues": [number], "why": f"the PC's processors are {busy_cpu}% in use, at or over {SPEC['cpu_load_max']}%"})
                continue
            adopted += 1
            PACE["count"] = adopted
        coordinator.write_ledger(held)
        try:
            entry = starter(repo, slug, [(number, name)])
        except Exception as error:  # 1 issue that cannot start leaves the others going, and JP is told.
            why = f"{type(error).__name__}: {error}"[:500]
            ask_not_started(slug, number, name, f"its start was refused: {why}")
            done.append({"repo": slug, "did": "start failed", "issues": [number], "error": why})
            continue
        held = coordinator.read_ledger()
        for one in held["started"]:
            if one.get("session_id") == entry["session_id"]:
                one["handed_off"] = True
        busy += 1
        began.add((slug.lower(), number))
        done.append({"repo": slug, "did": "started", "issues": [number], "session": entry["session_id"], "title": entry["title"], "why": "handed off"})
    # A handed-off issue of a parked repository waits with its project, recorded in the ledger and listed on the project's page, and is no question
    # to JP (JP, 2026-12-11, issue 194). Only a repository neither covered nor parked raises one, as the gap C101 names.
    covered = {slug.lower() for slug in slugs.values() if slug}
    for gone in withdraw_parked(parked):
        done.append({"did": "withdrew", "question": gone, "why": "its repository is parked, so its issue waits with its project"})
    record = ({key for key in kept if is_parked(key[0], parked)} | {(slug.lower(), number) for _, slug, number, _ in waiting if (slug.lower(), number) in kept}) - began
    for owner in sorted({slug.split("/")[0] for slug in covered if "/" in slug}):
        for slug, number, name, tags in searcher(owner):
            if not slug or slug.lower() in covered or PROGRESS in tags or (slug.lower(), number) in elsewhere or shut(slug):
                continue
            if is_parked(slug, parked):
                record.add((slug.lower(), number))
            elif ask_not_started(slug, number, name, "its repository is not one the daily routine covers (C101), so Artemis starts no session for it"):
                done.append({"repo": slug, "did": "asked JP", "issues": [number], "why": "its repository is not one the routine covers"})
    held["held"] = sorted([slug, number] for slug, number in record)

    for repo in repos:
        slug = slugs[repo]
        if not slug:
            continue
        # A session started for a handed-off issue is outside the 1-group limit (C130), so it holds the repository for no Ready group.
        ours = [entry for entry in held["started"] if same_repo(entry, slug) and entry.get("sdk") and entry.get("state", "running") == "running" and not entry.get("handed_off")]
        if any(getattr(running.live.get(entry["session_id"]), "state", None) in ACTIVE for entry in ours):
            continue
        if ours:
            done.append({"repo": slug, "did": "passed over", "why": f"its session for {', '.join('#' + str(n) for entry in ours for n in entry['issues'])} stopped, and follow-through takes it up"})
            continue
        issues = lister(slug)
        if issues is None:
            done.append({"repo": slug, "did": "passed over", "why": "GitHub could not be read"})
            continue
        others = held_by_another(issues, set())
        group, unread = ([], None) if others else ready_of(ready, repo, slug, held)
        if unread:
            done.append({"repo": slug, "did": "passed over", "why": unread})
            continue
        # A Ready group may name a handed-off issue this pass already started, whose claim its session makes only when it begins (C28).
        taken = sorted({number for number, _ in group} & {number for entry in held["started"] if same_repo(entry, slug) and entry.get("state", "running") in ("running", "blocked") for number in entry.get("issues") or []})
        if taken:
            done.append({"repo": slug, "did": "passed over", "why": f"{', '.join('#' + str(n) for n in taken)} of its Ready group is held by a session Artemis started"})
            continue
        if not group:
            if others:
                done.append({"repo": slug, "did": "passed over", "why": f"group {', '.join('#' + str(n) for n in others)} is in progress in another session (C27)"})
            continue
        full = no_room(limit, busy)
        if full:
            waited = waited or full[0] == "waiting"
            done.append({"repo": slug, "did": full[0], "why": full[1]})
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
