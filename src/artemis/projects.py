import os
import re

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


# The portfolio board (issue 133): every project of the catalog at once, each as a card with its type, its state, the group in progress, its open
# pull requests, what blocks it and its next group, so JP sees the whole portfolio in 1 view (JP, 2026-12-10, issue 133: "Portfolio board
# (Recommended)"; PMI, The Standard for Portfolio Management). Each field is read from its record when the board is asked for, GitHub, the ledger
# coordinator.json and StudioPolicy's open_steps.py next, and is kept nowhere else (C78). A record that could not be read says so, never "none".
UNREAD = "GitHub could not be read."


def kind_of(folder):
    # The project's type: the folder the studio groups it under (Games, Apps, Studio, Tools), read from its path; None when this PC has no folder for it.
    return os.path.basename(os.path.dirname(os.path.normpath(folder))) if folder else None


def read_github(slug):
    # The records of 1 repository the board shows: its open issues and its open pull requests; None for each list GitHub did not give.
    most = str(report.SPEC["github_limit"])
    return {
        "issues": report.gh("issue", "list", "--repo", slug, "--state", "open", "--limit", most, "--json", "number,title,labels,milestone,assignees"),
        "open": report.gh("pr", "list", "--repo", slug, "--state", "open", "--limit", most, "--json", "number,title,headRefName,isDraft,closingIssuesReferences"),
    }


def in_progress(issues):
    # The numbers of the open issues labeled in progress.
    return sorted(issue["number"] for group in report.groups_in_progress(issues or []).values() for issue in group)


def next_lines(entry, slug, issues, next_group):
    # The card's next group: the Ready group open_steps.py next names, or why there is none.
    if not slug:
        return ["It has no GitHub origin." if entry["folder"] else "This PC has no folder for it."]
    if not entry["active"]:
        return ["Parked, so Artemis starts no group here."]
    if next_group:
        return [f"#{number} {title}" for number, title in next_group]
    if issues is None:
        return [UNREAD]
    held = in_progress(issues)
    return [f"None while {report.numbers(held)} {'is' if len(held) == 1 else 'are'} in progress." if held else "No Ready group."]


def card(entry, slug, found, held, login):
    # 1 project's card: each field a list of lines as the window shows them. Its next group is None while it waits on open_steps.py next, which
    # takes seconds per repository, so the window asks for it card by card (next_of) and the board itself comes at once.
    out = {"name": entry["name"], "folder": entry["folder"], "active": entry["active"], "slug": slug, "type": kind_of(entry["folder"]) or "Not on this PC",
           "state": "Active" if entry["active"] else "Parked"}
    if not slug:
        reason = next_lines(entry, slug, None, [])
        return {**out, "progress": reason, "pulls": reason, "blocked": reason, "next": reason}
    issues, opened = found.get("issues"), found.get("open")
    groups = report.groups_in_progress(issues or [])
    out["progress"] = [UNREAD] if issues is None else [
        report.numbers(issue["number"] for issue in group) + " " + (group[0]["title"] if len(group) == 1 else f"milestone {key}") for key, group in groups.items()] or ["None."]
    # The group's own pull request first: the one that closes an issue of a group in progress.
    held_numbers = set(in_progress(issues))
    pulls = sorted(opened or [], key=lambda pull: (not report.closed_numbers(pull, slug) & held_numbers, pull["number"]))
    out["pulls"] = [UNREAD] if opened is None else [
        f"#{pull['number']} {pull['title']}" + (" (draft)" if pull.get("isDraft") else "") + (f", closing {', '.join(report.closes(pull, slug))}" if pull.get("closingIssuesReferences") else "")
        for pull in pulls] or ["None."]
    blocked = []
    for one in held["started"]:
        if (one.get("repo") or "").lower() == slug.lower() and one.get("state") == "blocked":
            on = supervisor.blocked_on(one)
            blocked.append(f"{one['title']}, " + ("on " + ", ".join(f"{repo}#{number}" for repo, number in on) if on else "on JP") + f": {one.get('blocked') or 'no reason recorded'}")
    if issues is None:
        blocked.append(UNREAD)
    elif not login:
        blocked.append("JP's login could not be read, so the issues waiting on him are not shown.")
    else:
        waiting = sorted(issue["number"] for issue in issues if any((one.get("login") or "").lower() == login.lower() for one in issue.get("assignees") or []))
        if waiting:
            blocked.append(f"{len(waiting)} {'issue' if len(waiting) == 1 else 'issues'} on JP, assigned to {login}: {report.numbers(waiting)}")
    out["blocked"] = blocked or ["Nothing."]
    out["next"] = None if entry["active"] and issues is not None else next_lines(entry, slug, issues, [])
    return out


def board(repos=None, parked=None, reader=None, slug_of=None, held=None, login=None):
    # Every project's card, in the catalog's order, each project's records read in parallel.
    import concurrent.futures
    from studio_jobs import jobs
    shown = catalog(repos, parked)
    reader, slug_of = reader or read_github, slug_of or jobs.github_slug
    held = coordinator.read_ledger() if held is None else held
    login = report.owner_login() if login is None else login

    def one(entry):
        slug = slug_of(entry["folder"]) if entry["folder"] else None
        return card(entry, slug, reader(slug) if slug else {}, held, login)
    with concurrent.futures.ThreadPoolExecutor(max(1, len(shown))) as pool:
        return list(pool.map(one, shown))


def next_of(name, repos=None, parked=None, lister=None, ready=None, slug_of=None):
    # 1 card's next group, by the project's name, or None when the catalog holds no project by that name.
    from studio_jobs import jobs
    found = next((one for one in catalog(repos, parked) if one["name"].lower() == (name or "").lower()), None)
    if found is None:
        return None
    slug = (slug_of or jobs.github_slug)(found["folder"]) if found["folder"] else None
    if not slug or not found["active"]:
        return next_lines(found, slug, None, [])
    return next_lines(found, slug, (lister or supervisor.open_issues)(slug), (ready or supervisor.next_ready)(found["folder"], slug))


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
