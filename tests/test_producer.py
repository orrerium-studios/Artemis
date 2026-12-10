import datetime
import http.client
import json
import os
import socket
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.parse
import urllib.request

# Usage: py -3.13 tests/test_producer.py
# Runs the associate producer program in a data folder of its own, with a stand-in for the agent run, so no test starts a model.
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from artemis import producer, producer_store

PICTURE = "# Studio\n- Beam: active (studio record line 11)\n\n# Beam\n## Where it stands\n- Aimia: master locked (`approved/LEDGER.md:11`)\n\n# StudioOperations\n## Where it stands\n- Version 1.15.0\n\n# Questions for JP\n- Which place is the game?\n"


class Runner:
    # Stands in for the agent run: records each prompt and answers with a set text and cost.
    def __init__(self, text=PICTURE, cost=0.5, error=None, session=None):
        self.text, self.cost, self.error, self.session, self.prompts, self.resumed = text, cost, error, session, [], []

    def __call__(self, prompt, resume=None):
        self.prompts.append(prompt)
        self.resumed.append(resume)
        if self.error:
            raise self.error
        return {"text": self.text, "cost_usd": self.cost, "usage": {"input_tokens": 10}, "turns": 3, "session": self.session}


def at(hour, minute=0):
    return datetime.datetime(2026, 12, 2, hour, minute).astimezone()


class ProducerCase(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        data, mark = producer.DATA, os.environ.pop(producer.RUN_MARK, None)
        producer.DATA = self.root
        self.addCleanup(setattr, producer, "DATA", data)
        # No test writes Artemis's real poll record, which StudioPolicy's guard reads (issue 31).
        self.addCleanup(setattr, producer, "POLL", producer.POLL)
        producer.POLL = os.path.join(self.root, "poll.json")
        # No test measures the real lanes of this PC; the test of the measurement builds its own repository.
        self.addCleanup(setattr, producer, "places", producer.places)
        self.measure, producer.places = producer.places, lambda project, folder=None: ""
        # No test asks GitHub or the real repositories for stale work or plans; the test of that measurement stubs both sources.
        self.real = {"stale": producer.stale, "plans": producer.plans}
        for name in self.real:
            self.addCleanup(setattr, producer, name, self.real[name])
        producer.stale, producer.plans = lambda moment=None: [], lambda: []
        # The service's pass runs the supervisor and then builds the morning report (issue 90): no test of the service runs either against the real
        # repositories, GitHub or sessions; tests/test_supervisor.py and tests/test_report.py test them with their stand-ins.
        from artemis import report, supervisor
        for owner, name, value in ((supervisor, "supervise", lambda: []), (report, "refresh", lambda moment=None: False)):
            self.addCleanup(setattr, owner, name, getattr(owner, name))
            setattr(owner, name, value)
        if mark:
            self.addCleanup(os.environ.__setitem__, producer.RUN_MARK, mark)

    def hook(self, kind, session="s1", cwd=r"C:\Users\jp\Orrery\Games\Beam"):
        return producer.hook_event(json.dumps({"hook_event_name": kind, "session_id": session, "cwd": cwd, "transcript_path": r"C:\t\s1.jsonl"}))

    def test_a_hook_event_is_queued_in_the_store(self):
        one = self.hook("Stop")
        self.assertTrue(os.path.isfile(producer.file("artemis.db")))
        [(queued, event)] = producer.pending()
        self.assertEqual((queued, event["kind"], event["session_id"]), (one, "Stop", "s1"))
        self.assertTrue(event["at"])

    def test_a_session_outside_the_studio_queues_no_event(self):
        self.assertIsNone(self.hook("Stop", cwd=r"C:\Users\jp\code\code-modding\Starfield Walkabout"))
        self.assertIsNone(producer.hook_event(json.dumps({"hook_event_name": "Stop", "session_id": "s1"})))
        self.assertEqual(producer.pending(), [])
        self.assertTrue(self.hook("Stop", cwd=r"D:\BeamLanes\lane-k"))

    def test_a_hook_event_the_journal_does_not_keep_is_dropped(self):
        self.assertIsNone(self.hook("PreToolUse"))
        self.assertIsNone(producer.hook_event("not json"))
        self.assertEqual(producer.pending(), [])

    def test_the_agents_own_run_queues_no_event(self):
        os.environ[producer.RUN_MARK] = "1"
        self.addCleanup(os.environ.pop, producer.RUN_MARK, None)
        self.assertIsNone(self.hook("Stop"))
        self.assertEqual(producer.pending(), [])

    def test_events_come_back_oldest_first(self):
        for session in ("a", "b", "c"):
            self.hook("Stop", session)
        self.assertEqual([event["session_id"] for _, event in producer.pending()], ["a", "b", "c"])

    def test_a_batch_folds_to_1_line_per_session(self):
        events = [{"at": "t1", "kind": "Stop", "session_id": "a", "cwd": "X", "machine": "PC"}, {"at": "t2", "kind": "Stop", "session_id": "a", "cwd": "X", "machine": "PC"}, {"at": "t3", "kind": "SessionEnd", "session_id": "a", "cwd": "X", "machine": "PC"}, {"at": "t4", "kind": "note", "session_id": "b", "cwd": "Y", "machine": "PC", "text": "pushed lane-i"}]
        lines = producer.digest(events).splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn("PC X: Stop 2, SessionEnd 1; t1 to t3", lines[0])
        self.assertIn("Notes: pushed lane-i", lines[1])

    def test_nothing_is_due_with_no_event_and_the_timer_off(self):
        self.assertEqual(producer.due({"last_wake": at(9).isoformat(), "last_nightly": "2026-12-02"}, [], at(10)), "")

    def test_events_wake_it_only_after_the_pause_since_the_last_wake(self):
        state = {"last_wake": at(10).isoformat(), "last_nightly": "2026-12-02"}
        pause = producer.CONFIG["event_pause_minutes"]
        self.assertEqual(producer.due(state, ["event"], at(10, pause - 1)), "")
        self.assertEqual(producer.due(state, ["event"], at(10, pause)), "events")
        self.assertEqual(producer.due({"last_nightly": "2026-12-02"}, ["event"], at(10)), "events")

    def test_the_nightly_check_is_due_once_past_its_hour_and_once_a_day(self):
        hour = producer.CONFIG["nightly_hour"]
        self.assertEqual(producer.due({"last_wake": at(hour).isoformat()}, [], at(hour, 1)), "nightly")
        self.assertEqual(producer.due({"last_wake": at(hour).isoformat(), "last_nightly": "2026-12-02"}, [], at(hour, 1)), "")
        self.assertEqual(producer.due({"last_wake": at(9).isoformat()}, [], at(hour - 1)), "")

    def test_the_timer_wakes_it_when_it_is_on(self):
        saved = producer.CONFIG["timer_minutes"]
        producer.CONFIG["timer_minutes"] = 60
        self.addCleanup(producer.CONFIG.__setitem__, "timer_minutes", saved)
        state = {"last_wake": at(9).isoformat(), "last_nightly": "2026-12-02"}
        self.assertEqual((producer.due(state, [], at(9, 59)), producer.due(state, [], at(10))), ("", "timer"))

    def test_the_first_wake_writes_the_picture_and_journals_the_events_and_the_cost(self):
        self.hook("Stop")
        runner = Runner()
        done = producer.wake("events", runner)
        self.assertEqual((done["reason"], done["events"], done["kept"], done["cost_usd"]), ("first", 1, True, 0.5))
        self.assertEqual(producer.read_picture(), PICTURE)
        self.assertEqual(producer.pending(), [])
        tail = producer.journal_tail(5)
        self.assertEqual([entry["kind"] for entry in tail], ["Stop", "wake"])
        self.assertEqual((tail[1]["cost_usd"], tail[1]["turns"], tail[1]["kept"]), (0.5, 3, True))
        self.assertIn("This is your first wake", runner.prompts[0])
        self.assertIn("Beam: Stop 1", runner.prompts[0])

    def test_a_later_wake_hands_the_agent_its_last_picture(self):
        producer.wake("events", Runner())
        self.hook("SessionEnd")
        runner = Runner(PICTURE.replace("1.15.0", "1.16.0"))
        self.assertEqual(producer.wake("events", runner)["reason"], "events")
        self.assertIn("Version 1.15.0", runner.prompts[0])
        self.assertIn("update only the parts of your picture those sessions touched", runner.prompts[0])
        self.assertIn("1.16.0", producer.read_picture())

    def test_an_answer_that_is_not_a_picture_leaves_the_last_picture_in_place(self):
        producer.wake("events", Runner())
        done = producer.wake("events", Runner("I could not read the records."))
        self.assertFalse(done["kept"])
        self.assertEqual(producer.read_picture(), PICTURE)
        self.assertFalse(producer.journal_tail(1)[0]["kept"])

    def test_the_nightly_wake_marks_its_day(self):
        producer.wake("events", Runner())
        producer.wake("nightly", Runner())
        state = producer.load("state", {})
        self.assertEqual(state["last_nightly"], datetime.date.today().isoformat())
        self.assertEqual(producer.due(state, [], producer.now().replace(hour=23)), "")

    def test_a_folder_is_named_to_its_project(self):
        self.assertEqual(producer.project_of(r"C:\Users\jp\Orrery\Games\Beam\worktrees\x"), "Beam")
        self.assertEqual(producer.project_of(r"D:\BeamLanes\lane-k"), "Beam")
        self.assertEqual(producer.project_of(r"C:\Users\jp\code\elsewhere"), "")

    def test_a_session_is_briefed_with_its_projects_section_only(self):
        producer.wake("events", Runner())
        text = producer.brief(r"C:\Users\jp\Orrery\Games\Beam\worktrees\x")
        self.assertIn("Brief from the associate producer", text)
        self.assertIn("for Beam", text)
        self.assertIn("Aimia: master locked", text)
        self.assertNotIn("Version 1.15.0", text)
        self.assertNotIn("Questions for JP", text)

    def test_a_worktree_folder_beside_a_project_gets_that_projects_brief(self):
        producer.wake("events", Runner())
        text = producer.brief(r"C:\Users\jp\Orrery\StudioOperations-producer")
        self.assertIn("for StudioOperations", text)
        self.assertIn("Version 1.15.0", text)

    def test_a_folder_outside_the_studio_or_with_no_picture_gets_no_brief(self):
        self.assertEqual(producer.brief(r"C:\Users\jp\Orrery\Games\Beam"), "")
        producer.wake("events", Runner())
        self.assertEqual(producer.brief(r"C:\Users\jp\code\elsewhere"), "")
        self.assertEqual(producer.brief(r"C:\Users\jp\Orrery\Studio\FrappeStack"), "")

    def test_a_long_brief_is_cut_at_the_limit_of_a_hooks_text(self):
        long = PICTURE.replace("- Aimia: master locked (`approved/LEDGER.md:11`)", "\n".join(f"- line {n} of the section" for n in range(1200)))
        producer.wake("events", Runner(long))
        text = producer.brief(r"C:\Users\jp\Orrery\Games\Beam")
        self.assertLessEqual(len(text), producer.BRIEF_CAP)
        self.assertTrue(text.endswith("(The brief is cut here at the limit of a hook's text.)"))

    def test_the_picture_renders_as_headings_lists_and_code(self):
        out = producer.to_html("# Studio\n- **Beam**: `active` <b>\n\ntext & more")
        self.assertIn("<h1>Studio</h1>", out)
        self.assertIn("<ul><li><strong>Beam</strong>: <code>active</code> &lt;b&gt;</li>\n</ul>", out)
        self.assertIn("<p>text &amp; more</p>", out)

    def test_a_question_is_answered_with_the_picture_in_hand_and_its_cost_journaled(self):
        producer.wake("events", Runner())
        runner = Runner("Aimia's master is locked (`approved/LEDGER.md:11`).", 0.25)
        self.assertEqual(producer.ask("Where does Aimia stand?", runner), "Aimia's master is locked (`approved/LEDGER.md:11`).")
        self.assertIn("JP asks you, through your page: Where does Aimia stand?", runner.prompts[0])
        self.assertIn("Aimia: master locked", runner.prompts[0])
        self.assertEqual(producer.spend_today(), (2, 0.75))

    def served(self, runner):
        server = producer.serve(runner, port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(producer.WORKING.clear)
        return f"http://127.0.0.1:{server.server_address[1]}", server

    def post(self, url, question=""):
        return urllib.request.urlopen(urllib.request.Request(url, data=urllib.parse.urlencode({"q": question}).encode()), timeout=10)

    def state(self, base):
        return json.loads(urllib.request.urlopen(base + "/state", timeout=10).read().decode("utf-8"))

    def test_the_page_shows_the_picture_and_answers_a_question(self):
        producer.wake("events", Runner())
        base, server = self.served(Runner("It stands at step 3."))
        shown = urllib.request.urlopen(base + "/", timeout=10).read().decode("utf-8")
        self.assertIn("<title>Artemis</title>", shown)
        self.assertNotIn("{name}", shown)
        state = self.state(base)
        self.assertIn("<h1>Beam</h1>", state["picture"])
        self.assertIn("Events waiting: 0.", state["meta"])
        self.assertEqual(state["turns"], [])
        self.assertIsNone(state["working"])
        self.assertEqual(self.post(base + "/ask", "Where is it?").read().decode("utf-8"), "It stands at step 3.")
        self.assertEqual(server.server_address[0], "127.0.0.1")
        with self.assertRaises(urllib.error.HTTPError) as missing:
            urllib.request.urlopen(base + "/other", timeout=10)
        self.assertEqual(missing.exception.code, 404)
        with self.assertRaises(urllib.error.HTTPError) as empty:
            self.post(base + "/chat")
        self.assertEqual(empty.exception.code, 400)

    def test_a_pasted_picture_is_saved_to_the_work_folder_and_its_path_returned(self):
        base, server = self.served(Runner())
        png = b"\x89PNG\r\n\x1a\n" + b"\0" * 32
        reply = urllib.request.urlopen(urllib.request.Request(base + "/paste", data=png, headers={"Content-Type": "image/png"}, method="POST"), timeout=10)
        path = reply.read().decode("utf-8")
        self.assertEqual(os.path.dirname(path), producer.file("work"))
        self.assertRegex(os.path.basename(path), r"^pasted-\d{8}-\d{6}-[0-9a-f]{6}\.png$")
        with open(path, "rb") as f:
            self.assertEqual(f.read(), png)
        for kind, data in (("text/html", b"<p>x</p>"), ("image/png", b"")):
            with self.assertRaises(urllib.error.HTTPError) as refused:
                urllib.request.urlopen(urllib.request.Request(base + "/paste", data=data, headers={"Content-Type": kind}, method="POST"), timeout=10)
            self.assertEqual(refused.exception.code, 400)
        self.assertEqual(os.listdir(producer.file("work")), [os.path.basename(path)])

    def test_a_conversation_hands_over_the_picture_once_and_then_resumes_the_same_run(self):
        producer.wake("events", Runner())
        runner = Runner("It stands at step 3.", session="run-1")
        self.assertEqual(producer.chat("Where is Aimia?", runner), "It stands at step 3.")
        self.assertIn("Where is Aimia?", runner.prompts[0])
        self.assertIn("he calls you Artemis", runner.prompts[0])
        self.assertIn("# Beam", runner.prompts[0])
        self.assertEqual(runner.resumed, [None])
        producer.chat("And the Moth?", runner)
        self.assertEqual(runner.prompts[1], "JP says: And the Moth?")
        self.assertEqual(runner.resumed, [None, "run-1"])
        talk = producer.load("chat", {})
        self.assertEqual([turn["q"] for turn in talk["turns"]], ["Where is Aimia?", "And the Moth?"])
        self.assertEqual(len([entry for entry in producer.journal_tail(10) if entry["kind"] == "ask"]), 2)

    def test_a_conversation_that_cannot_be_resumed_starts_again_with_the_picture(self):
        producer.wake("events", Runner())
        producer.chat("Where is Aimia?", Runner("First.", session="run-1"))

        class Lost(Runner):
            def __call__(self, prompt, resume=None):
                if resume:
                    self.resumed.append(resume)
                    raise RuntimeError("no conversation found")
                return super().__call__(prompt)

        runner = Lost("Second.", session="run-2")
        self.assertEqual(producer.chat("And the Moth?", runner), "Second.")
        self.assertEqual(runner.resumed, ["run-1", None])
        self.assertIn("# Beam", runner.prompts[0])
        self.assertEqual(producer.load("chat", {})["session"], "run-2")
        self.assertEqual(len([entry for entry in producer.journal_tail(10) if entry["kind"] == "chat_resume_failed"]), 1)

    def test_the_window_page_takes_a_question_shows_it_in_flight_and_then_the_answer(self):
        gate = threading.Event()

        class Slow(Runner):
            def __call__(self, prompt, resume=None):
                gate.wait(10)
                return super().__call__(prompt, resume)

        base, _ = self.served(Slow("| Bug | Step |\n|---|---|\n| Aimia | rig |", session="run-1"))
        self.assertEqual(self.post(base + "/chat", "Where is <Aimia>?").status, 202)
        self.assertEqual(self.state(base)["working"], "Where is &lt;Aimia&gt;?")
        for path in ("/chat", "/new"):
            with self.assertRaises(urllib.error.HTTPError) as busy:
                self.post(base + path, "Again?")
            self.assertEqual(busy.exception.code, 409)
        gate.set()
        for _ in range(100):
            if not producer.WORKING:
                break
            time.sleep(0.05)
        state = self.state(base)
        self.assertIsNone(state["working"])
        self.assertEqual(state["turns"], [{"q": "Where is &lt;Aimia&gt;?", "a": "<table><tr><th>Bug</th><th>Step</th></tr>\n<tr><td>Aimia</td><td>rig</td></tr>\n</table>"}])
        self.assertEqual(self.post(base + "/new").status, 200)
        self.assertEqual(self.state(base)["turns"], [])

    def test_new_reads_the_request_before_it_answers_409_while_a_turn_runs(self):
        # Issue 36: a server that answers with request data unread makes Windows reset the connection, so /new must read the body before its 409. The headers go first and the body is held back: the old code answers at once, the fixed code waits for the body.
        gate = threading.Event()
        self.addCleanup(gate.set)

        class Slow(Runner):
            def __call__(self, prompt, resume=None):
                gate.wait(10)
                return super().__call__(prompt, resume)

        base, server = self.served(Slow("Done.", session="run-1"))
        self.assertEqual(self.post(base + "/chat", "Where is it?").status, 202)
        body = urllib.parse.urlencode({"q": "Again?"}).encode()
        with socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=10) as conn:
            conn.sendall(b"POST /new HTTP/1.1\r\nHost: 127.0.0.1:" + str(server.server_address[1]).encode() + b"\r\nContent-Type: application/x-www-form-urlencoded\r\nContent-Length: " + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n")
            conn.settimeout(1)
            with self.assertRaises(socket.timeout, msg="/new answered before it read the request"):
                conn.recv(1024)
            conn.settimeout(10)
            conn.sendall(body)
            answer = b""
            while chunk := conn.recv(4096):
                answer += chunk
        self.assertTrue(answer.startswith(b"HTTP/1.1 409"), answer)
        self.assertTrue(answer.endswith(b"A turn is still running."), answer)

    def test_every_route_refuses_a_foreign_origin_and_a_foreign_host(self):
        # Issue 43: any web page in JP's browser could send to the page, and through DNS rebinding read it. Every route of the app is sent a foreign Host, a foreign Origin and both; the test fails when any 1 is served, and a route added later is covered with no change here.
        runner = Runner("Served.")
        base, server = self.served(runner)
        port = server.server_address[1]
        own = f"127.0.0.1:{port}"
        tried = 0
        for route in producer.site(port=port).routes:
            path = route.path.replace("{name}", "app.css")
            self.assertNotIn("{", path, f"{route.path} has a path parameter this test does not fill")
            for method in sorted(route.methods - {"HEAD"}):
                for headers in ({"Host": "evil.example"}, {"Host": f"evil.example:{port}"}, {"Host": "127.0.0.1"}, {"Host": own, "Origin": "http://evil.example"}, {"Host": own, "Origin": "null"}, {"Host": "evil.example", "Origin": "http://evil.example"}, {"Host": own, "Origin": f"http://localhost:{port}"}):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                    self.addCleanup(conn.close)
                    conn.request(method, path, body=b"q=Where+is+it%3F&id=1&words=yes" if method == "POST" else None, headers={**headers, "Content-Type": "application/x-www-form-urlencoded"})
                    answer = conn.getresponse()
                    self.assertEqual(answer.status, 403, f"{method} {path} with {headers} was served: {answer.read()[:200]!r}")
                    answer.read()
                    tried += 1
        self.assertEqual(tried, 7 * 18)
        self.assertEqual(runner.prompts, [], "a refused request reached a handler")
        self.assertEqual(producer.WORKING, {}, "a refused /chat started a turn")
        # The page's own requests still pass: the window's, which carry its origin, and the command line's, which carry none.
        for host in (own, f"localhost:{port}"):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            self.addCleanup(conn.close)
            conn.request("POST", "/answer", body=b"id=x", headers={"Host": host, "Origin": f"http://{host}", "Content-Type": "application/x-www-form-urlencoded"})
            answer = conn.getresponse()
            self.assertEqual((answer.status, answer.read()), (400, b"An answer names the question's id and holds words, or skips."))
        self.assertEqual(urllib.request.urlopen(base + "/picture.md", timeout=10).status, 200)

    def test_a_turn_that_fails_is_shown_as_the_answer_and_frees_the_window(self):
        base, _ = self.served(Runner(error=RuntimeError("limit reached")))
        self.post(base + "/chat", "Where is it?")
        for _ in range(100):
            if not producer.WORKING:
                break
            time.sleep(0.05)
        turns = self.state(base)["turns"]
        self.assertEqual(len(turns), 1)
        self.assertIn("I could not answer: the run failed. RuntimeError: limit reached", turns[0]["a"])

    def test_the_opening_report_is_what_changed_what_is_stuck_the_drift_and_1_question(self):
        picture = "# Studio\n- Beam: active\n\n# Beam\n## Where it stands\n- 7 complete\n## What changed\n- Moth wings locked (`approved/LEDGER.md:30`)\n## Stuck and waiting\n- The rig waits on JP since 2026-11-28\n## Drift from the plan\n- Roadmap says maps first; work is on bugs. I would finish the Moth, then return to maps.\n## In flight\n- lane-k\n\n# FrappeStack\n## Where it stands\n- site up\n## What changed\n\n## Stuck and waiting\n- Issue 1 waits\n\n# Questions for JP\n1. Which place is the game?\n   It decides what I measure.\n2. What have you played?\n"
        report = producer.opening(picture)
        self.assertEqual(report.split("\n")[0], "# What changed")
        self.assertIn("## Beam\n- Moth wings locked (`approved/LEDGER.md:30`)", report)
        self.assertIn("# Stuck and waiting\n## Beam\n- The rig waits on JP since 2026-11-28\n## FrappeStack\n- Issue 1 waits", report)
        self.assertIn("# Drift from the plan\n## Beam\n- Roadmap says maps first", report)
        self.assertNotIn("Which place is the game", report)
        self.assertNotIn("7 complete", report)
        self.assertNotIn("lane-k", report)
        self.assertNotIn("What have you played", report)
        self.assertIn("not written my picture", producer.opening(""))

    def test_the_service_wakes_on_a_queued_event_and_serves_the_page(self):
        port = producer.CONFIG["port"]
        producer.CONFIG["port"] = 0
        self.addCleanup(producer.CONFIG.__setitem__, "port", port)
        self.hook("Stop")
        producer.service(Runner(), rounds=1, pause=0)
        self.assertTrue(os.path.isfile(producer.file("picture.md")))
        self.assertEqual(producer.pending(), [])

    def test_a_failed_wake_is_journaled_and_the_service_goes_on(self):
        port = producer.CONFIG["port"]
        producer.CONFIG["port"] = 0
        self.addCleanup(producer.CONFIG.__setitem__, "port", port)
        self.hook("Stop")
        producer.service(Runner(error=RuntimeError("the agent run printed no result")), rounds=2, pause=0)
        failed = [entry for entry in producer.journal_tail(10) if entry["kind"] == "wake_failed"]
        self.assertEqual(len(failed), 1)
        self.assertIn("printed no result", failed[0]["error"])
        self.assertEqual(len(producer.pending()), 1)

    def engine(self, result=None, missing=False):
        # Puts a stand-in for the SDK in the program: it records the options and the prompt of each run and answers with the result given.
        kit = types.SimpleNamespace(__version__="0.0.0", runs=[])

        class ToolAgentOptions:
            def __init__(self, **given):
                self.given = given

        class ResultMessage:
            def __init__(self, **given):
                self.__dict__.update(given)

        async def query(prompt, options):
            kit.runs.append((prompt, options.given))
            yield types.SimpleNamespace(text="working")
            if result is not None:
                yield ResultMessage(**result)

        class HookMatcher:
            def __init__(self, matcher=None, hooks=()):
                self.matcher, self.hooks = matcher, list(hooks)

        kit.ToolAgentOptions, kit.query, kit.HookMatcher = ToolAgentOptions, query, HookMatcher

        def sdk():
            if missing:
                raise RuntimeError("the Agent SDK is not installed; run: py -3.13 -m artemis setup")
            return kit

        for name, stand_in in (("assistant", lambda: "tool"), ("role", lambda: "You are the associate producer."), ("sdk", sdk)):
            self.addCleanup(setattr, producer, name, getattr(producer, name))
            setattr(producer, name, stand_in)
        return kit

    def test_the_agent_options_never_ask_and_allow_no_write_tool_but_a_decision_log_edit(self):
        self.engine()
        options = producer.agent_options()
        self.assertEqual(options["permission_mode"], "dontAsk")
        self.assertEqual({key: options["system_prompt"][key] for key in ("type", "preset")}, {"type": "preset", "preset": "tool_code"})
        # The role comes first, then the rule to settle from the records, then the command forms that run with no one to approve them.
        told = options["system_prompt"]["append"]
        self.assertTrue(told.startswith("You are the associate producer.\n\nSettle what the records can settle"))
        for words in ("never needs", "refused whole", 'git -C "<folder>"', "--repo"):
            self.assertIn(words, told)
        self.assertIn(os.path.expanduser("~/.tool/projects"), options["add_dirs"])
        self.assertEqual(options["env"], {producer.RUN_MARK: "1"})
        self.assertTrue(os.path.isdir(options["cwd"]))
        allowed = options["allowed_tools"]
        # The 1 file a run may edit is the decision log of a ruling worktree, to file a ruling JP states (issues 113 and 44); tests/test_tool_guard.py holds every rule to the instructions.
        self.assertEqual([tool for tool in allowed if tool.split("(")[0] in ("Edit", "Write", "NotebookEdit")], ["Edit(~/Orrery/Worktrees/*Ruling*/docs/DECISIONS.md)"])
        self.assertEqual([tool for tool in allowed if tool in ("Bash", "PowerShell")], [])
        # On JP's word a run starts a session, files a ruling through a pull request and cuts a video into stills (issue 113).
        for tool in ("Bash(py -3.13 -m artemis start:*)", "Bash(gh pr " + "create --repo * --base working --head ruling-*)", "Bash(ffmpeg:*)", "Bash(ffprobe:*)"):
            self.assertIn(tool, allowed)
        for words in ("artemis start <owner>/<name>", "worktree add -b ruling-", "--base working", "-frames:v 12", "Read a picture by its path"):
            self.assertIn(words, told)
        self.assertNotIn("model", options)

    def test_the_role_is_the_body_of_the_definition_file(self):
        home = os.path.join(self.root, "home")
        os.makedirs(os.path.join(home, ".tool", "agents"))
        with open(os.path.join(home, ".tool", "agents", "associate-producer.md"), "w", encoding="utf-8", newline="") as out:
            out.write("---\r\nname: associate-producer\r\ndescription: x\r\n---\r\n\r\nYou are JP's associate producer.\r\n")
        saved = producer.assistant, os.path.expanduser
        self.addCleanup(lambda: (setattr(producer, "assistant", saved[0]), setattr(os.path, "expanduser", saved[1])))
        producer.assistant, os.path.expanduser = (lambda: "tool"), (lambda path: path.replace("~", home))
        self.assertEqual(producer.role(), "You are JP's associate producer.")

    def test_a_run_goes_through_the_sdk_and_returns_text_cost_and_turns(self):
        kit = self.engine({"is_error": False, "result": PICTURE, "total_cost_usd": 0.25, "usage": {"input_tokens": 7}, "num_turns": 4, "session_id": "run-1"})
        answer = producer.run_agent("the prompt")
        self.assertEqual(answer, {"text": PICTURE, "cost_usd": 0.25, "usage": {"input_tokens": 7}, "turns": 4, "session": "run-1"})
        self.assertNotIn("resume", kit.runs[0][1])
        producer.run_agent("the next prompt", resume="run-1")
        self.assertEqual(kit.runs[1][1]["resume"], "run-1")
        self.assertEqual(len(kit.runs), 2)
        self.assertEqual(kit.runs[0][0], "the prompt")
        self.assertEqual(kit.runs[0][1]["permission_mode"], "dontAsk")
        # Every tool call of every run passes the tool guard first (issue 44).
        (matcher,) = kit.runs[0][1]["hooks"]["PreToolUse"]
        self.assertEqual((matcher.matcher, matcher.hooks), (None, [producer.tool_guard.hook]))

    def test_a_run_that_ends_in_an_error_or_with_no_result_raises(self):
        self.engine({"is_error": True, "result": "limit reached", "total_cost_usd": 0, "usage": {}, "num_turns": 1, "session_id": "run-1"})
        with self.assertRaisesRegex(RuntimeError, "ended in an error: limit reached"):
            producer.run_agent("the prompt")
        self.engine(None)
        with self.assertRaisesRegex(RuntimeError, "no result"):
            producer.run_agent("the prompt")

    def test_a_wake_without_the_sdk_says_how_to_install_it_and_keeps_the_events(self):
        self.engine(missing=True)
        self.hook("Stop")
        with self.assertRaisesRegex(RuntimeError, "artemis setup"):
            producer.wake("events")
        self.assertEqual(len(producer.pending()), 1)

    def test_the_first_open_of_the_store_brings_in_the_loose_files_of_earlier_versions(self):
        os.makedirs(producer.file("events"))
        for name, text in (("events/1-a.json", '{"at": "2026-12-02T10:00:00-08:00", "kind": "Stop", "session_id": "old"}'), ("journal.jsonl", '{"at": "2026-12-02T09:00:00-08:00", "kind": "wake", "cost_usd": 1.5}\n'),
                           ("state.json", '{"last_wake": "2026-12-02T09:00:00-08:00"}'), ("chat.json", '{"session": "run-0", "turns": [{"q": "Where?", "a": "Here."}]}')):
            with open(producer.file(name), "w", encoding="utf-8") as out:
                out.write(text)
        self.assertEqual([event["session_id"] for _, event in producer.pending()], ["old"])
        self.assertEqual(producer.journal_tail(5)[0]["cost_usd"], 1.5)
        self.assertEqual(producer.load("state", {})["last_wake"], "2026-12-02T09:00:00-08:00")
        self.assertEqual(producer.load("chat", {})["session"], "run-0")
        for name in ("events/1-a.json", "journal.jsonl", "state.json", "chat.json"):
            self.assertFalse(os.path.isfile(producer.file(name)), name)
            self.assertTrue(os.path.isfile(producer.file(name + ".imported")), name)
        self.hook("Stop")
        self.assertEqual(len(producer.pending()), 2)

    def test_every_run_keeps_a_folder_with_its_prompt_answer_and_cost(self):
        self.hook("Stop")
        producer.wake("events", Runner())
        [run] = producer.store().runs(10)
        self.assertEqual((run["kind"], run["cost_usd"], run["turns"], run["usage"], run["error"]), ("wake", 0.5, 3, {"input_tokens": 10}, None))
        folder = os.path.join(producer.file("runs"), run["id"])
        with open(os.path.join(folder, "prompt.md"), encoding="utf-8") as f:
            self.assertIn("You are woken by the associate producer service", f.read())
        with open(os.path.join(folder, "answer.md"), encoding="utf-8") as f:
            self.assertTrue(f.read().startswith("# Studio"))
        with open(os.path.join(folder, "run.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["cost_usd"], 0.5)
        self.assertEqual(producer.journal_tail(1)[0]["run"], run["id"])

    def test_a_run_that_fails_keeps_its_folder_and_its_error(self):
        with self.assertRaises(RuntimeError):
            producer.ask("Where is it?", Runner(error=RuntimeError("limit reached")))
        [run] = producer.store().runs(10)
        self.assertEqual((run["kind"], run["error"], run["cost_usd"]), ("ask", "RuntimeError: limit reached", None))
        self.assertTrue(os.path.isfile(os.path.join(producer.file("runs"), run["id"], "prompt.md")))

    def needs(self, *entries):
        return PICTURE + "\n```needs\n" + json.dumps(list(entries)) + "\n```\n"

    def test_a_wake_puts_what_it_needs_to_the_broker_and_keeps_it_out_of_the_picture(self):
        place = {"key": "Beam.game place", "question": "Which place holds the game?", "choices": ["lane-i", "lane-k", "game-build", "another", "a fifth"], "why": "The book measures 2 places.", "searched": ["docs/DECISIONS.md: game, lane"], "decisions": ["what the book measures", "what I call the build"]}
        played = {"key": "beam.played", "question": "What have you played?", "choices": [], "why": "", "searched": ["docs/DECISIONS.md: game, lane"], "decisions": ["which steps are complete"]}
        idle = {"key": "beam.idle", "question": "Anything else?", "choices": [], "why": "", "searched": ["docs/DECISIONS.md: game, lane"], "decisions": []}
        done = producer.wake("events", Runner(self.needs(played, place, idle, dict(place))))
        self.assertEqual((done["kept"], done["asked"]), (True, 2))
        with open(producer.file("picture.md"), encoding="utf-8") as f:
            picture = f.read()
        self.assertNotIn("needs", picture)
        self.assertTrue(picture.startswith("# Studio"))
        first = producer_store.next_question(producer.store())
        self.assertEqual((first["fact_key"], first["question"], first["choices"], first["score"]), ("beam.game_place", "Which place holds the game?", ["lane-i", "lane-k", "game-build", "another"], 2))
        aside = [entry for entry in producer.journal_tail(3) if entry["kind"] == "wake"][-1]["set_aside"]
        self.assertEqual([(one["key"], one["why"]) for one in aside], [("beam.idle", "it changes no decision"), ("beam.game_place", "already held or already waiting on JP")])

    def test_a_session_question_comes_first_and_no_wake_or_release_takes_it_from_jp(self):
        # Issue 51: a working session's question outranks every wake's, survives the focus release, the review and a wake's settling, and stays out of the facts every run reads.
        place = {"key": "beam.game_place", "question": "Which place holds the game?", "choices": ["lane-i"], "why": "", "searched": ["docs/DECISIONS.md: game, lane"], "decisions": ["a", "b", "c"]}
        producer.wake("events", Runner(self.needs(place)))
        one, answer = producer.ask_jp("abc-123", "StudioPolicy: #9 A thing", "Retire main?", ["Yes", "No"], wait=False)
        self.assertIsNone(answer)
        first = producer_store.next_question(producer.store())
        self.assertEqual((first["id"], first["question"], first["choices"], first["why"]), (one, "Retire main?", ["Yes", "No"], "From the session StudioPolicy: #9 A thing"))
        key = first["fact_key"]
        self.assertTrue(key.startswith("session.abc_123."))
        self.assertEqual(producer_store.release(producer.store(), ["Beam"], producer.stamp()), [])
        self.assertEqual(producer_store.settle(producer.store(), [{"key": key, "answer": "Yes", "basis": "row 1"}], producer.stamp()), [])
        self.assertNotIn(key, producer_store.facts_text(producer.store()))
        reviewer = Runner("```settled\n[]\n```")
        producer.review(reviewer)
        self.assertTrue(all("Retire main?" not in prompt for prompt in reviewer.prompts))
        self.assertEqual(producer_store.next_question(producer.store())["id"], one)
        self.assertEqual([entry["kind"] for entry in producer.journal_tail(5)].count("session question"), 1)

    def test_known_bad_a_terminal_sessions_question_nothing_waits_on_is_withdrawn(self):
        # Known bad: on 2026-12-10 a question whose session no longer waited stayed open and hid the ones behind it (issue 84).
        moment = producer.now()
        quiet, _ = producer.ask_jp("s1", "StudioPolicy: #254 Layout", "Stop process 12220?", ["Yes"], wait=False)
        heard, _ = producer.ask_jp("s2", "Beam: #4 Work", "Ship it?", ["Yes"], wait=False)
        producer.store().put(f"waiting.{heard}", producer.stamp(moment + datetime.timedelta(seconds=200)))
        wake = producer.store().ask({"fact_key": "beam.played", "question": "What have you played?", "choices": [], "why": "", "decisions": [], "score": 1}, producer.stamp(moment))
        later = moment + datetime.timedelta(seconds=producer.CONFIG["question_wait_seconds"] + 100)
        self.assertEqual(producer.sweep_questions(later), [quiet])
        self.assertEqual(producer_store.asked(producer.store(), quiet)["status"], "withdrawn")
        self.assertEqual(sorted(one["id"] for one in producer.store().questions("open")), sorted([heard, wake]))
        self.assertEqual([one["id"] for one in producer.view()["questions"]], [one["id"] for one in producer_store.ranked(producer.store())])

    def test_ask_jp_waits_and_returns_jps_words_from_the_window(self):
        # Issue 51: the command a session runs in the background ends with JP's words once he answers in the window, and the answer adds no fact.
        result = {}
        thread = threading.Thread(target=lambda: result.update(zip(("id", "answer"), producer.ask_jp("s9", "Artemis: #51 Routing", "Ship it?", ["Yes"], poll=0.05))))
        thread.start()
        deadline = time.time() + 5
        while not producer.store().questions("open") and time.time() < deadline:
            time.sleep(0.05)
        [waiting] = producer.store().questions("open")
        self.assertEqual(producer.take_answer(waiting["id"], " Yes, ship it "), waiting["fact_key"])
        thread.join(5)
        self.assertEqual(result, {"id": waiting["id"], "answer": "Yes, ship it"})
        self.assertEqual(producer.store().facts(), [])
        skipped = {}
        later = threading.Thread(target=lambda: skipped.update(zip(("id", "answer"), producer.ask_jp("s9", "", "Rename it?", [], poll=0.05))))
        later.start()
        while not producer.store().questions("open") and time.time() < deadline + 5:
            time.sleep(0.05)
        producer.take_answer(producer.store().questions("open")[0]["id"], "", skip=True)
        later.join(5)
        self.assertIsNone(skipped["answer"])

    def test_a_question_put_with_no_wait_is_shown_to_the_window_app_and_waited_for_by_id(self):
        # Issue 55: StudioPolicy's guard puts a session's question with --no-wait; the window app reads it at /question to tell JP, and the session waits for it by its id with wait-jp.
        import contextlib
        import io
        put = io.StringIO()
        with contextlib.redirect_stdout(put):
            producer.main(["ask-jp", "--session", "s9", "--title", "Artemis: #55 Alert", "--no-wait", "Ship it?"])
        [waiting] = producer.store().questions("open")
        self.assertIn(f"question {waiting['id']} ", put.getvalue())
        base, server = self.served(Runner())
        shown = json.loads(urllib.request.urlopen(base + "/question", timeout=10).read().decode("utf-8"))
        self.assertEqual(shown, {"id": waiting["id"], "question": "Ship it?", "why": "From the session Artemis: #55 Alert"})
        heard = io.StringIO()
        def wait():
            with contextlib.redirect_stdout(heard):
                producer.main(["wait-jp", f"#{waiting['id']}", "999"])
        thread = threading.Thread(target=wait)
        thread.start()
        time.sleep(0.3)
        self.assertTrue(thread.is_alive())
        producer.take_answer(waiting["id"], "Yes")
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(heard.getvalue().splitlines(), [f"JP answered question {waiting['id']}: Yes", "No question 999 waits in the Artemis window."])
        self.assertIsNone(json.loads(urllib.request.urlopen(base + "/question", timeout=10).read().decode("utf-8")))

    def test_an_answer_becomes_a_fact_with_its_source_and_is_never_asked_again(self):
        place = {"key": "beam.game_place", "question": "Which place holds the game?", "choices": ["lane-i"], "why": "", "searched": ["docs/DECISIONS.md: game, lane"], "decisions": ["what the book measures"]}
        played = {"key": "beam.played", "question": "What have you played?", "choices": [], "why": "", "searched": ["docs/DECISIONS.md: game, lane"], "decisions": ["which steps are complete"]}
        producer.wake("events", Runner(self.needs(place, played)))
        one = producer_store.next_question(producer.store())["id"]
        self.assertEqual(producer.take_answer(one, " lane-i "), "beam.game_place")
        self.assertIsNone(producer.take_answer(one, "again"))
        [fact] = producer.store().facts()
        self.assertEqual((fact["key"], fact["value"], fact["state"]), ("beam.game_place", "lane-i", "known"))
        self.assertIn("JP in the Artemis window, 20", fact["source"])
        other = producer_store.next_question(producer.store())
        self.assertEqual(other["fact_key"], "beam.played")
        producer.take_answer(other["id"], "", skip=True)
        self.assertEqual({fact["key"]: fact["state"] for fact in producer.store().facts()}, {"beam.game_place": "known", "beam.played": "unknown"})
        self.assertIsNone(producer_store.next_question(producer.store()))
        runner = Runner(self.needs(place, played))
        self.assertEqual(producer.wake("events", runner)["asked"], 0)
        self.assertIn('"value": "lane-i"', runner.prompts[0])
        self.assertIn("```needs", runner.prompts[0])
        chatting = Runner("Noted.")
        producer.chat("Where is the game?", chatting)
        self.assertIn('"key": "beam.game_place"', chatting.prompts[0])

    def test_an_answer_whose_needs_block_does_not_parse_still_keeps_the_picture(self):
        done = producer.wake("events", Runner(PICTURE + "\n```needs\nnot json\n```"))
        self.assertEqual((done["kept"], done["asked"]), (True, 0))
        self.assertEqual(producer.split_needs("# Studio\nline"), ("# Studio\nline", []))

    def test_the_page_hands_jp_the_brokers_question_and_takes_his_answer(self):
        producer.wake("events", Runner(self.needs({"key": "beam.game_place", "question": "Which place holds the game?", "choices": ["lane-i", "lane-k"], "why": "The book measures 2 places.", "searched": ["docs/DECISIONS.md: game, lane"], "decisions": ["what the book measures"]})))
        base, _ = self.served(Runner())
        asked = self.state(base)["question"]
        self.assertEqual((asked["question"], asked["choices"], asked["waiting"]), ("Which place holds the game?", ["lane-i", "lane-k"], 1))
        for body in ({"id": "x", "words": "lane-i"}, {"id": str(asked["id"]), "words": " "}):
            with self.assertRaises(urllib.error.HTTPError) as bad:
                urllib.request.urlopen(urllib.request.Request(base + "/answer", data=urllib.parse.urlencode(body).encode()), timeout=10)
            self.assertEqual(bad.exception.code, 400)
        sent = urllib.request.urlopen(urllib.request.Request(base + "/answer", data=urllib.parse.urlencode({"id": asked["id"], "words": "lane-i"}).encode()), timeout=10)
        self.assertEqual(sent.read().decode("utf-8"), "Held as beam.game_place.")
        self.assertIsNone(self.state(base)["question"])
        with self.assertRaises(urllib.error.HTTPError) as gone:
            urllib.request.urlopen(urllib.request.Request(base + "/answer", data=urllib.parse.urlencode({"id": asked["id"], "words": "lane-k"}).encode()), timeout=10)
        self.assertEqual(gone.exception.code, 404)

    def test_the_answer_shows_as_it_is_written_and_the_event_stream_reports_it(self):
        gate, heard_some = threading.Event(), threading.Event()

        class Writing(Runner):
            def __call__(self, prompt, resume=None):
                heard = producer.STREAM.get()
                heard("Let me read the ledger.")
                heard(None)
                heard("It stands ")
                heard("at **step 3**")
                heard_some.set()
                gate.wait(10)
                return super().__call__(prompt, resume)

        base, _ = self.served(Writing("It stands at **step 3**."))
        stream = urllib.request.urlopen(base + "/events", timeout=10)
        self.addCleanup(stream.close)
        self.assertEqual(stream.headers["Content-Type"].split(";")[0], "text/event-stream")
        first = json.loads(stream.readline().decode("utf-8")[len("data: "):])
        self.assertEqual((first["working"], first["turns"]), (None, 0))
        self.post(base + "/chat", "Where is it?")
        self.assertTrue(heard_some.wait(10))
        self.assertEqual(self.state(base)["partial"], "<p>It stands at <strong>step 3</strong></p>")
        seen = []
        for _ in range(40):
            line = stream.readline().decode("utf-8")
            if line.startswith("data: "):
                seen.append(json.loads(line[len("data: "):]))
                if seen[-1]["partial"] == "It stands at **step 3**":
                    break
        self.assertEqual((seen[-1]["working"], seen[-1]["partial"]), ("Where is it?", "It stands at **step 3**"))
        gate.set()
        for _ in range(100):
            if not producer.WORKING:
                break
            time.sleep(0.05)
        state = self.state(base)
        self.assertEqual((state["partial"], state["turns"][0]["a"]), ("", "<p>It stands at <strong>step 3</strong>.</p>"))

    def test_a_real_run_traces_each_message_and_hands_on_the_text_as_it_is_written(self):
        kit = self.engine({"is_error": False, "result": "It stands.", "total_cost_usd": 0.25, "usage": {"input_tokens": 7}, "num_turns": 1, "session_id": "run-1"})
        plain = kit.query

        async def query(prompt, options):
            class StreamEvent:
                def __init__(self, event, parent=None):
                    self.event, self.parent_tool_use_id = event, parent
            yield StreamEvent({"type": "message_start"})
            yield StreamEvent({"type": "content_block_delta", "delta": {"type": "text_delta", "text": "It "}})
            yield StreamEvent({"type": "content_block_delta", "delta": {"type": "text_delta", "text": "helper text"}}, parent="tool-1")
            yield StreamEvent({"type": "content_block_delta", "delta": {"type": "text_delta", "text": "stands."}})
            async for message in plain(prompt, options):
                yield message

        kit.query = query
        heard = []
        answer = producer.run("ask", "the prompt", heard=heard.append)
        self.assertEqual(heard, [None, "It ", "stands."])
        self.assertTrue(kit.runs[0][1]["include_partial_messages"])
        self.assertEqual(answer["text"], "It stands.")
        with open(os.path.join(producer.file("runs"), answer["run"], "messages.jsonl"), encoding="utf-8") as f:
            kinds = [json.loads(line)["type"] for line in f]
        self.assertEqual(kinds, ["SimpleNamespace", "ResultMessage"])
        producer.run("ask", "the prompt")
        self.assertNotIn("include_partial_messages", kit.runs[1][1])

    def test_a_failed_wake_is_not_tried_again_until_the_pause_has_passed_whatever_the_reason(self):
        failed = {"last_wake": at(22, 5).isoformat(), "last_failed": at(22, 5).isoformat()}
        self.assertEqual(producer.due(failed, ["event"], at(22, 6)), "")
        self.assertEqual(producer.due(failed, ["event"], at(22, 34)), "")
        self.assertEqual(producer.due(failed, [], at(22, 35)), "nightly")
        self.assertEqual(producer.due({"last_wake": at(22, 5).isoformat()}, [], at(22, 6)), "nightly")

    def test_what_jp_sets_holds_for_the_next_wake_and_the_next_run_and_bad_values_change_nothing(self):
        self.assertEqual(producer.settings(), {"model": "", "effort": "", "event_pause_minutes": 30, "timer_minutes": 0, "nightly_hour": 22})
        good = {"model": "sonnet", "effort": "high", "event_pause_minutes": "5", "timer_minutes": "90", "nightly_hour": "23"}
        self.assertEqual(producer.set_settings(good), "")
        self.assertEqual(producer.settings(), {"model": "sonnet", "effort": "high", "event_pause_minutes": 5, "timer_minutes": 90, "nightly_hour": 23})
        state = {"last_wake": at(10).isoformat(), "last_nightly": "2026-12-02"}
        self.assertEqual(producer.due(state, ["event"], at(10, 4)), "")
        self.assertEqual(producer.due(state, ["event"], at(10, 5)), "events")
        self.assertEqual(producer.due(state, [], at(11, 30)), "timer")
        self.assertEqual(producer.due({"last_wake": at(22).isoformat()}, [], at(22, 30)), "")
        self.assertEqual(producer.due({"last_wake": at(22).isoformat()}, [], at(23)), "nightly")
        self.engine()
        options = producer.agent_options()
        self.assertEqual((options["model"], options["effort"]), ("sonnet", "high"))
        for bad, word in (({**good, "nightly_hour": "24"}, "from 0 to 23"), ({**good, "event_pause_minutes": "0"}, "from 1 to 1440"), ({**good, "effort": "most"}, "1 of"), ({**good, "model": "a model; rm"}, "cannot"), ({"model": "x"}, "from 1 to 1440")):
            self.assertIn(word, producer.set_settings(bad), bad)
        self.assertEqual(producer.settings()["nightly_hour"], 23)
        [entry] = [entry for entry in producer.journal_tail(10) if entry["kind"] == "settings"]
        self.assertEqual(entry["changed"]["model"], ["", "sonnet"])
        # Every effort level the Agent SDK takes, and a model by its exact ID.
        for level in ("xhigh", "max"):
            self.assertEqual(producer.set_settings({**good, "effort": level, "model": "claude-opus-5-5"}), "")
            self.assertEqual((producer.settings()["effort"], producer.settings()["model"]), (level, "claude-opus-5-5"))

    def test_the_activity_lists_each_run_with_its_cost_and_the_cost_of_each_day(self):
        producer.wake("events", Runner())
        producer.ask("Where is it?", Runner("Here.", cost=0.25))
        with self.assertRaises(RuntimeError):
            producer.ask("And now?", Runner(error=RuntimeError("limit reached")))
        seen = producer.activity()
        self.assertEqual([(run["kind"], run["cost_usd"], run["error"]) for run in seen["runs"]][::-1], [("wake", 0.5, None), ("ask", 0.25, None), ("ask", None, "RuntimeError: limit reached")])
        self.assertEqual(len(seen["days"]), 7)
        self.assertEqual((seen["days"][0]["runs"], seen["days"][0]["cost_usd"], seen["days"][1]["runs"]), (3, 0.75, 0))

    def test_the_spend_shown_adds_up_every_run_whatever_its_kind(self):
        # Issue 46: a review of the questions waiting for JP is a run with a cost, and the day's spend and the 7-day activity show it beside the wakes and the chat.
        producer.wake("events", Runner(cost=0.5))
        producer.store().ask({"fact_key": "aimia.master", "question": "Is Aimia's master locked?", "choices": [], "why": "", "decisions": ["the next render"], "score": 1}, producer.stamp())
        producer.review(Runner("Not in the records.", cost=1.25))
        producer.chat("Where is Aimia?", Runner("At step 3.", cost=0.25))
        kinds = sorted(run["kind"] for run in producer.store().runs(10))
        self.assertEqual(kinds, ["chat", "review", "wake"])
        spent = round(sum(run["cost_usd"] for run in producer.store().runs(10)), 2)
        self.assertEqual(producer.spend_today(), (3, spent))
        self.assertEqual((producer.activity()["days"][0]["runs"], producer.activity()["days"][0]["cost_usd"]), (3, spent))
        self.assertIn(f"Today: 3 runs, {spent} US dollars.", producer.status())

    def test_the_page_is_served_from_its_own_files_and_no_other_file_of_the_folder(self):
        base, _ = self.served(Runner())
        shown = urllib.request.urlopen(base + "/", timeout=10).read().decode("utf-8")
        self.assertIn('<script src="/ui/app.js"></script>', shown)
        self.assertNotIn("{name}", shown)
        style = urllib.request.urlopen(base + "/ui/app.css", timeout=10)
        self.assertEqual(style.headers["Content-Type"], "text/css; charset=utf-8")
        script = urllib.request.urlopen(base + "/ui/app.js", timeout=10)
        self.assertIn("EventSource", script.read().decode("utf-8"))
        for name in ("index.html", "..%2Fartemis.json"):
            with self.assertRaises(urllib.error.HTTPError) as missing:
                urllib.request.urlopen(base + "/ui/" + name, timeout=10)
            self.assertEqual(missing.exception.code, 404)
        self.assertEqual(json.loads(urllib.request.urlopen(base + "/settings", timeout=10).read())["nightly_hour"], 22)
        self.assertEqual(len(json.loads(urllib.request.urlopen(base + "/activity", timeout=10).read())["days"]), 7)

    def test_the_status_line_counts_the_queue_and_the_days_spend(self):
        self.hook("Stop")
        self.assertIn("Events waiting: 1. Today: 0 runs, 0 US dollars. Picture: not written.", producer.status())

    def test_a_wake_settles_a_waiting_question_from_the_records_and_stops_asking_it(self):
        place = {"key": "beam.game_place", "question": "Which place holds the game?", "choices": ["lane-i", "lane-k"], "why": "The book measures 2 places.", "searched": ["docs/DECISIONS.md: game, lane"], "decisions": ["what I state every stage from"]}
        played = {"key": "beam.played", "question": "What have you played?", "choices": ["Nothing"], "why": "No play is on record.", "searched": ["docs/DECISIONS.md: game, lane"], "decisions": ["which items I call played"]}
        producer.wake("events", Runner(self.needs(place, played)))
        self.assertEqual(len(producer.store().questions("open")), 2)
        settled = [{"key": "beam.game_place", "answer": "lane-i holds the game.", "basis": "docs/DECISIONS.md:427 and the newest commit of the lanes"},
                   {"key": "beam.played", "answer": "Nothing.", "basis": ""}, {"key": "beam.unasked", "answer": "x", "basis": "y"}]
        runner = Runner(PICTURE + "\n```settled\n" + json.dumps(settled) + "\n```\n```needs\n" + json.dumps([place]) + "\n```\n")
        done = producer.wake("events", runner)
        self.assertEqual((done["kept"], done["deduced"], done["asked"]), (True, 1, 0))
        # The reading is held with its basis and marked as the agent's own, the question about JP's own play stays his, and neither block reaches the picture.
        self.assertEqual([q["fact_key"] for q in producer.store().questions("open")], ["beam.played"])
        fact = [f for f in producer.store().facts() if f["key"] == "beam.game_place"][0]
        self.assertEqual((fact["value"], fact["state"], fact["source"]), ("lane-i holds the game.", "deduced", "docs/DECISIONS.md:427 and the newest commit of the lanes"))
        self.assertNotIn("```", producer.read_picture())
        self.assertIn("```settled", runner.prompts[0])
        self.assertIn("Which place holds the game?", runner.prompts[0])
        self.assertIn("never needs", runner.prompts[0])
        later = Runner(PICTURE)
        producer.wake("events", later)
        self.assertIn('"state": "deduced"', later.prompts[0])

    def test_the_places_of_a_project_are_measured_from_git_with_the_rows_that_name_them(self):
        import subprocess
        work = os.path.realpath(tempfile.mkdtemp())
        git = lambda folder, *words: subprocess.run(["git", "-C", folder, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *words], capture_output=True, text=True, check=True)
        origin, main, lanes = os.path.join(work, "origin.git"), os.path.join(work, "Game"), os.path.join(work, "Game-lanes")
        subprocess.run(["git", "init", "-q", "--bare", origin], check=True)
        subprocess.run(["git", "init", "-q", "-b", "working", main], check=True)
        os.makedirs(os.path.join(main, "docs"))
        with open(os.path.join(main, "docs", "DECISIONS.md"), "w", encoding="utf-8") as f:
            f.write("| Date | Asked | Ruling | Status |\n|---|---|---|---|\n| 2026-12-01 | Told the full game is on `lane-i`: \"Push it\" | Pushed. | In force |\n| 2026-12-02 | About lane-ix only | Nothing. | In force |\n")
        git(main, "add", "-A")
        git(main, "commit", "-q", "-m", "start")
        git(main, "remote", "add", "origin", origin)
        git(main, "push", "-q", "origin", "working")
        for name, files in (("lane-i", 2), ("lane-k", 1)):
            git(main, "worktree", "add", "-q", "-b", name, os.path.join(lanes, name), "working")
            for number in range(files):
                with open(os.path.join(lanes, name, f"{name}-{number}.txt"), "w") as f:
                    f.write("x")
                git(os.path.join(lanes, name), "add", "-A")
                git(os.path.join(lanes, name), "commit", "-q", "-m", f"{name} work {number}")
        with open(os.path.join(lanes, "lane-k", "loose.txt"), "w") as f:
            f.write("x")
        self.addCleanup(producer.CONFIG.__setitem__, "lanes", dict(producer.CONFIG["lanes"]))
        producer.CONFIG["lanes"] = {"Game-lanes": "Game"}
        text = self.measure("Game", main)
        lines = {line.split("`")[1]: line for line in text.splitlines()}
        self.assertEqual(sorted(lines), ["lane-i", "lane-k", "working"])
        self.assertIn("lane-i work 1; 3 files; 2 commits not on `working` and 0 of `working` not in it; 2 commits not on GitHub; 0 uncommitted files; 2 commits in no other lane; decision log rows naming it: 3 (2026-12-01)", lines["lane-i"])
        self.assertIn("1 uncommitted files; 1 commits in no other lane; decision log rows naming it: none", lines["lane-k"])
        self.assertEqual(self.measure("Other", main), "")

    def test_each_waiting_question_is_checked_against_the_records_once_before_it_reaches_jp(self):
        screens = {"key": "beam.screen_names", "question": "What are the names of the 13 UI screens?", "choices": ["Not chosen yet"], "why": "The book holds them as 1 item.", "searched": ["the book"], "decisions": ["a stage per screen"]}
        played = {"key": "beam.played", "question": "What have you played?", "choices": ["Nothing"], "why": "No play is on record.", "searched": ["docs/DECISIONS.md: played"], "decisions": ["which items I call played"]}
        verdict = [{"key": "beam.screen_names", "answer": "StartScreen, BugSelect, HUD and 10 more.", "basis": "docs/DECISIONS.md:214"}, {"key": "beam.played", "answer": "", "basis": "docs/DECISIONS.md and docs/archive: played, playtest"}]

        class Both(Runner):
            # Answers a wake with the picture and its needs, and the check of the questions with its verdict.
            def __call__(self, prompt, resume=None):
                self.text = "```settled\n" + json.dumps(verdict) + "\n```" if "Write no picture in this run." in prompt else PICTURE + "\n```needs\n" + json.dumps([screens, played]) + "\n```\n"
                return super().__call__(prompt, resume)

        runner = Both()
        done = producer.wake("events", runner)
        self.assertEqual((done["asked"], done["deduced"], len(runner.prompts)), (2, 1, 2))
        self.assertIn("What are the names of the 13 UI screens?", runner.prompts[1])
        self.assertIn("docs/archive", runner.prompts[1])
        # The question the records answer never reaches JP, the one that is his alone does, and the picture the wake wrote stands.
        self.assertEqual([q["fact_key"] for q in producer.store().questions("open")], ["beam.played"])
        self.assertEqual(producer_store.next_question(producer.store())["fact_key"], "beam.played")
        self.assertTrue(producer.read_picture().startswith("# Studio"))
        # A question is checked once: the next wake starts no second check.
        producer.wake("events", runner)
        self.assertEqual(len(runner.prompts), 3)
        # A check that fails leaves the wake done and the questions waiting.
        producer.store().ask({"fact_key": "beam.languages", "question": "Are the 10 languages decided?", "choices": [], "why": "w", "decisions": ["d"], "score": 1}, "2026-12-03T10:00:00")
        failing = Runner(PICTURE)
        calls = []
        def run(prompt, resume=None):
            calls.append(prompt)
            if len(calls) == 2:
                raise RuntimeError("no result")
            return failing(prompt, resume)
        self.assertTrue(producer.wake("events", run)["kept"])
        self.assertEqual(len(producer.store().questions("open")), 2)

    def test_only_the_project_in_focus_gets_questions_and_the_others_are_logged(self):
        old = {"fact_key": "glassspear.cost_view_scope", "question": "Who sees costs?", "choices": [], "why": "w", "decisions": ["d"], "score": 1}
        producer.store().ask(old, "2026-12-03T10:00:00")
        costs = {"key": "glassspear.release_date", "question": "When does it release?", "choices": [], "why": "w", "searched": ["docs/DECISIONS.md: release"], "decisions": ["what I report"]}
        played = {"key": "beam.played", "question": "What have you played?", "choices": [], "why": "w", "searched": ["docs/DECISIONS.md: played"], "decisions": ["which items I call played"]}
        phone = {"key": "studiooperations.phone_plan", "question": "When is the phone plan due?", "choices": [], "why": "w", "searched": ["docs/DECISIONS.md: phone"], "decisions": ["what I plan next"]}
        # The studio's repositories come from the installed studio-jobs, whose list grows by release (issue 33), so the expected list is read from the same settings.
        studio = [os.path.basename(one) for one in producer.AUDIT["weekly"]["open_projects"]] + list(producer.AUDIT["routine"]["also_covered"])
        self.assertTrue({"StudioPolicy", "StudioOperations", "UserFolder"} <= set(studio))
        self.assertEqual(producer.attended(), ["Beam"] + studio)
        runner = Runner(self.needs(costs, played, phone))
        done = producer.wake("events", runner)
        # The studio's own repositories stay in its attention beside the project in focus.
        self.assertEqual(done["asked"], 2)
        producer.store().close_question([q for q in producer.store().questions("open") if q["fact_key"] == "studiooperations.phone_plan"][0]["id"], "answered", "later", "2026-12-03T10:05:00")
        # The waiting question of the other project is closed before the run, and its new need is set aside.
        self.assertEqual([q["fact_key"] for q in producer.store().questions("open")], ["beam.played"])
        entry = [one for one in producer.journal_tail(3) if one["kind"] == "wake"][-1]
        self.assertEqual(entry["released"], ["glassspear.cost_view_scope"])
        self.assertEqual([(one["key"], one["why"]) for one in entry["set_aside"]], [("glassspear.release_date", "it is about a project outside the focus")])
        self.assertNotIn("Who sees costs?", runner.prompts[0])
        self.assertIn("Your full attention is on Beam", runner.prompts[0])
        self.assertIn("# Log of the other projects", runner.prompts[0])

    def test_stale_work_and_the_plans_in_progress_are_measured_and_lead_the_report(self):
        moment = datetime.datetime(2026, 12, 3, 16, 0, tzinfo=datetime.timezone.utc)

        def gh(*words):
            if words[:2] == ("pr", "list") and words[3].endswith("/StudioOperations"):
                return [
                    {"number": 22, "title": "Shared processors", "updatedAt": "2026-11-27T01:17:17Z", "isDraft": False, "statusCheckRollup": [{"conclusion": "SUCCESS"}]},
                    {"number": 23, "title": "Opened today", "updatedAt": "2026-12-03T15:00:00Z", "isDraft": False, "statusCheckRollup": [{"conclusion": "SUCCESS"}]},
                    {"number": 24, "title": "Failing", "updatedAt": "2026-11-20T00:00:00Z", "isDraft": False, "statusCheckRollup": [{"conclusion": "FAILURE"}]},
                    {"number": 25, "title": "Draft", "updatedAt": "2026-11-20T00:00:00Z", "isDraft": True, "statusCheckRollup": [{"conclusion": "SUCCESS"}]},
                ]
            if words[:2] == ("issue", "list") and words[3].endswith("/Beam"):
                return [{"number": 257, "title": "Laptop", "updatedAt": "2026-11-30T00:00:00Z"}, {"number": 258, "title": "Fresh", "updatedAt": "2026-12-03T00:00:00Z"}]
            return []
        row = "| 2026-12-03 | his words | Stage 1, StudioPolicy: a check. Stage 2, ProjectTemplate: another. | IN PROGRESS |"

        def git(folder, *words):
            return "\n".join(["# Decision log", "| 2026-12-01 | words | Stage 1 of an old plan. | COMPLETE |", row]) if words[:1] == ("show",) and folder.endswith("StudioPolicy") else ""
        for name, stub in (("gh_json", gh), ("git_out", git)):
            self.addCleanup(setattr, producer, name, getattr(producer, name))
            setattr(producer, name, stub)
        self.assertEqual(self.real["stale"](moment), [
            'Beam: issue 257, "Laptop", is claimed and has not changed for 3 days',
            'StudioOperations: pull request 22, "Shared processors", passed its checks and has not changed for 6 days',
        ])
        self.assertEqual(self.real["plans"](), [("StudioPolicy", 3, row)])
        producer.stale, producer.plans = lambda moment=None: self.real["stale"](moment), self.real["plans"]
        prompt = producer.wake_prompt("events", [], "")
        self.assertIn("StudioPolicy `docs/DECISIONS.md:3`: " + row, prompt)
        self.assertIn("Ready to start", prompt)
        # The report opens on the 2 measured sections, ahead of what changed.
        picture = "# Studio\n- Beam: active\n\n# Plans\nStage 1: COMPLETE\n\n# Stale\nNothing is stale.\n\n# Beam\n## What changed\n- A thing.\n"
        report = producer.opening(picture)
        self.assertTrue(report.startswith("# Plans\nStage 1: COMPLETE\n# Stale\nNothing is stale.\n# What changed"), report)


class DataFolderCase(unittest.TestCase):
    # Artemis's data moves from the folder of StudioOperations to its own once (JP, 2026-12-04, docs/DECISIONS.md).
    def test_the_old_folder_moves_to_the_new_place_when_only_it_exists(self):
        with tempfile.TemporaryDirectory() as root:
            old, new = os.path.join(root, "StudioOperations", "producer"), os.path.join(root, "Artemis")
            os.makedirs(old)
            with open(os.path.join(old, "coordinator.json"), "w", encoding="utf-8") as handle:
                handle.write("{}")
            self.assertEqual(producer.data_folder(old, new), new)
            self.assertTrue(os.path.isfile(os.path.join(new, "coordinator.json")))
            self.assertFalse(os.path.exists(old))

    def test_a_new_folder_that_exists_is_kept_and_the_old_one_left_alone(self):
        with tempfile.TemporaryDirectory() as root:
            old, new = os.path.join(root, "old"), os.path.join(root, "new")
            os.makedirs(old)
            os.makedirs(new)
            self.assertEqual(producer.data_folder(old, new), new)
            self.assertTrue(os.path.isdir(old))

    def test_the_old_folder_stays_in_use_while_a_program_holds_it(self):
        with tempfile.TemporaryDirectory() as root:
            old, new = os.path.join(root, "old"), os.path.join(root, "new")
            os.makedirs(old)
            held = open(os.path.join(old, "artemis.db"), "w", encoding="utf-8")
            try:
                self.assertEqual(producer.data_folder(old, new), old)
            finally:
                held.close()

    def test_loading_the_module_moves_no_folder_and_uses_the_old_one_until_the_service_moves_it(self):
        import subprocess
        with tempfile.TemporaryDirectory() as root:
            old = os.path.join(root, "OrreriumStudios", "StudioOperations", "producer")
            os.makedirs(old)
            code = "import sys; sys.path.insert(0, sys.argv[1]); from artemis import producer; print(producer.DATA)"
            seen = subprocess.run([sys.executable, "-c", code, os.path.join(HERE, "..", "src")], capture_output=True, text=True, env=dict(os.environ, LOCALAPPDATA=root))
            self.assertEqual(seen.returncode, 0, seen.stderr)
            self.assertEqual(os.path.normcase(seen.stdout.strip()), os.path.normcase(old))
            self.assertTrue(os.path.isdir(old))
            self.assertFalse(os.path.exists(os.path.join(root, "OrreriumStudios", "Artemis")))

    def test_with_neither_folder_the_new_place_is_used(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(producer.data_folder(os.path.join(root, "old"), os.path.join(root, "new")), os.path.join(root, "new"))


class NoConsoleWindowCase(unittest.TestCase):
    # The service runs windowless under pythonw.exe, so every console program it starts opens a visible window unless it is started with CREATE_NO_WINDOW (Microsoft, Process Creation Flags; issue 107).
    CALLS = ("run", "Popen", "call", "check_call", "check_output")
    # The call that opens a window on purpose: the window app. StudioOperations checks its own jobs.py the same way.
    ON_PURPOSE = {("producer.py", "window")}

    def test_every_child_process_in_the_source_starts_with_no_window(self):
        import ast
        missing = []
        for name in ("producer.py", "coordinator.py"):
            path = os.path.join(HERE, "..", "src", "artemis", name)
            tree = ast.parse(open(path, encoding="utf-8").read())
            for function in ast.walk(tree):
                if not isinstance(function, ast.FunctionDef) or (name, function.name) in self.ON_PURPOSE:
                    continue
                for call in ast.walk(function):
                    target = call.func if isinstance(call, ast.Call) else None
                    if not (isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name)):
                        continue
                    if (target.value.id, target.attr) in (("os", "system"), ("os", "startfile"), ("asyncio", "create_subprocess_exec"), ("asyncio", "create_subprocess_shell")):
                        missing.append(f"{name}:{call.lineno} {target.value.id}.{target.attr}")
                    elif target.value.id == "subprocess" and target.attr in self.CALLS:
                        flags = [keyword.value for keyword in call.keywords if keyword.arg == "creationflags"]
                        if not flags or "NO_WINDOW" not in ast.unparse(flags[0]):
                            missing.append(f"{name}:{call.lineno} subprocess.{target.attr}")
        self.assertEqual(missing, [], "child processes started without NO_WINDOW")

    @unittest.skipUnless(sys.platform == "win32", "CREATE_NO_WINDOW exists on Windows only")
    def test_the_named_places_pass_create_no_window_when_they_run(self):
        import subprocess
        started = []

        def fake_run(args, **kwargs):
            started.append((args, kwargs.get("creationflags", 0)))
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

        self.addCleanup(setattr, subprocess, "run", subprocess.run)
        subprocess.run = fake_run
        producer.git_out("C:/", "status")
        producer.gh_json("pr", "list")
        try:
            producer.assistant()
        except Exception:
            pass
        for name, stand_in in (("assistant", lambda: "tool"), ("sdk", lambda: types.SimpleNamespace(__version__="0"))):
            self.addCleanup(setattr, producer, name, getattr(producer, name))
            setattr(producer, name, stand_in)
        producer.setup()
        programs = [args[0] if args[0] != sys.executable else args[2] for args, _ in started]
        self.assertEqual(programs[:3], ["git", "gh", "git"])
        self.assertIn("pip", programs)
        self.assertEqual([args for args, flags in started if not flags & subprocess.CREATE_NO_WINDOW], [])

    @unittest.skipUnless(sys.platform == "win32", "CREATE_NO_WINDOW exists on Windows only")
    def test_the_sdk_starts_its_command_line_with_no_window(self):
        import asyncio
        import subprocess
        import unittest.mock
        given = []

        async def open_process(command, *, creationflags=0, **kwargs):
            given.append(creationflags)
            return command

        anyio = types.SimpleNamespace(open_process=open_process)
        self.addCleanup(setattr, producer, "assistant", producer.assistant)
        producer.assistant = lambda: "tool"
        with unittest.mock.patch.dict(sys.modules, {"tool_agent_sdk": types.SimpleNamespace(), "anyio": anyio}):
            producer.sdk()
            producer.sdk()
            asyncio.run(anyio.open_process(["cli"], stdin=None))
            asyncio.run(anyio.open_process(["cli"], creationflags=subprocess.CREATE_NEW_PROCESS_GROUP))
        # Loaded twice, the wrapper is applied once and keeps any flag the SDK gives.
        self.assertTrue(anyio.open_process.windowless)
        self.assertEqual(given, [subprocess.CREATE_NO_WINDOW, subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP])


if __name__ == "__main__":
    unittest.main(verbosity=2)
