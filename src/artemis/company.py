# The Company view of the window (issue 128): the studio overview JP chose (JP, 2026-12-10, docs/DECISIONS.md, "Studio overview (Recommended)";
# the executive dashboard, a single pane of glass): the studio's name and GitHub organization, its projects by type with each one's state, what
# waits for JP, the sessions running, today's usage and the service's health. Each part is read from its record when the view opens, and none is
# copied here (C78): the organization from GitHub and StudioOperations' github_accounts, the projects and their types from the routine's folders,
# their state from GitHub's issues, the questions from the broker, the sessions from the ledger and the running sessions, the usage from the runs
# and the journal, and the health from poll.json and the installed package.
import concurrent.futures
import datetime
import json
import os

from artemis import coordinator, producer, producer_store, projects, report, supervisor


def kind_of(folder):
    # A project's type is the folder it sits in under the studio's roots, as StudioPolicy #254 groups them: Studio, Games, Apps.
    return os.path.basename(os.path.dirname(os.path.normpath(folder))) if folder else "Not on this PC"


def organization(reader=None):
    # The studio's GitHub organization, the first of StudioOperations' github_accounts, with the name its GitHub profile gives it.
    from studio_jobs import jobs
    login = jobs.CONFIG["github_accounts"][0]
    found = (reader or producer.gh_json)("api", f"orgs/{login}")
    name = found.get("name") if isinstance(found, dict) else None
    return {"login": login, "name": name or login, "read": isinstance(found, dict)}


def project_state(one, lister, slug_of):
    # 1 project's line of the overview: its type, whether it is active, its group in progress and its open issues, from GitHub.
    from studio_jobs import jobs
    slug = (slug_of or jobs.github_slug)(one["folder"]) if one["folder"] else None
    issues = (lister or supervisor.open_issues)(slug) if slug else None
    state = {"name": one["name"], "type": kind_of(one["folder"]), "active": one["active"], "slug": slug}
    if issues is None:
        state["read"] = False
        return state
    labels = [supervisor.labels(issue) for issue in issues]
    state.update(read=True, open=len(issues), bugs=sum("bug" in held for held in labels),
                 progress=sorted(issue["number"] for issue, held in zip(issues, labels) if supervisor.PROGRESS in held),
                 ready=sum("do" in held and supervisor.PROGRESS not in held for held in labels))
    return state


def waiting(owner, reader=None):
    # What waits for JP: the questions in front of him in the window, and the open issues of the organization assigned to him on GitHub.
    from studio_jobs import jobs
    asked = producer_store.in_front(producer.store())
    found = (reader or producer.gh_json)("search", "issues", "--owner", jobs.CONFIG["github_accounts"][0], "--assignee", owner, "--state", "open", "--limit", "100", "--json", "number,title,repository") if owner else None
    return {
        "questions": [{"id": one["id"], "question": one["question"][:200], "why": one["why"]} for one in asked],
        "issues": [{"repo": (issue.get("repository") or {}).get("nameWithOwner") or "", "number": issue["number"], "title": issue["title"]} for issue in found] if isinstance(found, list) else None,
        "owner": owner,
    }


def usage_today(moment):
    # Today's usage: Artemis's own runs and their cost from the runs table, and the session turns and their cost from the journal.
    runs, cost = producer.spend_today()
    day = moment.date().isoformat()
    turns = [entry for entry in producer.store().journal_since(day) if entry.get("kind") == "session turn" and str(entry.get("at", "")).startswith(day)]
    return {"runs": runs, "runs_usd": cost, "session_turns": len(turns), "session_usd": round(sum(float(entry.get("cost_usd") or 0) for entry in turns), 2)}


def health(moment):
    # The service's health: the version it runs, its last pass from poll.json against the age at which it counts as not functioning (C29), and when the report was built.
    try:
        with open(producer.POLL, encoding="utf-8") as f:
            polled = report.parse(json.load(f).get("polled"))
    except (OSError, ValueError, AttributeError):
        polled = None
    stale = report.SPEC["poll_stale_minutes"]
    try:
        built = producer.stamp(datetime.datetime.fromtimestamp(os.path.getmtime(report.path())).astimezone())
    except OSError:
        built = None
    return {"version": producer.RUNNING_VERSION, "polled": producer.stamp(polled) if polled else None,
            "functioning": bool(polled) and (moment - polled).total_seconds() <= stale * 60, "stale_minutes": stale, "report_built": built}


def sessions_now():
    # The sessions Artemis runs now, with their live state, and the count the ledger holds as running.
    from artemis import sessions
    live = sessions.running().view() if sessions.RUNNING else []
    held = [entry for entry in coordinator.read_ledger().get("started", []) if entry.get("state", "running") == "running"]
    return {"live": [{"name": one["name"], "state": one["state"]} for one in live], "ledger_running": len(held)}


def overview(moment=None, lister=None, slug_of=None, reader=None):
    moment = moment or producer.now()
    listed = projects.catalog()
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        states = list(pool.map(lambda one: project_state(one, lister, slug_of), listed))
    types = {}
    for state in states:
        types.setdefault(state["type"], []).append(state)
    return {
        "organization": organization(reader),
        "types": [{"type": name, "projects": found} for name, found in types.items()],
        "waiting": waiting(report.owner_login(), reader),
        "sessions": sessions_now(),
        "usage": usage_today(moment),
        "health": health(moment),
    }
