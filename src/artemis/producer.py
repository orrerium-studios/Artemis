import asyncio
import contextvars
import dataclasses
import datetime
import html
import importlib
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid

# Usage: py -3.13 -m studio_jobs.producer service | wake [--reason <text>] | event [<kind>] | brief | ask <question> | status | setup | window
# The associate producer as a program (docs/DECISIONS.md, 2026-12-02): a service that starts with the PC, takes in what every session does
# as events, wakes the agent on them, on a timer and for the nightly check, keeps the agent's standing picture of the studio, hands each
# session its brief, and serves the page JP opens. The agent itself is the definition `associate-producer`, run unattended inside this program by run_agent.
from studio_jobs import producer_store

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = json.load(open(os.path.join(HERE, "studio_audit.json"), encoding="utf-8"))["producer"]
DATA = os.path.join(os.environ.get("LOCALAPPDATA", ""), "OrreriumStudios", "studio-operations", "producer")
# The hook events that are worth a line of the journal, and the text a session's brief opens with.
KINDS = ("SessionStart", "Stop", "SessionEnd", "commit", "note")
BRIEF_CAP = 10000
# The environment variable that marks the agent's own run, whose hook events are not queued.
RUN_MARK = "STUDIO_PRODUCER_RUN"


def now():
    return datetime.datetime.now().astimezone()


def stamp(moment=None):
    return (moment or now()).isoformat(timespec="seconds")


def file(name):
    return os.path.join(DATA, name)


def store():
    # Opens the store beside the picture. The first open in a data folder brings in what the program kept in loose files before version 1.19.0.
    path = file("artemis.db")
    fresh = not os.path.isfile(path)
    held = producer_store.Store(path)
    if fresh:
        import_files(held)
    return held


def import_files(held):
    # Moves the loose files of the earlier versions into the store, once: the queued events, the journal, the wake state and the conversation. Each file is kept beside the store with `.imported` on its name.
    folder = file("events")
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        if name.endswith(".json"):
            try:
                with open(os.path.join(folder, name), encoding="utf-8") as f:
                    held.add_event(json.load(f))
            except (OSError, ValueError):
                continue
            os.replace(os.path.join(folder, name), os.path.join(folder, name + ".imported"))
    try:
        with open(file("journal.jsonl"), encoding="utf-8") as f:
            entries = [json.loads(line) for line in f if line.strip()]
        held.journal(entries)
        os.replace(file("journal.jsonl"), file("journal.jsonl.imported"))
    except (OSError, ValueError):
        pass
    for name, key in (("state.json", "state"), ("chat.json", "chat")):
        try:
            with open(file(name), encoding="utf-8") as f:
                held.put(key, json.load(f))
            os.replace(file(name), file(name + ".imported"))
        except (OSError, ValueError):
            pass


def load(key, default):
    return store().get(key, default)


def save(key, value):
    store().put(key, value)


def read_picture():
    # Returns the picture the agent last wrote, or "" before its first wake.
    try:
        with open(file("picture.md"), encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def write_atomic(path, text):
    # Writes a file whole or not at all, so a reader never meets half of it.
    os.makedirs(os.path.dirname(path), exist_ok=True)
    part = f"{path}.{uuid.uuid4().hex}.part"
    with open(part, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(part, path)


def post_event(kind, fields):
    # Puts 1 event in the queue and returns its id; it costs no model run.
    event = {"at": stamp(), "kind": kind, "machine": os.environ.get("COMPUTERNAME", ""), **fields}
    return store().add_event(event)


def hook_event(text, kind=""):
    # Turns the JSON a session hook receives on its input into an event; a hook event the journal does not keep, or one from a folder outside the studio, returns None.
    try:
        given = json.loads(text) if text.strip() else {}
    except ValueError:
        given = {}
    kind = kind or given.get("hook_event_name", "")
    if kind not in KINDS or os.environ.get(RUN_MARK):
        return None
    # A session outside the studio's folders, such as a personal project, is not the associate producer's to track and must not wake it.
    if not project_of(given.get("cwd") or ""):
        return None
    keep = {key: given[key] for key in ("session_id", "cwd", "transcript_path", "reason", "source") if given.get(key)}
    return post_event(kind, keep)


def pending():
    # Returns the queued events, oldest first, each with its id.
    return store().events()


def journal(entries):
    store().journal(entries)


def journal_tail(count):
    return store().journal_tail(count)


def digest(events):
    # Folds a batch of events into 1 line per session: its folder, how many turns it finished and whether it ended.
    sessions = {}
    for event in events:
        key = event.get("session_id") or event.get("cwd") or event["kind"]
        row = sessions.setdefault(key, {"cwd": event.get("cwd", ""), "machine": event.get("machine", ""), "first": event["at"], "last": event["at"], "kinds": {}, "notes": [], "transcript": event.get("transcript_path", "")})
        row["last"] = event["at"]
        row["kinds"][event["kind"]] = row["kinds"].get(event["kind"], 0) + 1
        if event.get("text"):
            row["notes"].append(event["text"])
    lines = []
    for key, row in sessions.items():
        kinds = ", ".join(f"{kind} {n}" for kind, n in row["kinds"].items())
        note = f" Notes: {' | '.join(row['notes'])}" if row["notes"] else ""
        lines.append(f"- {row['machine']} {row['cwd'] or key}: {kinds}; {row['first']} to {row['last']}; transcript {row['transcript'] or 'not given'}.{note}")
    return "\n".join(lines)


def due(state, queued, moment):
    # Returns why the agent should wake now, or "": the nightly check once past its hour, queued events once the pause since the last wake has passed, the timer once its interval has.
    last = datetime.datetime.fromisoformat(state["last_wake"]) if state.get("last_wake") else None
    since = (moment - last).total_seconds() / 60 if last else None
    if moment.hour >= CONFIG["nightly_hour"] and state.get("last_nightly") != moment.date().isoformat():
        return "nightly"
    if queued and (since is None or since >= CONFIG["event_pause_minutes"]):
        return "events"
    if CONFIG["timer_minutes"] and (since is None or since >= CONFIG["timer_minutes"]):
        return "timer"
    return ""


def wake_prompt(reason, events, picture):
    # The message a wake hands the agent: why it woke, what the sessions did, the picture it wrote last time and the shape of the answer.
    asked = {
        "nightly": "This is the nightly check. Read the studio record and the whole book, bring the book in the site up to the files with the book job, check every line of your picture against the records, and correct what drifted.",
        "events": "Sessions have worked since your last wake. Read what each one did, from its transcript's last turns and from git, and update only the parts of your picture those sessions touched.",
        "timer": "This is the timed look. Read the studio record and look for what no session reports: work gone quiet, work that is only on this PC, issues and pull requests waiting.",
        "first": "This is your first wake. Read the studio record and the whole book and write your picture from them.",
    }[reason]
    return "\n\n".join([
        f"You are woken by the associate producer service, with no one present. Reason: {reason}. {asked}",
        "What the sessions did since your last wake:\n" + (digest(events) or "No session event is queued."),
        "Your picture as you last wrote it:\n" + (picture or "You have not written one yet."),
        "Answer with your whole picture, rewritten, as markdown and nothing else, in these sections in this order: `# Studio` (every company project as active or parked, 1 line each), then 1 section per active project named `# <project>` holding `## Where it stands`, `## What changed`, `## Stuck and waiting`, `## Drift from the plan` (with what you would do about each point) and `## In flight`, and nothing after them. Every line names the record that proves it, or the fact JP gave as `fact:<key>`. File nothing in this run.",
        producer_store.facts_text(store()) + "You never ask JP in the picture. After the picture, end your answer with 1 block fenced as ```needs that holds a JSON array, empty when you need nothing. Each entry names 1 fact that no record and no fact above holds and that only JP can give: `key` (a short name starting with the project, such as `projectbeam.game_place`; never a key held or waiting above), `question` (about exactly 1 thing, answerable in a sentence), `choices` (2 to 4 short likely answers read from the records; he can always write his own), `why` (why you ask), and `decisions` (each thing you would state or recommend differently once you know). Leave out a need that changes nothing.",
    ])


def split_needs(text):
    # Parts the agent's answer into its picture and the facts it needs from JP, read from the closing block fenced as needs; an answer without the block, or with one that does not parse, needs nothing.
    found = re.search(r"\n```needs[ \t]*\n(.*?)\n?```\s*$", text, re.S)
    if not found:
        return text.strip(), []
    try:
        needs = json.loads(found.group(1) or "[]")
    except ValueError:
        needs = []
    return text[:found.start()].strip(), needs if isinstance(needs, list) else []


def assistant():
    # The assistant's name, which is also its command and the name of its settings folder, from the studio's names helper beside the git hooks; the helper reads it from a file that stays out of git.
    read = lambda key: subprocess.run(["git", "config", "--global", "--get", key], capture_output=True, text=True).stdout.strip()
    found = re.search(r'"([^"]+)/git_check\.py"', read("hook.studio-check.command"))
    folder = found.group(1) if found else read("core.hooksPath")
    if folder not in sys.path:
        sys.path.insert(0, folder)
    import names
    return names.ASSISTANT


def role():
    # The agent's role, from the body of its definition file in the assistant's settings folder: the 1 file that says who the associate producer is.
    path = os.path.join(os.path.expanduser("~"), "." + assistant(), "agents", CONFIG["agent"] + ".md")
    with open(path, encoding="utf-8") as source:
        text = source.read()
    return re.sub(r"\A---\n.*?\n---\n", "", text.replace("\r\n", "\n"), flags=re.S).strip()


def agent_options():
    # The settings of 1 unattended agent run: the role on top of the assistant's own tool instructions, a fixed list of allowed tools and folders, and a permission mode that refuses what the list does not allow instead of asking.
    work = file("work")
    os.makedirs(work, exist_ok=True)
    options = {
        "system_prompt": {"type": "preset", "preset": assistant() + "_code", "append": role()},
        "allowed_tools": list(CONFIG["allowed_tools"]),
        "permission_mode": "dontAsk",
        "max_turns": CONFIG["max_turns"],
        "cwd": work,
        "add_dirs": [os.path.expandvars(os.path.expanduser(folder.replace("{assistant}", assistant()))) for folder in CONFIG["add_dirs"]],
        # The agent's own run fires the same hooks as any session; this mark keeps its events out of the queue, or each wake would cause the next.
        "env": {RUN_MARK: "1"},
    }
    if CONFIG["model"]:
        options["model"] = CONFIG["model"]
    return options


def sdk():
    # The maker's Agent SDK, which runs the model inside this program under the sign-in of the plan on this PC (JP, 2026-12-02: "Under plan sign-in"). `setup` installs it.
    try:
        return importlib.import_module(assistant() + "_agent_sdk")
    except ImportError:
        raise RuntimeError("the Agent SDK is not installed; run: py -3.13 -m studio_jobs.producer setup") from None


def setup():
    # Installs the Agent SDK at the version this program was tested with, into the Python that runs it.
    package = f"{assistant()}-agent-sdk=={CONFIG['sdk_version']}"
    done = subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--quiet", package], capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError(f"the Agent SDK did not install: {(done.stderr or done.stdout)[-300:]}")
    return f"Agent SDK {sdk().__version__} is installed. Start menu entry: {shortcut()}"


# The file the run in progress writes each of the SDK's messages to, and the function that takes the answer's text as it is written; a run sets both.
TRACE = contextvars.ContextVar("producer_trace", default=None)
STREAM = contextvars.ContextVar("producer_stream", default=None)


def trace(message):
    # Appends 1 message of the SDK to the run's record: the model's turns, its tool calls and their results, and the result with its token counts (OpenTelemetry's conventions for generative AI name the same parts of a call).
    path = TRACE.get()
    if not path:
        return
    body = dataclasses.asdict(message) if dataclasses.is_dataclass(message) else vars(message)
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps({"at": stamp(), "type": type(message).__name__, **body}, ensure_ascii=False, default=str) + "\n")


def run_agent(prompt, resume=None):
    # Runs the agent once through the SDK and returns its text, its cost in US dollars, its token counts, its turns and the run's id; `resume` continues the run with that id, which is how a conversation keeps what was said.
    kit = sdk()
    heard = STREAM.get()
    options = getattr(kit, assistant().capitalize() + "AgentOptions")(**agent_options(), **({"resume": resume} if resume else {}), **({"include_partial_messages": True} if heard else {}))

    async def run():
        result = None
        async for message in kit.query(prompt=prompt, options=options):
            kind = type(message).__name__
            if kind == "StreamEvent":
                # The answer's text as the model writes it, from the agent itself and not from a helper it started.
                event = getattr(message, "event", None) or {}
                delta = event.get("delta") or {}
                if heard and not getattr(message, "parent_tool_use_id", None) and event.get("type") == "content_block_delta" and delta.get("type") == "text_delta":
                    heard(delta.get("text") or "")
                elif heard and not getattr(message, "parent_tool_use_id", None) and event.get("type") == "message_start":
                    heard(None)
                continue
            trace(message)
            if kind == "ResultMessage":
                result = message
        return result

    try:
        result = asyncio.run(asyncio.wait_for(run(), CONFIG["timeout_minutes"] * 60))
    except asyncio.TimeoutError:
        raise RuntimeError(f"the agent run passed {CONFIG['timeout_minutes']} minutes and was stopped") from None
    if result is None:
        raise RuntimeError("the agent run ended with no result")
    if result.is_error:
        raise RuntimeError(f"the agent run ended in an error: {str(result.result)[:300]}")
    return {"text": result.result or "", "cost_usd": result.total_cost_usd, "usage": result.usage, "turns": result.num_turns, "session": result.session_id}


def run(kind, prompt, runner=None, resume=None, heard=None):
    # 1 run of the agent in a folder of its own (the run folders of Project Glass Spear): the prompt, every message of the SDK, the answer, and a record with the seconds, the cost in US dollars and the token counts. A run that fails keeps its folder and its error.
    runner = runner or run_agent
    started = now()
    run_id = f"{started.strftime('%Y%m%dT%H%M%S')}-{kind}-{uuid.uuid4().hex[:6]}"
    folder = os.path.join(file("runs"), run_id)
    os.makedirs(folder)
    write_atomic(os.path.join(folder, "prompt.md"), prompt)
    record = {"id": run_id, "at": stamp(started), "kind": kind, "resumed": resume}
    marks = TRACE.set(os.path.join(folder, "messages.jsonl")), STREAM.set(heard)
    try:
        answer = runner(prompt, resume=resume) if resume else runner(prompt)
    except Exception as error:
        record.update(seconds=round((now() - started).total_seconds(), 1), error=f"{type(error).__name__}: {error}"[:500])
        write_atomic(os.path.join(folder, "run.json"), json.dumps(record, indent=1, default=str))
        store().add_run(record)
        raise
    finally:
        TRACE.reset(marks[0])
        STREAM.reset(marks[1])
    record.update(seconds=round((now() - started).total_seconds(), 1), cost_usd=answer.get("cost_usd"), turns=answer.get("turns"), usage=answer.get("usage"), session=answer.get("session"))
    write_atomic(os.path.join(folder, "answer.md"), answer.get("text") or "")
    write_atomic(os.path.join(folder, "run.json"), json.dumps(record, indent=1, default=str))
    store().add_run(record)
    return {**answer, "run": run_id}


def wake(reason, runner=None):
    # Wakes the agent once: hands it the queued events, its last picture and the facts JP gave, keeps the picture it answers with, puts what it needs from JP to the question broker, and moves the events to the journal.
    queued = pending()
    events = [event for _, event in queued]
    state = load("state", {})
    picture = read_picture()
    reason = "first" if not picture and reason != "nightly" else reason
    started = now()
    answer = run("wake", wake_prompt(reason, events, picture), runner)
    text, needs = split_needs((answer.get("text") or "").strip())
    kept = text.startswith("# Studio")
    asked, aside = producer_store.submit(store(), needs, stamp()) if kept else ([], [])
    if kept:
        write_atomic(file("picture.md"), text + "\n")
    store().drop_events([one for one, _ in queued])
    state["last_wake"] = stamp()
    if reason == "nightly":
        state["last_nightly"] = started.date().isoformat()
    save("state", state)
    journal(events + [{"at": stamp(), "kind": "wake", "reason": reason, "events": len(events), "kept": kept, "asked": len(asked), "set_aside": aside, "run": answer.get("run"), "seconds": round((now() - started).total_seconds()), "cost_usd": answer.get("cost_usd"), "usage": answer.get("usage"), "turns": answer.get("turns")}])
    return {"reason": reason, "events": len(events), "kept": kept, "asked": len(asked), "cost_usd": answer.get("cost_usd")}


def project_of(cwd):
    # Names the company project a folder belongs to: the folder under a studio root, or the project a lane or worktree folder is named after.
    parts = re.split(r"[\\/]+", os.path.normpath(cwd))
    lowered = [part.lower() for part in parts]
    for root in CONFIG["roots"]:
        if root.lower() in lowered and lowered.index(root.lower()) + 1 < len(parts):
            return parts[lowered.index(root.lower()) + 1]
    for part in parts:
        for name in CONFIG["lanes"]:
            if part.lower().startswith(name.lower()):
                return CONFIG["lanes"][name]
    return ""


def section(picture, title):
    # Returns the top-level section of the picture with this title, heading included, or "".
    found = re.search(rf"^# {re.escape(title)}[ \t]*\n.*?(?=^# |\Z)", picture, re.M | re.S)
    return found.group(0).strip() if found else ""


def brief(cwd):
    # The text a session is handed at its start: the associate producer's section for its project, within the cap a hook's text is held to.
    picture = read_picture()
    folder = project_of(cwd)
    # A worktree folder beside a project carries the project's name and a suffix, so the longest section title the folder's name starts with is its project.
    titles = [title.strip() for title in re.findall(r"^# (.+)$", picture, re.M) if folder.lower().startswith(title.strip().lower())]
    project = max(titles, key=len) if folder and titles else ""
    part = section(picture, project) if project else ""
    if not part:
        return ""
    written = load("state", {}).get("last_wake", "an unknown time")
    head = f"Brief from the associate producer, written {written}, for {project}. It is a report of the records as they stood then: check a line against its record before you act on it, and rulings stay JP's.\n\n"
    text = head + part
    return text if len(text) <= BRIEF_CAP else text[:BRIEF_CAP - 60].rsplit("\n", 1)[0] + "\n(The brief is cut here at the limit of a hook's text.)"


def to_html(markdown):
    # Renders the agent's markdown as plain HTML: headings, list lines, tables, bold and code spans.
    out, block = [], ""

    def close(kind=""):
        nonlocal block
        if block and block != kind:
            out.append(f"</{block}>")
            block = ""

    for line in markdown.splitlines():
        text = html.escape(line)
        text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
        text = re.sub(r"`(.+?)`", r"<code>\1</code>", text)
        item = re.match(r"\s*(?:[-*]|\d+\.) (.*)", text)
        row = re.match(r"\s*\|(.+)\|\s*$", text)
        head = re.match(r"(#{1,3}) (.*)", text)
        if row:
            if re.fullmatch(r"[\s|:-]+", row.group(1)):
                continue
            close("table")
            cell = "td" if block else "th"
            out.append(("" if block else "<table>") + "<tr>" + "".join(f"<{cell}>{part.strip()}</{cell}>" for part in row.group(1).split("|")) + "</tr>")
            block = "table"
        elif item:
            close("ul")
            out.append(("" if block else "<ul>") + f"<li>{item.group(1)}</li>")
            block = "ul"
        else:
            close()
            if head:
                out.append(f"<h{len(head.group(1))}>{head.group(2)}</h{len(head.group(1))}>")
            elif text.strip():
                out.append(f"<p>{text}</p>")
    close()
    return "\n".join(out)


def opening(picture):
    # The report the window opens with, taken from the picture with no model run: what changed, what is stuck and where the work drifted from the plan. The question for JP comes from the broker, beside it.
    if not picture:
        return "I have not written my picture of the studio yet. My first wake writes it."
    projects = [title.strip() for title in re.findall(r"^# (.+)$", picture, re.M) if title.strip() not in ("Studio", "Questions for JP")]
    out = []
    for theme in ("What changed", "Stuck and waiting", "Drift from the plan"):
        parts = []
        for project in projects:
            found = re.search(rf"^## {re.escape(theme)}[ \t]*\n(.*?)(?=^##? |\Z)", section(picture, project), re.M | re.S)
            if found and found.group(1).strip():
                parts.append(f"## {project}\n{found.group(1).strip()}")
        if parts:
            out.append(f"# {theme}\n" + "\n".join(parts))
    return "\n".join(out) or "My picture holds no change, nothing stuck and no drift."


def spend_today():
    # Adds up what today's wakes and questions cost, from the journal.
    runs = store().journal_of_day(now().date().isoformat(), ("wake", "ask"))
    return len(runs), round(sum(entry.get("cost_usd") or 0 for entry in runs), 2)


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{name}</title><style>
html,body{height:100%;margin:0;overflow:hidden}body{font:16px/1.5 system-ui,sans-serif;background:#16181c;color:#e6e6e6;display:flex;flex-direction:column}
header{padding:.5rem 1rem;border-bottom:1px solid #333;display:flex;gap:1rem;align-items:center}header strong{font-size:1.05rem}header span{color:#9ecbff;font-size:.85rem}
.meta{color:#a0a0a0;font-size:.85rem;flex:1}main{flex:1;min-height:0;overflow-y:auto;padding:1rem}main>*{max-width:58rem;margin-left:auto;margin-right:auto}
h1{font-size:1.2rem;margin:1.2rem 0 .3rem}h2{font-size:1rem;color:#9ecbff;margin:.8rem 0 .2rem}h3{font-size:1rem}code{background:#2a2d33;padding:0 .25rem}
table{border-collapse:collapse;margin:.5rem 0}td,th{border:1px solid #444;padding:.2rem .6rem;text-align:left}ul{margin:.3rem 0;padding-left:1.3rem}p{margin:.4rem 0}
.a,.q{border-radius:.5rem;padding:.5rem 1rem;margin-top:.8rem;margin-bottom:.8rem}.a{background:#1f2329;border:1px solid #333}
.q{background:#243447;border:1px solid #35506e;white-space:pre-wrap}.wait{color:#a0a0a0}
details{color:#a0a0a0}details[open]{color:inherit}summary{cursor:pointer}
footer{border-top:1px solid #333;padding:.6rem 1rem}footer form{max-width:58rem;margin:0 auto;display:flex;gap:.5rem}#own{display:flex;gap:.5rem;margin-top:.5rem}
textarea{flex:1;min-height:2.8rem;max-height:12rem;font:inherit;background:#22252a;color:inherit;border:1px solid #555;border-radius:.4rem;padding:.4rem .6rem;resize:vertical}
button{font:inherit;padding:.4rem 1rem;background:#2d5d9f;color:#fff;border:0;border-radius:.4rem}button.plain{background:#33373e}button:disabled{opacity:.5}
</style></head><body>
<header><strong>{name}</strong><span>associate producer</span><span class="meta" id="meta"></span><button class="plain" id="fresh" title="Start a new conversation">New conversation</button></header>
<main id="main"><div class="a" id="opening"></div><div class="a" id="asked" hidden></div><div id="log"></div><details><summary>My whole picture of the studio</summary><div id="picture"></div></details></main>
<footer><form id="form"><textarea id="q" placeholder="Ask or tell {name}. Enter sends, Shift+Enter makes a new line." required></textarea><button id="send">Send</button></form></footer>
<script>
const $ = id => document.getElementById(id); let shown = "", timer = 0, first = true;
async function load() {
  clearTimeout(timer);
  try {
    const s = await (await fetch("/state")).json();
    $("meta").textContent = s.meta; $("opening").innerHTML = s.opening; ask(s.question);
    if (!$("picture").dataset.at || $("picture").dataset.at !== s.written) { $("picture").innerHTML = s.picture; $("picture").dataset.at = s.written; }
    const key = s.turns.length + "|" + (s.working || "") + "|" + (s.partial || "").length;
    if (key !== shown) {
      shown = key;
      $("log").innerHTML = s.turns.map(t => '<div class="q">' + t.q + '</div><div class="a">' + t.a + "</div>").join("") + (s.working ? '<div class="q">' + s.working + '</div><div class="a wait">' + (s.partial || "Reading the records. This takes up to a minute.") + "</div>" : "");
      if (!first || s.turns.length || s.working) { $("log").lastElementChild && $("log").lastElementChild.scrollIntoView({block: "end"}); }
    }
    first = false; $("send").disabled = !!s.working;
    timer = setTimeout(load, s.working ? 600 : 15000);
  } catch (error) { $("meta").textContent = "{name} is not answering: the service is not running."; timer = setTimeout(load, 5000); }
}
let asking = 0;
function ask(q) {
  if ((q ? q.id : 0) === asking) return;
  asking = q ? q.id : 0; const box = $("asked"); box.hidden = !q; if (!q) return;
  const text = t => { const e = document.createElement("span"); e.textContent = t; return e.innerHTML; };
  box.innerHTML = "<h1>A question for you</h1><p>" + text(q.question) + "</p>" + (q.why ? '<p class="wait">' + text(q.why) + "</p>" : "") + '<p id="choices"></p><form id="own"><textarea id="words" placeholder="Or answer in your own words."></textarea><button>Answer</button><button type="button" class="plain" id="skip">Skip</button></form>' + (q.waiting > 1 ? '<p class="wait">' + (q.waiting - 1) + " more waiting after this one.</p>" : "");
  const send = (words, skip) => fetch("/answer", {method: "POST", headers: {"Content-Type": "application/x-www-form-urlencoded"}, body: "id=" + q.id + "&words=" + encodeURIComponent(words || "") + (skip ? "&skip=1" : "")}).then(load);
  q.choices.forEach(choice => { const b = document.createElement("button"); b.className = "plain"; b.textContent = choice; b.addEventListener("click", () => send(choice)); $("choices").appendChild(b); $("choices").append(" "); });
  $("own").addEventListener("submit", event => { event.preventDefault(); const words = $("words").value.trim(); if (words) send(words); });
  $("skip").addEventListener("click", () => send("", true));
}
async function post(path, q) { await fetch(path, {method: "POST", headers: {"Content-Type": "application/x-www-form-urlencoded"}, body: "q=" + encodeURIComponent(q || "")}); load(); }
$("form").addEventListener("submit", event => { event.preventDefault(); const q = $("q").value.trim(); if (q && !$("send").disabled) { $("q").value = ""; post("/chat", q); } });
$("q").addEventListener("keydown", event => { if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); $("form").requestSubmit(); } });
$("fresh").addEventListener("click", () => post("/new"));
load(); $("q").focus();
</script></body></html>"""
# The name JP gave the associate producer (docs/DECISIONS.md, 2026-12-02), shown on its window, its page, its tray entry and its Start menu entry.
TITLE = CONFIG["name"]
# The question the agent is answering now, for the page to show; empty when it is idle.
WORKING = {}
LOCK = threading.Lock()


def page():
    return PAGE.replace("{name}", html.escape(TITLE))


def view():
    # What the page shows, as 1 JSON object: the status line, the opening report, the question the broker hands JP, the picture, the conversation, and the question in flight with the answer as far as it is written.
    picture = read_picture()
    runs, cost = spend_today()
    written = load("state", {}).get("last_wake", "not yet")
    asked = producer_store.next_question(store())
    return {
        "meta": f"Picture written {written}. Today: {runs} runs, {cost} US dollars. Events waiting: {len(pending())}.",
        "written": written,
        "opening": to_html(opening(picture)),
        "question": {"id": asked["id"], "question": asked["question"], "choices": asked["choices"], "why": asked["why"], "decisions": asked["decisions"], "waiting": len(store().questions("open"))} if asked else None,
        "picture": to_html(picture),
        "turns": [{"q": html.escape(turn["q"]), "a": to_html(turn["a"])} for turn in load("chat", {}).get("turns", [])],
        "working": html.escape(WORKING["question"]) if WORKING else None,
        "partial": to_html(WORKING.get("text") or "") if WORKING else "",
    }


def pulse():
    # The few values the page watches for change, sent on the event stream: the question in flight, how far its answer is written, and the counts that tell the page to read its state again.
    return {"working": WORKING.get("question"), "written": len(WORKING.get("text") or ""), "partial": WORKING.get("text") or "", "turns": len(load("chat", {}).get("turns", [])), "wake": load("state", {}).get("last_wake"), "questions": len(store().questions("open"))}


def chat(question, runner=None, heard=None):
    # 1 turn of JP's conversation with the agent in its window. The first turn hands it its picture and the facts he gave; a later turn resumes the same run of the SDK, so the agent keeps what was said. The turn is kept for the page and journaled with its cost.
    talk = load("chat", {})
    answer = None
    if talk.get("session"):
        try:
            answer = run("chat", f"JP says: {question}", runner, resume=talk["session"], heard=heard)
        except Exception as error:  # A conversation the SDK can no longer resume starts again below with the picture in hand.
            journal([{"at": stamp(), "kind": "chat_resume_failed", "error": f"{type(error).__name__}: {error}"[:300]}])
    if answer is None:
        answer = run("chat", f"JP is talking with you in your own window, where he calls you {TITLE}, and this conversation goes on over several messages. He says: {question}\n\nYour picture as you last wrote it, to check against the records before you answer:\n{read_picture() or 'You have not written one yet.'}\n\n{producer_store.facts_text(store())}\nAnswer him as his associate producer, in short plain paragraphs and lists, with the record behind each statement. File nothing unless he tells you to.", runner, heard=heard)
    text = (answer.get("text") or "").strip()
    talk = {"session": answer.get("session") or talk.get("session"), "turns": (talk.get("turns", []) + [{"at": stamp(), "q": question, "a": text, "run": answer.get("run")}])[-CONFIG["chat_turns"]:]}
    save("chat", talk)
    journal([{"at": stamp(), "kind": "ask", "question": question, "run": answer.get("run"), "cost_usd": answer.get("cost_usd"), "usage": answer.get("usage"), "turns": answer.get("turns")}])
    return text


def start_chat(question, runner=None):
    # Starts 1 turn on a thread of its own, so the page stays live while the agent reads and shows the answer as it is written; returns False while an earlier turn is still running.
    with LOCK:
        if WORKING:
            return False
        WORKING.update(question=question, text="")

    def heard(text):
        # A new turn of the model starts its text again, so what shows is the turn being written, and at the end the final answer.
        WORKING["text"] = "" if text is None else WORKING.get("text", "") + text

    def turn():
        try:
            chat(question, runner, heard)
        except Exception as error:  # A failed turn is shown to JP as the answer, with its cause, and the window stays usable.
            talk = load("chat", {})
            talk["turns"] = (talk.get("turns", []) + [{"at": stamp(), "q": question, "a": f"I could not answer: the run failed. {type(error).__name__}: {error}"[:600]}])[-CONFIG["chat_turns"]:]
            save("chat", talk)
        finally:
            WORKING.clear()

    threading.Thread(target=turn, daemon=True).start()
    return True


def take_answer(one, words, skip=False):
    # Takes JP's answer to the broker's question from the window and holds it as a fact with its source, so it is asked once; the next wake reads it.
    key = producer_store.answer(store(), one, words, f"JP in the {TITLE} window, {stamp()}", stamp(), skip)
    if key:
        journal([{"at": stamp(), "kind": "fact", "key": key, "skipped": bool(skip)}])
    return key


def ask(question, runner=None):
    # Puts JP's question to the agent with its picture in hand and returns the answer; the run is journaled with its cost.
    picture = read_picture()
    answer = run("ask", f"JP asks you, through your page: {question}\n\nYour picture as you last wrote it, to check against the records before you answer:\n{picture or 'You have not written one yet.'}\n\n{producer_store.facts_text(store())}\nAnswer him as his associate producer, with the record behind each statement. File nothing in this run.", runner)
    journal([{"at": stamp(), "kind": "ask", "question": question, "run": answer.get("run"), "cost_usd": answer.get("cost_usd"), "usage": answer.get("usage"), "turns": answer.get("turns")}])
    return (answer.get("text") or "").strip()


def site(runner=None):
    # The service's web application, on Starlette (ASGI): the page, its state, the event stream the page listens to, and the 4 things JP can send: a message, an answer to the broker's question, a new conversation, and a question from the command line.
    from starlette.applications import Starlette
    from starlette.concurrency import run_in_threadpool
    from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, StreamingResponse
    from starlette.routing import Route
    fresh = {"Cache-Control": "no-store"}

    async def form(request):
        return {key: values[0] for key, values in urllib.parse.parse_qs((await request.body()).decode("utf-8")).items()}

    async def home(request):
        return HTMLResponse(page(), headers=fresh)

    async def state(request):
        return JSONResponse(await run_in_threadpool(view), headers=fresh)

    async def picture(request):
        return PlainTextResponse(read_picture(), media_type="text/markdown; charset=utf-8", headers=fresh)

    async def events(request):
        async def stream():
            last, quiet = None, 0
            while not await request.is_disconnected():
                now_ = json.dumps(await run_in_threadpool(pulse))
                if now_ != last:
                    last, quiet = now_, 0
                    yield f"data: {now_}\n\n"
                else:
                    quiet += 1
                    if quiet % 60 == 0:
                        yield ": still here\n\n"
                await asyncio.sleep(0.25)
        return StreamingResponse(stream(), media_type="text/event-stream", headers={**fresh, "X-Accel-Buffering": "no"})

    async def new(request):
        if WORKING:
            return PlainTextResponse("A turn is still running.", 409)
        save("chat", {})
        return PlainTextResponse("A new conversation is started.")

    async def message(request):
        question = ((await form(request)).get("q") or "").strip()
        if not question:
            return PlainTextResponse("No question was given.", 400)
        if request.url.path == "/ask":
            return PlainTextResponse(await run_in_threadpool(ask, question, runner))
        if not start_chat(question, runner):
            return PlainTextResponse("An earlier question is still being answered.", 409)
        return PlainTextResponse("Started.", 202)

    async def answered(request):
        given = await form(request)
        skip = given.get("skip") == "1"
        if not (given.get("id") or "").isdigit() or not (skip or (given.get("words") or "").strip()):
            return PlainTextResponse("An answer names the question's id and holds words, or skips.", 400)
        key = await run_in_threadpool(take_answer, int(given["id"]), given.get("words") or "", skip)
        return PlainTextResponse(f"Held as {key}.") if key else PlainTextResponse("That question is not waiting.", 404)

    return Starlette(routes=[
        Route("/", home), Route("/state", state), Route("/picture.md", picture), Route("/events", events),
        Route("/new", new, methods=["POST"]), Route("/chat", message, methods=["POST"]), Route("/ask", message, methods=["POST"]), Route("/answer", answered, methods=["POST"]),
    ])


class Served:
    # The page on this PC only, on uvicorn; it offers the 4 calls the service and the tests use: the address, run, stop and close.
    def __init__(self, runner=None, port=None):
        import uvicorn
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.socket.bind(("127.0.0.1", CONFIG["port"] if port is None else port))
        self.server_address = self.socket.getsockname()
        self.server = uvicorn.Server(uvicorn.Config(site(runner), log_config=None, lifespan="off", timeout_graceful_shutdown=1))
        self.running, self.ended = threading.Event(), threading.Event()

    def serve_forever(self):
        self.running.set()
        try:
            self.server.run(sockets=[self.socket])
        finally:
            self.ended.set()

    def shutdown(self):
        # Asks the server to stop and waits for it, so the socket is closed only once nothing is using it.
        self.server.should_exit = True
        if self.running.is_set():
            self.ended.wait(10)

    def server_close(self):
        try:
            self.socket.close()
        except OSError:
            pass


def serve(runner=None, port=None):
    # Starts the page on this PC only and returns the server; the caller runs or stops it.
    return Served(runner, port)


def service(runner=None, rounds=None, pause=None):
    # The service: serves the page and, every pause, wakes the agent when a wake is due. A wake that fails is journaled and the service goes on.
    server = serve(runner)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"Associate producer service: page at http://127.0.0.1:{server.server_address[1]}/", flush=True)
    done = 0
    try:
        while rounds is None or done < rounds:
            reason = due(load("state", {}), pending(), now())
            if reason:
                try:
                    print(f"{stamp()} wake: {wake(reason, runner)}", flush=True)
                except Exception as error:  # A failed run must not stop the service that every later wake depends on.
                    journal([{"at": stamp(), "kind": "wake_failed", "reason": reason, "error": f"{type(error).__name__}: {error}"[:500]}])
                    state = load("state", {})
                    state["last_wake"] = stamp()
                    save("state", state)
                    print(f"{stamp()} wake failed: {type(error).__name__}: {error}", flush=True)
            done += 1
            time.sleep(CONFIG["poll_seconds"] if pause is None else pause)
    finally:
        server.shutdown()
        server.server_close()


def status():
    state = load("state", {})
    runs, cost = spend_today()
    return f"Last wake: {state.get('last_wake', 'none')}. Last nightly check: {state.get('last_nightly', 'none')}. Events waiting: {len(pending())}. Today: {runs} runs, {cost} US dollars. Picture: {'written' if os.path.isfile(file('picture.md')) else 'not written'}."




def icon_file():
    # Draws the app's icon, a planet on its orbit, and keeps it beside the program's data as the file the window, the tray and the Start menu entry share.
    from PIL import Image, ImageDraw
    path = file("producer.ico")
    side = 256
    image = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 0, side - 1, side - 1), radius=56, fill=(22, 24, 28, 255))
    draw.ellipse((44, 44, 212, 212), outline=(158, 203, 255, 255), width=12)
    draw.ellipse((104, 104, 152, 152), fill=(255, 196, 87, 255))
    draw.ellipse((176, 52, 220, 96), fill=(158, 203, 255, 255), outline=(22, 24, 28, 255), width=8)
    os.makedirs(DATA, exist_ok=True)
    image.save(path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (256, 256)])
    return path, image


def windowless():
    # The Python that runs with no console window, for the service and the window to start under.
    folder = os.path.dirname(sys.executable)
    found = os.path.join(folder, "pythonw.exe")
    return found if os.path.isfile(found) else sys.executable


def ensure_service(wait=15):
    # Makes sure the service answers on this PC, starting it when it does not, and returns the page's address.
    url = f"http://127.0.0.1:{CONFIG['port']}/"

    def answers():
        try:
            with urllib.request.urlopen(url + "state", timeout=3) as reply:
                return reply.status == 200
        except OSError:
            return False

    if not answers():
        subprocess.Popen([windowless(), "-m", "studio_jobs.producer", "service"], creationflags=getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0), close_fds=True)
        ends = time.time() + wait
        while time.time() < ends and not answers():
            time.sleep(0.5)
    return url


def window():
    # The associate producer's own window: the page in a desktop window with its icon, and an entry in the tray that brings it back. Closing the window keeps it in the tray; Quit in the tray ends it. The service goes on either way.
    import ctypes
    import pystray
    import webview
    shell, user = ctypes.windll.shell32, ctypes.windll.user32
    # 1 window per sign-in: a second start brings the first to the front and ends.
    mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "OrreriumStudios.AssociateProducer.Window")
    already = ctypes.windll.kernel32.GetLastError() == 183
    if already:
        found = user.FindWindowW(None, TITLE)
        if found:
            user.ShowWindow(found, 5)
            user.ShowWindow(found, 9)
            user.SetForegroundWindow(found)
        return
    # The taskbar groups the window under its own name and icon, not under Python's.
    shell.SetCurrentProcessExplicitAppUserModelID("OrreriumStudios.AssociateProducer")
    path, image = icon_file()
    view = webview.create_window(TITLE, ensure_service(), width=1100, height=860, min_size=(520, 480), background_color="#16181c")
    state = {"quit": False}

    def show(*_):
        view.show()
        view.restore()

    def leave(*_):
        state["quit"] = True
        tray.stop()
        view.destroy()

    def closing():
        if state["quit"]:
            return True
        view.hide()
        return False

    def set_icon():
        # Gives the window its icon by posting the message to it. A posted message never waits on the window's thread; setting the icon from inside the window's shown event did, and froze the window (1.18.1).
        user.FindWindowW.restype = ctypes.c_void_p
        user.LoadImageW.restype = ctypes.c_void_p
        user.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
        for _ in range(40):
            found = user.FindWindowW(None, TITLE)
            if found:
                for which, side in ((1, 48), (0, 16)):
                    handle = user.LoadImageW(None, path, 1, side, side, 0x10)
                    if handle:
                        user.PostMessageW(found, 0x0080, which, handle)
                return
            time.sleep(0.25)

    view.events.closing += closing
    threading.Thread(target=set_icon, daemon=True).start()
    tray = pystray.Icon("associate-producer", image, TITLE, menu=pystray.Menu(pystray.MenuItem("Open", show, default=True), pystray.MenuItem("Quit", leave)))
    tray.run_detached()
    webview.start()
    tray.stop()
    del mutex


def shortcut():
    # Puts the window in the Start menu, as a shortcut with the app's icon.
    path, _ = icon_file()
    link = os.path.join(os.environ["APPDATA"], "Microsoft", "Windows", "Start Menu", "Programs", TITLE + ".lnk")
    script = "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:LINK); $s.TargetPath = $env:TARGET; $s.Arguments = '-m studio_jobs.producer window'; $s.IconLocation = $env:ICON; $s.WorkingDirectory = $env:TEMP; $s.Description = 'The associate producer of the studio'; $s.Save()"
    done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], env={**os.environ, "LINK": link, "TARGET": windowless(), "ICON": path}, capture_output=True, text=True)
    if done.returncode or not os.path.isfile(link):
        raise RuntimeError(f"the Start menu shortcut was not made: {(done.stderr or done.stdout)[-300:]}")
    return link


def main(args=None):
    args = sys.argv[1:] if args is None else args
    job = args[0] if args else ""
    if job == "event":
        hook_event(sys.stdin.read() if not sys.stdin.isatty() else "", args[1] if len(args) > 1 else "")
    elif job == "brief":
        try:
            given = json.loads(sys.stdin.read()) if not sys.stdin.isatty() else {}
        except ValueError:
            given = {}
        hook_event(json.dumps(given), "SessionStart")
        text = brief(given.get("cwd") or os.getcwd())
        if text:
            print(text)
    elif job == "wake":
        print(wake(args[args.index("--reason") + 1] if "--reason" in args else "events"))
    elif job == "ask":
        print(ask(" ".join(args[1:])))
    elif job == "service":
        service()
    elif job == "status":
        print(status())
    elif job == "setup":
        print(setup())
    elif job == "window":
        window()
    else:
        sys.exit("Usage: py -3.13 -m studio_jobs.producer service | wake [--reason <text>] | event [<kind>] | brief | ask <question> | status | setup | window")


if __name__ == "__main__":
    main()
