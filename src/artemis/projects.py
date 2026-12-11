import re
import threading
import time

# The catalog of the projects Artemis attends to (issues 4 and 16): every active project the daily routine covers, Beam first, then the parked
# ones, and each project's own view, its lane in the window: its state, its sessions, its open issues and its section of the morning report
# (JP, 2026-12-10, docs/DECISIONS.md, which projects: "it needs PROPER compartmentalization", each project with "their own lane in the window and
# the report"). The list is the routine's own, StudioOperations' studio_jobs.jobs.routine_repositories() from its studio_audit.json and this PC's
# local.json; this module only reads it, so the fact stays in 1 file (C78).
from artemis import coordinator, producer, report, supervisor


def name_of(repo):
    return producer.project_of(repo)


# The catalog as last read, with when: reading the routine's folders takes seconds, and the window's list asks for it on every change, so it is
# served from what was last read, and read again in the background once older than CATALOG_SECONDS (issue 140; stale-while-revalidate, RFC 5861).
CATALOG = {}
CATALOG_SECONDS = 60
READING = threading.Lock()


def read_again():
    # Reads the catalog in the background; 1 read at a time.
    if not READING.acquire(blocking=False):
        return
    try:
        CATALOG["held"] = (time.monotonic(), read_catalog())
    except Exception as error:  # A failed read leaves the catalog last read in place, and is journaled.
        producer.journal([{"at": producer.stamp(), "kind": "catalog_failed", "error": f"{type(error).__name__}: {error}"[:500]}])
    finally:
        READING.release()


def catalog(repos=None, parked=None):
    # Every project of the routine, active ones first in the order Artemis attends to them (Beam first), then each parked one, with its folder when this PC has it.
    if repos is None and parked is None:
        held = CATALOG.get("held")
        if held:
            if time.monotonic() - held[0] >= CATALOG_SECONDS and not READING.locked():
                threading.Thread(target=read_again, daemon=True).start()
            return [dict(one) for one in held[1]]
        found = read_catalog()
        CATALOG["held"] = (time.monotonic(), found)
        return [dict(one) for one in found]
    return read_catalog(repos, parked)


def read_catalog(repos=None, parked=None):
    # With no list given, the routine's own list holds the covered checkouts outside the roots too, such as UserFolder's (issue 169).
    from studio_jobs import jobs
    if repos is None:
        active = jobs.routine_repositories()
        every = jobs.repositories()
        every += [repo for repo in active if repo not in every]
    else:
        every = repos
        active = jobs.routine_repositories(every)
    active = supervisor.ordered(active)
    shown = [{"name": name_of(repo), "folder": repo, "active": True} for repo in active]
    taken = {one["name"].lower() for one in shown}
    for name in jobs.CONFIG["routine"]["parked"] if parked is None else parked:
        if name.lower() in taken:
            continue
        folder = next((repo for repo in every if name_of(repo).lower() == name.lower()), None)
        shown.append({"name": name, "folder": folder, "active": False})
    return shown


def section(name, text=None):
    # The lines of the morning report under the project's own heading `# <name>`, up to the next heading of that level; empty when the report has none.
    text = report.latest() if text is None else text
    kept, inside = [], False
    for line in text.splitlines():
        if line.startswith("# "):
            inside = line[2:].strip().lower() == name.lower()
            continue
        if inside:
            kept.append(line)
    return "\n".join(kept).strip()


def sessions_of(slug, held, live):
    # The sessions Artemis started for the repository, newest first, each with its ledger state and its live state while it runs.
    found = []
    for entry in reversed(held["started"]):
        if not slug or (entry.get("repo") or "").lower() != slug:
            continue
        running = live.get(entry.get("session_id")) or {}
        found.append({"id": entry.get("session_id"), "title": running.get("name") or entry.get("title"), "issues": entry.get("issues") or [], "branch": entry.get("branch"),
                      "ledger": entry.get("state", "running"), "state": running.get("state"), "blocked": entry.get("blocked")})
    return found


def state_lines(issues, sessions):
    # Where the project stands, 1 line per fact, each naming the record it is read from.
    if issues is None:
        lines = ["GitHub could not be read, so its issues are not shown (gh issue list)."]
    else:
        progress = sorted(issue["number"] for issue in issues if supervisor.PROGRESS in supervisor.labels(issue))
        ready = [issue for issue in issues if "do" in supervisor.labels(issue) and supervisor.PROGRESS not in supervisor.labels(issue)]
        bugs = [issue for issue in issues if "bug" in supervisor.labels(issue)]
        lines = [
            f"Group in progress: {', '.join('#' + str(n) for n in progress)} (label `in progress`)." if progress else "No group in progress (label `in progress`).",
            f"Open issues: {len(issues)}, of which {len(bugs)} labeled `bug` and {len(ready)} decided \"do\" and waiting (gh issue list).",
        ]
    running = [one for one in sessions if one["ledger"] == "running"]
    lines.append(f"Sessions of Artemis running: {len(running)} (coordinator.json)." if running else "No session of Artemis runs here (coordinator.json).")
    lines += [f"Blocked: {one['title']}: {one['blocked']} (coordinator.json)." for one in sessions if one["ledger"] == "blocked"]
    return lines


def view(name, repos=None, parked=None, lister=None, slug_of=None, text=None):
    # 1 project's own view, by its name, or None when the catalog holds no project by that name.
    from artemis import sessions
    from studio_jobs import jobs
    found = next((one for one in catalog(repos, parked) if one["name"].lower() == (name or "").lower()), None)
    if found is None:
        return None
    slug = (slug_of or jobs.github_slug)(found["folder"]) if found["folder"] else None
    issues = (lister or supervisor.open_issues)(slug) if slug else []
    live = {one["id"]: one for one in sessions.RUNNING.view()} if sessions.RUNNING else {}
    mine = sessions_of(slug, coordinator.read_ledger(), live)
    shown = section(found["name"], text)
    return {
        **found,
        "slug": slug,
        "state": state_lines(issues, mine) if slug else ["It has no GitHub origin, so GitHub holds no record of it (git remote)."],
        "sessions": mine,
        "issues": [{"number": issue["number"], "title": issue["title"], "labels": sorted(supervisor.labels(issue))} for issue in issues or []],
        "report": producer.to_html(shown) if shown else "",
    }


# The changes JP makes to the project list from the window (issue 16): each becomes a pull request into StudioOperations, made by a session Artemis
# starts, so it takes effect once that pull request merges and StudioOperations' release installs, its history stays in git and the list stays in
# 1 file (JP, 2026-12-10, docs/DECISIONS.md:36, "Pull request (Recommended)"; GitOps; C78). The window writes no runtime file and no local override.
HOME = "orrerium-studios/StudioOperations"
LIST_FILE = "src/studio_jobs/studio_audit.json"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
# Per action: the issue's title and its change, each with {name} filled in, and the state the catalog must show the project in before it.
CHANGES = {
    "add": ("Add the project {name} to the projects Artemis attends to",
            "Add the project `{name}` to the projects the daily routine covers, as active: its folder under the studio's roots goes into `weekly.open_projects` of `" + LIST_FILE + "`.",
            None),
    "remove": ("Remove the project {name} from the projects Artemis attends to",
               "Remove `{name}` from the projects the daily routine covers: take it out of each list of `" + LIST_FILE + "` that holds it (`weekly.open_projects`, `weekly.tracked_projects`, `routine.also_covered`, `routine.parked`).",
               "listed"),
    "park": ("Park the project {name}",
             "Park `{name}`: take it out of the active lists of `" + LIST_FILE + "` (`weekly.open_projects`, `weekly.tracked_projects`, `routine.also_covered`) and add it to `routine.parked`.",
             "active"),
    "activate": ("Make the project {name} active again",
                 "Make `{name}` active again: take it out of `routine.parked` of `" + LIST_FILE + "` and put its folder under the studio's roots into `weekly.open_projects`.",
                 "parked"),
}


def change_issue(action, name, at):
    # The title and body of the StudioOperations issue that carries 1 change JP made in the window.
    title, change, _ = CHANGES[action]
    body = (
        "## Change\n\n"
        f"JP, in Artemis's window at {at}: {change.format(name=name)}\n\n"
        "A change to the project list made in the window is a pull request into this repository, made by a session Artemis starts, and takes effect once it merges and this repository's release installs "
        "(JP, 2026-12-10, orrerium-studios/Artemis docs/DECISIONS.md:36: \"Pull request (Recommended)\").\n\n"
        "## Done when\n\n"
        f"- `{LIST_FILE}` holds the change on `working`, through a pull request whose required checks pass.\n"
        f"- After the release installs, the Projects view of Artemis's window shows `{name}` as the change sets.\n"
    )
    return title.format(name=name), body


def queue_change(slug, title, body, runner=None):
    # Opens the issue and records JP's "do" on it with StudioPolicy's open_steps.py decide, so it waits in the Ready queue and the supervisor starts
    # its session once the group in progress merges (C27, C130). Returns the issue's number.
    from studio_jobs import jobs
    number = coordinator.open_issue(slug, title, body)
    code, out = (runner or coordinator.run_text)(["py", "-3.13", "-I", jobs.open_steps_script(), "decide", "--repo", slug, "--issue", str(number), "--as", "do"])
    if code:
        producer.journal([{"at": producer.stamp(), "kind": "decide_failed", "repo": slug, "issue": number, "error": out[-300:]}])
        raise RuntimeError(f"#{number} of {slug} is opened, and open_steps.py decide exited {code}: {out[-300:]}")
    producer.journal([{"at": producer.stamp(), "kind": "decided", "repo": slug, "issue": number, "as": "do"}])
    return number


def request_change(action, name, repos=None, parked=None, steps=None, starter=None, queuer=None):
    # Carries out 1 change JP asked for in the window: checks it against the catalog, then starts the session that makes its pull request, or, while a
    # group of StudioOperations is in progress, puts its issue in the Ready queue. Journals what it did (issue 29) and returns it.
    from studio_jobs import jobs
    name = (name or "").strip()
    if action not in CHANGES:
        raise ValueError(f"The window adds, removes, parks or makes active a project; {action!r} is none of these.")
    if not NAME.fullmatch(name):
        raise ValueError("A project's name is its folder's name: letters, digits, dots, dashes and underscores, up to 64 characters.")
    shown = next((one for one in catalog(repos, parked) if one["name"].lower() == name.lower()), None)
    wanted = CHANGES[action][2]
    if wanted is None and shown:
        raise ValueError(f"{shown['name']} is already in the catalog.")
    if wanted and not shown:
        raise ValueError(f"The catalog holds no project named {name}.")
    if (wanted == "active" and not shown["active"]) or (wanted == "parked" and shown["active"]):
        raise ValueError(f"{shown['name']} is {'active' if shown['active'] else 'parked'} already.")
    name = shown["name"] if shown else name
    title, body = change_issue(action, name, producer.stamp())
    found = (steps or jobs.open_steps)(HOME)
    if found.get("error"):
        raise RuntimeError(f"Not changed: {found['error']}.")
    if found.get("progress"):
        number = (queuer or queue_change)(HOME, title, body)
        done = {"action": action, "name": name, "repo": HOME, "issue": number, "queued": True, "session": None}
    else:
        entry = (starter or coordinator.open_and_start)(HOME, title, body, steps=lambda slug: found)
        done = {"action": action, "name": name, "repo": HOME, "issue": entry["issues"][0], "queued": False, "session": entry["title"]}
    producer.journal([{"at": producer.stamp(), "kind": "project change", **done}])
    return done
