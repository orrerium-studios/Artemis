import asyncio
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.parse
import urllib.request

# Usage: py -3.13 tests/test_sessions.py
# Runs Artemis's working sessions (issue 69) against a stand-in for the Agent SDK, so no test starts a model: the stand-in client asks the permission callback as the SDK does, and the test answers in the broker as JP does in the window.
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from artemis import producer, producer_store, sessions


class Allow:
    def __init__(self, updated_input=None):
        self.updated_input = updated_input


class Deny:
    def __init__(self, message=""):
        self.message = message


class HookMatcher:
    def __init__(self, matcher=None, hooks=()):
        self.matcher, self.hooks = matcher, list(hooks)


class Options:
    def __init__(self, **given):
        self.given = given


class ResultMessage:
    def __init__(self, result="", total_cost_usd=0.0):
        self.result, self.total_cost_usd = result, total_cost_usd


class Client:
    # Stands in for the SDK's client: each query asks the permission callback for the requests the test set, as the SDK does before a tool runs, then ends the turn.
    def __init__(self, session, requests):
        self.session, self.requests, self.queries, self.results, self.stopped = session, list(requests), [], [], False
        self.turns = asyncio.Queue()

    async def connect(self):
        pass

    async def query(self, prompt):
        self.queries.append(prompt)
        await self.turns.put(prompt)

    async def receive_messages(self):
        while True:
            await self.turns.get()
            while self.requests:
                tool, data, title = self.requests.pop(0)
                self.results.append(await self.session.permission(tool, data, types.SimpleNamespace(title=title)))
            yield ResultMessage("Done.", 0.25)

    async def interrupt(self):
        self.stopped = True

    async def disconnect(self):
        pass


class Base(unittest.TestCase):
    # The data folder, the stand-in SDK and the helpers every case of the sessions shares.
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(setattr, producer, "DATA", producer.DATA)
        producer.DATA = self.root
        kit = types.SimpleNamespace(PermissionResultAllow=Allow, PermissionResultDeny=Deny, HookMatcher=HookMatcher, ToolAgentOptions=Options)
        for name, stand_in in (("assistant", lambda: "tool"), ("sdk", lambda: kit)):
            self.addCleanup(setattr, producer, name, getattr(producer, name))
            setattr(producer, name, stand_in)
        self.clients = []
        # These cases take the studio's sign-off mode as prompt, so a request waits for JP; AutoCase takes it as auto.
        self.addCleanup(setattr, sessions, "signoff", sessions.signoff)
        sessions.signoff = lambda: self.mode
        self.mode = "prompt"

    def start(self, requests, prompt="Work on issue 7."):
        def factory(session):
            self.clients.append(Client(session, requests))
            return self.clients[-1]

        running = sessions.Sessions(client_factory=factory)
        self.addCleanup(running.close)
        one = running.open(self.root, "Artemis: #7 A session", prompt=prompt)
        return running, one

    def open_question(self, limit=1.0):
        # The first open question in the broker and the seconds it took to arrive.
        begun = time.monotonic()
        while time.monotonic() - begun < limit:
            found = producer_store.next_question(producer.store())
            if found:
                return found, time.monotonic() - begun
            time.sleep(0.01)
        self.fail(f"no question reached the broker within {limit} seconds")

    def settled(self, running, one, state="idle", limit=5.0):
        begun = time.monotonic()
        while time.monotonic() - begun < limit:
            if running.live[one].state == state:
                return
            time.sleep(0.01)
        self.fail(f"the session is {running.live[one].state}, not {state}")

class SessionsCase(Base):
    def test_a_permission_request_reaches_the_window_within_1_second_and_jp_allows_it(self):
        running, one = self.start([("Bash", {"command": "git push -u origin sessions-7"}, "run git push")])
        found, seconds = self.open_question()
        self.assertLess(seconds, 1.0)
        self.assertEqual(found["question"], "Artemis: #7 A session asks to run git push:\ngit push -u origin sessions-7")
        self.assertEqual(json.loads(found["choices"]) if isinstance(found["choices"], str) else found["choices"], ["Allow", "Deny"])
        self.assertEqual(found["why"], "From the session Artemis: #7 A session")
        self.assertEqual(running.live[one].state, "waiting on JP")
        producer_store.answer(producer.store(), found["id"], "Allow", producer.stamp())
        self.settled(running, one)
        result = self.clients[0].results[0]
        self.assertIsInstance(result, Allow)
        self.assertEqual(result.updated_input, {"command": "git push -u origin sessions-7"})
        kinds = [step["kind"] for step in running.live[one].steps]
        self.assertEqual(kinds, ["started", "permission", "allowed", "turn ended"])
        # Every step is also in the session's own record on disk.
        with open(os.path.join(self.root, "sessions", f"{one}.jsonl"), encoding="utf-8") as f:
            self.assertEqual([json.loads(line)["kind"] for line in f], kinds)

    def test_jp_denies_a_request_and_his_words_go_back_to_the_session(self):
        running, one = self.start([("Write", {"file_path": "C:/x.txt", "content": "x"}, None)])
        found, _ = self.open_question()
        self.assertEqual(found["question"], "Artemis: #7 A session asks to use Write:\nC:/x.txt")
        producer_store.answer(producer.store(), found["id"], "Not that file", producer.stamp())
        self.settled(running, one)
        result = self.clients[0].results[0]
        self.assertIsInstance(result, Deny)
        self.assertEqual(result.message, "JP denied this in Artemis's window: Not that file")

    def test_a_skipped_request_is_denied(self):
        running, one = self.start([("Bash", {"command": "rm x"}, None)])
        found, _ = self.open_question()
        producer_store.answer(producer.store(), found["id"], "", producer.stamp(), skip=True)
        self.settled(running, one)
        self.assertIsInstance(self.clients[0].results[0], Deny)

    def test_a_question_of_the_session_reaches_the_window_and_jp_answers_it(self):
        asked = {"questions": [{"question": "Which branch?", "header": "Branch", "multiSelect": False, "options": [{"label": "working", "description": "a"}, {"label": "main", "description": "b"}]}]}
        running, one = self.start([("AskUserQuestion", asked, None)])
        found, seconds = self.open_question()
        self.assertLess(seconds, 1.0)
        self.assertEqual(found["question"], "Which branch?")
        producer_store.answer(producer.store(), found["id"], "working", producer.stamp())
        self.settled(running, one)
        result = self.clients[0].results[0]
        self.assertIsInstance(result, Allow)
        # The session is told to file JP's answer as a ruling (C121; issue 75).
        self.assertEqual(result.updated_input["answers"], {"Which branch?": f"working\n\n(Artemis: {producer_store.FILE_RULING})"})
        self.assertEqual(result.updated_input["questions"], asked["questions"])

    def test_jp_sends_a_message_and_stops_the_session(self):
        running, one = self.start([])
        self.settled(running, one)
        self.assertTrue(running.send(one, "Push the branch now."))
        self.settled(running, one)
        self.assertEqual(self.clients[0].queries, ["Work on issue 7.", "Push the branch now."])
        self.assertFalse(running.send("no-such-id", "x"))
        self.assertTrue(running.stop(one))
        self.assertTrue(self.clients[0].stopped)
        self.assertEqual(running.live[one].state, "stopped")
        self.assertEqual(running.view()[0]["name"], "Artemis: #7 A session")

    def test_an_idle_session_whose_issues_are_closed_is_archived_and_one_with_an_open_issue_runs_on(self):
        from artemis import coordinator
        held = coordinator.read_ledger()
        held["started"] += [{"session_id": "s-done", "repo": "o/r", "issues": [7, 8]}, {"session_id": "s-open", "repo": "o/r", "issues": [9]}]
        coordinator.write_ledger(held)

        def factory(session):
            self.clients.append(Client(session, []))
            return self.clients[-1]

        running = sessions.Sessions(client_factory=factory)
        self.addCleanup(running.close)
        running.open(self.root, "Artemis: #7 Done", session_id="s-done", prompt="Go.")
        running.open(self.root, "Artemis: #9 Open", session_id="s-open", prompt="Go.")
        self.settled(running, "s-done")
        self.settled(running, "s-open")
        self.assertEqual((running.live["s-done"].slug, running.live["s-done"].issues), ("o/r", [7, 8]))
        asked = []

        def closed(slug, number):
            asked.append((slug, number))
            return number in (7, 8)

        self.assertEqual(running.tidy(closed), ["s-done"])
        self.assertEqual(running.live["s-done"].state, "archived")
        self.assertTrue(self.clients[0].stopped)
        self.assertEqual(running.live["s-open"].state, "idle")
        self.assertFalse(self.clients[1].stopped)
        self.assertIn(("o/r", 9), asked)
        self.assertIn("session archived", [entry["kind"] for entry in producer.journal_tail(50)])

    def test_the_options_carry_the_folder_the_settings_the_mark_and_the_title(self):
        session = sessions.Session(None, "Artemis: #7 A session", self.root, "id-1")
        given = session.options(producer.sdk()).given
        self.assertEqual(given["cwd"], self.root)
        self.assertEqual(given["setting_sources"], ["user", "project", "local"])
        self.assertEqual(given["env"], {sessions.MARK: "id-1"})
        self.assertEqual(given["extra_args"], {"name": "Artemis: #7 A session", "session-id": "id-1"})
        self.assertEqual(given["can_use_tool"], session.permission)
        self.assertEqual(len(given["hooks"]["PreToolUse"]), 1)

    def test_the_window_lists_messages_and_stops_sessions(self):
        running, one = self.start([])
        self.settled(running, one)
        self.addCleanup(setattr, sessions, "RUNNING", sessions.RUNNING)
        sessions.RUNNING = running
        server = producer.serve(lambda prompt, resume=None: {"text": "", "cost_usd": 0, "usage": {}, "turns": 0, "session": None}, port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        shown = json.loads(urllib.request.urlopen(base + "/sessions", timeout=10).read().decode("utf-8"))
        self.assertEqual([(each["id"], each["state"]) for each in shown], [(one, "idle")])

        def post(path, **given):
            return urllib.request.urlopen(urllib.request.Request(base + path, data=urllib.parse.urlencode(given).encode()), timeout=10)

        self.assertEqual(post("/sessions/message", id=one, words="Go on.").read().decode("utf-8"), "Sent.")
        with self.assertRaises(urllib.error.HTTPError) as missing:
            post("/sessions/message", id="no-such-id", words="Go on.")
        self.assertEqual(missing.exception.code, 404)
        self.assertEqual(post("/sessions/stop", id=one).read().decode("utf-8"), "Stopped.")
        self.assertEqual(running.live[one].state, "stopped")
        # The command line's start reaches the coordinator in this program, which opens the session through the window's runner.
        from artemis import coordinator
        begun = []
        self.addCleanup(setattr, coordinator, "start_existing", coordinator.start_existing)
        coordinator.start_existing = lambda slug, numbers: begun.append((slug, numbers)) or {"title": "t", "session_id": "s", "folder": "f", "branch": "b"}
        self.assertEqual(json.loads(post("/sessions/start", slug="o/r", issues="#7 #8").read().decode("utf-8"))["session_id"], "s")
        self.assertEqual(begun, [("o/r", [7, 8])])
        coordinator.start_existing = lambda slug, numbers: (_ for _ in ()).throw(RuntimeError("Not started: busy."))
        with self.assertRaises(urllib.error.HTTPError) as refused:
            post("/sessions/start", slug="o/r", issues="#7")
        self.assertEqual((refused.exception.code, refused.exception.read().decode("utf-8")), (409, "Not started: busy."))
        with self.assertRaises(urllib.error.HTTPError) as bad:
            post("/sessions/start", slug="not a repo", issues="#7")
        self.assertEqual(bad.exception.code, 400)


class AutoCase(Base):
    def test_in_sign_off_mode_auto_a_call_the_guard_let_through_runs_without_asking(self):
        # JP, 2026-12-10, docs/DECISIONS.md, unattended permissions: the guard's refusals stay refusals and no other call waits for him.
        self.mode = "auto"
        running, one = self.start([("Bash", {"command": "git push -u origin sessions-7"}, "run git push")])
        self.settled(running, one)
        self.assertIsInstance(self.clients[0].results[0], Allow)
        self.assertIsNone(producer_store.next_question(producer.store()))
        self.assertEqual([step["kind"] for step in running.live[one].steps], ["started", "allowed", "turn ended"])

    def test_in_sign_off_mode_auto_a_question_still_reaches_jp(self):
        self.mode = "auto"
        running, one = self.start([("AskUserQuestion", {"questions": [{"question": "Ship it?", "options": [{"label": "Yes"}, {"label": "No"}]}]}, "")])
        found, _ = self.open_question()
        self.assertEqual(found["question"], "Ship it?")


class ResumeCase(Base):
    def test_a_resumed_session_reopens_its_own_conversation_and_a_new_one_takes_its_recorded_id(self):
        running = sessions.Sessions(client_factory=lambda session: None)
        self.addCleanup(running.close)
        kit = producer.sdk()
        fresh = sessions.Session(running, "Beam: #4 Work", self.root, "id-4", "orrerium-studios/Beam", [4])
        again = sessions.Session(running, "Beam: #4 Work", self.root, "id-4", "orrerium-studios/Beam", [4], resume=True)
        self.assertEqual(fresh.options(kit).given["extra_args"], {"name": "Beam: #4 Work", "session-id": "id-4"})
        self.assertNotIn("resume", fresh.options(kit).given)
        self.assertEqual(again.options(kit).given["resume"], "id-4")
        self.assertEqual(again.options(kit).given["extra_args"], {"name": "Beam: #4 Work"})

    def test_a_turn_the_usage_limit_ended_is_counted_once_with_its_reset(self):
        running = sessions.Sessions(client_factory=lambda session: None)
        self.addCleanup(running.close)
        session = sessions.Session(running, "Beam: #4 Work", self.root, "id-4")
        message = ResultMessage("You've hit your usage limit. Your limit resets 3am.")
        message.is_error = True
        asyncio.run(session.seen(message))
        hit, reset = running.limit_hit()
        self.assertTrue(hit)
        self.assertEqual(reset.astimezone().hour, 3)
        self.assertEqual(running.limit_hit(), (False, None))
        asyncio.run(session.seen(ResultMessage("Done.")))
        self.assertEqual(running.limit_hit(), (False, None))


class RulingCase(Base):
    def test_known_bad_a_question_a_ruling_answers_never_reaches_jp(self):
        # Known bad: on 2026-12-10 every question of a session reached JP, those his rulings answer included (T4; issue 71).
        from artemis import knowledge
        self.addCleanup(setattr, knowledge, "answer_from_rulings", knowledge.answer_from_rulings)
        knowledge.answer_from_rulings = lambda question, choices: {"answer": "Yes", "ref": "Beam docs/DECISIONS.md:5", "quote": "No approval per release, the required checks decide it"} if question == "Ship it?" else None
        running, one = self.start([("AskUserQuestion", {"questions": [{"question": "Ship it?", "options": [{"label": "Yes"}, {"label": "No"}]}, {"question": "Which color?", "options": [{"label": "Red"}]}]}, "")])
        found, _ = self.open_question()
        self.assertEqual(found["question"], "Which color?")
        producer_store.answer(producer.store(), found["id"], "Red", producer.stamp())
        self.settled(running, one)
        answers = self.clients[0].results[0].updated_input["answers"]
        self.assertTrue(answers["Ship it?"].startswith("Yes (answered by Artemis from Beam docs/DECISIONS.md:5"))
        self.assertEqual(answers["Which color?"], f"Red\n\n(Artemis: {producer_store.FILE_RULING})")
        self.assertEqual(len(producer.store().questions()), 1)


class WithdrawCase(Base):
    def test_known_bad_a_question_of_a_session_that_stopped_leaves_the_window(self):
        # Known bad: on 2026-12-10 question 5 stayed in JP's window after its session stopped waiting for it, and hid questions 6 and 7 (issue 84).
        running, one = self.start([("AskUserQuestion", {"questions": [{"question": "Stop process 12220?", "options": [{"label": "Yes"}]}]}, "")])
        found, _ = self.open_question()
        running.stop(one)
        begun = time.monotonic()
        while producer_store.asked(producer.store(), found["id"])["status"] == "open" and time.monotonic() - begun < 5:
            time.sleep(0.05)
        self.assertEqual(producer_store.asked(producer.store(), found["id"])["status"], "withdrawn")
        self.assertIsNone(producer_store.next_question(producer.store()))


if __name__ == "__main__":
    unittest.main()
