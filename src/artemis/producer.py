import asyncio
import datetime
import html
import http.server
import importlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid

# Usage: py -3.13 -m studio_jobs.producer service | wake [--reason <text>] | event [<kind>] | brief | ask <question> | status | setup
# The associate producer as a program (docs/DECISIONS.md, 2026-12-02): a service that starts with the PC, takes in what every session does
# as events, wakes the agent on them, on a timer and for the nightly check, keeps the agent's standing picture of the studio, hands each
# session its brief, and serves the page JP opens. The agent itself is the definition `associate-producer`, run unattended inside this program by run_agent.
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


def read_json(name, default):
    try:
        with open(file(name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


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
    # Drops 1 event into the queue as a file of its own and returns its path; it costs no model run.
    event = {"at": stamp(), "kind": kind, "machine": os.environ.get("COMPUTERNAME", ""), **fields}
    path = os.path.join(file("events"), f"{time.time_ns()}-{uuid.uuid4().hex[:8]}.json")
    write_atomic(path, json.dumps(event, ensure_ascii=False))
    return path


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
    # Returns the queued events, oldest first, each with the path of its file.
    folder = file("events")
    found = []
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        if name.endswith(".json"):
            try:
                with open(os.path.join(folder, name), encoding="utf-8") as f:
                    found.append((os.path.join(folder, name), json.load(f)))
            except (OSError, ValueError):
                continue
    return found


def journal(entries):
    # Appends entries to the journal, 1 line each.
    os.makedirs(DATA, exist_ok=True)
    with open(file("journal.jsonl"), "a", encoding="utf-8", newline="\n") as f:
        for entry in entries:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def journal_tail(count):
    try:
        with open(file("journal.jsonl"), encoding="utf-8") as f:
            return [json.loads(line) for line in f.readlines()[-count:] if line.strip()]
    except (OSError, ValueError):
        return []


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
        "Answer with your whole picture, rewritten, as markdown and nothing else, in these sections in this order: `# Studio` (every company project as active or parked, 1 line each), then 1 section per active project named `# <project>` holding `## Where it stands`, `## What changed`, `## Stuck and waiting`, `## Drift from the plan` (with what you would do about each point) and `## In flight`, then `# Questions for JP` (facts no record holds, most useful first). Every line names the record that proves it. Ask nothing and file nothing in this run.",
    ])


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
    return f"Agent SDK {sdk().__version__} is installed."


def run_agent(prompt):
    # Runs the agent once through the SDK and returns its text, its cost in US dollars, its token counts and its turns.
    kit = sdk()
    options = getattr(kit, assistant().capitalize() + "AgentOptions")(**agent_options())

    async def run():
        result = None
        async for message in kit.query(prompt=prompt, options=options):
            if type(message).__name__ == "ResultMessage":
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
    return {"text": result.result or "", "cost_usd": result.total_cost_usd, "usage": result.usage, "turns": result.num_turns}


def wake(reason, runner=None):
    # Wakes the agent once: hands it the queued events and its last picture, keeps the picture it answers with, and moves the events to the journal.
    runner = runner or run_agent
    queued = pending()
    events = [event for _, event in queued]
    state = read_json("state.json", {})
    picture = read_picture()
    reason = "first" if not picture and reason != "nightly" else reason
    started = now()
    answer = runner(wake_prompt(reason, events, picture))
    text = (answer.get("text") or "").strip()
    kept = text.startswith("# Studio")
    if kept:
        write_atomic(file("picture.md"), text + "\n")
    for path, _ in queued:
        os.remove(path)
    state["last_wake"] = stamp()
    if reason == "nightly":
        state["last_nightly"] = started.date().isoformat()
    write_atomic(file("state.json"), json.dumps(state, indent=1))
    journal(events + [{"at": stamp(), "kind": "wake", "reason": reason, "events": len(events), "kept": kept, "seconds": round((now() - started).total_seconds()), "cost_usd": answer.get("cost_usd"), "usage": answer.get("usage"), "turns": answer.get("turns")}])
    return {"reason": reason, "events": len(events), "kept": kept, "cost_usd": answer.get("cost_usd")}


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
    written = read_json("state.json", {}).get("last_wake", "an unknown time")
    head = f"Brief from the associate producer, written {written}, for {project}. It is a report of the records as they stood then: check a line against its record before you act on it, and rulings stay JP's.\n\n"
    text = head + part
    return text if len(text) <= BRIEF_CAP else text[:BRIEF_CAP - 60].rsplit("\n", 1)[0] + "\n(The brief is cut here at the limit of a hook's text.)"


def to_html(markdown):
    # Renders the picture's markdown as plain HTML: headings, list lines, bold and code spans.
    out, listing = [], False
    for line in markdown.splitlines():
        text = html.escape(line)
        text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
        text = re.sub(r"`(.+?)`", r"<code>\1</code>", text)
        item = re.match(r"\s*[-*] (.*)", text)
        if listing and not item:
            out.append("</ul>")
            listing = False
        head = re.match(r"(#{1,3}) (.*)", text)
        if head:
            out.append(f"<h{len(head.group(1))}>{head.group(2)}</h{len(head.group(1))}>")
        elif item:
            out.append(("" if listing else "<ul>") + f"<li>{item.group(1)}</li>")
            listing = True
        elif text.strip():
            out.append(f"<p>{text}</p>")
    return "\n".join(out + (["</ul>"] if listing else []))


def spend_today():
    # Adds up what today's wakes and questions cost, from the journal.
    today = now().date().isoformat()
    runs = [entry for entry in journal_tail(2000) if entry.get("kind") in ("wake", "ask") and entry.get("at", "").startswith(today)]
    return len(runs), round(sum(entry.get("cost_usd") or 0 for entry in runs), 2)


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Associate producer</title><style>body{{font:16px/1.5 system-ui,sans-serif;max-width:60rem;margin:0 auto;padding:1rem;background:#16181c;color:#e6e6e6}}
h1{{font-size:1.4rem;border-bottom:1px solid #444;padding-bottom:.3rem;margin-top:2rem}}h2{{font-size:1.1rem;color:#9ecbff}}code{{background:#2a2d33;padding:0 .25rem}}
textarea{{width:100%;min-height:4rem;font:inherit;background:#22252a;color:inherit;border:1px solid #555}}button{{font:inherit;padding:.4rem 1rem;margin-top:.4rem}}
.meta{{color:#a0a0a0;font-size:.9rem}}.answer{{background:#1f2a1f;border:1px solid #3c5a3c;padding:.5rem 1rem;white-space:pre-wrap}}</style></head><body>
<p class="meta">Associate producer. Picture written {written}. Today: {runs} runs, {cost} US dollars. Events waiting: {waiting}.</p>
<form method="post" action="/ask"><label for="q">Ask the associate producer</label><textarea id="q" name="q" required></textarea><button>Ask</button></form>
{answer}{picture}</body></html>"""


def page(answer=""):
    picture = read_picture()
    runs, cost = spend_today()
    shown = f'<h1>Answer</h1><div class="answer">{html.escape(answer)}</div>' if answer else ""
    body = to_html(picture) if picture else "<p>The associate producer has not written its picture yet. Its first wake writes it.</p>"
    return PAGE.format(written=html.escape(read_json("state.json", {}).get("last_wake", "not yet")), runs=runs, cost=cost, waiting=len(pending()), answer=shown, picture=body)


def ask(question, runner=None):
    # Puts JP's question to the agent with its picture in hand and returns the answer; the run is journaled with its cost.
    runner = runner or run_agent
    picture = read_picture()
    answer = runner(f"JP asks you, through your page: {question}\n\nYour picture as you last wrote it, to check against the records before you answer:\n{picture or 'You have not written one yet.'}\n\nAnswer him as his associate producer, with the record behind each statement. File nothing in this run.")
    journal([{"at": stamp(), "kind": "ask", "question": question, "cost_usd": answer.get("cost_usd"), "usage": answer.get("usage"), "turns": answer.get("turns")}])
    return (answer.get("text") or "").strip()


class Handler(http.server.BaseHTTPRequestHandler):
    runner = None

    def log_message(self, *args):
        pass

    def send(self, code, text, kind="text/html; charset=utf-8"):
        body = text.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/":
            return self.send(200, page())
        if self.path == "/picture.md":
            return self.send(200, read_picture(), "text/markdown; charset=utf-8")
        self.send(404, "Not found", "text/plain; charset=utf-8")

    def do_POST(self):
        if self.path != "/ask":
            return self.send(404, "Not found", "text/plain; charset=utf-8")
        form = urllib.parse.parse_qs(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode("utf-8"))
        question = (form.get("q") or [""])[0].strip()
        if not question:
            return self.send(400, page("No question was given."))
        self.send(200, page(ask(question, type(self).runner)))


def serve(runner=None, port=None):
    # Starts the page on this PC only and returns the server; the caller runs or stops it.
    Handler.runner = runner
    return http.server.ThreadingHTTPServer(("127.0.0.1", CONFIG["port"] if port is None else port), Handler)


def service(runner=None, rounds=None, pause=None):
    # The service: serves the page and, every pause, wakes the agent when a wake is due. A wake that fails is journaled and the service goes on.
    server = serve(runner)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"Associate producer service: page at http://127.0.0.1:{server.server_address[1]}/", flush=True)
    done = 0
    try:
        while rounds is None or done < rounds:
            reason = due(read_json("state.json", {}), pending(), now())
            if reason:
                try:
                    print(f"{stamp()} wake: {wake(reason, runner)}", flush=True)
                except Exception as error:  # A failed run must not stop the service that every later wake depends on.
                    journal([{"at": stamp(), "kind": "wake_failed", "reason": reason, "error": f"{type(error).__name__}: {error}"[:500]}])
                    state = read_json("state.json", {})
                    state["last_wake"] = stamp()
                    write_atomic(file("state.json"), json.dumps(state, indent=1))
                    print(f"{stamp()} wake failed: {type(error).__name__}: {error}", flush=True)
            done += 1
            time.sleep(CONFIG["poll_seconds"] if pause is None else pause)
    finally:
        server.shutdown()
        server.server_close()


def status():
    state = read_json("state.json", {})
    runs, cost = spend_today()
    return f"Last wake: {state.get('last_wake', 'none')}. Last nightly check: {state.get('last_nightly', 'none')}. Events waiting: {len(pending())}. Today: {runs} runs, {cost} US dollars. Picture: {'written' if os.path.isfile(file('picture.md')) else 'not written'}."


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
    else:
        sys.exit("Usage: py -3.13 -m studio_jobs.producer service | wake [--reason <text>] | event [<kind>] | brief | ask <question> | status | setup")


if __name__ == "__main__":
    main()
