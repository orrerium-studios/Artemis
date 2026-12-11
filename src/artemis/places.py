# The places of the window that show projects (docs/WINDOW.md; JP, 2026-12-10, docs/DECISIONS.md:46 to 53): Portfolio, the dashboard of the
# user's games, apps and tools, with each project's page; and Studio, the studio's own repositories, apart from the portfolio.
# No view waits on GitHub (docs/DECISIONS.md:51; stale-while-revalidate, RFC 5861): what git holds, the last merge, is read from the user's own
# checkouts in the folders of their setting (folders.py; C10, docs/DECISIONS.md:53); what lives only on GitHub (the owners' repositories, their
# issues, pull requests, checks and releases, what waits for the user's decision) comes from a snapshot that the service refreshes in the
# background on its poll, and that a view asks to refresh, without waiting, when it is older than SPEC["refresh_minutes"]. The view shows when the
# snapshot was read. Nothing is copied by hand (C78): the snapshot is a cache of GitHub's record.
import concurrent.futures
import os
import re
import subprocess
import sys
import threading
import time

from artemis import company, coordinator, folders, producer, projects, report, supervisor, workspace

SPEC = producer.AUDIT["places"]
SNAPSHOT = "places snapshot"
# When the snapshot was last read, apart from it, so the event stream carries it to the page without loading the snapshot.
READ_AT = "places read at"
REFRESHING = threading.Lock()
# The last merge of each checkout as last read, with when.
MERGES = {}


def repositories(listed=None):
    # Every project of the user (folders.projects): each checkout in the user's folders and each repository of the owners on GitHub with none
    # here, as the snapshot last listed them; then each studio repository a session of the ledger worked in that neither names.
    rows = folders.projects((snapshot() or {}).get("listed") if listed is None else listed)
    known = {(one["slug"] or "").lower() for one in rows}
    for slug in sorted({(entry.get("repo") or "").lower() for entry in coordinator.read_ledger().get("started", [])}):
        if slug and slug not in known and slug.split("/")[-1] in folders.STUDIO_BY_NAME:
            rows.append({"name": slug.split("/")[-1], "folder": None, "active": True, "slug": slug, "place": "Studio", "type": "Studio"})
    return rows


def listing(owned, reader=None):
    # The repositories of the owners on GitHub, not archived and not forks, as {owner/name in GitHub's case: its 1-line description}; None when
    # GitHub cannot be read.
    ask, found = reader or producer.gh_json, {}
    for owner in owned:
        got = ask("repo", "list", owner, "--limit", str(SPEC["listed_limit"]), "--json", "nameWithOwner,description,isArchived,isFork")
        if not isinstance(got, list):
            return None
        found.update({one["nameWithOwner"]: one.get("description") or "" for one in got if not one.get("isArchived") and not one.get("isFork")})
    return dict(sorted(found.items(), key=lambda item: item[0].lower()))


def last_merge(folder, starter=None):
    # The last commit on the base branch of the user's local checkout, as git holds it, with no GitHub call; None when the folder is not a checkout. A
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
    # Reads what the places need from this computer, the user's projects and each checkout's last merge, so the first view the user opens
    # after the service starts does not wait on it (docs/DECISIONS.md:51). The service runs it in the background at its start.
    try:
        # A user with no project folders yet, as on the service's first start before `artemis setup`, has them found now (C10).
        if not folders.held()["at"]:
            folders.setup()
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
    # title, with its number, is what the user knows the merge by.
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


def refresh(reader=None, lister=None, owned=None):
    # Lists the owners' repositories on GitHub, then reads GitHub for every repository of both places, side by side, and keeps both as the
    # snapshot the views read; 1 refresh at a time, and a second asked while one runs returns at once with None. A list GitHub does not give
    # keeps the one the snapshot held.
    if not REFRESHING.acquire(blocking=False):
        return None
    try:
        listed = listing(folders.held()["owners"] if owned is None else owned, reader)
        if listed is None:
            listed = (snapshot() or {}).get("listed") or []
        rows = [row for row in repositories(listed) if row["slug"]]
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            waited = pool.submit(company.waiting, report.owner_login(), reader)
            read = dict(zip([row["slug"].lower() for row in rows], pool.map(lambda row: read_repository(row["slug"], reader, lister), rows)))
            assigned = waited.result().get("issues")
        decided = None
        if assigned is not None:
            decided = {}
            for issue in assigned:
                decided[issue["repo"].lower()] = decided.get(issue["repo"].lower(), 0) + 1
        held = {"at": producer.stamp(), "listed": listed, "repos": read, "decisions": decided}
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
    # service's: on a thread of the service they held its interpreter lock, and a view opened during a refresh on a studio's records took up to 2.3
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
    # A project's sessions as the list counts them: working (running or asking the user) and blocked.
    return {"working": sum(one["mark"] in ("running", "asks") for one in held), "blocked": sum(one["mark"] == "blocked" for one in held)}


def facts(row, held, merged, by_repo):
    # What the snapshot, the checkout and the ledger say of 1 repository.
    slug = (row["slug"] or "").lower()
    got = ((held or {}).get("repos") or {}).get(slug) or {}
    found = got.get("issues")
    decided = (held or {}).get("decisions")
    listed = (held or {}).get("listed")
    described = {name.lower(): text for name, text in listed.items()} if isinstance(listed, dict) else {}
    # here: whether the project has a checkout in the user's folders; a project with none shows in full from GitHub, marked not on this computer.
    return {"name": row["name"], "type": row["type"], "active": row["active"], "slug": row["slug"], "here": bool(row["folder"]), "description": described.get(slug, ""),
            "merged": merged, **counts(by_repo.get(slug, [])),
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
    # The Portfolio dashboard: the user's games, apps and tools, each as a card (docs/WINDOW.md, Portfolio).
    rows, at = place("Portfolio", starter)
    return {"projects": rows, "read_at": at}


def lately(names, count):
    # The studio's last events, from the master chat, where the feed puts every event (docs/WINDOW.md, Studio).
    found = [turn for turn in producer.conversation("", producer.master_tab()).get("turns", []) if turn.get("event") and turn.get("project") in names]
    return [{"at": turn.get("at"), "event": turn["event"]} for turn in found[-count:]][::-1]


def studio(starter=None):
    # The Studio's Overview: the studio's own repositories, apart from the user's portfolio (docs/WINDOW.md, Studio).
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
