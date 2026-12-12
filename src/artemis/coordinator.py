import datetime
import json
import os
import re
import subprocess
import threading
import uuid

# Usage: py -3.13 -m artemis start <owner>/<name> <issue title> <issue body> | start <owner>/<name> #<number> [#<number> ...]
# Artemis as JP's coordinator (StudioPolicy docs/DECISIONS.md:176 and :177; issues 109 and 110): after a group's pull request merges, Artemis alone
# starts the session for that repository's next group. This is the service delivery manager role of the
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
    return {**held, "seen": held.get("seen") or {}, "started": held.get("started") or []}


# Each read, change and write of the ledger in the service holds this lock, so 2 threads never write it from 2 copies (issue 163).
LEDGER = threading.RLock()


def write_ledger(held):
    # Writes the ledger, keeping each entry the file holds that held lacks: a supervisor pass writes the ledger it read at its start, and that
    # write dropped each session a start on JP's word recorded meanwhile, so its group stayed in progress with no session (issue 163: 7 sessions
    # on 2026-12-10, #173's among them). No entry is ever taken out of the ledger, so 1 missing from held is 1 written after it was read.
    with LEDGER:
        known = {entry.get("session_id") for entry in held.get("started") or []}
        kept = [entry for entry in read_ledger()["started"] if entry.get("session_id") not in known]
        if kept:
            held["started"] = list(held.get("started") or []) + kept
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


def check_title(slug, issues, text):
    # Raises ValueError unless the text is a title C129 sets for a session of this repository: `<Project>: #<issue> <issue title>` naming 1 of its issues, or `<Project>: Milestone <number> <milestone title>` (issue 3).
    name = project_name(slug) if slug else None
    found = re.fullmatch(r"(.+?): (?:#(\d+)|Milestone \d+) \S.*", text or "")
    if not found or (name and found.group(1) != name):
        raise ValueError(f"A session title is `{name or '<Project>'}: #<issue> <issue title>` or `{name or '<Project>'}: Milestone <number> <milestone title>` (C129).")
    if found.group(2) and issues and int(found.group(2)) not in issues:
        raise ValueError(f"The title names #{found.group(2)}, which is not an issue of this session ({', '.join('#' + str(n) for n in issues)}; C129).")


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
        "Stay on this group until its pull request merges or it is blocked (JP, 2026-12-10, Artemis docs/DECISIONS.md, compartments). "
        "A problem you find outside this group, or one that blocks it, you open at once with `open_steps.py open --hand-off` and do not fix here: Artemis starts it as its own session. "
        "When this group is blocked, end your turn with a line that starts `BLOCKED:` and names each issue that blocks it as `owner/repo#number`: Artemis resumes you once every one of them is closed. "
        "Start and propose no other session (C29)."
    )


def worktrees_folder():
    # The folder each worktree Artemis makes goes to, new or rebuilt: the one StudioOperations names, from the setting STUDIO_WORKTREES when it
    # is set, else the first company root's Worktrees folder (StudioPolicy issue 358; issue 186). An installed studio_jobs older than that
    # function gets the same folder from Artemis, so every start does not fail with AttributeError (issue 203).
    from studio_jobs import jobs
    if hasattr(jobs, "new_worktrees_folder"):
        return jobs.new_worktrees_folder()
    named = os.environ.get("STUDIO_WORKTREES", "").strip()
    return jobs.path(named) if named else os.path.join(jobs.path(jobs.COMPANY["roots"][0]), "Worktrees")


def worktrees_folders():
    # Every folder that holds worktrees: the one new worktrees go to, then each company root's Worktrees folder, from StudioOperations, or
    # from Artemis where the installed studio_jobs is older than that function (issues 186 and 203).
    from studio_jobs import jobs
    if hasattr(jobs, "worktrees_folders"):
        return jobs.worktrees_folders()
    return [worktrees_folder()] + [os.path.join(jobs.path(root), "Worktrees") for root in jobs.COMPANY["roots"]]


def worktree(repo, branch, place=None):
    # Makes the worktree the session works in, in the worktrees folder (place, else worktrees_folder()) as <Repository><Branch> in PascalCase (JP, 2026-12-09,
    # StudioPolicy docs/DECISIONS.md; issue 254), on a new branch cut from origin/working (C84), and returns its folder. A branch an earlier
    # start left is used again, where `worktree add -b` refused it on every pass (issue 111): a clean worktree left for it elsewhere is removed,
    # and git refuses one with uncommitted work, which then stays for its owner and fails the start; the branch is cut again from origin/working
    # when it holds no commits of its own and kept as it is when it does.
    from studio_jobs import jobs
    # The worktree made or used again, each leftover worktree removed, or the reason it could not be made, is journaled before the start goes on (issue 29).
    folder = os.path.join(place or worktrees_folder(), producer.project_of(repo) + "".join(w[:1].upper() + w[1:] for w in re.split(r"[^0-9A-Za-z]+", branch) if w))
    base = f"origin/{SPEC['base']}"
    try:
        jobs.git_ok(repo, "fetch", "--quiet", "origin", SPEC["base"])
        jobs.git_ok(repo, "worktree", "prune")
        held = [entry["worktree"] for entry in listed_worktrees(repo) if entry.get("branch") == f"refs/heads/{branch}"]
        if held and same_folder(held[0], folder):
            producer.journal([{"at": producer.stamp(), "kind": "worktree added", "repo": repo, "branch": branch, "folder": folder, "reused": True}])
            return folder
        for left in held:
            jobs.git_ok(repo, "worktree", "remove", left)
            producer.journal([{"at": producer.stamp(), "kind": "worktree removed", "repo": repo, "branch": branch, "folder": left}])
        if jobs.git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")[0] != 0:
            jobs.git_ok(repo, "worktree", "add", "-b", branch, folder, base)
        elif jobs.git(repo, "merge-base", "--is-ancestor", f"refs/heads/{branch}", base)[0] == 0:
            jobs.git_ok(repo, "worktree", "add", "-B", branch, folder, base)
        else:
            jobs.git_ok(repo, "worktree", "add", folder, branch)
    except Exception as error:
        producer.journal([{"at": producer.stamp(), "kind": "worktree_add_failed", "repo": repo, "branch": branch, "folder": folder, "error": f"{type(error).__name__}: {error}"[:500]}])
        raise
    producer.journal([{"at": producer.stamp(), "kind": "worktree added", "repo": repo, "branch": branch, "folder": folder}])
    return folder


def rebuild(slug, branch, gone, place=None):
    # Makes again the worktree of a session whose folder is gone, from its branch on GitHub, so its resume opens in it (issue 156: a resume in a
    # removed folder failed with WinError 267), under the gone folder's name in the worktrees folder (place, else worktrees_folder(); issue 186);
    # the session resumes there by its id, which the session program finds from any folder. Returns (the folder made, None), or (None, the reason it cannot
    # be made) for the item to be blocked on. A local branch that GitHub's holds is moved up to it; one with commits GitHub lacks is kept as it is,
    # so no commit is lost.
    from studio_jobs import jobs
    if not branch:
        return None, f"its folder {gone} is gone and its ledger entry names no branch"
    folder = os.path.join(place or worktrees_folder(), os.path.basename(os.path.normpath(gone)))
    try:
        repo = repository_of(slug)
        code, _ = jobs.git(repo, "ls-remote", "--exit-code", "--heads", "origin", branch)
        if code == 2:
            return None, f"its folder {gone} is gone and its branch {branch} is not on GitHub"
        if code:
            raise RuntimeError(f"git ls-remote exited {code}")
        remote = f"refs/remotes/origin/{branch}"
        jobs.git_ok(repo, "fetch", "--quiet", "origin", f"+refs/heads/{branch}:{remote}")
        jobs.git_ok(repo, "worktree", "prune")
        if jobs.git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")[0] != 0:
            jobs.git_ok(repo, "worktree", "add", "--track", "-b", branch, folder, remote)
        elif jobs.git(repo, "merge-base", "--is-ancestor", f"refs/heads/{branch}", remote)[0] == 0:
            jobs.git_ok(repo, "worktree", "add", "-B", branch, folder, remote)
        else:
            jobs.git_ok(repo, "worktree", "add", folder, branch)
    except Exception as error:
        producer.journal([{"at": producer.stamp(), "kind": "worktree_add_failed", "repo": slug, "branch": branch, "folder": folder, "error": f"{type(error).__name__}: {error}"[:500]}])
        return None, f"its folder {gone} is gone and could not be made again at {folder} from {branch}: {type(error).__name__}: {error}"[:500]
    producer.journal([{"at": producer.stamp(), "kind": "worktree added", "repo": slug, "branch": branch, "folder": folder, "rebuilt": True}])
    return folder, None


def listed_worktrees(repo):
    # The repository's worktrees as `git worktree list --porcelain` gives them: 1 dict per worktree, with its folder and its branch when it has one.
    from studio_jobs import jobs
    found = []
    for line in jobs.git_ok(repo, "worktree", "list", "--porcelain").splitlines():
        key, _, value = line.partition(" ")
        if key == "worktree":
            found.append({"worktree": value})
        elif found and key:
            found[-1][key] = value
    return found


def same_folder(one, other):
    # True when 2 paths name 1 folder, with case and slashes as Windows reads them.
    return os.path.normcase(os.path.realpath(one)) == os.path.normcase(os.path.realpath(other))


def launch(folder, name, session_id, prompt):
    # Opens the session in a terminal tab of its own, under the session id Artemis recorded. The terminal is a window on purpose; the flag keeps the call like every other.
    # The terminal it started, or the reason it could not, is journaled (issue 29).
    from studio_jobs import jobs
    args = [jobs.path(jobs.LOCAL["terminal"]), "-w", "new", "new-tab", "--title", name, "-d", folder, jobs.path(jobs.LOCAL["assistant"]), "--session-id", session_id, "--name", name, prompt]
    try:
        subprocess.Popen(args, close_fds=True, creationflags=NO_WINDOW)
    except OSError as error:
        producer.journal([{"at": producer.stamp(), "kind": "launch_failed", "session": session_id, "title": name, "folder": folder, "error": f"{type(error).__name__}: {error}"[:500]}])
        raise
    producer.journal([{"at": producer.stamp(), "kind": "launched", "session": session_id, "title": name, "folder": folder}])
    return args


def archived(slug):
    # Whether GitHub reports the repository as archived: True or False, or None when GitHub cannot be read, which decides nothing (issue 251).
    found = producer.gh_json("repo", "view", slug, "--json", "isArchived")
    return found.get("isArchived") if isinstance(found, dict) and isinstance(found.get("isArchived"), bool) else None


def archived_why(slug):
    return f"{slug} is archived on GitHub, which refuses every write to it, so Artemis starts no session for it (issue 251)"


def refuse_archived(slug, issues=()):
    # Raises, and journals as `start refused`, the start of a session for a repository GitHub reports as archived: GitHub refuses every push, pull
    # request, comment and close there, so its group can never reach a merged pull request (issue 251: a session started for group #1 of
    # FrappeStack, archived on 2026-12-11, could only end blocked).
    if archived(slug):
        why = f"Not started: {archived_why(slug)}."
        producer.journal([{"at": producer.stamp(), "kind": "start refused", "repo": slug, "issues": list(issues), "why": why}])
        raise RuntimeError(why)


def start(repo, slug, issues, opener=None):
    # Starts the session for 1 group: the worktree, the ledger entry under a new session id, written before the session exists, then the session itself.
    from studio_jobs import jobs
    refuse_archived(slug, [number for number, _ in issues])
    milestone = shared_milestone(slug, issues)
    name = title(slug, issues, milestone)
    branch = SPEC["branch"].format(issue=issues[0][0])
    folder = worktree(repo, branch)
    claim = subprocess.list2cmdline(claim_args(slug, [number for number, _ in issues]))
    return record_and_launch(slug, issues, name, folder, branch, brief(slug, issues, claim), opener)


def brief_claimed(slug, issues, work):
    # The first message of a session Artemis starts for a group already in progress that no session works (issue 163): the claim stands, so it
    # claims nothing, and it carries on from the branches and pull requests earlier sessions of the group left.
    listed = ", ".join(f"#{number}" for number, _ in issues)
    left = "; ".join(work) if work else "none"
    return (
        f"Artemis started this session for {slug}, group {listed}, which is already in progress (label `in progress`) and which no session works any more, as StudioPolicy docs/DECISIONS.md:177 sets. "
        f"The group's claim stands, so do not run `open_steps.py claim` for it (C28). Branches and pull requests earlier sessions of the group left: {left}; read them before you begin, and carry their work into this 1 group. "
        f"Read each issue with `gh issue view <number> --repo {slug}` and work the group in 1 pull request into working whose text closes each of its issues. "
        "Stay on this group until its pull request merges or it is blocked (JP, 2026-12-10, Artemis docs/DECISIONS.md, compartments). "
        "A problem you find outside this group, or one that blocks it, you open at once with `open_steps.py open --hand-off` and do not fix here: Artemis starts it as its own session. "
        "When this group is blocked, end your turn with a line that starts `BLOCKED:` and names each issue that blocks it as `owner/repo#number`: Artemis resumes you once 1 of them closes. "
        "Start and propose no other session (C29)."
    )


def work_left(slug, numbers):
    # The branches on GitHub that earlier sessions of these issues cut, each with its open pull request when it has one, as text for the brief (issue 163).
    branches = [SPEC["branch"].format(issue=number) for number in numbers]
    pulls = producer.gh_json("pr", "list", "--repo", slug, "--state", "open", "--limit", "100", "--json", "number,headRefName")
    by_head = {one["headRefName"]: one["number"] for one in pulls} if isinstance(pulls, list) else {}
    from studio_jobs import jobs
    try:
        code, out = jobs.git(repository_of(slug), "ls-remote", "--heads", "origin", *branches)
    except Exception:
        code, out = 1, ""
    remote = {line.rsplit("refs/heads/", 1)[-1].strip() for line in (out or "").splitlines() if "refs/heads/" in line} if code == 0 else set()
    return [f"{branch} (pull request #{by_head[branch]})" if branch in by_head else branch for branch in branches if branch in remote or branch in by_head]


def start_claimed(repo, slug, issues, milestone=None, opener=None):
    # Starts 1 session for a group already in progress that no session works (issue 163), titled as C129 sets, in the worktree of its first issue,
    # with the brief that keeps its claim (C28).
    refuse_archived(slug, [number for number, _ in issues])
    name = title(slug, issues, milestone)
    branch = SPEC["branch"].format(issue=issues[0][0])
    folder = worktree(repo, branch)
    # The entry is marked adopted, so a session that blocks on JP's word is left for him and not started again on the next pass.
    return record_and_launch(slug, issues, name, folder, branch, brief_claimed(slug, issues, work_left(slug, [number for number, _ in issues])), opener, {"adopted": True})


def claim_args(slug, numbers):
    # The claim of StudioPolicy's installed open steps program for these issues (C28).
    from studio_jobs import jobs
    return ["py", "-3.13", jobs.open_steps_script(), "claim", "--repo", slug, "--issue", *[str(number) for number in numbers]]


def claim_issues(slug, numbers, folder):
    # Claims the issues with the open steps program from the worktree the work starts in (C28), and journals the claim, or its failure before it raises (issue 29).
    named = ", ".join(f"#{number}" for number in numbers)
    try:
        code, out = run_text(claim_args(slug, numbers), cwd=folder)
        if code or not out.startswith("Claimed"):
            raise RuntimeError(f"the claim of {named} failed: {out[-300:]}")
    except Exception as error:
        producer.journal([{"at": producer.stamp(), "kind": "claim_failed", "repo": slug, "issues": list(numbers), "folder": folder, "error": f"{type(error).__name__}: {error}"[:500]}])
        raise
    producer.journal([{"at": producer.stamp(), "kind": "claim", "repo": slug, "issues": list(numbers), "folder": folder}])


def cleaned(slug, lines):
    # Journals each worktree and branch the open steps program's `next` removed or kept in the repository's checkout, as its cleanup lines name them (C29), since that run changes the checkout (issue 29); returns those lines.
    notes = [line.strip() for line in lines or [] if line.strip().startswith("cleanup:")]
    if notes:
        producer.journal([{"at": producer.stamp(), "kind": "cleanup", "repo": slug, "notes": notes}])
    return notes


# The opener the service sets at its start: Artemis's own sessions, run through the Agent SDK in its window, in place of a terminal tab (JP, 2026-12-09, StudioPolicy docs/DECISIONS.md:220; issue 69). A program with no service, such as a test, leaves it unset.
OPENER = None


def holder(slug, numbers, held):
    # The title of a running session that already holds 1 of these issues of the repository, or None (issue 212): a session the ledger records
    # under the repository in any case of its name whose session Artemis runs or a live process of the session program runs, or a live process
    # whose title names 1 of them as C129 titles a session.
    from artemis import sessions, supervisor
    wanted, live, keeper = set(numbers), sessions.processes(), sessions.RUNNING
    for entry in held["started"]:
        if (entry.get("repo") or "").lower() != slug.lower() or not wanted & set(entry.get("issues") or []) or entry.get("state") in ("archived", "done"):
            continue
        session = keeper.live.get(entry.get("session_id")) if keeper else None
        if getattr(session, "state", None) in supervisor.ACTIVE or entry.get("session_id") in live:
            return entry.get("title") or entry.get("session_id")
    names = sessions.live_names()
    if not names:
        return None
    heads = [f"{project_name(slug)}: #{number} ".lower() for number in wanted]
    return next((name for name in names if any((name + " ").lower().startswith(head) for head in heads)), None)


def record_and_launch(slug, issues, name, folder, branch, prompt, opener=None, more=None):
    # Records the session in the ledger under a new session id, written before the session exists, then opens it.
    # A session run in Artemis's window through the Agent SDK is marked, so the supervisor resumes it after a restart (issue 88).
    entry = {"session_id": str(uuid.uuid4()), "repo": slug, "issues": [number for number, _ in issues], "title": name, "folder": folder, "branch": branch, "at": producer.stamp(), "sdk": bool(opener or OPENER), "state": "running", **(more or {})}
    # Every start, on JP's word or in the supervisor's pass, is journaled once its session opens, and a start that fails is journaled before it raises (issue 29).
    with LEDGER:
        held = read_ledger()
        # A start whose issue a running session holds is refused, so 2 sessions never work 1 group in 1 worktree (issue 212).
        holding = holder(slug, entry["issues"], held)
        if holding:
            why = f"Not started: {', '.join('#' + str(n) for n in entry['issues'])} of {slug} is held by the session {holding}, which runs, and 1 session works a group (C27, C28)."
            producer.journal([{"at": producer.stamp(), "kind": "start refused", "repo": slug, "issues": entry["issues"], "title": name, "why": why}])
            raise RuntimeError(why)
        held["started"].append(entry)
        write_ledger(held)
    try:
        (opener or OPENER or launch)(folder, name, entry["session_id"], prompt)
    except Exception as error:
        producer.journal([{"at": producer.stamp(), "kind": "start_failed", "session_id": entry["session_id"], "repo": slug, "issues": entry["issues"], "error": f"{type(error).__name__}: {error}"[:500]}])
        raise
    producer.journal([{"at": producer.stamp(), "kind": "start", **entry}])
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
    # Opens the issue on GitHub and returns its number; the issue opened, or the failure, is journaled before it returns or raises (issue 29).
    try:
        code, out = run_text(["gh", "issue", "create", "--repo", slug, "--title", title, "--body-file", "-"], data=body)
        found = re.search(r"/issues/(\d+)\s*$", out)
        if code or not found:
            raise RuntimeError(f"gh issue create exited {code}: {out[-300:]}")
    except Exception as error:
        producer.journal([{"at": producer.stamp(), "kind": "issue_open_failed", "repo": slug, "title": title, "error": f"{type(error).__name__}: {error}"[:500]}])
        raise
    number = int(found.group(1))
    producer.journal([{"at": producer.stamp(), "kind": "issue opened", "repo": slug, "issue": number, "title": title, "by": "gh issue create"}])
    return number


def close_issue(slug, number, why):
    # Closes an issue whose session could not start, so nothing waits with no owner (C130), and journals the close or its failure (issue 29); returns whether GitHub closed it.
    try:
        code, out = run_text(["gh", "issue", "close", str(number), "--repo", slug, "--reason", "not planned", "--comment", why])
    except Exception as error:
        producer.journal([{"at": producer.stamp(), "kind": "issue_close_failed", "repo": slug, "issue": number, "error": f"{type(error).__name__}: {error}"[:500]}])
        raise
    if code:
        producer.journal([{"at": producer.stamp(), "kind": "issue_close_failed", "repo": slug, "issue": number, "error": f"gh issue close exited {code}: {out[-300:]}"}])
        return False
    producer.journal([{"at": producer.stamp(), "kind": "issue closed", "repo": slug, "issue": number, "why": why}])
    return True


def new_issue_allowed(slug, issue_title, body, steps=None):
    # Raises the reason a new issue may not be opened and started, before anything reaches GitHub: its text names the assistant, the repository
    # is not one Artemis knows, a group of it is in progress (C27) or it has no name in the session titles list (C129). A start is checked when
    # it is asked and again when the queue runs it (issue 217).
    from studio_jobs import jobs
    named = re.compile(r"\b" + re.escape(producer.assistant()) + r"\b", re.I)
    if named.search(issue_title) or named.search(body):
        raise ValueError("Text sent to GitHub names no assistant (working agreement, section 7).")
    repository_of(slug)
    refuse_archived(slug)
    found = (steps or jobs.open_steps)(slug)
    cleaned(slug, found.get("next"))
    if found.get("error") or found.get("progress"):
        raise RuntimeError(f"Not started: {found.get('error') or 'a group of ' + slug + ' is in progress'}, and 1 group is in progress per repository (C27).")
    title(slug, [(0, issue_title)])


def open_and_start(slug, issue_title, body, opener=None, steps=None):
    # Opens the issue, then its worktree, its claim and its session, as 1 command; an issue whose worktree or claim fails is closed again and the reason raised.
    new_issue_allowed(slug, issue_title, body, steps)
    repo = repository_of(slug)
    number = open_issue(slug, issue_title, body)
    issues = [(number, issue_title)]
    branch = SPEC["branch"].format(issue=number)
    try:
        folder = worktree(repo, branch)
        claim_issues(slug, [number], folder)
    except Exception as error:
        close_issue(slug, number, f"Closed: its session could not start ({error}).")
        raise
    prompt = (
        f"Artemis opened #{number} of {slug} on JP's word and claimed it from this worktree, as C29 and C130 set. "
        f"Read it with `gh issue view {number} --repo {slug}` and work it in 1 pull request into working whose text closes it. "
        "Start and propose no other session (C29)."
    )
    return record_and_launch(slug, issues, title(slug, issues), folder, branch, prompt, opener)


def group_pattern():
    # The milestone title that marks a group, as StudioPolicy's installed open steps settings set it for `open_steps.py claim` (C28), with any number in it.
    from studio_jobs import jobs
    with open(os.path.join(os.path.dirname(jobs.HOOKS), *jobs.CONFIG["open_steps"]["config"].split("/")), encoding="utf-8") as held:
        marked = json.load(held)["group_milestone"]
    return re.compile(re.escape(marked).replace(re.escape("{number}"), r"\d+"))


def group_milestone(held):
    # The issue's milestone when it marks a group, or None.
    milestone = held.get("milestone") or {}
    return milestone if group_pattern().fullmatch(milestone.get("title") or "") else None


def number_of(milestone):
    # A milestone as the session titles name it: its number, then its title.
    return f"{milestone['number']} {milestone['title']}"


def labels_of(held):
    # An issue's label names, in lower case.
    return [label.get("name", "").lower() for label in held.get("labels", [])]


def milestone_issues(slug, name):
    # The open issues under the milestone of this title, with what start_existing reads of each; none when GitHub could not be read.
    held = producer.gh_json("issue", "list", "--repo", slug, "--milestone", name, "--state", "open", "--limit", "100", "--json", "number,title,state,labels,milestone")
    return held if isinstance(held, list) else []


def start_existing(slug, numbers, opener=None, steps=None, viewer=None, lister=None):
    # Starts the session for issues that already exist and that JP named, once existing_issues allows it, and the session claims them at once from its worktree (C28), as the next group's session does.
    issues = existing_issues(slug, numbers, steps, viewer, lister)
    return start(repository_of(slug), slug, [(number, name) for number, name, _ in issues], opener)


def existing_issues(slug, numbers, steps=None, viewer=None, lister=None):
    # The issues a start of existing issues starts, as (number, title, labels), or the reason it may not, raised: each must be open and decided "do", none may be in progress already or held by a session Artemis started (C28; issue 146), a group milestone's issues start as 1 session for the whole group (C27, C129; issue 146), and no group of the repository may be in progress (C27) unless every issue carries the label found, as open_steps.py claim allows (C28; issue 82). A start is checked when it is asked and again when the queue runs it (issue 217).
    from studio_jobs import jobs
    refuse_archived(slug, numbers)
    found = (steps or jobs.open_steps)(slug)
    cleaned(slug, found.get("next"))
    if found.get("error"):
        raise RuntimeError(f"Not started: {found['error']}.")
    listed = {}
    for number in dict.fromkeys(numbers):
        held = (viewer or (lambda n: producer.gh_json("issue", "view", str(n), "--repo", slug, "--json", "number,title,state,labels,milestone")))(number)
        if not isinstance(held, dict) or held.get("state") != "OPEN":
            raise RuntimeError(f"Not started: #{number} of {slug} is not an open issue.")
        listed[number] = held
    # A group held under 1 milestone is started as 1 session for the whole group, never as 1 session per issue of it (C27, C129; issue 146).
    marked = {(one["number"], one["title"]) for one in map(group_milestone, listed.values()) if one}
    if len(marked) > 1:
        raise RuntimeError(f"Not started: the issues named are under {len(marked)} group milestones ({', '.join(f'{number} {name}' for number, name in sorted(marked))}), and 1 session fixes 1 group (C27).")
    members = []
    if marked:
        number, name = marked.pop()
        members = (lister or milestone_issues)(slug, name)
        if not members:
            raise RuntimeError(f"Not started: the issues of milestone {number} {name} of {slug} could not be read.")
        listed.update({one["number"]: one for one in members if one["number"] not in listed})
    group = ", ".join(f"#{number}" for number in sorted(listed))
    # An issue already in progress is a group that was claimed once, by the session that works it, so no second session starts for it (C28; issue 146).
    for number in sorted(listed):
        if "in progress" in labels_of(listed[number]):
            holder = f"the group under milestone {number_of(group_milestone(listed[number]))}" if group_milestone(listed[number]) else f"the group #{number}"
            raise RuntimeError(f"Not started: #{number} of {slug} is already in progress in {holder} ({group}), and a group is claimed once, by the session that works it (C28). When no session holds it, Artemis's next pass gives it 1 session under that claim (issue 163).")
    for entry in read_ledger()["started"]:
        shared = sorted(set(entry.get("issues", [])) & set(listed))
        # The ledger records a repository's name in the case the start used, so they are compared in any case (issue 212: #116 started again
        # under orrerium-studios/Artemis beside the session recorded under orrerium-studios/artemis).
        if (entry.get("repo") or "").lower() == slug.lower() and entry.get("state", "running") in ("running", "blocked") and shared:
            raise RuntimeError(f"Not started: #{shared[0]} of {slug} is held by the session {entry.get('title')} that Artemis started at {entry.get('at')}, and a group is claimed once, by the session that works it (C28).")
    issues, all_found = [], True
    for number in sorted(listed):
        labels = labels_of(listed[number])
        if "do" not in labels:
            raise RuntimeError(f"Not started: #{number} of {slug} is not decided \"do\" (C130).")
        all_found = all_found and "found" in labels
        issues.append((number, listed[number]["title"], labels))
    if found.get("progress") and not all_found:
        raise RuntimeError(f"Not started: a group of {slug} is in progress, and 1 group is in progress per repository unless every issue named carries the label found (C27, C28).")
    title(slug, [(number, name) for number, name, _ in issues])  # A repository with no name in the session titles list stops here, before anything changes (C129).
    return issues
