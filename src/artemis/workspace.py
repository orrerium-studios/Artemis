# The Workspace of the window (issues 139 and 140; JP, 2026-12-10, docs/DECISIONS.md, the Workspace picture, "Approve (Recommended)"): 1 list of
# every project with its conversations and its sessions, the studio first and then each project the routine covers, Beam first, the parked ones
# last, beside 1 pane that holds the conversation or session picked. Everything is read from its record when asked: the projects from the routine
# (projects.catalog), the conversations from the store, the sessions from the ledger coordinator.json, the sessions Artemis runs now and each
# session's own record sessions/<id>.jsonl, so nothing is copied (C78).
import json
import os

from artemis import coordinator, producer, producer_store, projects

# The ledger states and live states each state mark stands for: (o) running, (!) waiting on JP, (x) blocked, and done.
DONE = ("done", "archived")
STOPPED = ("stopped", "failed")
# A project's repository on GitHub, by its folder, read once per folder: it runs git, and a folder's origin does not change while the service runs.
SLUGS = {}
# The pull request of a session's branch, by (repository, branch), with when it was read; read again after PULL_SECONDS.
PULLS = {}
PULL_SECONDS = 60


def slug_of(folder):
    from studio_jobs import jobs
    if folder and folder not in SLUGS:
        SLUGS[folder] = jobs.github_slug(folder)
    return SLUGS.get(folder) if folder else None


def asking():
    # The sessions with a question in front of JP, by the session part of the question's key, as the store names them, each with its first question.
    found = {}
    for one in producer_store.ranked(producer.store()):
        if producer_store.from_session(one["fact_key"]):
            found.setdefault(".".join(one["fact_key"].split(".")[:2]), one["question"])
    return found


def waits(mark_, entry, last, question):
    # What a session waits on, as the Sessions panel shows it: its question to JP, what blocks it, or its last step while it runs.
    if mark_ == "asks":
        return f"Asks you: {question}" if question else "Waits on you"
    if mark_ == "blocked":
        return f"Blocked: {entry.get('blocked') or 'no reason recorded'}"
    if mark_ in ("done", "stopped"):
        return mark_.capitalize()
    if last:
        return f"{last.get('kind', '')}: {str(last.get('text', ''))[:160]}".strip(": ")
    return "Running"


def mark(ledger_state, live_state, asks):
    # The state mark of 1 session: waiting on JP before anything else, then blocked, done, stopped, and running.
    if asks or live_state == "waiting on JP":
        return "asks"
    if ledger_state == "blocked":
        return "blocked"
    if ledger_state in DONE or live_state == "archived":
        return "done"
    if ledger_state in STOPPED or live_state in STOPPED:
        return "stopped"
    return "running"


def last_step_at(session_id, live):
    # The time of a session's newest step: from memory while it runs, else from its own record.
    if live and live.get("steps"):
        return live["steps"][-1].get("at")
    found = record(session_id, 1)
    return found[-1].get("at") if found else None


def record(session_id, count):
    # The last steps a session wrote to its own record, sessions/<id>.jsonl, oldest first; [] when it has none.
    try:
        with open(os.path.join(producer.file("sessions"), f"{session_id}.jsonl"), encoding="utf-8") as f:
            lines = f.readlines()[-count:]
    except OSError:
        return []
    found = []
    for line in lines:
        try:
            found.append(json.loads(line))
        except ValueError:
            continue
    return found


def sessions_by_repo():
    # Every session the ledger holds, newest first, by its repository in lower case, each with its live state while Artemis runs it.
    from artemis import sessions
    live = {one["id"]: one for one in sessions.RUNNING.view()} if sessions.RUNNING else {}
    asks = asking()
    found = {}
    for entry in reversed(coordinator.read_ledger().get("started", [])):
        one = live.get(entry.get("session_id")) or {}
        key = f"{producer_store.SESSION}{producer_store.norm_key(entry.get('session_id'))}"
        state_mark = mark(entry.get("state", "running"), one.get("state"), key in asks)
        last = (one.get("steps") or [None])[-1] if one else ((record(entry.get("session_id"), 1) or [None])[-1] if state_mark == "running" else None)
        found.setdefault((entry.get("repo") or "").lower(), []).append({
            "id": entry.get("session_id"), "title": one.get("name") or entry.get("title") or entry.get("session_id"), "issues": entry.get("issues") or [],
            "mark": state_mark, "state": one.get("state") or entry.get("state", "running"),
            "at": (last or {}).get("at") or last_step_at(entry.get("session_id"), one), "live": bool(one), "waits": waits(state_mark, entry, last, asks.get(key))})
    return found


def conversations(project):
    # A project's conversations, newest first, each with its title and the time of its last item.
    held = producer.talks(project)
    return [{"id": one["id"], "title": producer.tab_title(one), "at": (one.get("turns") or [{}])[-1].get("at") or one.get("at")} for one in reversed(held["tabs"])]


def tree():
    # The Workspace's list: the studio, then each project of the routine, each with its conversations and its sessions, the done sessions apart.
    by_repo = sessions_by_repo()
    groups = [{"name": "", "title": "Studio", "active": True, "conversations": conversations(""), "sessions": [], "done": []}]
    placed = set()
    for one in projects.catalog():
        slug = slug_of(one["folder"])
        held = by_repo.get((slug or "").lower(), [])
        placed.add((slug or "").lower())
        groups.append({"name": one["name"], "title": one["name"], "active": one["active"], "slug": slug, "conversations": conversations(one["name"]),
                       "sessions": [s for s in held if s["mark"] != "done"], "done": [s for s in held if s["mark"] == "done"]})
    # A session of a repository the routine does not cover, as one a hand-off started elsewhere, is listed under its repository, so none is hidden.
    for slug, held in by_repo.items():
        if slug and slug not in placed:
            groups.insert(len([g for g in groups if g["active"]]), {"name": slug, "title": slug, "active": True, "slug": slug, "conversations": conversations(slug),
                                                                    "sessions": [s for s in held if s["mark"] != "done"], "done": [s for s in held if s["mark"] == "done"]})
    return groups


def pull_of(slug, branch, moment=None, reader=None):
    # The pull request of a session's branch, its number and whether it is a draft, merged or open; None when it has none or GitHub cannot be read.
    if not slug or not branch:
        return None
    moment = moment or producer.now()
    held = PULLS.get((slug, branch))
    if held and (moment - held[0]).total_seconds() < PULL_SECONDS:
        return held[1]
    found = (reader or producer.gh_json)("pr", "list", "--repo", slug, "--head", branch, "--state", "all", "--limit", "1", "--json", "number,isDraft,state,url")
    pull = found[0] if isinstance(found, list) and found else None
    PULLS[(slug, branch)] = (moment, pull)
    return pull


def session(session_id, reader=None):
    # 1 session's pane: its title, project, issues, branch, pull request, state mark and steps, from the ledger, its live state and its record; None when the ledger holds no session by that id.
    from artemis import sessions
    entry = next((one for one in coordinator.read_ledger().get("started", []) if one.get("session_id") == session_id), None)
    live = sessions.RUNNING.one(session_id) if sessions.RUNNING else None
    if not entry and not live:
        return None
    entry = entry or {"session_id": session_id, "repo": live.get("slug"), "issues": live.get("issues"), "title": live.get("name")}
    key = f"{producer_store.SESSION}{producer_store.norm_key(session_id)}"
    steps = live["steps"] if live else record(session_id, 200)
    name = next((one["name"] for one in projects.catalog() if (slug_of(one["folder"]) or "").lower() == (entry.get("repo") or "").lower()), entry.get("repo") or "")
    return {
        "id": session_id, "title": (live or {}).get("name") or entry.get("title") or session_id, "project": name, "repo": entry.get("repo"),
        "issues": entry.get("issues") or [], "branch": entry.get("branch"), "pull": pull_of(entry.get("repo"), entry.get("branch"), reader=reader),
        "mark": mark(entry.get("state", "running"), (live or {}).get("state"), key in asking()), "state": (live or {}).get("state") or entry.get("state", "running"),
        "blocked": entry.get("blocked"), "live": bool(live), "working": bool(live) and live.get("state") in ("working", "starting"),
        "steps": [{"at": step.get("at"), "kind": step.get("kind"), "text": step.get("text", "")} for step in steps],
    }
