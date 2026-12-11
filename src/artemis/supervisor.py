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
    lines = [line for line in out.splitlines() if line.strip()]
    start = next((i for i, line in enumerate(lines) if line.startswith("next: #")), None)
    return [] if code or start is None else coordinator.next_group(lines[start:])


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
    from artemis import producer_store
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
        one = producer_store.ask_for_session(producer.store(), entry["session_id"], entry["title"], question, ["Seen"], producer.stamp())
        producer.journal([{"at": producer.stamp(), "kind": "session question", "id": one, "session": entry["session_id"], "title": entry["title"], "question": question, "choices": ["Seen"]}])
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
    others = [one for one in held["started"] if one is not entry and one.get("sdk") and one.get("repo") == entry["repo"]
              and one.get("state", "running") not in ("archived", "done") and numbers & set(one.get("issues") or [])]
    live = [one for one in others if getattr(running.live.get(one["session_id"]), "state", None) in ACTIVE or running.held(one["session_id"])]
    if live:
        keeper = live[0]
        keeper["issues"] = sorted(set(keeper.get("issues") or []) | set(entry.get("issues") or []))
        return retire(entry, running, f"its group, milestone {coordinator.number_of(marked)}, is worked by the session {keeper.get('title') or keeper['session_id']} (C27)"), []
    entry["issues"] = [number for number, _ in group]
    entry["title"] = coordinator.title(entry["repo"], group, (marked["number"], marked["title"]))
    return None, [retire(one, running, f"its group, milestone {coordinator.number_of(marked)}, is worked by the session {entry['title']} (C27)") for one in others]


def resumed(entry, running, why, held=None, lister=None, **more):
    # Resumes 1 session and reports what came of it: resumed, archived as its issues are closed, or blocked as its folder could not be made again (issue 156).
    # A session a live process still runs is passed over and not resumed, so it never runs in 2 processes at once (issue 172).
    still = running.held(entry["session_id"])
    if still:
        return {"repo": entry["repo"], "session": entry["session_id"], "did": "passed over", "why": f"it is not resumed: {still}"}
    before = list(entry.get("issues") or [])
    joined, archived = join(entry, held, running, lister)
    if joined:
        return joined
    if archived:
        more["archived"] = archived
    if entry.get("issues") != before:
        why += f", and the sessions of its group are joined in this one, which works {', '.join('#' + str(n) for n in entry['issues'])} in 1 pull request (C27)"
    running.resume(entry, why)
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


def supervise(repos=None, running=None, lister=None, ready=None, starter=None, memory=None, puller=None, searcher=None):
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

    # The plan's usage limit or the PC running short halves the limit; a usage limit also holds every start until its reset.
    hit, reset = running.limit_hit()
    load = memory()
    short = "the plan's usage limit was reached" if hit else (f"the PC's memory is {load}% in use" if load >= SPEC["memory_load_max"] else "")
    if hit:
        limit["hits"] = int(limit.get("hits") or 0) + 1
        limit["hold_until"] = backoff_until(limit, reset)
    elif limit.get("hold_until") and limit["hold_until"] <= stamp():
        limit["hits"], limit["hold_until"] = 0, None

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
            done.append(resumed(entry, running, "the PC or its service restarted", held, lister, title=entry["title"]))

    followed, expedite = follow(held, running, lister, puller)
    done += followed
    # The repositories whose issues block a session go first (expedite).
    repos = sorted(repos, key=lambda repo: (slugs[repo] or "").lower() not in {slug.lower() for slug in expedite})
    coordinator.write_ledger(held)
    busy = sum(1 for session in running.live.values() if session.state in ACTIVE)
    waited = False

    # Each handed-off issue starts as its own session before any Ready group, outside the 1-group limit (C130), the blockers of a blocked session
    # first (issue 181). One that cannot start, as its repository is not one the routine covers or its start was refused, goes to JP as 1 question.
    for repo, slug, number, name in handed_off(held, repos, slugs, lister, elsewhere):
        full = no_room(limit, busy)
        if full:
            waited = waited or full[0] == "waiting"
            done.append({"repo": slug, "did": full[0], "issues": [number], "why": full[1]})
            continue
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
        done.append({"repo": slug, "did": "started", "issues": [number], "session": entry["session_id"], "title": entry["title"], "why": "handed off"})
    covered = {slug.lower() for slug in slugs.values() if slug}
    for owner in sorted({slug.split("/")[0] for slug in covered if "/" in slug}):
        for slug, number, name, tags in searcher(owner):
            if slug and slug.lower() not in covered and PROGRESS not in tags and (slug.lower(), number) not in elsewhere:
                if ask_not_started(slug, number, name, "its repository is not one the daily routine covers (C101), so Artemis starts no session for it"):
                    done.append({"repo": slug, "did": "asked JP", "issues": [number], "why": "its repository is not one the routine covers"})

    for repo in repos:
        slug = slugs[repo]
        if not slug:
            continue
        # A session started for a handed-off issue is outside the 1-group limit (C130), so it holds the repository for no Ready group.
        ours = [entry for entry in held["started"] if entry.get("repo") == slug and entry.get("sdk") and entry.get("state", "running") == "running" and not entry.get("handed_off")]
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
        group = [] if others else ready(repo, slug)
        # A Ready group may name a handed-off issue this pass already started, whose claim its session makes only when it begins (C28).
        taken = sorted({number for number, _ in group} & {number for entry in held["started"] if entry.get("repo") == slug and entry.get("state", "running") in ("running", "blocked") for number in entry.get("issues") or []})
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
