# Artemis's forward planning (docs/PLAN.md, part 6; issue 91): once a night, at the hour of its nightly look and before the overnight work, it
# compares each active project's goal, Definition of Done and plan with its open issues and opens an issue for each gap (T6). A defect, and a fix
# that follows a named industry standard, goes to the Ready queue handed off for Artemis to start; every other gap waits for JP's "do", "later" or
# "won't do" (JP, 2026-12-10, docs/DECISIONS.md, new work Artemis finds; StudioPolicy docs/DECISIONS.md:200). The model reads the records; the
# program opens the issues, so every issue it opens is journaled (issue 29).
import datetime
import json
import os
import re
import threading

from artemis import coordinator, producer

SPEC = producer.AUDIT["planner"]
# The name the issues it opens give as the one that found the gap (C130: --found-by takes a session's title, or another name when it has none).
FINDER = "Artemis forward planning"
KINDS = ("defect", "standard", "feature")
DASHES = re.compile("[\u2013\u2014]")
RUNNING = threading.Lock()


def records(repo):
    # The project's own statement of its goal and plan: each file the settings list that the checkout holds, cut to the settings' length.
    found = []
    for name in SPEC["files"]:
        # {RULES} stands for the project's rules file, named after the assistant, which the settings do not spell out.
        name = name.replace("{RULES}", producer.assistant().upper() + ".md")
        path = os.path.join(repo, *name.split("/"))
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read(SPEC["file_chars"] + 1)
        except OSError:
            continue
        cut = "\n[cut at the length the settings allow]" if len(text) > SPEC["file_chars"] else ""
        found.append(f"### {name}\n{text[:SPEC['file_chars']]}{cut}")
    return found


def issue_lines(slug, state):
    # The repository's issues in this state as 1 line each: number, title and labels.
    held = producer.gh_json("issue", "list", "--repo", slug, "--state", state, "--limit", str(SPEC["issue_limit"]), "--json", "number,title,labels")
    if not isinstance(held, list):
        return None
    return [f"#{one['number']} {one['title']} [{', '.join(label.get('name', '') for label in one.get('labels') or [])}]" for one in held]


def prompt(slug, repo, files, open_lines, closed_lines):
    return "\n".join([
        f"Forward planning for {slug}, whose checkout is {repo}. Compare the project's goal, Definition of Done, roadmap and plan below with its open issues, and name each gap: "
        "work the goal or the Definition of Done needs that no open issue covers, a defect the records show that no issue covers, or a step of the plan that has no issue. "
        "You may read more files of the checkout. Name no gap an open issue covers, none an issue below closed or decided, and nothing the records do not support; "
        "every gap cites the file and the words of the record it comes from.",
        "Answer with only 1 JSON array, no other text. Each item: {\"title\": the issue title, 1 sentence that states the problem, "
        "\"problem\": what is missing and the record that shows it, \"done_when\": what is true once it is done, "
        "\"kind\": \"defect\" for something broken, \"standard\" for a fix an industry standard prescribes, \"feature\" for anything else, "
        "\"standard\": the industry standard by name for kind standard, else \"\"}. Answer [] when there is no gap. "
        "Use no em dash or en dash, exact numbers only, and do not name the assistant or its maker.",
        "## The project's records", *files,
        "## Open issues", *(open_lines or ["none"]),
        "## Issues closed or decided lately", *(closed_lines or ["none"]),
    ])


def gaps(text):
    # The gaps of the model's answer, each checked; an answer that holds no JSON array gives none.
    found = re.search(r"\[.*\]", text or "", re.S)
    try:
        items = json.loads(found.group(0)) if found else []
    except ValueError:
        return []
    named = re.compile(r"\b" + re.escape(producer.assistant()) + r"\b", re.I)
    kept = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or item.get("kind") not in KINDS or not str(item.get("title") or "").strip():
            continue
        if item["kind"] == "standard" and not str(item.get("standard") or "").strip():
            item["kind"] = "feature"
        clean = {key: DASHES.sub(", ", str(item.get(key) or "")).strip() for key in ("title", "problem", "done_when", "standard")}
        if any(named.search(value) for value in clean.values()):
            continue
        kept.append({**clean, "kind": item["kind"]})
    return kept


def body(gap):
    lines = ["## Problem", "", gap["problem"], "", "## Done when", "", f"- {gap['done_when']}"]
    if gap["kind"] == "standard":
        lines += ["", "## Standard", "", gap["standard"]]
    return "\n".join(lines) + "\n"


def command(slug, title, path, gap):
    # The open steps command that opens the gap's issue: handed off to the Ready queue for a defect or a standard fix, proposed for JP's decision for anything else.
    from studio_jobs import jobs
    words = ["py", "-3.13", "-I", jobs.open_steps_script(), "open", "--repo", slug, "--title", title, "--body-file", path, "--found-by", FINDER]
    if gap["kind"] == "defect":
        return words + ["--label", "bug", "--hand-off"]
    if gap["kind"] == "standard":
        return words + ["--hand-off"]
    return words + ["--propose"]


def open_gap(repo, slug, gap, runner=None):
    # Opens 1 gap's issue and returns its number, or raises with the reason.
    folder = producer.file("work")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"gap-{datetime.datetime.now().strftime('%Y%m%dT%H%M%S%f')}.md")
    producer.write_atomic(path, body(gap))
    # The issue opened, or the reason it was not, is journaled as it happens, ahead of the night's plan entry (issue 29).
    try:
        try:
            code, out = (runner or coordinator.run_text)(command(slug, gap["title"], path, gap), cwd=repo)
        finally:
            try:
                os.remove(path)
            except OSError:
                pass
        found = re.search(r"Opened: #(\d+)", out or "")
        if code or not found:
            raise RuntimeError(f"open_steps.py open exited {code}: {(out or '')[-300:]}")
    except Exception as error:
        producer.journal([{"at": producer.stamp(), "kind": "issue_open_failed", "repo": slug, "title": gap["title"], "error": f"{type(error).__name__}: {error}"[:500]}])
        raise
    number = int(found.group(1))
    producer.journal([{"at": producer.stamp(), "kind": "issue opened", "repo": slug, "issue": number, "title": gap["title"], "by": "open_steps.py open", "gap": gap["kind"]}])
    return number


def plan_one(repo, slug, run=None, opener=None):
    # 1 project's forward planning: the model's gaps, each opened as its issue; returns what it did.
    files = records(repo)
    open_lines, closed_lines = issue_lines(slug, "open"), issue_lines(slug, "closed")
    if not files or open_lines is None:
        return {"repo": slug, "did": "passed over", "why": "no goal or plan record in the checkout" if not files else "GitHub could not be read"}
    answer = (run or producer.run)("plan", prompt(slug, repo, files, open_lines, (closed_lines or [])[:SPEC["closed_shown"]]))
    opened, failed = [], []
    for gap in gaps(answer.get("text")):
        try:
            opened.append({"issue": (opener or open_gap)(repo, slug, gap), "kind": gap["kind"], "title": gap["title"]})
        except Exception as error:  # 1 gap that cannot be opened leaves the others going.
            failed.append({"title": gap["title"], "error": f"{type(error).__name__}: {error}"[:300]})
    return {"repo": slug, "did": "planned", "opened": opened, "failed": failed, "run": answer.get("run"), "cost_usd": answer.get("cost_usd")}


def due(held, moment=None):
    # Whether tonight's forward planning is due: the nightly hour has come and no planning ran since it last came.
    moment = (moment or datetime.datetime.now()).astimezone()
    hour = producer.CONFIG["nightly_hour"]
    last_hour = moment.replace(hour=hour, minute=0, second=0, microsecond=0)
    if moment < last_hour:
        last_hour -= datetime.timedelta(days=1)
    return (held.get("planned") or "") < last_hour.isoformat()


def plan(repos=None, run=None, opener=None, moment=None):
    # Tonight's forward planning over every active project, Beam first; marks it done in Artemis's state first, so a failing night is not run again and again. The mark lives outside the ledger, which the supervisor rewrites on each pass.
    from artemis import supervisor
    from studio_jobs import jobs
    producer.save("planner", {"planned": (moment or datetime.datetime.now()).astimezone().isoformat()})
    done = []
    for repo in supervisor.ordered(jobs.routine_repositories() if repos is None else repos):
        slug = jobs.github_slug(repo)
        if not slug:
            continue
        try:
            one = plan_one(repo, slug, run, opener)
        except Exception as error:  # 1 project whose planning fails leaves the others going.
            one = {"repo": slug, "did": "failed", "error": f"{type(error).__name__}: {error}"[:500]}
        done.append(one)
        producer.journal([{"at": producer.stamp(), "kind": "plan", **one}])
    return done


def start_if_due(moment=None):
    # Starts tonight's forward planning on a thread of its own when it is due and none runs, so the supervisor's passes go on meanwhile; returns the thread or None.
    if RUNNING.locked() or not due(producer.load("planner", {}), moment):
        return None

    def work():
        with RUNNING:
            try:
                plan(moment=moment)
            except Exception as error:  # A failed night is journaled and the service goes on.
                producer.journal([{"at": producer.stamp(), "kind": "plan_failed", "error": f"{type(error).__name__}: {error}"[:500]}])

    thread = threading.Thread(target=work, daemon=True, name="artemis-planning")
    thread.start()
    return thread
