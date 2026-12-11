# Artemis's morning report (docs/PLAN.md, part 5; issue 90; tests T5 and T8, and T1 is judged from it): for each active project the routine
# covers, Beam first, what merged since the previous start of day, what runs now, what is blocked and on whom, what is next, each problem found
# overnight with the task that found it, where the work drifted, and the plan usage overnight. It is built from the records alone (GitHub, the
# ledger coordinator.json, the journal, the sessions' records and the poll record), with no model run, so it costs nothing to build, and every
# line names the record it comes from. Part 6 (issue 91) adds the comparison with each project's goal to the drift.
import datetime
import json
import os
import re
import subprocess
import sys

from artemis import coordinator, producer, producer_store, supervisor

SPEC = producer.AUDIT["report"]
BASE = coordinator.SPEC["base"]
# The line of a found issue's body that names the session that found it, as StudioPolicy's open_steps.py open writes it.
FOUND_BY = re.compile(r"Found by the session titled:\s*(.+)")
# The outcomes of a supervisor pass that left Ready work with no session while nothing held it back.
MISSED = ("start failed",)


def parse(text):
    # An ISO time as an aware moment; a time with no zone is this PC's local time. None when it does not parse.
    try:
        moment = datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.astimezone()


def studio_start():
    # The newest start of day the studio's routine recorded: `last_start` in StudioOperations' state.json, which its start of day writes (C102).
    from studio_jobs import jobs
    try:
        return jobs.load_json("state", {}).get("last_start")
    except (OSError, ValueError, AttributeError):
        return None


def since(moment):
    # The previous start of day: the newest start the routine recorded before the day of the moment, as (moment, why). The routine's state holds only
    # its newest start, so Artemis keeps each one it has seen; with none before today, the report covers the 24 hours before.
    starts = producer.load("report_starts", [])
    latest = studio_start()
    if latest and parse(latest) and latest not in starts:
        starts = sorted(starts + [latest], key=parse)[-SPEC["starts_kept"]:]
        producer.save("report_starts", starts)
    before = [one for one in (parse(text) for text in starts) if one and one.astimezone(moment.tzinfo).date() < moment.date()]
    if before:
        return max(before), "the previous start of day (StudioOperations state.json, last_start)"
    return moment - datetime.timedelta(hours=24), "the 24 hours before, as no start of day before today is recorded (StudioOperations state.json, last_start)"


def gh(*words):
    # What 1 gh command prints as JSON, or None when gh fails, so the report tells a failed read from an empty one.
    try:
        done = subprocess.run(["gh", *words], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, creationflags=producer.NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode:
        return None
    try:
        return json.loads(done.stdout or "[]")
    except ValueError:
        return None


def read(slug, start, reader=None):
    # The records of 1 repository on GitHub: its open issues, its open pull requests, the pull requests merged into working and the found issues
    # opened since the start (searched from the day before, in GitHub's time, and cut to the start here); None for each list that could not be read.
    day = (start.astimezone(datetime.timezone.utc) - datetime.timedelta(days=1)).date().isoformat()
    return {
        "issues": every(reader, "issue", "list", "--repo", slug, "--state", "open", "--json", "number,title,labels,milestone,assignees"),
        "open": every(reader, "pr", "list", "--repo", slug, "--state", "open", "--json", "number,title,headRefName,isDraft,closingIssuesReferences"),
        "merged": every(reader, "pr", "list", "--repo", slug, "--base", BASE, "--state", "merged", "--search", f"merged:>={day}", "--json", "number,title,mergedAt,headRefName,closingIssuesReferences"),
        "found": every(reader, "issue", "list", "--repo", slug, "--label", supervisor.FOUND, "--state", "all", "--search", f"created:>={day}", "--json", "number,title,createdAt,body,state"),
    }


def every(reader, *words):
    # The whole of 1 list GitHub gives, read past its page: a list as long as the limit asked may hold more, so it is read again with a limit
    # SPEC["github_growth"] times larger until it comes back shorter than asked or reaches SPEC["github_most"], so a count is never a query's
    # limit (the master's review of draft 4, fix 5). None when GitHub cannot be read.
    limit = SPEC["github_limit"]
    while True:
        found = (reader or gh)(*words, "--limit", str(limit))
        if not isinstance(found, list) or len(found) < limit or limit >= SPEC["github_most"]:
            return found
        limit = min(limit * SPEC["github_growth"], SPEC["github_most"])


def owner_login():
    # JP's GitHub login, from StudioPolicy's installed scripts/open_steps.json, as the routine reads it; None when it cannot be read.
    from studio_jobs import jobs
    try:
        with open(os.path.join(os.path.dirname(jobs.HOOKS), *jobs.CONFIG["open_steps"]["config"].split("/")), encoding="utf-8") as f:
            return json.load(f)["owner_login"]
    except (OSError, ValueError, KeyError, AttributeError):
        return None


def journal_since(start):
    # The journal's entries from the start on (T8). The store sorts them by the text of their time, so it is asked from the day before and cut here.
    floor = (start - datetime.timedelta(days=1)).date().isoformat()
    return [entry for entry in producer.store().journal_since(floor) if (parse(entry.get("at")) or start) >= start]


def last_step(session_id):
    # The last step a session of Artemis wrote to its own record, sessions/<id>.jsonl, or None.
    path = os.path.join(producer.file("sessions"), f"{session_id}.jsonl")
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 65536))
            lines = [line for line in f.read().decode("utf-8", errors="replace").splitlines() if line.strip()]
        return json.loads(lines[-1]) if lines else None
    except (OSError, ValueError):
        return None


def live_state(session_id):
    # The state of a session the service runs now, or None outside the service or for a session it does not hold.
    from artemis import sessions
    session = sessions.RUNNING.live.get(session_id) if sessions.RUNNING else None
    return getattr(session, "state", None)


def numbers(issues):
    return ", ".join(f"#{n}" for n in issues)


def closes(pull, slug):
    # The issues a pull request closes, as #<number> in its own repository and <owner>/<name>#<number> in another.
    out = []
    for ref in pull.get("closingIssuesReferences") or []:
        repo = ref.get("repository") or {}
        other = f"{(repo.get('owner') or {}).get('login', '')}/{repo.get('name', '')}".lower()
        out.append(f"#{ref.get('number')}" if not repo or other == slug.lower() else f"{other}#{ref.get('number')}")
    return out


def closed_numbers(pull, slug):
    return {ref.get("number") for ref in pull.get("closingIssuesReferences") or [] if not ref.get("repository") or f"{(ref['repository'].get('owner') or {}).get('login', '')}/{ref['repository'].get('name', '')}".lower() == slug.lower()}


def groups_in_progress(issues):
    # The issues labeled in progress, gathered by milestone (1 group per milestone, C28), each issue with no milestone a group of its own.
    groups = {}
    for issue in sorted(issues, key=lambda one: one["number"]):
        if supervisor.PROGRESS in supervisor.labels(issue):
            key = (issue.get("milestone") or {}).get("title") or f"#{issue['number']}"
            groups.setdefault(key, []).append(issue)
    return groups


def usage(entries, sessions_of):
    # The plan usage the journal holds since the start: the session turns and their cost per repository, and the usage limit hits.
    per = {}
    for entry in entries:
        if entry.get("kind") == "session turn":
            repo = sessions_of.get(entry.get("session"), "")
            turns, cost = per.get(repo, (0, 0.0))
            per[repo] = (turns + 1, cost + float(entry.get("cost_usd") or 0))
    return per, [entry for entry in entries if entry.get("kind") == "usage limit"]


def dollars(cost):
    return f"{cost:.2f} US dollars"


def project(name, slug, found, next_group, held, entries, per, room, start):
    # The lines of 1 project, each naming its source.
    lines = [f"# {name}"]
    if not slug:
        return lines + ["- **Records:** it has no GitHub origin, so GitHub holds no record of it (git remote)."]
    issues, opened, merged, new = found["issues"], found["open"], found["merged"], found["found"]
    unread = "GitHub could not be read ({})."

    # What merged since the previous start of day.
    if merged is None:
        lines.append("- **Merged:** " + unread.format(f"gh pr list --base {BASE} --state merged"))
    else:
        done = sorted((pull for pull in merged if (parse(pull.get("mergedAt")) or start) >= start), key=lambda pull: pull.get("mergedAt") or "")
        for pull in done:
            closing = closes(pull, slug)
            lines.append(f"- **Merged:** pull request #{pull['number']} \"{pull['title']}\" at {pull.get('mergedAt')}" + (f", closing {', '.join(closing)}" if closing else ", closing no issue") + f" (GitHub, pull request #{pull['number']}).")
        if not done:
            lines.append(f"- **Merged:** no pull request into {BASE} (GitHub, pull requests into {BASE}).")

    # What runs now: Artemis's sessions from the ledger, and the groups in progress that another session holds.
    mine = [entry for entry in held["started"] if (entry.get("repo") or "").lower() == slug.lower()]
    running = [entry for entry in mine if entry.get("state", "running") == "running"]
    held_issues = {n for entry in running for n in entry.get("issues") or []}
    for entry in running:
        step = last_step(entry["session_id"])
        state = live_state(entry["session_id"]) or (f"its last step {step['kind']} at {step['at']}" if step else "no step recorded")
        branch = entry.get("branch") or ""
        pull = next((one for one in opened or [] if one.get("headRefName") == branch), None) or next((one for one in merged or [] if one.get("headRefName") == branch), None)
        where = (f"pull request #{pull['number']}" + (" merged" if pull.get("mergedAt") else " (draft)" if pull.get("isDraft") else "")) if pull else "no pull request yet"
        lines.append(f"- **Running:** session \"{entry['title']}\" ({entry['session_id']}) on {numbers(entry['issues'])}: {state}; {where} (ledger coordinator.json; sessions/{entry['session_id']}.jsonl).")
    groups = groups_in_progress(issues or [])
    for key, group in groups.items():
        if not {issue["number"] for issue in group} & held_issues:
            named = f"\"{group[0]['title']}\"" if len(group) == 1 else f"of the milestone {key}"
            lines.append(f"- **Running:** {numbers(issue['number'] for issue in group)} {named} in progress in a session Artemis did not start (GitHub, label in progress on {numbers(issue['number'] for issue in group)}).")
    if not running and not groups:
        lines.append("- **Running:** no session and no group in progress (ledger coordinator.json; GitHub, label in progress)." if issues is not None else "- **Running:** no session of Artemis (ledger coordinator.json); " + unread.format("gh issue list"))

    # What is blocked and on whom: the ledger's blocked items, and the issues assigned to JP.
    for entry in mine:
        if entry.get("state") == "blocked":
            # Every issue the entry waits on: a list of pairs since issue 107, 1 pair in a ledger written before it (issue 123).
            on = supervisor.blocked_on(entry)
            whom = "on " + ", ".join(f"{repo}#{number}" for repo, number in on) if on else "on JP"
            lines.append(f"- **Blocked:** session \"{entry['title']}\" ({entry['session_id']}) {whom}: {entry.get('blocked') or 'no reason recorded'} (ledger coordinator.json).")
    login = held.get("owner")
    waiting = [issue for issue in issues or [] if login and any((one.get("login") or "").lower() == login.lower() for one in issue.get("assignees") or [])]
    if waiting:
        # 1 line for all of them, so a long list of JP's decisions does not bury the rest of the project.
        lines.append(f"- **Blocked:** {len(waiting)} {'issue' if len(waiting) == 1 else 'issues'} on JP, assigned to {login}: {numbers(sorted(issue['number'] for issue in waiting))} (GitHub, issues assigned to {login}).")
    if not any(line.startswith("- **Blocked:**") for line in lines):
        lines.append("- **Blocked:** nothing (ledger coordinator.json; GitHub, issues assigned to JP)." if issues is not None and login else "- **Blocked:** nothing in the ledger (ledger coordinator.json); " + ("JP's login could not be read (StudioPolicy scripts/open_steps.json)." if issues is not None else unread.format("gh issue list")))

    # What is next: the group open_steps.py next names.
    if isinstance(next_group, str):
        lines.append(f"- **Next:** it could not be read: {next_group} (open_steps.py next).")
        next_group = []
    elif next_group:
        lines.append("- **Next:** " + ", ".join(f"#{n} \"{title}\"" for n, title in next_group) + " (open_steps.py next).")
    else:
        lines.append("- **Next:** no Ready group (open_steps.py next).")

    # The problems found overnight, with the task that found them.
    if new is None:
        lines.append("- **Found:** " + unread.format("gh issue list --label found"))
    else:
        fresh = sorted((issue for issue in new if (parse(issue.get("createdAt")) or start) >= start), key=lambda issue: issue["number"])
        for issue in fresh:
            finder = FOUND_BY.search(issue.get("body") or "")
            by = f"found by the session titled \"{finder.group(1).strip()}\"" if finder else "its body names no session that found it"
            lines.append(f"- **Found:** issue #{issue['number']} \"{issue['title']}\", {by} (GitHub, issue #{issue['number']}).")
        if not fresh:
            lines.append("- **Found:** no problem (GitHub, issues labeled found).")

    # Where the work drifted: a group in progress with no open pull request, Ready work with no session while the limit had room, and a start that failed.
    drift = []
    for key, group in groups.items():
        group_numbers = {issue["number"] for issue in group}
        branches = {entry.get("branch") for entry in running if set(entry.get("issues") or []) & group_numbers}
        if opened is not None and not any(closed_numbers(pull, slug) & group_numbers or pull.get("headRefName") in branches for pull in opened):
            drift.append(f"- **Drift:** {numbers(sorted(group_numbers))} is in progress with no open pull request (GitHub, label in progress and open pull requests; C84).")
    free = issues is not None and not supervisor.held_by_another(issues, set()) and not running
    if next_group and free and room:
        drift.append(f"- **Drift:** Ready group {numbers(n for n, _ in next_group)} has no session while the limit has room (open_steps.py next; ledger coordinator.json, limit).")
    for entry in entries:
        if entry.get("kind") == "supervise" and (entry.get("repo") or "").lower() == slug.lower() and entry.get("did") in MISSED:
            drift.append(f"- **Drift:** at {entry.get('at')} the start of {numbers(entry.get('issues') or [])} failed: {entry.get('error') or entry.get('why')} (journal, supervise).")
    lines += drift or ["- **Drift:** none found (GitHub; ledger coordinator.json; journal)."]

    # The plan usage overnight.
    turns, cost = per.get(slug.lower(), (0, 0.0))
    lines.append(f"- **Usage:** {turns} session turns since the previous start of day, {dollars(cost)} at API prices as the SDK counts them, not a charge on a subscription plan (journal, session turn).")
    return lines


def studio(moment, held, entries, per, hits):
    # The lines for the whole studio: the plan usage, the usage limit, the sessions against the limit and Artemis's service.
    turns, cost = sum(one[0] for one in per.values()), sum(one[1] for one in per.values())
    runs = [run for run in producer.store().runs(SPEC["runs_read"]) if (parse(run.get("at")) or moment) >= held["since"]]
    lines = ["# Studio", f"- **Usage:** {turns} session turns since the previous start of day, {dollars(cost)} at API prices as the SDK counts them, in every project, not a charge on a subscription plan (journal, session turn); Artemis's own runs: {len(runs)}, {dollars(sum(run.get('cost_usd') or 0 for run in runs))} at API prices; the status bar's figure is today's alone, since midnight (runs table)."]
    if hits:
        lines.append(f"- **Usage limit:** reached {len(hits)} {'time' if len(hits) == 1 else 'times'}; the last at {hits[-1].get('at')}: {hits[-1].get('text', '')[:200]} (journal, usage limit).")
    else:
        lines.append("- **Usage limit:** not reached (journal, usage limit).")
    limit = held.get("limit") or {}
    count = sum(1 for entry in held["started"] if entry.get("sdk") and entry.get("state", "running") == "running")
    hold = f"; every start is held until {limit['hold_until']}" if limit.get("hold_until") and (parse(limit["hold_until"]) or moment) > moment else ""
    lines.append(f"- **Sessions:** {count} of Artemis's sessions run, under a limit of {int(limit.get('value') or supervisor.SPEC['start_limit'])}{hold} (ledger coordinator.json, limit).")
    try:
        with open(producer.POLL, encoding="utf-8") as f:
            polled = parse(json.load(f).get("polled"))
    except (OSError, ValueError, AttributeError):
        polled = None
    if polled is None:
        lines.append("- **Drift:** Artemis's service has recorded no pass, so it starts no Ready work (poll.json; C29).")
    elif (moment - polled).total_seconds() > SPEC["poll_stale_minutes"] * 60:
        lines.append(f"- **Drift:** Artemis's service recorded no pass since {producer.stamp(polled)}, more than {SPEC['poll_stale_minutes']} minutes ago, so no Ready work started in that time (poll.json; C29).")
    else:
        lines.append(f"- **Service:** its last pass at {producer.stamp(polled)} (poll.json).")
    # JP's answers to sessions in the report's span, and those no decision log row files yet (C121; issue 75).
    from artemis import knowledge
    span = [one for one in producer.store().questions("answered") if (parse(one.get("answered")) or moment) >= held["since"] and producer_store.from_session(one["fact_key"])]
    answered = [one for one in span if one["choices"] != producer_store.PERMISSION and not producer_store.by_artemis(one)]
    left = [one for one in knowledge.unfiled() if one in answered]
    # The questions and requests Artemis answered itself, each with the ruling or the standard it answered from (JP, 2026-12-10, docs/DECISIONS.md:20; issue 153).
    settled = [one for one in span if producer_store.by_artemis(one)]
    if settled:
        lines.append(f"- **Answered by Artemis:** {len(settled)} of the sessions' questions and requests, none of which reached JP: " + "; ".join(f"question {one['id']} from {one['source']}" + (f", overturned by JP: {one['overturned']}" if one.get("overturned") else "") for one in settled) + " (questions table, source).")
    if answered:
        named = "; ".join(f"question {one['id']} ({one['why'].splitlines()[0]})" for one in left)
        lines.append(f"- **Rulings:** {len(answered) - len(left)} of JP's {len(answered)} answers to sessions are filed as decision log rows" + (f"; not yet filed: {named}" if left else "") + " (questions table, ruling; C121).")
    failed = [entry for entry in entries if entry.get("kind") == "coordinate_failed"]
    if failed:
        lines.append(f"- **Drift:** {len(failed)} {'pass' if len(failed) == 1 else 'passes'} of the supervisor failed; the last at {failed[-1].get('at')}: {failed[-1].get('error')} (journal, coordinate_failed).")
    return lines


def build(moment=None, repos=None, reader=None, ready=None):
    # The report as markdown, from the records alone. Returns the text; the journal records the build (T8).
    from studio_jobs import jobs
    moment = moment or producer.now()
    start, why = since(moment)
    reader, ready = reader or read, ready or supervisor.next_ready
    repos = supervisor.ordered(jobs.routine_repositories() if repos is None else repos)
    held = coordinator.read_ledger()
    held["since"], held["owner"] = start, owner_login()
    entries = journal_since(start)
    per, hits = usage(entries, {entry["session_id"]: (entry.get("repo") or "").lower() for entry in held["started"]})
    limit = held.get("limit") or {}
    count = sum(1 for entry in held["started"] if entry.get("sdk") and entry.get("state", "running") == "running")
    room = count < int(limit.get("value") or supervisor.SPEC["start_limit"]) and not (limit.get("hold_until") and (parse(limit["hold_until"]) or moment) > moment)
    out = ["# Morning report", f"Built at {producer.stamp(moment)} from the records alone, with no model run. It covers from {producer.stamp(start)}, {why}, to the time it was built.", ""]
    out += studio(moment, held, entries, per, hits) + [""]
    for repo in repos:
        slug = jobs.github_slug(repo)
        found = reader(slug, start) if slug else {}
        try:
            group = ready(repo, slug) if slug else []
        except Exception as error:  # 1 repository whose Ready group cannot be read leaves the rest of the report (issue 226).
            group = f"{type(error).__name__}: {error}"[:300]
        out += project(producer.project_of(repo), slug, found, group, held, entries, per, room, start) + [""]
    producer.journal([{"at": producer.stamp(), "kind": "report", "since": producer.stamp(start), "projects": len(repos)}])
    return "\n".join(out).rstrip("\n") + "\n"


def path():
    return producer.file(SPEC["file"])


def latest():
    # The newest report, as the service or the command wrote it; empty when none is written yet.
    try:
        with open(path(), encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


# The kinds of line of a project's section that say something changed or needs JP, each with the start of a line that says the opposite.
CHANGES = (("Merged", "merged", "- **Merged:** no pull request"), ("Found", "found", "- **Found:** no problem"), ("Blocked", "blocked", "- **Blocked:** nothing"), ("Drift", "drifted", "- **Drift:** none found"))


def summary(text):
    # The short summary the conversation opens with (issue 127): when the report was built and, per project, how many lines of it say something
    # merged, was found, is blocked or drifted, never the report's own lines; the report itself is the Report view. At most summary_chars.
    if not (text or "").strip():
        return "# What changed\nThe morning report is not written yet: the service writes it after its first pass."
    built = next((line for line in text.splitlines() if line.startswith("Built at ")), "")
    at = re.match(r"Built at (\S+)", built)
    counts, name = {}, None
    for line in text.splitlines():
        if line.startswith("# "):
            name = line[2:].strip()
            continue
        for label, word, nothing in CHANGES:
            if name and line.startswith(f"- **{label}:**") and not line.startswith(nothing) and "could not be read" not in line:
                counts.setdefault(name, {}).setdefault(word, 0)
                counts[name][word] += 1
    head = f"# What changed\nThe morning report of {at.group(1) if at else 'the last pass'}: "
    if not counts:
        return head + "nothing merged, was found, is blocked or drifted."
    totals = {word: sum(one.get(word, 0) for one in counts.values()) for _, word, _ in CHANGES}
    head += ", ".join(f"{count} {word}" for word, count in totals.items() if count) + f", in {len(counts)} {'part' if len(counts) == 1 else 'parts'} of the studio."
    lines = [head]
    for project, found in counts.items():
        line = f"- **{project}:** " + ", ".join(f"{count} {word}" for word, count in found.items())
        if len("\n".join(lines + [line, "- and more in the report."])) > SPEC["summary_chars"]:
            lines.append("- and more in the report.")
            break
        lines.append(line)
    return "\n".join(lines)


def make(**given):
    # Builds the report, writes it to report.md in the data folder, keeps it as its day's report, and returns it.
    text = build(**given)
    producer.write_atomic(path(), text)
    keep_day(text, given.get("moment"))
    return text


def days_folder():
    return producer.file(SPEC["days_folder"])


def keep_day(text, moment=None):
    # Keeps the report as the report of its day, the day's last build, and drops the days past the number kept, so the Report place lists the days
    # newest first (docs/WINDOW.md, Report).
    folder, day = days_folder(), (moment or producer.now()).date().isoformat()
    try:
        os.makedirs(folder, exist_ok=True)
        producer.write_atomic(os.path.join(folder, f"{day}.md"), text)
        dropped = days()[SPEC["days_kept"]:]
        for old in dropped:
            os.remove(os.path.join(folder, f"{old}.md"))
    except OSError as error:
        producer.journal([{"at": producer.stamp(), "kind": "report_keep_failed", "day": day, "error": str(error)}])
        raise
    producer.journal([{"at": producer.stamp(), "kind": "report kept", "day": day, "dropped": dropped}])


def days():
    # The days with a report kept, newest first, as ISO dates.
    try:
        names = os.listdir(days_folder())
    except OSError:
        return []
    return sorted((name[:-3] for name in names if re.fullmatch(r"\d{4}-\d{2}-\d{2}\.md", name)), reverse=True)


def listed_days():
    # The days the Report place lists, newest first: each day kept, and the day of the newest report when it was written by a build that kept
    # no day, as a release before issue 127 does (draft 4, Report).
    found = days()
    try:
        newest = datetime.datetime.fromtimestamp(os.path.getmtime(path())).date().isoformat()
    except OSError:
        return found
    return sorted(set(found) | {newest}, reverse=True)


def of_day(day):
    # The report kept for 1 day, or the newest report when the day has none kept; "" when none is written.
    if day and re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        try:
            with open(os.path.join(days_folder(), f"{day}.md"), encoding="utf-8") as f:
                return f.read()
        except OSError:
            pass
    return latest()


def refresh(moment=None, **given):
    # The service's rebuild after a pass, once the report is older than its rebuild interval; a build that fails is journaled and the service goes on.
    moment = moment or producer.now()
    try:
        age = moment.timestamp() - os.path.getmtime(path())
    except OSError:
        age = None
    if age is not None and age < SPEC["rebuild_minutes"] * 60:
        return False
    try:
        make(moment=moment, **given)
    except Exception as error:  # The report must not stop the service.
        producer.journal([{"at": producer.stamp(), "kind": "report_failed", "error": f"{type(error).__name__}: {error}"[:500]}])
        return False
    return True


def show():
    # The command `report`: builds the report, writes it and prints it, for the start of day to show.
    text = make()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    print(text, end="")
