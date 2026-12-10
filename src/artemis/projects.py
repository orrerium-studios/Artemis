import os

# The catalog of the projects Artemis attends to (issues 4 and 16): every active project the daily routine covers, Beam first, then the parked
# ones, and each project's own view, its lane in the window: its state, its sessions, its open issues and its section of the morning report
# (JP, 2026-12-10, docs/DECISIONS.md, which projects: "it needs PROPER compartmentalization", each project with "their own lane in the window and
# the report"). The list is the routine's own, StudioOperations' studio_jobs.jobs.routine_repositories() from its studio_audit.json and this PC's
# local.json; this module only reads it, so the fact stays in 1 file (C78).
from artemis import coordinator, producer, report, supervisor


def name_of(repo):
    return os.path.basename(os.path.normpath(repo))


def catalog(repos=None, parked=None):
    # Every project of the routine, active ones first in the order Artemis attends to them (Beam first), then each parked one, with its folder when this PC has it.
    from studio_jobs import jobs
    every = jobs.repositories() if repos is None else repos
    active = supervisor.ordered(jobs.routine_repositories(every))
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
