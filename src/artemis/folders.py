# The folders that hold the user's projects, and the projects in them, so Artemis works for any user's setup (C10; JP, 2026-12-10,
# docs/DECISIONS.md:53). Artemis keeps no copy of a project: it reads the user's own checkouts. Which folders hold them is the user's setting,
# kept in the user's data store, chosen at `artemis setup` and changed in Settings. Its default is found, not assumed: the folders holding git
# checkouts whose origin is a repository of the user's GitHub accounts or organizations. A repository of those owners with no checkout on the
# computer comes from the snapshot of GitHub (places.py) and is marked not on this computer.
import collections
import os
import re
import time

from artemis import producer

SPEC = producer.AUDIT["folders"]
# The user's folders, the owners whose repositories are the user's projects, and whether the folders were found or chosen.
SETTING = "project folders"
# A project's type as a card names it, from the name of the folder its checkout sits in; any other folder makes it a Project.
TYPES = {"Games": "Game", "Apps": "App", "Tools": "Tool", "Studio": "Studio"}
# The studio's repositories that sit outside a Studio folder, placed in Studio by their name in lower case (docs/WINDOW.md, A project's place).
STUDIO_BY_NAME = tuple(one.lower() for one in SPEC["studio_names"])
ORIGIN = re.compile(r'\[remote "origin"\][^\[]*?url\s*=\s*(\S+)', re.S)
# The checkouts of the folders as last listed, with when.
LISTED = {}


def slug_of_url(url, case=False):
    # The owner/name, lowercased, of a GitHub remote's URL, by HTTPS or SSH; with case, as the URL spells it; None for any other host.
    found = re.match(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([^/\s]+/[^/\s]+?)(?:\.git)?/?$", (url or "").strip())
    return (found.group(1) if case else found.group(1).lower()) if found else None


def origin(folder, case=False):
    # The owner/name of a checkout's origin, lowercased, or with case as its URL spells it, read from its .git/config with no program run; None
    # when it is not a checkout with a GitHub origin. A worktree, whose .git is a file, is a 2nd copy of a checkout and is no project of its own.
    try:
        with open(os.path.join(folder, ".git", "config"), encoding="utf-8", errors="replace") as f:
            found = ORIGIN.search(f.read())
    except OSError:
        return None
    return slug_of_url(found.group(1), case) if found else None


def held():
    # The user's setting: {"folders": [...], "owners": [...], "found": bool, "at": ...}; empty lists before setup.
    kept = producer.load(SETTING, None) or {}
    return {"folders": list(kept.get("folders") or []), "owners": [one.lower() for one in kept.get("owners") or []], "found": bool(kept.get("found")), "at": kept.get("at")}


def owners(reader=None):
    # Whose repositories are the user's projects, lowercased: first the accounts and organizations the user chose in GitHub's sign-in (the store
    # key SPEC["owners_key"]); else the account GitHub's CLI signs in as and its organizations; else, where StudioOperations is installed, the
    # studio's organization, its first configured account. An empty list when none is known. It may read GitHub, so it runs at setup or in the
    # background, never while a view opens.
    chosen = producer.load(SPEC["owners_key"], None)
    if chosen:
        return sorted({one.lower() for one in chosen})
    ask = reader or producer.gh_json
    me = ask("api", "user")
    if isinstance(me, dict) and me.get("login"):
        orgs = ask("api", "user/orgs")
        return sorted({me["login"].lower(), *[one["login"].lower() for one in orgs if isinstance(one, dict) and one.get("login")]} if isinstance(orgs, list) else {me["login"].lower()})
    try:
        from studio_jobs import jobs
        return [jobs.CONFIG["github_accounts"][0].lower()]
    except (ImportError, KeyError, IndexError):
        return []


def find(owned, home=None):
    # The folders under the home folder, to SPEC["find_depth"] levels, that hold a checkout whose origin is a repository of the owners: each
    # checkout's parent, or the checkout itself when it sits straight under the home folder. Hidden folders and the ones SPEC["skip"] names are
    # not searched, but a hidden folder can itself be a checkout. Where 2 folders hold a checkout of the same repository, the one worked in
    # last (its .git/index written last) holds it, and a folder that holds no repository's newest checkout, an old copy of the projects, is
    # left out. A folder beside 1 of them that holds a checkout with no GitHub origin, a project not yet on GitHub, is kept too. The newest
    # folder comes first, as the first folder holding a repository wins (checkouts).
    home = os.path.normpath(home or os.path.expanduser("~"))
    owned, skip = set(owned), {one.lower() for one in SPEC["skip"]}
    held, unpublished, queue = {}, set(), collections.deque([(home, 0)])
    while queue:
        folder, depth = queue.popleft()
        try:
            children = subfolders(folder)
        except OSError:
            continue
        for child in children:
            if os.path.isdir(os.path.join(child, ".git")):
                slug = origin(child)
                # A checkout straight under the home folder is kept as itself, as the home folder holds far more than projects.
                if slug and slug.split("/")[0] in owned:
                    held.setdefault(child if folder == home else folder, {})[slug] = worked(child)
                elif not slug and folder != home:
                    unpublished.add(folder)
                continue
            name = os.path.basename(child)
            if depth + 1 < SPEC["find_depth"] and not name.startswith(".") and name.lower() not in skip:
                queue.append((child, depth + 1))
    newest = {}
    for folder, slugs in held.items():
        for slug, at in slugs.items():
            if slug not in newest or at > held[newest[slug]][slug]:
                newest[slug] = folder
    kept = sorted(set(newest.values()), key=lambda folder: (-max(held[folder].values()), folder))
    beside = {os.path.dirname(folder) for folder in kept} - {home}
    return kept + sorted(folder for folder in unpublished if folder not in kept and os.path.dirname(folder) in beside)


def subfolders(folder):
    # A folder's own subfolders, by full path; a link to a folder elsewhere (a symbolic link, or a junction on Windows) is not followed, as the
    # folder it points to is listed where it is, and a folder of links to the projects would list each project twice.
    return sorted(entry.path for entry in os.scandir(folder) if entry.is_dir(follow_symlinks=False) and not getattr(entry, "is_junction", lambda: False)())


def worked(checkout):
    # When a checkout was last worked in: when git last wrote its index; 0 when it cannot be read.
    try:
        return os.stat(os.path.join(checkout, ".git", "index")).st_mtime
    except OSError:
        return 0


def setup(reader=None, home=None):
    # The step of `artemis setup` that finds the user's project folders and keeps them, with the owners they were found by; a folder the user
    # chose is kept as it is. Journaled. Returns the setting.
    kept = held()
    owned = kept["owners"] or owners(reader)
    folders = kept["folders"] if kept["folders"] and not kept["found"] else find(owned, home)
    return keep(folders, owned, found=not (kept["folders"] and not kept["found"]))


def find_again(reader=None, home=None):
    # Finds the user's project folders afresh, by the owners, in place of the ones kept, chosen or found: Settings' Find again.
    owned = held()["owners"] or owners(reader)
    return keep(find(owned, home), owned, found=True)


def told(setting):
    # What `artemis setup` says of the folders it kept.
    if not setting["folders"]:
        return "No folder of your projects was found: no git checkout under your home folder has its origin on GitHub in " + (", ".join(setting["owners"]) or "an account Artemis knows") + ". Name them in Settings, Project folders."
    return "Your projects are read from " + ", ".join(setting["folders"]) + ". Change them in Settings, Project folders."


def keep(folders, owned=None, found=False):
    # Keeps the user's project folders, each a full path to a folder that exists, in the user's data store; ValueError names one that is not.
    # Journaled.
    clean = []
    for one in folders:
        path = os.path.normpath(os.path.expanduser(str(one).strip()))
        if not os.path.isabs(path) or not os.path.isdir(path):
            raise ValueError(f"{one} is not a folder on this computer: give its full path.")
        if path not in clean:
            clean.append(path)
    setting = {"folders": clean, "owners": sorted({o.lower() for o in (owned if owned is not None else held()["owners"])}), "found": found, "at": producer.stamp()}
    producer.save(SETTING, setting)
    LISTED.clear()
    producer.journal([{"at": setting["at"], "kind": "project folders", "folders": clean, "owners": setting["owners"], "found": found}])
    return setting


def checkouts(folders=None, owned=None):
    # The checkouts in the user's folders, as (owner/name or None, folder) pairs: each folder's direct subfolders that are git checkouts, or the
    # folder itself when it is one. A checkout whose origin is a repository of another owner is not the user's project and is left out; one with
    # no GitHub origin is a project with no repository on GitHub. 1 checkout per repository, the first folder in the setting's order winning.
    # Kept for SPEC["keep_seconds"], as each listing reads every checkout's .git/config.
    setting = held()
    folders, owned = (setting["folders"] if folders is None else folders), set(setting["owners"] if owned is None else owned)
    key = (tuple(folders), tuple(sorted(owned)))
    kept = LISTED.get(key)
    if kept and time.monotonic() - kept[0] < SPEC["keep_seconds"]:
        return list(kept[1])
    found, seen = [], set()
    for folder in folders:
        if os.path.isdir(os.path.join(folder, ".git")):
            children = [folder]
        else:
            try:
                children = subfolders(folder)
            except OSError:
                continue
        for child in children:
            if not os.path.isdir(os.path.join(child, ".git")):
                continue
            slug = origin(child)
            if slug and (slug.split("/")[0] not in owned or slug in seen):
                continue
            seen.add(slug)
            found.append((slug, os.path.normpath(child)))
    LISTED[key] = (time.monotonic(), found)
    return list(found)


def parked():
    # The projects the studio's routine parks, by name in lower case, where StudioOperations is installed; none elsewhere.
    try:
        from studio_jobs import jobs
        return {one.lower() for one in jobs.CONFIG["routine"]["parked"]}
    except (ImportError, KeyError):
        return set()


def row(name, folder, slug, kind, parked_names):
    place = "Studio" if kind == "Studio" or name.lower() in STUDIO_BY_NAME or (slug or "").split("/")[-1] in STUDIO_BY_NAME else "Portfolio"
    return {"name": name, "folder": folder, "slug": slug, "active": name.lower() not in parked_names, "type": TYPES.get(kind) or ("Studio" if place == "Studio" else "Project"),
            "place": place}


def projects(listed=None):
    # Every project of the user: each checkout in the user's folders, then each repository of the owners on GitHub (listed, as owner/name in
    # GitHub's case) with no checkout here, its folder None. Active ones first, the one Artemis attends to first (supervisor's "first") at their
    # head, each part by name.
    local, parked_names = checkouts(), parked()
    names = {full.lower(): full.split("/")[-1] for full in listed or []}
    rows = []
    for slug, folder in local:
        name = os.path.basename(folder)
        # A checkout in a hidden folder, as a settings folder, goes by its repository's name.
        rows.append(row(names.get(slug) or (origin(folder, case=True) or slug).split("/")[-1] if slug and name.startswith(".") else name, folder, slug, os.path.basename(os.path.dirname(folder)), parked_names))
    here = {slug for slug, _ in local}
    for full in listed or []:
        if full.lower() not in here:
            rows.append(row(full.split("/")[-1], None, full.lower(), None, parked_names))
    first = producer.AUDIT["supervisor"]["first"].lower()
    return sorted(rows, key=lambda one: (not one["active"], one["name"].lower() != first, one["name"].lower()))
