import datetime
import json
import os
import re
import subprocess
import uuid

# Usage: py -3.13 -m artemis coordinate | start <owner>/<name> <issue title> <issue body> | message <session id> <text>
# Artemis as JP's coordinator (StudioPolicy docs/DECISIONS.md:176 and :177; issues 109 and 110): after a group's pull request merges, Artemis alone
# starts the session for that repository's next group, and it can message a working session. This is the service delivery manager role of the
# Kanban Method (Anderson, Kanban, 2010): one role pulls the next item when capacity frees. Every recommendation Artemis gives names, in the same
# sentence, the industry standard it comes from and the decision log row it rests on (C16); `refused` names each one that does not.
from artemis import producer

SPEC = producer.AUDIT["coordinator"]
NO_WINDOW = producer.NO_WINDOW


def ledger_path():
    # The file that records every session Artemis started, by session id. StudioPolicy's guard reads it to tell a session Artemis started from any other.
    return producer.file(SPEC["ledger"])


def read_ledger():
    try:
        with open(ledger_path(), encoding="utf-8") as f:
            held = json.load(f)
    except (OSError, ValueError):
        held = {}
    return {"seen": held.get("seen") or {}, "started": held.get("started") or []}


def write_ledger(held):
    producer.write_atomic(ledger_path(), json.dumps(held, indent=1, ensure_ascii=False) + "\n")


# The check of issue 110: a sentence that recommends must name an industry standard and a decision log row.
def _patterns(key):
    return [re.compile(one, re.I if key == "recommends" else 0) for one in SPEC["recommendation"][key]]


def sentences(text):
    # Splits text into sentences, line by line, so a list item is never joined to the next one; a list mark or a heading mark is not part of a sentence.
    found = []
    for line in text.splitlines():
        line = re.sub(r"^\s*([-*+]|\d+\.|#+)\s+", "", line)
        found += [part.strip() for part in re.split(r"(?<=[.!?])\s+(?=[A-Z`*(\"])", line) if part.strip()]
    return found


def unquoted(sentence):
    # The sentence without the words it quotes, so JP's own "(Recommended)" in a quote is not read as Artemis recommending.
    return re.sub(r"\"[^\"]*\"|“[^”]*”", "", sentence)


def refused(text):
    # Every sentence of the text that recommends and does not name, in that same sentence, both an industry standard and a decision log row.
    out = []
    for sentence in sentences(text):
        bare = unquoted(sentence)
        if not any(one.search(bare) for one in _patterns("recommends")):
            continue
        has_standard = any(one.search(sentence) for one in _patterns("standard"))
        has_row = any(one.search(sentence) for one in _patterns("row"))
        if not (has_standard and has_row):
            out.append(sentence)
    return out


def strip_refused(text):
    # The text with each refused sentence taken out, and the sentences taken out. A line left with nothing but its list mark goes too.
    gone = refused(text)
    kept = []
    for line in text.splitlines():
        for sentence in gone:
            line = line.replace(sentence, "")
        if gone and re.fullmatch(r"\s*([-*]|\d+\.)?\s*(What I would do:)?\s*", line) and line.strip():
            continue
        kept.append(line.rstrip() if gone else line)
    return "\n".join(kept), gone


# The coordinator role of issue 109.
def project_name(slug):
    # The name a session of the repository is titled by: the first name StudioPolicy's hooks/session_titles.json lists for it (C129).
    from studio_jobs import jobs
    with open(os.path.join(os.path.dirname(jobs.HOOKS), *SPEC["titles"].split("/")), encoding="utf-8") as f:
        projects = json.load(f)["projects"]
    name = slug.split("/", 1)[-1].lower()
    for key, names in projects.items():
        if key.lower() == name:
            return names[0]
    raise RuntimeError(f"{slug} has no entry in {SPEC['titles']}, so no session of it can be titled (C129)")


def next_group(lines):
    # The issues `open_steps.py next` prints as the next group, as (number, title), from its lines; none when it printed `next: none`.
    if not lines or not lines[0].startswith("next: #"):
        return []
    return [(int(found.group(1)), found.group(2).strip()) for line in lines[1:] for found in [re.match(r"\s*#(\d+)\s+(.*)", line)] if found]


def shared_milestone(slug, issues):
    # The milestone every issue of the group is under, as (number, title), or None.
    seen = set()
    for number, _ in issues:
        held = producer.gh_json("issue", "view", str(number), "--repo", slug, "--json", "milestone")
        milestone = held.get("milestone") if isinstance(held, dict) else None
        seen.add((milestone["number"], milestone["title"]) if milestone else None)
    return seen.pop() if len(seen) == 1 else None


def title(slug, issues, milestone=None):
    # The session's title as C129 sets it: `<Project>: Milestone <number> <title>` for a group under 1 milestone, else `<Project>: #<issue> <issue title>` for its first issue.
    name = project_name(slug)
    if milestone and len(issues) > 1:
        return f"{name}: Milestone {milestone[0]} {milestone[1]}"
    return f"{name}: #{issues[0][0]} {issues[0][1]}"


def brief(slug, issues, claim):
    # The first message of the session Artemis starts: what it is, the claim it runs at once (C28) and how its work lands.
    listed = ", ".join(f"#{number}" for number, _ in issues)
    return (
        f"Artemis started this session for {slug}, group {listed}, as StudioPolicy docs/DECISIONS.md:177 sets. "
        f"Claim the group at once from this worktree, before any other step: `{claim}`. "
        f"Then read each issue with `gh issue view <number> --repo {slug}` and work the group in 1 pull request into working whose text closes each of its issues. "
        "Start and propose no other session (C29)."
    )


def worktree(repo, branch):
    # Makes the worktree the session works in, in the studio's Worktrees folder as <Repository><Branch> in PascalCase (JP, 2026-12-09,
    # StudioPolicy docs/DECISIONS.md; issue 254), on a new branch cut from origin/working (C84), and returns its folder.
    from studio_jobs import jobs
    folder = os.path.join(jobs.path(jobs.COMPANY["roots"][0]), "Worktrees", os.path.basename(os.path.normpath(repo)) + "".join(w[:1].upper() + w[1:] for w in re.split(r"[^0-9A-Za-z]+", branch) if w))
    jobs.git_ok(repo, "fetch", "--quiet", "origin", SPEC["base"])
    jobs.git_ok(repo, "worktree", "add", "-b", branch, folder, f"origin/{SPEC['base']}")
    return folder


def launch(folder, name, session_id, prompt):
    # Opens the session in a terminal tab of its own, under the session id Artemis recorded. The terminal is a window on purpose; the flag keeps the call like every other.
    from studio_jobs import jobs
    args = [jobs.path(jobs.LOCAL["terminal"]), "-w", "new", "new-tab", "--title", name, "-d", folder, jobs.path(jobs.LOCAL["assistant"]), "--session-id", session_id, "--name", name, prompt]
    subprocess.Popen(args, close_fds=True, creationflags=NO_WINDOW)
    return args


def start(repo, slug, issues, opener=None):
    # Starts the session for 1 group: the worktree, the ledger entry under a new session id, written before the session exists, then the session itself.
    from studio_jobs import jobs
    milestone = shared_milestone(slug, issues)
    name = title(slug, issues, milestone)
    branch = SPEC["branch"].format(issue=issues[0][0])
    folder = worktree(repo, branch)
    claim = subprocess.list2cmdline(claim_args(slug, [number for number, _ in issues]))
    return record_and_launch(slug, issues, name, folder, branch, brief(slug, issues, claim), opener)


def claim_args(slug, numbers):
    # The claim of StudioPolicy's installed open steps program for these issues (C28).
    from studio_jobs import jobs
    return ["py", "-3.13", jobs.open_steps_script(), "claim", "--repo", slug, "--issue", *[str(number) for number in numbers]]


# The opener the service sets at its start: Artemis's own sessions, run through the Agent SDK in its window, in place of a terminal tab (JP, 2026-12-09, StudioPolicy docs/DECISIONS.md:220; issue 69). A program with no service, such as a test, leaves it unset.
OPENER = None


def record_and_launch(slug, issues, name, folder, branch, prompt, opener=None):
    # Records the session in the ledger under a new session id, written before the session exists, then opens it.
    entry = {"session_id": str(uuid.uuid4()), "repo": slug, "issues": [number for number, _ in issues], "title": name, "folder": folder, "branch": branch, "at": producer.stamp()}
    held = read_ledger()
    held["started"].append(entry)
    write_ledger(held)
    (opener or OPENER or launch)(folder, name, entry["session_id"], prompt)
    return entry


# The start on JP's word in the chat (issue 113): 1 command opens the issue for a piece of work, cuts its worktree, claims the issue from that
# worktree at once and opens the session, titled as C129 sets (C29, C130). This is the same pull of the Kanban Method as `coordinate`, with JP's
# word in place of a merge as the signal (Anderson, Kanban, 2010).
def repository_of(slug):
    # The checkout of a GitHub repository among those the routine covers.
    from studio_jobs import jobs
    for repo in jobs.routine_repositories():
        if jobs.github_slug(repo) == slug.lower():
            return repo
    raise RuntimeError(f"{slug} is not a repository the routine covers, so Artemis starts no session for it (C101)")


def run_text(args, cwd=None, data=None):
    # 1 command's exit code and its output, stdout then stderr, with no console window.
    done = subprocess.run(args, cwd=cwd, input=data, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, creationflags=NO_WINDOW)
    return done.returncode, (done.stdout + done.stderr).strip()


def open_issue(slug, title, body):
    # Opens the issue on GitHub and returns its number.
    code, out = run_text(["gh", "issue", "create", "--repo", slug, "--title", title, "--body-file", "-"], data=body)
    found = re.search(r"/issues/(\d+)\s*$", out)
    if code or not found:
        raise RuntimeError(f"gh issue create exited {code}: {out[-300:]}")
    return int(found.group(1))


def close_issue(slug, number, why):
    # Closes an issue whose session could not start, so nothing waits with no owner (C130).
    run_text(["gh", "issue", "close", str(number), "--repo", slug, "--reason", "not planned", "--comment", why])


def open_and_start(slug, issue_title, body, opener=None, steps=None):
    # Opens the issue, then its worktree, its claim and its session, as 1 command; an issue whose worktree or claim fails is closed again and the reason raised.
    from studio_jobs import jobs
    named = re.compile(r"\b" + re.escape(producer.assistant()) + r"\b", re.I)
    if named.search(issue_title) or named.search(body):
        raise ValueError("Text sent to GitHub names no assistant (working agreement, section 7).")
    repo = repository_of(slug)
    found = (steps or jobs.open_steps)(slug)
    if found.get("error") or found.get("progress"):
        raise RuntimeError(f"Not started: {found.get('error') or 'a group of ' + slug + ' is in progress'}, and 1 group is in progress per repository (C27).")
    issues = [(0, issue_title)]
    title(slug, issues)  # A repository with no name in the session titles list stops here, before anything reaches GitHub (C129).
    number = open_issue(slug, issue_title, body)
    issues = [(number, issue_title)]
    branch = SPEC["branch"].format(issue=number)
    try:
        folder = worktree(repo, branch)
        code, out = run_text(claim_args(slug, [number]), cwd=folder)
        if code or not out.startswith("Claimed"):
            raise RuntimeError(f"the claim of #{number} failed: {out[-300:]}")
    except Exception as error:
        close_issue(slug, number, f"Closed: its session could not start ({error}).")
        raise
    prompt = (
        f"Artemis opened #{number} of {slug} on JP's word and claimed it from this worktree, as C29 and C130 set. "
        f"Read it with `gh issue view {number} --repo {slug}` and work it in 1 pull request into working whose text closes it. "
        "Start and propose no other session (C29)."
    )
    entry = record_and_launch(slug, issues, title(slug, issues), folder, branch, prompt, opener)
    producer.journal([{"at": producer.stamp(), "kind": "start", **entry}])
    return entry


def start_existing(slug, numbers, opener=None, steps=None, viewer=None):
    # Starts the session for issues that already exist and that JP named: each must be open and decided "do", no group of the repository may be in progress (C27) unless every issue carries the label found, as open_steps.py claim allows (C28; issue 82), and the session claims them at once from its worktree (C28), as the next group's session does.
    from studio_jobs import jobs
    found = (steps or jobs.open_steps)(slug)
    if found.get("error"):
        raise RuntimeError(f"Not started: {found['error']}.")
    issues, all_found = [], True
    for number in numbers:
        held = (viewer or (lambda n: producer.gh_json("issue", "view", str(n), "--repo", slug, "--json", "number,title,state,labels")))(number)
        if not isinstance(held, dict) or held.get("state") != "OPEN":
            raise RuntimeError(f"Not started: #{number} of {slug} is not an open issue.")
        labels = [label.get("name", "").lower() for label in held.get("labels", [])]
        if "do" not in labels:
            raise RuntimeError(f"Not started: #{number} of {slug} is not decided \"do\" (C130).")
        all_found = all_found and "found" in labels
        issues.append((number, held["title"]))
    if found.get("progress") and not all_found:
        raise RuntimeError(f"Not started: a group of {slug} is in progress, and 1 group is in progress per repository unless every issue named carries the label found (C27, C28).")
    title(slug, issues)  # A repository with no name in the session titles list stops here, before anything changes (C129).
    entry = start(repository_of(slug), slug, issues, opener)
    producer.journal([{"at": producer.stamp(), "kind": "start", **entry}])
    return entry


def merged_groups(slug, since):
    # The pull requests into the development line merged after `since` that closed at least 1 issue: the end of a group (C27).
    found = producer.gh_json("pr", "list", "--repo", slug, "--state", "merged", "--base", SPEC["base"], "--limit", str(SPEC["merged_limit"]), "--json", "number,mergedAt,closingIssuesReferences")
    return [pull for pull in found if pull.get("mergedAt", "") > since and pull.get("closingIssuesReferences")]


def coordinate(repos=None, steps=None, opener=None):
    # 1 look over the repositories the routine covers. A repository seen for the first time is only marked, so no group merged before Artemis watched starts a session. After a group's merge, Artemis reads `open_steps.py next` and starts the session for the group it prints, once per group.
    from studio_jobs import jobs
    held = read_ledger()
    steps = steps or jobs.open_steps
    done = []
    for repo in jobs.routine_repositories() if repos is None else repos:
        slug = jobs.github_slug(repo)
        if not slug:
            continue
        since = held["seen"].get(slug)
        if not since:
            held["seen"][slug] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            continue
        merged = merged_groups(slug, since)
        if not merged:
            continue
        held["seen"][slug] = max(pull["mergedAt"] for pull in merged)
        write_ledger(held)
        found = steps(slug)
        issues = [] if found.get("error") or found.get("progress") else next_group(found.get("next") or [])
        numbers = [number for number, _ in issues]
        if not issues or any(entry["repo"] == slug and entry["issues"] == numbers for entry in held["started"]):
            done.append({"repo": slug, "merged": [pull["number"] for pull in merged], "started": None, "why": found.get("error") or ("in progress" if found.get("progress") else "no group waiting or already started")})
            continue
        entry = start(repo, slug, issues, opener)
        held = read_ledger()
        done.append({"repo": slug, "merged": [pull["number"] for pull in merged], "started": entry})
    write_ledger(held)
    if done:
        producer.journal([{"at": producer.stamp(), "kind": "coordinate", **one} for one in done])
    return done


def message(session_id, text):
    # Queues a message to a working session, delivered when its turn next ends. A message with a recommendation that names no industry standard and no decision log row is refused whole (issue 110).
    gone = refused(text)
    if gone:
        raise ValueError("refused: each recommendation names its industry standard and its decision log row in the same sentence (C16): " + " | ".join(gone))
    inbox = producer.load("inbox", {})
    inbox.setdefault(session_id, []).append({"at": producer.stamp(), "text": text})
    producer.save("inbox", inbox)
    producer.journal([{"at": producer.stamp(), "kind": "message", "session_id": session_id, "text": text}])
    return len(inbox[session_id])


def deliver(session_id):
    # The messages waiting for a session, taken out of the inbox, as the text its Stop hook hands back; "" when none waits.
    inbox = producer.load("inbox", {})
    waiting = inbox.pop(session_id, []) if session_id else []
    if not waiting:
        return ""
    producer.save("inbox", inbox)
    return "\n\n".join(f"Message from Artemis, {one['at']}: {one['text']}" for one in waiting)
