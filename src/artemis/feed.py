# What happens in each project, added to its conversation as it happens (issue 130; JP, 2026-12-10: "The conversation just stays the same day in
# and day out, does not update or change based on what is happening in the project."). Each look reads the journal entries written since the last
# one and, at most every merged_minutes, the pull requests merged on GitHub since the last seen, and adds 1 line per event to the open conversation
# of the project it belongs to and to the studio's. The first look of a data folder only sets where it reads from, so the conversations do not fill
# with the past. The events come from the records alone, with no model run.
import datetime
import os

from artemis import coordinator, producer

SPEC = producer.AUDIT["feed"]
BASE = coordinator.SPEC["base"]
# Where the feed has read to: the last journal id, and per repository the newest merge seen, with the time of the last read of GitHub.
JOURNAL = "feed.journal"
MERGED = "feed.merged"
# The project names by repository, and when they were read.
NAMES = {"at": None, "map": {}}


def parse(text):
    # An ISO time as an aware moment, or None.
    try:
        moment = datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.astimezone()


def numbers(found):
    return ", ".join(f"#{n}" for n in found or [])


def describe(entry, titles):
    # 1 journal entry as (repository or "", the line JP reads), or None for an entry that is no event in a project. `titles` maps a session id to (repository, title).
    kind = entry.get("kind")
    slug, title = titles.get(entry.get("session") or "", ("", ""))
    slug = entry.get("repo") or slug
    named = f"\"{entry.get('title') or title}\"" if (entry.get("title") or title) else "a session"
    if kind == "supervise":
        did = entry.get("did")
        if did == "started":
            return slug, f"Artemis started the session {named} for {numbers(entry.get('issues'))}."
        if did == "blocked":
            return slug, f"The session {named} is blocked: {entry.get('why')}"
        if did == "resumed":
            return slug, f"Artemis resumed the session {named}" + (f": {entry['why']}." if entry.get("why") else ".")
        if did == "done":
            return slug, f"The session {named} finished: its issues are closed."
        if did == "start failed":
            return slug, f"The start of {numbers(entry.get('issues'))} failed: {str(entry.get('error'))[:200]}"
        return None
    if kind == "issue opened":
        return slug, f"Issue #{entry.get('issue')} \"{entry.get('title')}\" was opened."
    if kind == "issue closed":
        return slug, f"Issue #{entry.get('issue')} was closed: {entry.get('why')}."
    if kind == "session archived":
        return slug, f"The session {named} was archived: {entry.get('why')}."
    if kind == "session failed":
        return slug, f"The session {named} failed: {str(entry.get('error'))[:200]}"
    if kind == "session question":
        return slug, f"The session {named} asked you: {str(entry.get('question'))[:200]}"
    if kind == "usage limit":
        return "", f"The plan's usage limit was reached: {str(entry.get('text'))[:200]}"
    return None


def project_names(repos=None, slug_of=None):
    # The name of each project the routine covers, by its repository on GitHub in lower case.
    from studio_jobs import jobs
    found = {}
    for repo in jobs.routine_repositories() if repos is None else repos:
        slug = (slug_of or jobs.github_slug)(repo)
        if slug:
            found[slug.lower()] = os.path.basename(os.path.normpath(repo))
    return found


def add(slug, text, names):
    # Adds 1 event to the open conversation of its project, when the routine covers it, and to the studio's, naming the project there.
    name = names.get((slug or "").lower())
    if name:
        producer.add_to_conversation(name, {"event": text, "project": name})
    producer.add_to_conversation("", {"event": f"{name or slug}: {text}" if (name or slug) else text, "project": name or ""})


def merged(slug):
    # The pull requests merged into the base of the repository, newest first, or None when GitHub cannot be read.
    found = producer.gh_json("pr", "list", "--repo", slug, "--base", BASE, "--state", "merged", "--limit", str(SPEC["github_limit"]), "--json", "number,title,mergedAt")
    return found if isinstance(found, list) else None


def post(moment=None, names=None, reader=None):
    # 1 look: adds every event since the last look to the conversations and returns how many it added.
    moment = moment or producer.now()
    store = producer.store()
    if names is None:
        # The names are read again with GitHub's merges, as each read runs git in every project's folder.
        if NAMES["at"] is None or (moment - NAMES["at"]).total_seconds() >= SPEC["merged_minutes"] * 60:
            NAMES.update(at=moment, map=project_names())
        names = NAMES["map"]
    added = 0
    last = producer.load(JOURNAL, None)
    if last is None:
        producer.save(JOURNAL, store.journal_top())
    else:
        found = store.journal_after(last, SPEC["journal_read"])
        if found:
            titles = {entry["session_id"]: ((entry.get("repo") or ""), entry.get("title") or "") for entry in coordinator.read_ledger().get("started", [])}
            for _, entry in found:
                event = describe(entry, titles)
                if event:
                    add(event[0], event[1], names)
                    added += 1
            producer.save(JOURNAL, found[-1][0])
    held = producer.load(MERGED, {})
    read_at = parse(held.get("read_at"))
    if read_at and (moment - read_at).total_seconds() < SPEC["merged_minutes"] * 60:
        return added
    seen = held.get("seen", {})
    for slug in names:
        pulls = (reader or merged)(slug)
        if pulls is None:
            continue
        newest = max((pull.get("mergedAt") or "" for pull in pulls), default="")
        if slug in seen:
            for pull in sorted(pulls, key=lambda pull: pull.get("mergedAt") or ""):
                if (pull.get("mergedAt") or "") > seen[slug]:
                    add(slug, f"Pull request #{pull['number']} \"{pull['title']}\" merged into {BASE}.", names)
                    added += 1
        seen[slug] = max(newest, seen.get(slug, ""))
    producer.save(MERGED, {"read_at": producer.stamp(moment), "seen": seen})
    return added
