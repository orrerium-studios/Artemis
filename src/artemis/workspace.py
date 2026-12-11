# The Workspace of the window (issues 139 and 140; JP, 2026-12-10, docs/DECISIONS.md, the Workspace picture, "Approve (Recommended)"): 1 list of
# every project with its conversations and its sessions, the studio first and then each project the routine covers, Beam first, the parked ones
# last, beside 1 pane that holds the conversation or session picked. Everything is read from its record when asked: the projects from the routine
# (projects.catalog), the conversations from the store, the sessions from the ledger coordinator.json, the sessions Artemis runs now and each
# session's own record sessions/<id>.jsonl, so nothing is copied (C78).
import functools
import json
import os
import threading

from artemis import coordinator, producer, producer_store, projects

# The ledger states and live states each state mark stands for: (o) running, (!) waiting on JP, (x) blocked, and done.
DONE = ("done", "archived")
STOPPED = ("stopped", "failed")
# A project's repository on GitHub, by its folder, read once per folder: it runs git, and a folder's origin does not change while the service runs.
SLUGS = {}
# The pull request of a session's branch, by (repository, branch), with when it was read; read again after PULL_SECONDS.
PULLS = {}
PULL_SECONDS = 60
# The bytes of a session's record read at a time from its end.
TAIL_BYTES = 65536
# The steps read back from a session's record to find the last thing it said, for its second line in the list.
SAID_STEPS = 40
# The steps last read from each record, by (session, count), with the record's size and time then.
RECORDS = {}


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


def waits(mark_, entry, last, question=None):
    # A session's second line in the list: what blocks it, or what it last said, else what it last did. A question to JP is never named here: it shows only in the
    # conversations (JP, 2026-12-10, docs/DECISIONS.md:40, "That can go away and live only in the chat window"); its state mark says it asks.
    if mark_ == "blocked":
        return f"Blocked: {entry.get('blocked') or 'no reason recorded'}"
    if mark_ in ("done", "stopped"):
        return mark_.capitalize()
    if last and last.get("kind") == "text":
        return " ".join(str(last.get("text", "")).split())[:160]
    if last:
        return f"{last.get('kind', '')}: {str(last.get('text', ''))[:160]}".strip(": ")
    return "Started"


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
    # The last steps a session wrote to its own record, sessions/<id>.jsonl, oldest first; [] when it has none. Only the record's tail is read, a
    # block at a time from its end, as a record grows to megabytes and the list reads every session's last step on each change (issue 140); a
    # record unchanged since it was last read, by its size and time, is not read again.
    path = os.path.join(producer.file("sessions"), f"{session_id}.jsonl")
    try:
        mark_ = os.stat(path)
    except OSError:
        return []
    held = RECORDS.get((session_id, count))
    if held and held[0] == (mark_.st_size, mark_.st_mtime_ns):
        return held[1]
    found = read_record(path, count)
    RECORDS[(session_id, count)] = ((mark_.st_size, mark_.st_mtime_ns), found)
    return found


def read_record(path, count):
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            end = size = f.tell()
            data = b""
            while end > 0 and data.count(b"\n") <= count:
                start = max(0, end - TAIL_BYTES)
                f.seek(start)
                data = f.read(end - start) + data
                end = start
    except OSError:
        return []
    lines = data.decode("utf-8", errors="replace").splitlines()
    lines = (lines if end == 0 else lines[1:])[-count:] if size else []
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
        steps = one.get("steps") if one else (record(entry.get("session_id"), SAID_STEPS) if state_mark in ("running", "asks") else [])
        last = (steps or [None])[-1]
        said = next((step for step in reversed(steps or []) if step.get("kind") == "text"), None)
        found.setdefault((entry.get("repo") or "").lower(), []).append({
            "id": entry.get("session_id"), "title": one.get("name") or entry.get("title") or entry.get("session_id"), "issues": entry.get("issues") or [],
            "mark": state_mark, "state": one.get("state") or entry.get("state", "running"),
            "at": (last or {}).get("at") or last_step_at(entry.get("session_id"), one), "live": bool(one), "waits": waits(state_mark, entry, said or last)})
    return found


# The studio's repositories outside the project roots, placed in Studio by name (docs/WINDOW.md, A project's place).
STUDIO_BY_NAME = ("user-folder", "userfolder")


def place_of(kind, slug=None):
    # A project's place in the window: the studio's own repositories in Studio, apart from JP's portfolio of games, apps and tools (JP, 2026-12-10,
    # docs/DECISIONS.md:46); a project's place is the folder it sits in under Orrery, and a repository outside them is placed by its name.
    if kind:
        return "Studio" if kind == "Studio" else "Portfolio"
    return "Studio" if (slug or "").split("/")[-1].lower() in STUDIO_BY_NAME else "Portfolio"


def conversations(project):
    # A project's conversations, newest first, each with its title and the time of its last item.
    held = producer.talks(project)
    return [{"id": one["id"], "title": producer.tab_title(one), "at": (one.get("turns") or [{}])[-1].get("at") or one.get("at")} for one in reversed(held["tabs"])]


def tree():
    # The Workspace's list: the studio, then each project of the routine, each with its conversations and its sessions, the done sessions apart.
    by_repo = sessions_by_repo()
    from artemis import company
    groups = [{"name": "", "title": "Studio", "active": True, "place": "", "master": producer.master_tab(), "conversations": conversations(""), "sessions": [], "done": []}]
    placed = set()
    for one in projects.catalog():
        slug = slug_of(one["folder"])
        held = by_repo.get((slug or "").lower(), [])
        placed.add((slug or "").lower())
        groups.append({"name": one["name"], "title": one["name"], "active": one["active"], "slug": slug, "place": place_of(company.kind_of(one["folder"])), "conversations": conversations(one["name"]),
                       "sessions": [s for s in held if s["mark"] != "done"], "done": [s for s in held if s["mark"] == "done"]})
    # A session of a repository the routine does not cover, as one a hand-off started elsewhere, is listed under its repository, so none is hidden.
    for slug, held in by_repo.items():
        if slug and slug not in placed:
            groups.insert(len([g for g in groups if g["active"]]), {"name": slug, "title": slug.split("/")[-1], "active": True, "slug": slug, "place": place_of(None, slug), "conversations": conversations(slug),
                                                                    "sessions": [s for s in held if s["mark"] != "done"], "done": [s for s in held if s["mark"] == "done"]})
    return groups


def pull_of(slug, branch, moment=None, reader=None, starter=None):
    # The pull request of a session's branch, its number and whether it is a draft, merged or open; None when it has none, GitHub cannot be read
    # or it is not read yet. No view waits on GitHub (JP, 2026-12-10, docs/DECISIONS.md:51; RFC 5861): the pull request as last read is returned,
    # and one never read or older than PULL_SECONDS is read in the background, by starter, which runs the read it is given on a thread of its own.
    if not slug or not branch:
        return None
    moment = moment or producer.now()
    key = (slug, branch)
    held = PULLS.get(key)
    if (not held or (moment - held[0]).total_seconds() >= PULL_SECONDS) and key not in PULLING:
        PULLING.add(key)

        def read():
            try:
                found = (reader or producer.gh_json)("pr", "list", "--repo", slug, "--head", branch, "--state", "all", "--limit", "1", "--json", "number,isDraft,state,url")
                PULLS[key] = (moment, found[0] if isinstance(found, list) and found else None)
            finally:
                PULLING.discard(key)
        (starter or (lambda run: threading.Thread(target=run, daemon=True).start()))(read)
    held = PULLS.get(key)
    return held[1] if held else None


# The (repository, branch) pairs whose pull request is being read in the background.
PULLING = set()


@functools.lru_cache(maxsize=4096)
def rendered(text):
    # What a session wrote, rendered as the master chat renders Artemis's answers (bold, code, lists, tables), each line escaped first; kept by its
    # text, as a session's pane is read again on every update.
    return producer.to_html(text)


def session(session_id, reader=None, starter=None):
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
        "issues": entry.get("issues") or [], "branch": entry.get("branch"), "pull": pull_of(entry.get("repo"), entry.get("branch"), reader=reader, starter=starter),
        "pull_read": (entry.get("repo"), entry.get("branch")) in PULLS,
        "mark": mark(entry.get("state", "running"), (live or {}).get("state"), key in asking()), "state": (live or {}).get("state") or entry.get("state", "running"),
        "blocked": entry.get("blocked"), "live": bool(live), "working": bool(live) and live.get("state") in ("working", "starting"),
        "steps": [{"at": step.get("at"), "kind": step.get("kind"), "text": step.get("text", ""), **({"html": rendered(step.get("text", ""))} if step.get("kind") == "text" else {})} for step in steps],
    }
