# Artemis runs every working session itself through the Agent SDK, in its own window (JP, 2026-12-09, StudioPolicy docs/DECISIONS.md:220: "Seems like
# that is what I have been aiming for"; issue 69). Each session's permission requests and questions reach the SDK's permission callback, which puts
# them into the question broker at once, names the session, the tool and its exact input, and waits until JP answers in the window; his answer goes
# back to that session (human-in-the-loop approval through the permission callback; orchestrator-workers, "Building effective agents").
# The sessions run in 1 event loop on a thread of their own, so the service's page and its passes go on while a session waits for JP.
import asyncio
import concurrent.futures
import ctypes
import datetime
import json
import os
import re
import threading
import uuid

from artemis import producer, producer_store, screen

# The seconds between 2 looks at the broker for JP's answer: well inside the second issue 69 measures.
LOOK = 0.1
# The steps of a session the window holds in memory; every step is also written to the session's own record.
KEPT_STEPS = 200
# The variable each session's programs see, which names the session Artemis runs, so StudioPolicy's guard leaves its questions to Artemis.
MARK = "ARTEMIS_SESSION"
# The bytes 1 message of a session's program may hold before the SDK's reader fails the session: 64 MiB, 64 times the SDK's own 1,048,576, which a
# session's message passed twice on 2026-12-10 (issue 174). The reader holds a message this size only while it reads one.
BUFFER = 64 * 1024 * 1024
# The folder where the session program keeps 1 record per process it runs: the process id, the time Windows created the process, the session id it
# runs and its status, "busy" or "idle". None means the sessions folder in the user's settings folder; a test names a folder of its own (issue 172).
RECORDS = None
# A process that still runs reports this exit code (Microsoft, GetExitCodeProcess); a process id Windows does not know is refused with this error.
STILL_ACTIVE, NO_SUCH_PROCESS = 259, 87
# What a wait for JP's answer gives back when the service stops: the call ends with Artemis's own words naming the restart, and the question
# stays open (issue 208). CLOSE_SECONDS is the longest the service's stop waits for a session's waiting calls to end so; SETTLE_SECONDS is the
# time the SDK then has to send each call's end to the session program before the stop interrupts it.
RESTARTING = "restarting"
CLOSE_SECONDS, SETTLE_SECONDS = 5.0, 0.5


def records_folder():
    return RECORDS or os.path.join(os.path.expanduser("~"), "." + producer.assistant(), "sessions")


def alive(pid, created=None):
    # Whether process pid runs and is the process the record names: Windows gives a process id to a new process once the old one ends, so the time
    # the process was created (a FILETIME, as the record's procStart holds it) must match too. A process this account may not open counts as running,
    # so a session is never started a second time on a failed look.
    if os.name != "nt":
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            return False
        except OSError:
            return True
        return True
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype, kernel.OpenProcess.argtypes = wintypes.HANDLE, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    handle = kernel.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ctypes.get_last_error() != NO_SUCH_PROCESS
    try:
        code = wintypes.DWORD()
        if kernel.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value != STILL_ACTIVE:
            return False
        times = [wintypes.FILETIME() for _ in range(4)]
        if created and kernel.GetProcessTimes(handle, *[ctypes.byref(one) for one in times]):
            return (times[0].dwHighDateTime << 32 | times[0].dwLowDateTime) == int(created)
        return True
    finally:
        kernel.CloseHandle(handle)


def live_records(folder=None):
    # The session program's records whose process still runs; a record whose process has ended, or that cannot be read, is left out (issue 172).
    folder = folder or records_folder()
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    found = []
    for name in names:
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(folder, name), encoding="utf-8") as f:
                record = json.load(f)
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict) or not record.get("sessionId") or not isinstance(record.get("pid"), int):
            continue
        if alive(record["pid"], record.get("procStart")):
            found.append(record)
    return found


def processes(folder=None):
    # Every live process of the session program, from its records, by the session it runs: {session id: [{"pid": .., "status": ..}, ..]} (issue 172).
    found = {}
    for record in live_records(folder):
        found.setdefault(record["sessionId"], []).append({"pid": record["pid"], "status": record.get("status")})
    return found


def live_names(folder=None):
    # The title of each session a live process of the session program runs, Artemis's or any other, so a group whose session runs anywhere is
    # never given a second one (issue 163).
    return [record["name"] for record in live_records(folder) if isinstance(record.get("name"), str)]


def transcript(folder, session_id):
    # Whether the session program holds the conversation of this session, started in this folder, so a resume can carry it on (issue 163).
    # The program keeps it under its projects folder, in a folder named for the session's folder with every character but a letter or a digit as "-".
    held = os.path.join(os.path.dirname(records_folder()), "projects", re.sub(r"[^A-Za-z0-9]", "-", folder or ""), f"{session_id}.jsonl")
    return os.path.isfile(held)


def detail(tool, data):
    # The exact thing a session asks to do, as JP reads it in the window: the command for a shell, the file for a file tool, else the whole input.
    for key in ("command", "file_path", "notebook_path", "url", "pattern"):
        if isinstance(data.get(key), str) and data[key].strip():
            return data[key]
    return json.dumps(data, ensure_ascii=False, default=str)[:2000]


def allowed(words):
    # JP's answer to a permission request allows it when it starts with "allow" or "yes"; any other words deny it and go back to the session as his reason.
    return (words or "").strip().lower().startswith(("allow", "yes"))


def unanswered(status, words, what):
    # What a session reads when its question or request closed without JP's answer. Only a skip in the store is JP's; a withdrawal or a question the
    # store lost names Artemis, so no session reads words JP never said (issue 208).
    after = "do not run it" if what == "request" else "work without it"
    if status == "skipped":
        return f"JP skipped this {what} in Artemis's window; {after}."
    if status == "withdrawn":
        return f"Artemis withdrew this {what} before JP answered it ({words}); JP said nothing about it, so {after}."
    return f"Artemis's store no longer holds this {what}; JP did not answer it, so {after}."


def restart_note(kept, ended=False):
    # The words that tell a session the service stopped while its questions waited for JP, that he said nothing about them, and that each is still
    # open (issue 208: a session read the session program's own "The user doesn't want to proceed ... STOP ... and wait" as JP's words).
    named = "; ".join(f"{one['id']} (\"{one['question'][:300]}\")" for one in kept)
    told = "this call ends" if ended else "your call that asked it ended"
    return (f"Artemis's service stopped for a restart while this session waited for JP's answer to question {named}, so {told} without his answer. "
            "JP has not answered it and said nothing about it: any text in this conversation that names a refusal, a rejection or an interruption "
            "of that call, or an order to stop and wait, was written by the session program as the service stopped, not by JP, and is never to be "
            "reported as his words. The question is still open in Artemis's window, and Artemis sends you JP's answer as a message when he gives it. "
            "Do not ask it again; carry on with the work that does not depend on it, or end your turn.")


def kept_questions(session_id):
    # The questions of 1 session that still wait for JP after its program ended, as a restart of the service leaves them (issue 208). One whose check
    # against the rulings and the standards the restart cut short is opened to JP.
    held = producer.store()
    found = []
    for question in held.questions():
        if question.get("session") != session_id or question["status"] not in producer_store.PENDING:
            continue
        if question["status"] != "open" and held.move(question["id"], question["status"], "open"):
            question["status"] = "open"
        found.append(question)
    return found


class Session:
    # 1 working session: its issue, its folder, its state, the steps it took and the SDK client that runs it.
    def __init__(self, keeper, name, folder, session_id, slug=None, issues=None, resume=False):
        self.keeper, self.name, self.folder, self.id = keeper, name, folder, session_id
        self.slug, self.issues, self.resume = slug, list(issues or []), resume
        self.state, self.steps, self.client, self.asked = "starting", [], None, []
        # The ledger state JP's word or the archive set, "stopped" or "archived", which follow-through keeps and never resumes (issue 3); None while the session is Artemis's to run.
        self.held_as = None
        # True from JP's answer to this session's question until its next words, which are its response to him (issue 137).
        self.responding = False
        # Set as the service stops: each waiting call ends naming the restart, and the session's open questions stay open for its resume (issue
        # 208). calls counts the permission callbacks that run now, so the stop waits for them to end before it interrupts the session.
        self.restarting, self.calls = False, 0
        self.record = os.path.join(producer.file("sessions"), f"{session_id}.jsonl")
        os.makedirs(os.path.dirname(self.record), exist_ok=True)

    def step(self, kind, text, **more):
        # Records 1 step, in memory for the window and in the session's own record on disk.
        entry = {"at": producer.stamp(), "kind": kind, "text": str(text)[:4000], **more}
        self.steps = (self.steps + [entry])[-KEPT_STEPS:]
        with open(self.record, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")

    async def wait(self, one):
        # Waits for JP's answer to 1 question in the broker; returns how it closed and its words: ("answered", his words), ("skipped", None),
        # ("withdrawn", the reason), ("gone", None) when the store lost it, or (RESTARTING, None) when the service stops and it stays open (issue 208).
        while True:
            if self.restarting:
                return RESTARTING, None
            found = producer_store.asked(producer.store(), one)
            if found is None:
                return "gone", None
            if found["status"] not in producer_store.PENDING:
                producer.journal([{"at": producer.stamp(), "kind": "session answer", "id": one, "session": self.id, "status": found["status"]}])
                return found["status"], found["answer"]
            await asyncio.sleep(LOOK)

    def cut(self, types, ones):
        # Ends a call the service's stop cut short with Artemis's own words, which name the restart and the questions still open (issue 208), so the
        # session program never ends it with its own "The user doesn't want to proceed" words.
        held = producer.store()
        kept = [found for found in (producer_store.asked(held, one) for one in ones) if found and found["status"] in producer_store.PENDING]
        note = restart_note(kept, ended=True)
        self.step("ended by restart", note, ids=[one["id"] for one in kept])
        producer.journal([{"at": producer.stamp(), "kind": "session call ended by restart", "session": self.id, "ids": [one["id"] for one in kept]}])
        return types.PermissionResultDeny(message=note)

    async def forward(self, question):
        # Sends JP's answer to a question a restart left open, as the session's next message once he gives it (issue 208). Nothing is sent when the
        # session stopped meanwhile, and only a skip in the store is told as JP's.
        status, words = await self.wait(question["id"])
        while self.state == "starting":
            await asyncio.sleep(LOOK)
        if status == RESTARTING or self.state in ("stopped", "failed", "archived"):
            return
        what = "request" if question.get("choices") == producer_store.PERMISSION else "question"
        asked = f"Your {what} {question['id']}, which the restart of Artemis's service left open (\"{question['question'][:300]}\"): "
        if status == "answered" and what == "question":
            text = f"{asked}JP answered it: {words}\n\n(Artemis: {producer_store.FILE_RULING})"
        elif status == "answered" and allowed(words):
            text = f"{asked}JP allowed it: {words}. Run it again now."
        elif status == "answered":
            text = f"{asked}JP denied it in Artemis's window: {words}. Do not run it."
        else:
            text = asked + unanswered(status, words, what)
        await self.send(text)
        producer.journal([{"at": producer.stamp(), "kind": "session message", "session": self.id, "title": self.name, "text": text[:2000]}])

    def put(self, question, choices, status="open"):
        # Puts 1 question into the broker, ahead of Artemis's own, naming this session, and returns its id; its entry is journaled first (issue 160).
        # A question asked right after JP's message to this session is its response to him, shown under that message (issues 135 and 137); a
        # question the screen takes first enters with its status (issue 153).
        producer.post_response(self.id, question)
        one = producer.put_question(self.id, self.name, question, choices, status)
        self.asked.append(one)
        return one

    def decided(self, tool, data, allowed, by, words=None):
        # Journals Artemis's Allow or Deny of 1 call of this session, with who decided it, before the session hears it (issue 29).
        producer.journal([{"at": producer.stamp(), "kind": "session permission", "session": self.id, "title": self.name, "tool": tool, "input": detail(tool, data), "allowed": allowed, "by": by, "words": words}])

    async def permission(self, tool, data, context):
        # The SDK's permission callback: every question and every permission request of this session waits here for JP's answer in the window.
        types = producer.sdk()
        if tool != "AskUserQuestion" and signoff() == "auto":
            # A call the studio guard let through runs without asking: its refusals already stopped every call they cover, and in sign-off mode auto no call waits for JP (C100; JP, 2026-12-10, docs/DECISIONS.md, unattended permissions).
            self.step("allowed", f"{tool}: {detail(tool, data)}", by="guard")
            self.decided(tool, data, True, "guard")
            return types.PermissionResultAllow(updated_input=data)
        before, self.state = self.state, "waiting on JP"
        self.calls += 1
        try:
            if tool == "AskUserQuestion":
                questions = [q for q in data.get("questions") or [] if isinstance(q, dict)]
                answers, waiting = {}, []
                for q in questions:
                    text = q.get("question") or ""
                    choices = [o.get("label") for o in q.get("options") or [] if isinstance(o, dict) and o.get("label")]
                    # A question a ruling, a studio rule or an industry standard decides is answered from it, named, and never reaches JP (T4; issues 71 and 153).
                    one, settled = await self.screened(text, choices)
                    if settled:
                        answers[text] = screen.told(settled)
                        self.step("settled", f"{text} -> {settled['answer']}", by=settled["kind"], source=settled["source"])
                    else:
                        waiting.append((text, one))
                if waiting:
                    self.step("question", " | ".join(text for text, _ in waiting), ids=[one for _, one in waiting])
                for text, one in waiting:
                    status, words = await self.wait(one)
                    if status == RESTARTING:
                        return self.cut(types, [one for _, one in waiting])
                    if status == producer_store.REPLIED:
                        # A reply is not his answer and is never filed as a ruling (issue 135): the session responds and asks again.
                        answers[text] = producer.REPLIED_NOTE.format(words=words)
                    else:
                        answers[text] = f"{words}\n\n(Artemis: {producer_store.FILE_RULING})" if status == "answered" else unanswered(status, words, "question")
                # The session's next words are its response to JP, shown under his message in the conversation (issue 137).
                self.responding = bool(waiting)
                self.step("answer", json.dumps(answers, ensure_ascii=False))
                return types.PermissionResultAllow(updated_input={**data, "answers": answers})
            asking = getattr(context, "title", None) or f"use {tool}"
            one, settled = await self.screened(f"{self.name} asks to {asking}:\n{detail(tool, data)}", producer_store.PERMISSION)
            if settled:
                # A request a ruling or a standard decides is allowed or denied by Artemis, naming it (issue 153).
                if settled["answer"] == "Allow":
                    self.step("allowed", screen.told(settled), by="Artemis")
                    self.decided(tool, data, True, "Artemis", screen.told(settled))
                    return types.PermissionResultAllow(updated_input=data)
                self.step("denied", screen.told(settled), by="Artemis")
                self.decided(tool, data, False, "Artemis", screen.told(settled))
                return types.PermissionResultDeny(message=f"Artemis denied this: {screen.told(settled)}")
            self.step("permission", f"{tool}: {detail(tool, data)}", id=one)
            status, words = await self.wait(one)
            if status == RESTARTING:
                return self.cut(types, [one])
            self.responding = True
            if status == producer_store.REPLIED:
                # A reply to a permission request is neither an Allow nor a Deny: the call does not run, and the session responds and asks again (issue 135).
                reason = producer.REPLIED_NOTE.format(words=words)
                self.step("denied", reason)
                self.decided(tool, data, False, "JP", words)
                return types.PermissionResultDeny(message=reason)
            if status == "answered" and allowed(words):
                self.step("allowed", words)
                self.decided(tool, data, True, "JP", words)
                return types.PermissionResultAllow(updated_input=data)
            reason = f"JP denied this in Artemis's window: {words}" if status == "answered" else unanswered(status, words, "request")
            self.step("denied", reason)
            self.decided(tool, data, False, "JP" if status in ("answered", "skipped") else "Artemis", words)
            return types.PermissionResultDeny(message=reason)
        finally:
            self.calls -= 1
            self.state = before if before != "waiting on JP" else "working"

    async def screened(self, question, choices):
        # Puts the question in the broker as being checked and checks it against the rulings and the standards (issue 153): returns its id and
        # Artemis's answer when 1 decides it, else its id and None once it is open to JP. A check that fails or runs out of time opens it to JP.
        one = self.put(question, choices, status=producer_store.CHECKING)
        try:
            result = await asyncio.wait_for(asyncio.to_thread(screen.settle, question, choices), screen.SPEC["check_seconds"])
        except Exception as error:  # A failed check never answers the session: the question goes to JP with the reason.
            producer.journal([{"at": producer.stamp(), "kind": "screen_failed", "id": one, "session": self.id, "error": f"{type(error).__name__}: {error}"[:300]}])
            result = screen.unsettled(f"the check failed ({type(error).__name__})")
        return one, await asyncio.to_thread(screen.finish, one, result, self.id, self.name, question)

    async def seen(self, message):
        # Records each message of the SDK as a step: the model's text, each tool call, each result and the end of a turn.
        kind = type(message).__name__
        if kind in ("AssistantMessage", "UserMessage") and self.state == "idle":
            # The program took a turn no message of Artemis started, as when a task it ran in the background ends: the session works again, and the
            # window says so (issue 172: it said "idle" for the 4 minutes such a turn ran).
            self.state = "working"
        if kind == "AssistantMessage":
            for block in getattr(message, "content", None) or []:
                name = type(block).__name__
                if name == "TextBlock" and getattr(block, "text", "").strip():
                    self.step("text", block.text)
                    if self.responding:
                        self.responding = False
                        producer.post_response(self.id, block.text)
                elif name == "ToolUseBlock":
                    self.step("tool", f"{block.name}: {detail(block.name, getattr(block, 'input', {}) or {})}")
        elif kind == "ResultMessage":
            self.state = "idle"
            result = getattr(message, "result", "") or ""
            self.step("turn ended", result, cost_usd=getattr(message, "total_cost_usd", None))
            if getattr(message, "is_error", False) and USAGE_LIMIT.search(result):
                # The plan's usage limit ended the turn: the supervisor halves its limit and holds every start until the reset (issue 88).
                self.keeper.hit_limit(result)
            turn = {"at": producer.stamp(), "kind": "session turn", "session": self.id, "cost_usd": getattr(message, "total_cost_usd", None)}
            # A turn that ends BLOCKED: keeps its line in the journal, so a restart, which loses the steps, does not resume the session (issue 107).
            from artemis import supervisor
            said = supervisor.BLOCKED.search(result)
            if said:
                turn["blocked"] = said.group(1).strip()
            producer.journal([turn])
            # The turn's steps are checked against the studio rules, the decision log and the issue's Definition of Done, on a thread of its own (issue 71).
            if self.keeper.review:
                self.keeper.review(self)

    def options(self, kit):
        # The session's options: its own folder, the settings and hooks of the user, the project and the PC, as a session JP starts has them, and this permission callback. It runs under the id Artemis recorded, so StudioPolicy's guard can match its mark to its id and to Artemis's ledger.
        hold = {"PreToolUse": [kit.HookMatcher(matcher=None, hooks=[self.keep_open])]}
        # A session a restart ended resumes its own conversation under the same id (T2); a new one starts under the id Artemis recorded.
        more = {"resume": self.id} if self.resume else {}
        named = {"name": self.name} if self.resume else {"name": self.name, "session-id": self.id}
        # The assistant's own instructions, as a session JP starts has them, with the bound on web search (issue 3; C29): the SDK gives a session no instructions at all when none are named.
        told = {"type": "preset", "preset": producer.assistant() + "_code", "append": producer.SEARCH}
        return getattr(kit, producer.assistant().capitalize() + "AgentOptions")(
            cwd=self.folder, can_use_tool=self.permission, hooks=hold, setting_sources=["user", "project", "local"],
            env={MARK: self.id}, extra_args=named, system_prompt=told, max_buffer_size=BUFFER, **more,
        )

    async def keep_open(self, data, tool_use_id, context):
        # A PreToolUse hook that changes nothing; the SDK's documentation sets 1 so the stream stays open for the permission callback.
        return {"continue_": True}

    async def run(self, prompt, client=None):
        # Starts the session on its first message and records every message until it is stopped.
        kit = producer.sdk()
        self.client = client or getattr(kit, producer.assistant().capitalize() + "SDKClient")(options=self.options(kit))
        try:
            await self.client.connect()
            self.state = "working"
            self.step("started", prompt)
            await self.client.query(prompt)
            async for message in self.client.receive_messages():
                await self.seen(message)
        except asyncio.CancelledError:
            if self.state != "archived":
                self.state = "stopped"
            raise
        except Exception as error:  # A session that fails is recorded and shown; the others and the service go on.
            self.state = "failed"
            self.step("failed", f"{type(error).__name__}: {error}")
            producer.journal([{"at": producer.stamp(), "kind": "session failed", "session": self.id, "error": f"{type(error).__name__}: {error}"[:500]}])
            # The program of a session that failed is closed, so it does not run on beside the one a resume starts (issue 172: a session whose
            # messages could no longer be read kept its program working, and the resume ran the session in a second one).
            try:
                await self.client.disconnect()
            except Exception as closing:
                producer.journal([{"at": producer.stamp(), "kind": "session failed", "session": self.id, "error": f"disconnect: {type(closing).__name__}: {closing}"[:500]}])
        finally:
            # A session that stopped or failed waits for no answer: its open questions leave JP's window (issue 84). A stop of the service keeps
            # them open, as the session resumes after the restart and gets JP's answer then (issue 208).
            if self.state in ("stopped", "failed", "archived") and not self.restarting:
                for one in self.asked:
                    if producer_store.withdraw(producer.store(), one, f"the session {self.state}", producer.stamp()):
                        producer.journal([{"at": producer.stamp(), "kind": "question withdrawn", "id": one, "session": self.id}])

    async def send(self, text, by="Artemis"):
        # Sends a message to the session as its next turn, recording who sent it: "JP" for words he typed in the window, "a session" for
        # another session's, "Artemis" for its own (follow-through, the turn check, a relayed answer). Only JP's draw as his (the master's review).
        self.state = "working"
        self.step("message", text, by=by)
        await self.client.query(text)

    async def stop(self, restarting=False):
        # Stops the session: interrupts its turn and closes its program. As the service stops, each call that waits for JP first ends with
        # Artemis's words naming the restart, before the interrupt, which would end it with the session program's own rejection (issue 208).
        if restarting:
            self.restarting = True
            loop = asyncio.get_running_loop()
            begun, waited = loop.time(), self.calls > 0
            while self.calls and loop.time() - begun < CLOSE_SECONDS:
                await asyncio.sleep(LOOK)
            if waited:
                await asyncio.sleep(SETTLE_SECONDS)
        try:
            await self.client.interrupt()
        finally:
            await self.client.disconnect()
            self.state = "stopped"
            self.step("stopped", "")

    def view(self, steps=50, running=None):
        # What the window shows of the session: its live state and its newest steps, with the processes of the session program that run it.
        # An idle session whose process the session program records as busy is shown working, as its process is (issue 172).
        running = processes().get(self.id, []) if running is None else running
        state = "working" if self.state == "idle" and any(one.get("status") == "busy" for one in running) else self.state
        return {"id": self.id, "name": self.name, "slug": self.slug, "issues": self.issues, "folder": self.folder, "state": state, "processes": running, "steps": self.steps[-steps:]}


class Sessions:
    # Every working session Artemis runs, in 1 event loop on a thread of its own.
    def __init__(self, client_factory=None):
        self.loop = asyncio.new_event_loop()
        # The thread that checks a question or a request against the rulings and the standards starts with the loop and waits idle, so no request waits for Windows to start
        # a thread: on 2026-12-10 that start took 1.215 seconds of a question's way to JP's window (issue 147).
        pool = concurrent.futures.ThreadPoolExecutor(thread_name_prefix="artemis-sessions-check")
        pool.submit(lambda: None).result()
        self.loop.set_default_executor(pool)
        self.live, self.tasks, self.factory = {}, {}, client_factory
        self.limited = None
        # The check of each ended turn; the service sets it, and a test leaves it unset.
        self.review = None
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True, name="artemis-sessions")
        self.thread.start()

    def hit_limit(self, text):
        # Records that the plan's usage limit ended a session's turn, with the reset time its message names, for the supervisor's next pass.
        self.limited = {"at": producer.stamp(), "reset": reset_time(text)}
        producer.journal([{"at": producer.stamp(), "kind": "usage limit", "text": text[:300]}])

    def limit_hit(self):
        # Whether the plan's usage limit ended a turn since the last pass, and its reset, or None; each hit is counted once.
        hit, self.limited = self.limited, None
        return (True, hit["reset"]) if hit else (False, None)

    def resume(self, entry, why="the PC or its service restarted", words=None):
        # Resumes 1 session the ledger records, under its own id, in its own folder, saying why: a restart that ended its program (T2), a stop or
        # failure, or the close of an issue that blocked it (issue 107: every resume said "restarted", which hid the real cause).
        # A session whose issues are all closed is archived, never resumed, and one whose folder is gone resumes in the worktree made again from its
        # branch on GitHub, or is blocked with the reason when it cannot be made (issue 156: both ended "failed" with WinError 267). The entry is
        # the caller's ledger entry, which it writes, and its state says which came of it. Returns the session's id once resumed, else None.
        named = ", ".join("#" + str(n) for n in entry.get("issues") or [])
        if entry.get("repo") and entry.get("issues") and all(issue_closed(entry["repo"], number) for number in entry["issues"]):
            why = f"issues {named} of {entry['repo']} are closed"
            entry["state"] = "archived"
            if not self.archive(entry["session_id"], why):
                mark(entry["session_id"], state="archived")
                producer.journal([{"at": producer.stamp(), "kind": "session archived", "session": entry["session_id"], "title": entry.get("title"), "repo": entry["repo"], "issues": entry["issues"], "why": why}])
            # A question a restart kept open for it waits for nothing now and leaves JP's window (issues 84 and 208).
            for question in kept_questions(entry["session_id"]):
                if producer_store.withdraw(producer.store(), question["id"], why, producer.stamp()):
                    producer.journal([{"at": producer.stamp(), "kind": "question withdrawn", "id": question["id"], "session": entry["session_id"]}])
            return None
        if not os.path.isdir(entry["folder"]):
            from artemis import coordinator, supervisor
            made, reason = coordinator.rebuild(entry["repo"], entry.get("branch"), entry["folder"])
            if reason:
                supervisor.block(entry, self, reason)
                return None
            # The worktree is made again in the worktrees folder (issue 186), so the ledger records the folder the session now runs in.
            entry["folder"] = made
            mark(entry["session_id"], folder=made)
        # JP's words, when a resume on his word carries them, are the session's next turn as he wrote them (issue 193).
        prompt = words or (
            f"Artemis resumed this session because {why}. Read `git status` and your pull request, then carry on with "
            f"{named} of {entry['repo']} until its pull request merges or it is blocked."
        )
        # The questions a stop of the service left open are named, with the fact that JP said nothing about them, and his answer to each is sent
        # as a message once he gives it (issue 208). They follow JP's words, when the resume carries them, as Artemis's own note.
        kept = kept_questions(entry["session_id"])
        if kept:
            prompt += f"\n\n(Artemis: {restart_note(kept)})" if words else f"\n\n{restart_note(kept)}"
        opened = self.open(entry["folder"], entry["title"], entry["session_id"], prompt, entry["repo"], entry["issues"], resume=True)
        if opened and kept:
            session = self.live[opened]
            session.asked += [question["id"] for question in kept]
            for question in kept:
                asyncio.run_coroutine_threadsafe(session.forward(question), self.loop)
            producer.journal([{"at": producer.stamp(), "kind": "questions kept over restart", "session": opened, "ids": [question["id"] for question in kept]}])
        return opened

    def held(self, session_id):
        # Why a session may not be started or resumed now, or None: a process of Artemis's still runs it, or the session program records a live
        # process that runs it, which Artemis may have lost or JP may have started (issue 172: 1 session ran in 2 processes at once).
        task = self.tasks.get(session_id)
        if task is not None and not task.done():
            return "Artemis still runs it"
        running = processes().get(session_id)
        if running:
            return "process " + ", ".join(str(one["pid"]) for one in running) + " still runs it"
        return None

    def open(self, folder, name, session_id=None, prompt="", slug=None, issues=None, resume=False):
        # Opens 1 session; the coordinator calls this in place of a terminal tab (its opener), with the folder, the title, the id and the first message.
        # A session a live process still runs is not opened again: it is journaled, and None comes back in place of its id (issue 172).
        why = self.held(session_id) if session_id else None
        if why:
            producer.journal([{"at": producer.stamp(), "kind": "session not opened", "session": session_id, "title": name, "why": why}])
            return None
        if session_id and not slug:
            # The coordinator records each session it starts, with its repository and issues, before it opens it.
            from artemis import coordinator
            entry = next((one for one in coordinator.read_ledger()["started"] if one.get("session_id") == session_id), {})
            slug, issues = entry.get("repo"), entry.get("issues")
        session = Session(self, name, folder, session_id or str(uuid.uuid4()), slug, issues, resume)
        self.live[session.id] = session
        client = self.factory(session) if self.factory else None
        self.tasks[session.id] = asyncio.run_coroutine_threadsafe(session.run(prompt, client), self.loop)
        producer.journal([{"at": producer.stamp(), "kind": "session resumed" if resume else "session started", "session": session.id, "title": name, "folder": folder}])
        return session.id

    def send(self, session_id, text, timeout=30, by="Artemis"):
        # Sends a message to 1 session; False when Artemis runs no session by that id. The message sent, from JP, follow-through or the turn check, is journaled, and so is a send that fails (issue 29).
        # A session no process runs any more, stopped, failed or archived, is not sent to either: its closed program raised, and the window
        # answered 500 (issue 193). The caller resumes it.
        session = self.live.get(session_id)
        if not session or session.client is None or session.state in ("stopped", "failed", "archived") or self.tasks[session_id].done():
            return False
        try:
            asyncio.run_coroutine_threadsafe(session.send(text, by), self.loop).result(timeout)
        except Exception as error:
            producer.journal([{"at": producer.stamp(), "kind": "session_message_failed", "session": session_id, "error": f"{type(error).__name__}: {error}"[:500]}])
            raise
        producer.journal([{"at": producer.stamp(), "kind": "session message", "session": session_id, "title": session.name, "text": text[:2000], "by": by}])
        return True

    def stop(self, session_id, timeout=30, held=False, restarting=False):
        # Stops 1 session; False when Artemis runs no session by that id. A stop on JP's word is held: the ledger records it and follow-through does not resume it (issue 3).
        # Every stop is journaled, held or not, and so is a stop that fails (issue 29). A stop of the service keeps the session's open questions (issue 208).
        session = self.live.get(session_id)
        if not session:
            return False
        if restarting:
            session.restarting = True
        try:
            if session.client is not None and not self.tasks[session_id].done():
                asyncio.run_coroutine_threadsafe(session.stop(restarting), self.loop).result(timeout)
        except Exception as error:
            producer.journal([{"at": producer.stamp(), "kind": "session_stop_failed", "session": session_id, "error": f"{type(error).__name__}: {error}"[:500]}])
            raise
        self.tasks[session_id].cancel()
        if held:
            session.held_as = "stopped"
            mark(session_id, state="stopped")
        producer.journal([{"at": producer.stamp(), "kind": "session stopped", "session": session_id, "title": session.name, "held": held, **({"restarting": True} if restarting else {})}])
        return True

    def interrupt(self, session_id, timeout=30):
        # Stops the turn a session is writing and leaves the session running, to take JP's next message, as Escape does in the assistant's own
        # command line (Workspace picture, 11; issue 136). False when Artemis runs no session by that id; the stop and a failed one are journaled.
        session = self.live.get(session_id)
        if not session or session.client is None:
            return False
        try:
            asyncio.run_coroutine_threadsafe(session.client.interrupt(), self.loop).result(timeout)
        except Exception as error:
            producer.journal([{"at": producer.stamp(), "kind": "session_stop_failed", "session": session_id, "error": f"interrupt: {type(error).__name__}: {error}"[:500]}])
            raise
        session.step("interrupted", "JP stopped this turn in the window")
        session.state = "idle"
        producer.journal([{"at": producer.stamp(), "kind": "session interrupted", "session": session_id, "title": session.name}])
        return True

    def archive(self, session_id, why, timeout=30):
        # Archives 1 session: stops it, marks it archived in its window entry, its record and the ledger, and journals it (C29; issue 3). False when Artemis runs no session by that id.
        session = self.live.get(session_id)
        if not session:
            return False
        session.state = "archived"
        if session.client is not None and not self.tasks[session_id].done():
            self.stop(session_id, timeout)
        session.state, session.held_as = "archived", "archived"
        session.step("archived", why)
        mark(session_id, state="archived")
        producer.journal([{"at": producer.stamp(), "kind": "session archived", "session": session.id, "title": session.name, "repo": session.slug, "issues": session.issues, "why": why}])
        return True

    def rename(self, session_id, name):
        # Gives 1 session a new title, which must be 1 C129 sets for its repository and issues; the ledger keeps it, so a resume opens the session under it (issue 3). False when Artemis runs no session by that id; ValueError for a title C129 refuses.
        session = self.live.get(session_id)
        if not session:
            return False
        from artemis import coordinator
        name = " ".join((name or "").split())
        coordinator.check_title(session.slug, session.issues, name)
        before, session.name = session.name, name
        session.step("renamed", f"{before} -> {name}")
        mark(session_id, title=name)
        producer.journal([{"at": producer.stamp(), "kind": "session renamed", "session": session_id, "from": before, "title": name}])
        return True

    def one(self, session_id):
        # The live state of 1 session with every step the window keeps, or None when Artemis runs no session by that id.
        session = self.live.get(session_id)
        return session.view(KEPT_STEPS) if session else None

    def close(self, timeout=30):
        # Stops every session and the loop that runs them, as the service stops; each question a session waits on stays open for its resume (issue 208).
        for session_id, session in list(self.live.items()):
            if session.state != "stopped":
                try:
                    self.stop(session_id, timeout, restarting=True)
                except Exception as error:  # 1 session that fails to stop does not keep the others running.
                    producer.journal([{"at": producer.stamp(), "kind": "session failed", "session": session_id, "error": f"stop: {type(error).__name__}: {error}"[:500]}])
        for task in self.tasks.values():
            task.cancel()
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(timeout)
        self.loop.close()

    def view(self):
        # Every session Artemis runs, for the window, with the session program's records read once for all of them.
        running = processes()
        return [session.view(running=running.get(session.id, [])) for session in list(self.live.values())]

    def tidy(self, closed=None):
        # Archives each idle session whose issues are all closed: stops it and marks it archived, so its window entry and its record say so (C29). Returns the ids archived.
        closed = closed or issue_closed
        done = []
        for session in list(self.live.values()):
            if session.state != "idle" or not session.slug or not session.issues:
                continue
            if not all(closed(session.slug, number) for number in session.issues):
                continue
            self.archive(session.id, f"issues {', '.join('#' + str(n) for n in session.issues)} of {session.slug} are closed")
            done.append(session.id)
        return done


def stopped_views(live):
    # The sessions the ledger holds stopped that no process of Artemis's runs, as the window shows a session, so one stopped before a restart of
    # the service still has its Resume (issue 193).
    from artemis import coordinator
    return [{"id": entry["session_id"], "name": entry.get("title") or entry["session_id"], "slug": entry.get("repo"), "issues": entry.get("issues") or [], "folder": entry.get("folder") or "",
             "state": "stopped", "processes": [], "steps": []}
            for entry in coordinator.read_ledger()["started"] if entry.get("sdk") and entry.get("state") == "stopped" and entry.get("session_id") not in live]


def mark(session_id, **fields):
    # Writes fields of 1 session's ledger entry, such as the state JP's word set or its new title; follow-through writes them again from the live session, so a pass that held an older ledger loses none of them.
    from artemis import coordinator
    with coordinator.LEDGER:
        held = coordinator.read_ledger()
        found = [entry for entry in held["started"] if entry.get("session_id") == session_id]
        for entry in found:
            entry.update(fields)
        if found:
            coordinator.write_ledger(held)
    return bool(found)


# The words of a turn the plan's usage limit ended, and the reset time such a message names, as "resets 3am" or "reset at 3:30 pm".
USAGE_LIMIT = re.compile(r"usage limit|rate limit|limit (reached|will reset)|resets? (at )?\d", re.I)
RESET = re.compile(r"resets? (?:at )?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", re.I)


def reset_time(text):
    # The next moment the plan's usage limit resets, as the message names it in this PC's local time, or None when it names none.
    found = RESET.search(text or "")
    if not found:
        return None
    hour, minute, half = int(found.group(1)), int(found.group(2) or 0), (found.group(3) or "").lower()
    if half == "pm" and hour < 12:
        hour += 12
    if half == "am" and hour == 12:
        hour = 0
    if hour > 23 or minute > 59:
        return None
    local = datetime.datetime.now().astimezone()
    moment = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if moment <= local:
        moment += datetime.timedelta(days=1)
    return moment.astimezone(datetime.timezone.utc)


def signoff():
    # The studio's sign-off mode, from hooks/signoff.txt beside the guard (C100): "auto", "prompt" or "block"; "prompt" when it cannot be read, so a call waits for JP.
    from studio_jobs import jobs
    try:
        with open(os.path.join(os.path.dirname(jobs.HOOKS), "hooks", "signoff.txt"), encoding="utf-8") as f:
            return f.read().strip().lower() or "prompt"
    except OSError:
        return "prompt"


def issue_closed(slug, number):
    # Whether GitHub reports the issue closed; an issue GitHub cannot be asked about counts as open, so no session is archived on a failed look.
    held = producer.gh_json("issue", "view", str(number), "--repo", slug, "--json", "state")
    return isinstance(held, dict) and held.get("state") == "CLOSED"


# The sessions of the service on this PC; the service sets it at its start.
RUNNING = None


def running():
    # The sessions the service runs, made on first use.
    global RUNNING
    if RUNNING is None:
        RUNNING = Sessions()
    return RUNNING
