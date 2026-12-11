# The places of the window that show projects (docs/WINDOW.md; JP, 2026-12-10, docs/DECISIONS.md:46 to 51): Portfolio, the dashboard of JP's
# games, apps and tools, with each project's page; and Studio, the studio's own repositories, apart from his portfolio.
# No view waits on GitHub (JP, 2026-12-10, docs/DECISIONS.md:51; stale-while-revalidate, RFC 5861): what git holds, the last merge, is read from
# JP's local checkouts under Orrery; what lives only on GitHub (issues, pull requests, checks, releases, the issues assigned to JP) comes from a
# snapshot that the service refreshes in the background on its poll, and that a view asks to refresh, without waiting, when it is older than
# SPEC["refresh_minutes"]. The view shows when the snapshot was read. Nothing is copied by hand (C78): the snapshot is a cache of GitHub's record.
import concurrent.futures
import os
import re
import subprocess
import sys
import threading
import time

from artemis import company, coordinator, producer, projects, report, supervisor, workspace

SPEC = producer.AUDIT["places"]
SNAPSHOT = "places snapshot"
# When the snapshot was last read, apart from it, so the event stream carries it to the page without loading the snapshot.
READ_AT = "places read at"
REFRESHING = threading.Lock()
# The last merge of each checkout as last read, with when.
MERGES = {}
# A project's type as a card names it, from the folder it sits in.
TYPES = {"Games": "Game", "Apps": "App", "Tools": "Tool", "Studio": "Studio"}


def repositories(slug_of=None):
    # Every project of the catalog, with its slug, place and type, and each studio repository outside the project roots that the ledger names.
    listed = []
    for one in projects.catalog():
        kind = company.kind_of(one["folder"])
        listed.append({"name": one["name"], "folder": one["folder"], "active": one["active"], "slug": (slug_of or workspace.slug_of)(one["folder"]) if one["folder"] else None,
                       "place": workspace.place_of(kind), "type": TYPES.get(kind, kind)})
    known = {(one["slug"] or "").lower() for one in listed}
    for slug in sorted({(entry.get("repo") or "").lower() for entry in coordinator.read_ledger().get("started", [])}):
        if slug and slug not in known and workspace.place_of(None, slug) == "Studio":
            listed.append({"name": slug.split("/")[-1], "folder": None, "active": True, "slug": slug, "place": "Studio", "type": "Studio"})
    return listed


def last_merge(folder, starter=None):
    # The last commit on the base branch of JP's local checkout, as git holds it, with no GitHub call; None when the folder is not a checkout. A
    # read is kept, and once older than git_keep_seconds it is still returned while git reads it again in the background (RFC 5861), so only
    # the first read of a checkout, which warm makes at the service's start, waits on git.
    held = MERGES.get(folder)
    if held:
        if time.monotonic() - held[0] >= SPEC["git_keep_seconds"] and folder not in MERGING:
            MERGING.add(folder)
            (starter or (lambda: threading.Thread(target=merge_again, args=(folder,), daemon=True).start()))()
        return held[1]
    found = read_merge(folder)
    MERGES[folder] = (time.monotonic(), found)
    return found


# The checkouts whose last merge is being read again in the background.
MERGING = set()


def merge_again(folder):
    try:
        MERGES[folder] = (time.monotonic(), read_merge(folder))
    finally:
        MERGING.discard(folder)


def warm():
    # Reads what the places need from this PC, the catalog, each repository's slug and each checkout's last merge, so the first view JP opens
    # after the service starts does not wait on it (docs/DECISIONS.md:51). The service runs it in the background at its start.
    try:
        merges([row for row in repositories() if row["folder"]])
        # The sessions' records, read once into their cache, so a place's counts of sessions are read from it.
        workspace.sessions_by_repo()
    except Exception as error:  # A failed warm-up leaves the views to read for themselves; it must not stop the service.
        producer.journal([{"at": producer.stamp(), "kind": "places_warm_failed", "error": f"{type(error).__name__}: {error}"[:500]}])


def read_merge(folder):
    if not folder or not os.path.isdir(folder):
        return None
    for ref in (f"origin/{report.BASE}", report.BASE):
        try:
            done = subprocess.run(["git", "-C", folder, "log", "-1", "--first-parent", "--format=%cI%x1f%s%x1f%b", ref, "--"], capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=SPEC["git_seconds"], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.TimeoutExpired):
            return None
        if done.returncode == 0 and SEPARATOR in done.stdout:
            at, subject, body = (done.stdout.strip().split(SEPARATOR, 2) + [""])[:3]
            return {"at": at, "title": merge_title(subject, body)}
    return None


def merge_title(subject, body):
    # A merge commit GitHub makes says "Merge pull request #N from <branch>", and the pull request's title is the first line of its body: the
    # title, with its number, is what JP knows the merge by.
    found = re.match(r"Merge pull request #(\d+) from \S+$", subject.strip())
    title = next((line.strip() for line in body.splitlines() if line.strip()), "")
    return f"{title} (#{found.group(1)})" if found and title else subject


# The unit separator git puts between a commit's date and its subject, as --format's %x1f asks.
SEPARATOR = chr(31)


def merges(rows):
    # The last merge of each row's checkout, read side by side.
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        return dict(zip([row["name"] for row in rows], pool.map(lambda row: last_merge(row["folder"]), rows)))


def read_repository(slug, reader=None, lister=None):
    # What GitHub alone holds of 1 repository: its open issues with their labels, its open pull requests, the last run of its checks on the base
    # branch and its last release; a part GitHub does not give is None.
    ask = reader or producer.gh_json
    found = (lister or supervisor.open_issues)(slug)
    pulls = ask("pr", "list", "--repo", slug, "--state", "open", "--limit", "50", "--json", "number,title,isDraft,url")
    ran = ask("run", "list", "--repo", slug, "--branch", report.BASE, "--workflow", SPEC["checks_workflow"], "--limit", "1", "--json", "conclusion,status,workflowName")
    # A prerelease, such as the `working-build` the deploy installs from, is not a release of the project.
    released = ask("release", "list", "--repo", slug, "--exclude-pre-releases", "--limit", "1", "--json", "tagName,publishedAt")
    return {"issues": None if found is None else [{"number": one["number"], "title": one["title"], "labels": sorted(supervisor.labels(one))} for one in found],
            "pulls": pulls if isinstance(pulls, list) else None, "check": ran[0] if isinstance(ran, list) and ran else None,
            "release": released[0] if isinstance(released, list) and released else None}


def refresh(reader=None, lister=None, slug_of=None):
    # Reads GitHub for every repository of both places, side by side, and keeps it as the snapshot the views read; 1 refresh at a time, and a
    # second asked while one runs returns at once with None.
    if not REFRESHING.acquire(blocking=False):
        return None
    try:
        rows = [row for row in repositories(slug_of) if row["slug"]]
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            waited = pool.submit(company.waiting, report.owner_login(), reader)
            read = dict(zip([row["slug"].lower() for row in rows], pool.map(lambda row: read_repository(row["slug"], reader, lister), rows)))
            assigned = waited.result().get("issues")
        decided = None
        if assigned is not None:
            decided = {}
            for issue in assigned:
                decided[issue["repo"].lower()] = decided.get(issue["repo"].lower(), 0) + 1
        held = {"at": producer.stamp(), "repos": read, "decisions": decided}
        producer.save(SNAPSHOT, held)
        producer.save(READ_AT, held["at"])
        return held
    finally:
        REFRESHING.release()


def snapshot():
    return producer.load(SNAPSHOT, None)


def stale(held, moment=None):
    if not held:
        return True
    at = report.parse(held.get("at"))
    return at is None or ((moment or producer.now()) - at).total_seconds() > SPEC["refresh_minutes"] * 60


def revalidate(held, starter=None):
    # A snapshot missing or older than refresh_minutes is refreshed in the background; the view goes on with what it has (RFC 5861).
    if stale(held) and not REFRESHING.locked():
        try:
            (starter or refresh_apart)()
        except OSError:
            pass  # refresh_apart journaled it; the view goes on with the snapshot it has.
        return True
    return False


# The process refreshing the snapshot, while one runs.
CHILD = {}


def refresh_apart(opener=None):
    # Starts the refresh in a process of its own, `python -m artemis places`, and returns at once. Its reads of GitHub run apart from the
    # service's: on a thread of the service they held its interpreter lock, and a view opened during a refresh on JP's records took up to 2.3
    # seconds (docs/DECISIONS.md:51). 1 such process at a time; False while one runs.
    running = CHILD.get("process")
    if running is not None and running.poll() is None:
        return False
    try:
        CHILD["process"] = (opener or subprocess.Popen)([sys.executable, "-m", "artemis", "places"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                                        stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as error:
        producer.journal([{"at": producer.stamp(), "kind": "places_refresh_failed", "error": f"{type(error).__name__}: {error}"[:500]}])
        raise
    producer.journal([{"at": producer.stamp(), "kind": "places refresh started", "pid": CHILD["process"].pid}])
    return True


def refresh_quietly():
    # A background refresh that fails is journaled, and the views keep the snapshot they have.
    try:
        refresh()
    except Exception as error:  # A failed read of GitHub must not stop the service or the page.
        producer.journal([{"at": producer.stamp(), "kind": "places_refresh_failed", "error": f"{type(error).__name__}: {error}"[:500]}])


def counts(held):
    # A project's sessions as the list counts them: working (running or asking JP) and blocked.
    return {"working": sum(one["mark"] in ("running", "asks") for one in held), "blocked": sum(one["mark"] == "blocked" for one in held)}


def facts(row, held, merged, by_repo):
    # What the snapshot, the checkout and the ledger say of 1 repository.
    slug = (row["slug"] or "").lower()
    got = ((held or {}).get("repos") or {}).get(slug) or {}
    found = got.get("issues")
    decided = (held or {}).get("decisions")
    return {"name": row["name"], "type": row["type"], "active": row["active"], "slug": row["slug"], "merged": merged, **counts(by_repo.get(slug, [])),
            "read": bool(got), "progress": None if found is None else [{"number": one["number"], "title": one["title"]} for one in found if supervisor.PROGRESS in one["labels"]],
            "ready": None if found is None else sum("do" in one["labels"] and supervisor.PROGRESS not in one["labels"] for one in found),
            "decisions": None if decided is None else decided.get(slug, 0), "pulls": got.get("pulls"), "check": got.get("check"), "release": got.get("release")}


def place(name, starter=None):
    # 1 place's rows, from the snapshot, the checkouts and the ledger, with no GitHub call, and when the snapshot was read.
    held = snapshot()
    revalidate(held, starter)
    rows = [row for row in repositories() if row["place"] == name]
    merged, by_repo = merges(rows), workspace.sessions_by_repo()
    return [facts(row, held, merged[row["name"]], by_repo) for row in rows], (held or {}).get("at")


def portfolio(starter=None):
    # The Portfolio dashboard: JP's games, apps and tools, each as a card (docs/WINDOW.md, Portfolio).
    rows, at = place("Portfolio", starter)
    return {"projects": rows, "read_at": at}


def lately(names, count):
    # The studio's last events, from the master chat, where the feed puts every event (docs/WINDOW.md, Studio).
    found = [turn for turn in producer.conversation("", producer.master_tab()).get("turns", []) if turn.get("event") and turn.get("project") in names]
    return [{"at": turn.get("at"), "event": turn["event"]} for turn in found[-count:]][::-1]


def studio(starter=None):
    # The Studio's Overview: the studio's own repositories, apart from JP's portfolio (docs/WINDOW.md, Studio).
    rows, at = place("Studio", starter)
    return {"repositories": rows, "lately": lately({row["name"] for row in rows}, SPEC["lately"]), "read_at": at}


def page(name, starter=None):
    # 1 project's page, in Portfolio or Studio: facts no other view shows (docs/WINDOW.md, Portfolio); None when no place holds a project by that name.
    held = snapshot()
    revalidate(held, starter)
    row = next((one for one in repositories() if one["name"].lower() == (name or "").lower()), None)
    if row is None:
        return None
    by_repo = workspace.sessions_by_repo()
    shown = projects.section(row["name"])
    return {**facts(row, held, last_merge(row["folder"]), by_repo), "place": row["place"], "sessions": len(by_repo.get((row["slug"] or "").lower(), [])),
            "report": producer.to_html(shown) if shown else "", "read_at": (held or {}).get("at")}
