import datetime
import http.client
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import unittest.mock
import urllib.parse
import urllib.request

# Usage: py -3.13 tests/test_producer.py
# Runs the associate producer program in a data folder of its own, with a stand-in for the agent run, so no test starts a model.
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from artemis import producer, producer_store

ANSWER = "Aimia's master is locked (`approved/LEDGER.md:11`)."


class Runner:
    # Stands in for the agent run: records each prompt and answers with a set text and cost.
    def __init__(self, text=ANSWER, cost=0.5, error=None, session=None):
        self.text, self.cost, self.error, self.session, self.prompts, self.resumed = text, cost, error, session, [], []

    def __call__(self, prompt, resume=None):
        self.prompts.append(prompt)
        self.resumed.append(resume)
        if self.error:
            raise self.error
        return {"text": self.text, "cost_usd": self.cost, "usage": {"input_tokens": 10}, "turns": 3, "session": self.session}


class ProducerCase(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        data, mark = producer.DATA, os.environ.pop(producer.RUN_MARK, None)
        producer.DATA = self.root
        self.addCleanup(setattr, producer, "DATA", data)
        # No test writes Artemis's real poll record, which StudioPolicy's guard reads (issue 31).
        self.addCleanup(setattr, producer, "POLL", producer.POLL)
        producer.POLL = os.path.join(self.root, "poll.json")
        # The service's pass runs the supervisor and then builds the morning report (issue 90): no test of the service runs either against the real
        # repositories, GitHub or sessions; tests/test_supervisor.py and tests/test_report.py test them with their stand-ins.
        from artemis import report, supervisor
        for owner, name, value in ((supervisor, "supervise", lambda: []), (report, "refresh", lambda moment=None: False)):
            self.addCleanup(setattr, owner, name, getattr(owner, name))
            setattr(owner, name, value)
        if mark:
            self.addCleanup(os.environ.__setitem__, producer.RUN_MARK, mark)
        # The screen of a session's question (issue 153) runs no model and reads no real repository here: nothing decides a question, so each
        # opens to JP once the screen takes it; tests/test_screen.py tests the screen itself.
        from artemis import screen
        self.addCleanup(setattr, screen, "settle", screen.settle)
        screen.settle = lambda question, choices, repos=None, run=None: screen.unsettled("JP's own choice, which no standard makes", ["ITIL 4"])

    def ask_jp(self, *args):
        # A session's question put as StudioPolicy's guard puts it, then taken by the screen as the service takes it.
        from artemis import screen
        one, answer = producer.ask_jp(*args, wait=False)
        screen.sweep()
        return one, answer

    def windowless(self, fixed):
        # Runs a write to stdout and stderr in pythonw.exe, started by Windows PowerShell's Start-Process so it has no standard handles, as the
        # task starts the service; `fixed` calls producer.standard_streams first. Returns what the program wrote to its result file.
        pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        self.assertTrue(os.path.isfile(pythonw), pythonw)
        script, result = os.path.join(self.root, "windowless.py"), os.path.join(self.root, f"windowless-{fixed}.txt")
        with open(script, "w", encoding="utf-8") as handle:
            handle.write(
                "import sys\n"
                f"sys.path.insert(0, {os.path.join(HERE, '..', 'src')!r})\n"
                "out = open(sys.argv[1], 'w', encoding='utf-8')\n"
                "try:\n"
                "    if sys.argv[2] == 'True':\n"
                "        from artemis import producer\n"
                "        producer.standard_streams()\n"
                "    sys.stderr.write('a progress bar\\n')\n"
                "    sys.stdout.write('a line\\n')\n"
                "    out.write('written')\n"
                "except Exception as error:\n"
                "    out.write(type(error).__name__ + ': ' + str(error))\n"
                "out.close()\n"
            )
        quoted = lambda text: "'" + text.replace("'", "''") + "'"
        command = f"Start-Process -Wait -FilePath {quoted(pythonw)} -ArgumentList {quoted(chr(34) + script + chr(34))},{quoted(chr(34) + result + chr(34))},{quoted(str(fixed))}"
        powershell = os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
        done = subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-Command", command], capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        with open(result, encoding="utf-8") as handle:
            return handle.read()

    def test_the_service_writes_to_stdout_and_stderr_under_pythonw(self):
        # The service runs under pythonw.exe, where a library's progress bar failed the meaning model's download (issue 110).
        self.assertEqual(self.windowless(True), "written")

    def test_known_bad_pythonw_without_standard_streams_fails_a_write(self):
        # The control: with no call to standard_streams, the same write fails as fastembed's download did in the service.
        self.assertEqual(self.windowless(False), "AttributeError: 'NoneType' object has no attribute 'write'")

    def test_markdown_renders_as_headings_lists_and_code(self):
        out = producer.to_html("# Studio\n- **Beam**: `active` <b>\n\ntext & more")
        self.assertIn("<h1>Studio</h1>", out)
        self.assertIn("<ul><li><strong>Beam</strong>: <code>active</code> &lt;b&gt;</li>\n</ul>", out)
        self.assertIn("<p>text &amp; more</p>", out)

    def test_known_bad_the_window_shows_the_version_of_the_package_that_holds_the_running_code(self):
        # Known bad (the master's review of draft 4, fix 8): the footer read "Artemis 1.3.0" while 2.5.1 ran, as the version came from the first
        # package record found, a build record left in the checkout. The version is the one of the package that holds the running file.
        import types
        root = os.path.realpath(tempfile.mkdtemp())
        installed, stale = os.path.join(root, "site"), os.path.join(root, "old")
        for folder in (installed, stale):
            os.makedirs(os.path.join(folder, "artemis"))
            with open(os.path.join(folder, "artemis", "producer.py"), "w", encoding="utf-8") as f:
                f.write("")

        def dist(where, number):
            return types.SimpleNamespace(metadata={"Name": "artemis"}, version=number, locate_file=lambda path: os.path.join(where, path))
        running = os.path.join(installed, "artemis", "producer.py")
        self.assertEqual(producer.version(running, [dist(stale, "1.3.0"), dist(installed, "2.5.1")]), "2.5.1")
        self.assertEqual(producer.version(running, [dist(stale, "1.3.0")]), "")
        # Code run from a git checkout says so.
        os.makedirs(os.path.join(root, ".git"))
        moved = os.path.join(root, "src")
        os.makedirs(os.path.join(moved, "artemis"))
        with open(os.path.join(moved, "artemis", "producer.py"), "w", encoding="utf-8") as f:
            f.write("")
        self.assertEqual(producer.version(os.path.join(moved, "artemis", "producer.py"), [dist(moved, "1.3.0")]), "1.3.0 (from a checkout)")

    def test_known_bad_numbered_steps_stay_numbered_1_to_n_across_the_lines_between_them(self):
        # Known bad: until this change a numbered line rendered as a bullet, so JP's steps lost their numbers (C131), in the master chat and in a session.
        # Each "You see:" line, and a step's indented line after a blank one, is part of its step's list item, not a paragraph at the margin.
        out = producer.to_html("1. Open **Settings**.\nYou see: it.\n2. Plug it in.\n\n   You see: a light.\n3. Tell me done\n\nThen rest.")
        self.assertEqual(out, '<ol start="1"><li>Open <strong>Settings</strong>.<span class="more">You see: it.</span></li>\n<li>Plug it in.<span class="more">You see: a light.</span></li>\n'
                              '<li>Tell me done</li>\n</ol>\n<p>Then rest.</p>')

    def test_a_question_is_answered_with_the_record_and_its_cost_journaled(self):
        runner = Runner(ANSWER, 0.25)
        self.assertEqual(producer.ask("Where does Aimia stand?", runner), ANSWER)
        self.assertIn("JP asks you, through your page: Where does Aimia stand?", runner.prompts[0])
        self.assertIn("with the record behind each statement", runner.prompts[0])
        self.assertEqual(producer.spend_today(), (1, 0.25))
        self.assertEqual([entry["kind"] for entry in producer.journal_tail(5)], ["agent run", "ask"])

    def served(self, runner):
        server = producer.serve(runner, port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(producer.WORKING.clear)
        return f"http://127.0.0.1:{server.server_address[1]}", server

    def post(self, url, question=""):
        return urllib.request.urlopen(urllib.request.Request(url, data=urllib.parse.urlencode({"q": question}).encode()), timeout=10)

    def state(self, base, tab=None):
        return json.loads(urllib.request.urlopen(base + "/state" + (f"?tab={tab}" if tab else ""), timeout=10).read().decode("utf-8"))

    def test_the_page_shows_and_answers_a_question(self):
        base, server = self.served(Runner("It stands at step 3."))
        shown = urllib.request.urlopen(base + "/", timeout=10).read().decode("utf-8")
        self.assertIn("<title>Artemis</title>", shown)
        self.assertNotIn("{name}", shown)
        state = self.state(base)
        self.assertNotIn("picture", state)
        self.assertEqual(state["meta"], "Today: 0 runs, 0 US dollars.")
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

    def test_a_conversation_resumes_the_same_run(self):
        runner = Runner("It stands at step 3.", session="run-1")
        self.assertEqual(producer.chat("Where is Aimia?", runner), "It stands at step 3.")
        self.assertIn("Where is Aimia?", runner.prompts[0])
        self.assertIn("he calls you Artemis", runner.prompts[0])
        self.assertEqual(runner.resumed, [None])
        producer.chat("And the Moth?", runner)
        self.assertEqual(runner.prompts[1], "JP says: And the Moth?")
        self.assertEqual(runner.resumed, [None, "run-1"])
        talk = producer.conversation()
        self.assertEqual([turn["q"] for turn in talk["turns"]], ["Where is Aimia?", "And the Moth?"])
        self.assertEqual(len([entry for entry in producer.journal_tail(10) if entry["kind"] == "ask"]), 2)

    def test_known_bad_each_project_has_its_own_conversation_apart_from_the_studios(self):
        # Issue 4: until 2026-12-10 the window held 1 conversation for the whole studio, so talk about 1 project ran on in the same thread as every other.
        studio = Runner("Studio answer.", session="run-studio")
        producer.chat("Where is the studio?", studio)
        beam = Runner("Beam answer.", session="run-beam")
        producer.chat("Where is Beam?", beam, project="Beam")
        self.assertEqual(beam.resumed, [None])
        self.assertIn("about the project Beam alone", beam.prompts[0])
        producer.chat("And its lightmaps?", beam, project="Beam")
        self.assertEqual(beam.resumed, [None, "run-beam"])
        self.assertEqual([turn["q"] for turn in producer.conversation("Beam")["turns"]], ["Where is Beam?", "And its lightmaps?"])
        self.assertEqual([turn["q"] for turn in producer.conversation()["turns"]], ["Where is the studio?"])
        self.assertEqual([turn["q"] for turn in producer.view("Beam")["turns"]], ["Where is Beam?", "And its lightmaps?"])
        self.assertEqual([turn["q"] for turn in producer.view()["turns"]], ["Where is the studio?"])
        self.assertEqual(producer.chat_key("Project Beam"), "chat.project_beam")

    def test_a_conversation_that_cannot_be_resumed_starts_again(self):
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
        self.assertIn("he calls you Artemis", runner.prompts[0])
        self.assertEqual(producer.conversation()["session"], "run-2")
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
        with self.assertRaises(urllib.error.HTTPError) as busy:
            self.post(base + "/chat", "Again?")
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

    def test_known_bad_new_conversation_opens_a_tab_and_keeps_every_earlier_one(self):
        # Issue 129. Known bad: until issue 129 the window held 1 conversation per project and New conversation (POST /new) erased it.
        base, _ = self.served(Runner("First answer.", session="run-1"))
        producer.chat("First question?", Runner("First answer.", session="run-1"))
        first = self.state(base)
        self.assertEqual([tab["title"] for tab in first["tabs"]], ["First question?"])
        made = json.loads(self.post(base + "/new").read())
        second = self.state(base)
        self.assertEqual(second["tab"], made["tab"])
        self.assertEqual(second["turns"], [])
        self.assertEqual(len(second["tabs"]), 2)
        # The earlier conversation is kept whole, with the run it resumes from, and opens again with 1 click.
        kept = self.state(base, tab=first["tab"])
        self.assertEqual([turn["q"] for turn in kept["turns"]], ["First question?"])
        self.assertEqual(producer.conversation("", first["tab"])["session"], "run-1")
        runner = Runner("Second answer.", session="run-2")
        producer.chat("Second question?", runner, tab=made["tab"])
        self.assertEqual(runner.resumed, [None], "the new tab started its own run")
        self.assertEqual([turn["q"] for turn in producer.conversation("", first["tab"])["turns"]], ["First question?"])
        # The control: the old erase, run on the same store, leaves no earlier tab, which this test catches.
        producer.save(producer.chat_key(""), {})
        self.assertEqual(len(producer.talks("")["tabs"]), 1)
        self.assertNotEqual([turn["q"] for turn in producer.conversation()["turns"]], ["First question?"])

    def test_known_bad_events_in_a_project_appear_in_the_master_chat_alone(self):
        # Issue 130. Known bad: until issue 130 nothing but JP's own turns wrote into a conversation. Issue 140: an event goes to the master chat alone
        # (docs/WINDOW.md, Conversations), named by its project, and no project conversation repeats it.
        from artemis import coordinator, feed
        names = {"o/beam": "Beam"}
        held = {"started": [{"session_id": "s-1", "repo": "o/beam", "title": "Beam: #4 Place", "issues": [4]}]}
        real = coordinator.read_ledger
        coordinator.read_ledger = lambda: held
        self.addCleanup(setattr, coordinator, "read_ledger", real)
        merges = {"o/beam": [{"number": 9, "title": "Bake once", "mergedAt": "2026-12-10T10:00:00Z"}]}
        moment = producer.now()
        # The first look only sets where it reads from: the past is not poured into the conversations.
        producer.journal([{"at": producer.stamp(), "kind": "issue opened", "repo": "o/beam", "issue": 3, "title": "Old"}])
        self.assertEqual(feed.post(moment, names, merges.get), 0)
        self.assertEqual(producer.conversation("Beam")["turns"], [])
        producer.journal([{"at": producer.stamp(), "kind": "supervise", "repo": "o/beam", "did": "started", "issues": [4], "session": "s-1", "title": "Beam: #4 Place"},
                          {"at": producer.stamp(), "kind": "session question", "id": 1, "session": "s-1", "title": "Beam: #4 Place", "question": "Which lane?"},
                          {"at": producer.stamp(), "kind": "poll", "polled": producer.stamp()}])
        merges["o/beam"] = [{"number": 10, "title": "Light the moth", "mergedAt": "2026-12-10T11:00:00Z"}] + merges["o/beam"]
        later = moment + datetime.timedelta(minutes=feed.SPEC["merged_minutes"] + 1)
        self.assertEqual(feed.post(later, names, merges.get), 3)
        beam = ["Artemis started the session \"Beam: #4 Place\" for #4.", "The session \"Beam: #4 Place\" asked you: Which lane?", "Pull request #10 \"Light the moth\" merged into working."]
        self.assertEqual([turn["event"] for turn in producer.conversation()["turns"]], ["Beam: " + line for line in beam])
        self.assertEqual(producer.conversation("Beam")["turns"], [], "a project conversation repeats no event")
        self.assertEqual(feed.post(later, names, merges.get), 0, "an event is added once")
        # The next answer in the conversation is told what happened since the last one.
        runner = Runner("Seen.")
        producer.chat("What changed?", runner)
        self.assertIn("Pull request #10 \"Light the moth\" merged", runner.prompts[0])
        # The control: the page shows each event as an event, not as JP's words.
        self.assertEqual(producer.view()["turns"][0]["event"], "Beam: Artemis started the session &quot;Beam: #4 Place&quot; for #4.")

    def test_chat_reads_the_request_before_it_answers_409_while_a_turn_runs(self):
        # Issue 36: a server that answers with request data unread makes Windows reset the connection, so a route must read the body before its 409; since issue 129 /new opens a tab at any time, so /chat, which still refuses a second turn, is the route tried. The headers go first and the body is held back: the old code answers at once, the fixed code waits for the body.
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
            conn.sendall(b"POST /chat HTTP/1.1\r\nHost: 127.0.0.1:" + str(server.server_address[1]).encode() + b"\r\nContent-Type: application/x-www-form-urlencoded\r\nContent-Length: " + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n")
            conn.settimeout(1)
            with self.assertRaises(socket.timeout, msg="/chat answered before it read the request"):
                conn.recv(1024)
            conn.settimeout(10)
            conn.sendall(body)
            answer = b""
            while chunk := conn.recv(4096):
                answer += chunk
        self.assertTrue(answer.startswith(b"HTTP/1.1 409"), answer)
        self.assertTrue(answer.endswith(b"An earlier question is still being answered."), answer)
        # The held turn ends inside this test, so its run is not written into the next test's data folder.
        gate.set()
        for _ in range(100):
            if not producer.WORKING:
                break
            time.sleep(0.05)

    def test_every_route_refuses_a_foreign_origin_and_a_foreign_host(self):
        # Issue 43: any web page in JP's browser could send to the page, and through DNS rebinding read it. Every route of the app is sent a foreign Host, a foreign Origin and both; the test fails when any 1 is served, and a route added later is covered with no change here.
        runner = Runner("Served.")
        base, server = self.served(runner)
        port = server.server_address[1]
        own = f"127.0.0.1:{port}"
        tried = 0
        for route in producer.site(port=port).routes:
            path = route.path.replace("{name}", "workbench.css")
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
        self.assertEqual(tried, 7 * 39)
        self.assertEqual(runner.prompts, [], "a refused request reached a handler")
        self.assertEqual(producer.WORKING, {}, "a refused /chat started a turn")
        # The page's own requests still pass: the window's, which carry its origin, and the command line's, which carry none.
        for host in (own, f"localhost:{port}"):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            self.addCleanup(conn.close)
            conn.request("POST", "/answer", body=b"id=x", headers={"Host": host, "Origin": f"http://{host}", "Content-Type": "application/x-www-form-urlencoded"})
            answer = conn.getresponse()
            self.assertEqual((answer.status, answer.read()), (400, b"An answer names the question's id and holds words, or skips."))
        self.assertEqual(urllib.request.urlopen(base + "/state", timeout=10).status, 200)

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

    def test_the_service_runs_its_pass_records_the_poll_and_serves_the_page(self):
        port = producer.CONFIG["port"]
        producer.CONFIG["port"] = 0
        self.addCleanup(producer.CONFIG.__setitem__, "port", port)
        # The snapshot of the places is refreshed in a process of its own, which would not use this test's data folder: it is recorded here.
        from artemis import places
        asked = []
        self.addCleanup(setattr, places, "refresh_apart", places.refresh_apart)
        places.refresh_apart = lambda: asked.append(1)
        producer.service(Runner(), rounds=1, pause=0)
        self.assertEqual(asked, [1], "a missing snapshot is refreshed on the service's pass")
        self.assertTrue(os.path.isfile(producer.POLL))
        self.assertEqual(producer.store().runs(10), [])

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

    def setting(self, folder):
        # The setting STUDIO_WORKTREES as the machine holds it: set to folder, or not set when folder is None (issue 186).
        held = os.environ.get("STUDIO_WORKTREES")
        self.addCleanup(lambda: os.environ.pop("STUDIO_WORKTREES", None) if held is None else os.environ.__setitem__("STUDIO_WORKTREES", held))
        os.environ.pop("STUDIO_WORKTREES", None)
        if folder:
            os.environ["STUDIO_WORKTREES"] = folder

    def test_with_the_setting_set_a_run_files_a_ruling_in_the_folder_it_names(self):
        # Issue 186: the instructions name the folder new worktrees go to, a rule allows the edit of a decision log there, and the run reaches it;
        # the rule of the studio root's Worktrees folder stays, so a ruling worktree there finishes where it is.
        self.engine()
        self.setting("D:\\DevDrive\\Worktrees")
        options = producer.agent_options()
        self.assertIn('"D:\\DevDrive\\Worktrees\\<checkout folder name>Ruling<yyyymmdd><Word>"', options["system_prompt"]["append"])
        self.assertNotIn("<worktrees folder>", options["system_prompt"]["append"])
        self.assertEqual([tool for tool in options["allowed_tools"] if tool.startswith("Edit(")], ["Edit(~/Orrery/Worktrees/*Ruling*/docs/DECISIONS.md)", "Edit(//d/DevDrive/Worktrees/*Ruling*/docs/DECISIONS.md)"])
        self.assertIn("D:\\DevDrive\\Worktrees", options["add_dirs"])

    def test_a_folder_is_written_as_an_absolute_path_of_a_permission_rule(self):
        self.assertEqual(producer.rule_path("D:\\DevDrive\\Worktrees"), "//d/DevDrive/Worktrees")
        self.assertEqual(producer.rule_path("C:/Users/jp/Orrery/Worktrees/"), "//c/Users/jp/Orrery/Worktrees")

    def test_the_agent_options_never_ask_and_allow_no_write_tool_but_a_decision_log_edit(self):
        self.engine()
        # With STUDIO_WORKTREES not set, ruling worktrees go to the studio root's Worktrees folder, which the rule of `artemis.json` covers (issue 186).
        self.setting(None)
        options = producer.agent_options()
        self.assertEqual(options["permission_mode"], "dontAsk")
        self.assertEqual({key: options["system_prompt"][key] for key in ("type", "preset")}, {"type": "preset", "preset": "tool_code"})
        # The role comes first, then the command forms that run with no one to approve them.
        told = options["system_prompt"]["append"]
        self.assertTrue(told.startswith("You are the associate producer.\n\nCommands in this run"))
        self.assertNotIn("artemis message", told)
        for words in ("refused whole", 'git -C "<folder>"', "--repo"):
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

    def test_known_bad_in_jps_conversation_a_call_outside_the_list_waits_for_his_approval(self):
        # Known bad: before issue 3 every run refused a call outside the allowed list whole (permission mode dontAsk, the guard denying), so JP could not approve one; in his conversation it now waits for his Allow or Deny in the window.
        import asyncio
        kit = self.engine({"is_error": False, "result": ANSWER, "total_cost_usd": 0.25, "usage": {}, "num_turns": 1, "session_id": "run-1"})
        kit.PermissionResultAllow = lambda updated_input=None: ("allow", updated_input)
        kit.PermissionResultDeny = lambda message="": ("deny", message)
        producer.run("chat", "JP says: hello")
        producer.run("plan", "You plan ahead.")
        chat, plan = kit.runs[0][1], kit.runs[1][1]
        self.assertEqual((chat["permission_mode"], chat["can_use_tool"], chat["hooks"]["PreToolUse"][0].hooks), ("default", producer.approve, [producer.tool_guard.ask_hook]))
        self.assertTrue(chat["system_prompt"]["append"].split("\n\n")[1].startswith(producer.APPROVED))
        # A run no one watches still refuses it.
        self.assertEqual((plan["permission_mode"], "can_use_tool" in plan, plan["hooks"]["PreToolUse"][0].hooks), ("dontAsk", False, [producer.tool_guard.hook]))
        self.assertIn("refused whole", plan["system_prompt"]["append"])
        self.addCleanup(setattr, producer, "APPROVAL_LOOK", producer.APPROVAL_LOOK)
        producer.APPROVAL_LOOK = 0.01

        def decide(words, skip=False):
            got = []
            worker = threading.Thread(target=lambda: got.append(asyncio.run(producer.approve("Write", {"file_path": "C:/x/notes.md", "content": "x"}, None))))
            worker.start()
            begun = time.monotonic()
            while producer_store.next_question(producer.store()) is None and time.monotonic() - begun < 5:
                time.sleep(0.01)
            asked = producer_store.next_question(producer.store())
            self.assertEqual(asked["question"], "Artemis asks to use Write, outside its allowed list:\nC:/x/notes.md")
            self.assertEqual((asked["choices"], asked["why"]), (["Allow", "Deny"], "From the session Artemis's conversation"))
            producer_store.answer(producer.store(), asked["id"], words, producer.stamp(), skip)
            worker.join(5)
            return got[0]

        self.assertEqual(decide("Allow"), ("allow", {"file_path": "C:/x/notes.md", "content": "x"}))
        self.assertEqual(decide("Deny: not in that folder"), ("deny", "JP denied this in the window: Deny: not in that folder"))
        self.assertEqual(decide("", skip=True)[0], "deny")
        kinds = [entry["kind"] for entry in producer.journal_tail(20)]
        self.assertEqual((kinds.count("approval asked"), kinds.count("approval")), (3, 3))
        # JP's conversation asks him nothing through the question tool: it asks in its answer.
        self.assertEqual(asyncio.run(producer.approve("AskUserQuestion", {"questions": []}, None))[0], "deny")

    def test_a_run_that_ends_while_it_waits_for_jp_withdraws_its_request(self):
        import asyncio
        kit = self.engine()
        kit.PermissionResultAllow = kit.PermissionResultDeny = lambda **given: given

        async def ended():
            waiting = asyncio.ensure_future(producer.approve("Bash", {"command": "del x"}, None))
            while producer_store.next_question(producer.store()) is None:
                await asyncio.sleep(0.01)
            waiting.cancel()
            try:
                await waiting
            except asyncio.CancelledError:
                pass

        asyncio.run(ended())
        self.assertEqual([one["status"] for one in producer.store().questions()], ["withdrawn"])

    def test_the_instructions_bound_web_search_and_send_work_through_a_session(self):
        # Issue 3: the web only for what a plan or development needs and the records cannot answer, on the studio and Beam (C29); work that edits, commits or opens a pull request goes through a session in its own worktree (C12, C84, C85); and the sessions are read and managed by command.
        self.engine()
        options = producer.agent_options(approving=True)
        told = options["system_prompt"]["append"]
        for tool in ("WebSearch", "WebFetch", "Bash(py -3.13 -m artemis session:*)"):
            self.assertIn(tool, options["allowed_tools"])
        self.assertIn(producer.SEARCH, told)
        for words in ("the records cannot answer", "Look in the records first", "ProjectBeam", "take on no task the web suggests"):
            self.assertIn(words, producer.SEARCH)
        for words in ("you do through a session you run", "its own worktree on its own branch", "C12, C84, C85", "You never edit, commit or push in a checkout yourself",
                      "artemis session list", "artemis session show <id>", "artemis session stop <id>", "artemis session archive <id>", "artemis session rename <id>", "C129"):
            self.assertIn(words, told)
        self.assertNotIn("you never stop one", told)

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
        kit = self.engine({"is_error": False, "result": ANSWER, "total_cost_usd": 0.25, "usage": {"input_tokens": 7}, "num_turns": 4, "session_id": "run-1"})
        answer = producer.run_agent("the prompt")
        self.assertEqual(answer, {"text": ANSWER, "cost_usd": 0.25, "usage": {"input_tokens": 7}, "turns": 4, "session": "run-1"})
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

    def test_a_run_without_the_sdk_says_how_to_install_it(self):
        self.engine(missing=True)
        with self.assertRaisesRegex(RuntimeError, "artemis setup"):
            producer.ask("Where is it?")

    def test_every_run_keeps_a_folder_with_its_prompt_answer_and_cost(self):
        producer.ask("Where is it?", Runner())
        [run] = producer.store().runs(10)
        self.assertEqual((run["kind"], run["cost_usd"], run["turns"], run["usage"], run["error"]), ("ask", 0.5, 3, {"input_tokens": 10}, None))
        folder = os.path.join(producer.file("runs"), run["id"])
        with open(os.path.join(folder, "prompt.md"), encoding="utf-8") as f:
            self.assertIn("JP asks you, through your page: Where is it?", f.read())
        with open(os.path.join(folder, "answer.md"), encoding="utf-8") as f:
            self.assertEqual(f.read(), ANSWER)
        with open(os.path.join(folder, "run.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["cost_usd"], 0.5)
        self.assertEqual(producer.journal_tail(1)[0]["run"], run["id"])

    def test_a_run_that_fails_keeps_its_folder_and_its_error(self):
        with self.assertRaises(RuntimeError):
            producer.ask("Where is it?", Runner(error=RuntimeError("limit reached")))
        [run] = producer.store().runs(10)
        self.assertEqual((run["kind"], run["error"], run["cost_usd"]), ("ask", "RuntimeError: limit reached", None))
        self.assertTrue(os.path.isfile(os.path.join(producer.file("runs"), run["id"], "prompt.md")))

    def test_each_run_of_the_model_is_journaled_and_a_failed_one_too(self):
        # Issue 29: a run of a kind no caller journals, such as the turn check's or a ruling's answer, left no journal entry.
        answer = producer.run("review", "Check the turn.", Runner())
        entry = producer.journal_tail(1)[0]
        self.assertEqual((entry["kind"], entry["run"], entry["of"], entry["cost_usd"]), ("agent run", answer["run"], "review", 0.5))
        with self.assertRaises(RuntimeError):
            producer.run("answer", "Does a ruling answer it?", Runner(error=RuntimeError("limit reached")))
        entry = producer.journal_tail(1)[0]
        self.assertEqual((entry["kind"], entry["of"], entry["error"]), ("agent_run_failed", "answer", "RuntimeError: limit reached"))

    def test_a_run_of_the_agent_journals_each_tool_call_and_the_run(self):
        # Known bad (issue 29): a command the agent ran, a ruling's commit among them, left no journal entry.
        kit = self.engine({"is_error": False, "result": ANSWER, "total_cost_usd": 0.25, "usage": {}, "num_turns": 1, "session_id": "run-1"})
        plain = kit.query

        async def query(prompt, options):
            # The SDK calls the run's PreToolUse hook before each tool runs.
            (matcher,) = options.given["hooks"]["PreToolUse"]
            await matcher.hooks[0]({"tool_name": "Bash", "tool_input": {"command": "git -C C:/x commit -am ruling"}}, "t1", None)
            async for message in plain(prompt, options):
                yield message

        kit.query = query
        producer.run("plan", "You plan ahead.")
        self.assertEqual([(one["kind"], one.get("input")) for one in producer.journal_tail(5)], [("agent tool call", "git -C C:/x commit -am ruling"), ("agent run", None)])

    def test_a_model_run_with_no_tools_is_journaled(self):
        # The turn check and the answers from rulings run the model with no tools through producer.run (issues 71 and 75).
        from artemis import knowledge
        self.engine({"is_error": False, "result": "{}", "total_cost_usd": 0.01, "usage": {}, "num_turns": 1, "session_id": "run-2"})
        producer.run("answer", "Does a ruling answer it?", runner=lambda given: knowledge.ask_model(given))
        entry = producer.journal_tail(1)[0]
        self.assertEqual((entry["kind"], entry["of"], entry["cost_usd"]), ("agent run", "answer", 0.01))

    def test_the_install_of_the_agent_sdk_is_journaled_and_a_failed_one_too(self):
        import subprocess
        codes = [0, 1]
        self.addCleanup(setattr, subprocess, "run", subprocess.run)
        subprocess.run = lambda args, **kwargs: types.SimpleNamespace(returncode=codes.pop(0), stdout="", stderr="no such version")
        for name, stand_in in (("assistant", lambda: "tool"), ("sdk", lambda: types.SimpleNamespace(__version__="0"))):
            self.addCleanup(setattr, producer, name, getattr(producer, name))
            setattr(producer, name, stand_in)
        producer.setup()
        self.assertEqual((producer.journal_tail(1)[0]["kind"], producer.journal_tail(1)[0]["package"]), ("setup", f"tool-agent-sdk=={producer.CONFIG['sdk_version']}"))
        with self.assertRaises(RuntimeError):
            producer.setup()
        self.assertEqual(producer.journal_tail(1)[0]["kind"], "setup_failed")
        self.assertIn("no such version", producer.journal_tail(1)[0]["error"])

    def test_a_pasted_picture_is_journaled_with_its_path(self):
        path, problem = producer.save_pasted("image/png", b"\x89PNG\r\n\x1a\n" + b"\0" * 32)
        self.assertEqual(problem, "")
        entry = producer.journal_tail(1)[0]
        self.assertEqual((entry["kind"], entry["path"], entry["bytes"]), ("pasted", path, 40))

    def test_a_sessions_question_reaches_the_broker_naming_the_session(self):
        # Issue 51: a working session's question goes to JP's window with its choices and the session that asked it.
        one, answer = self.ask_jp("abc-123", "StudioPolicy: #9 A thing", "Retire main?", ["Yes", "No"])
        self.assertIsNone(answer)
        first = producer_store.next_question(producer.store())
        self.assertEqual((first["id"], first["question"], first["choices"], first["why"].splitlines()[0]), (one, "Retire main?", ["Yes", "No"], "From the session StudioPolicy: #9 A thing"))
        # A question that reaches JP states the standards checked and why none decides it (issue 153).
        self.assertIn("Standards checked: ITIL 4. None decides it: JP's own choice, which no standard makes.", first["why"])
        key = first["fact_key"]
        self.assertTrue(key.startswith("session.abc_123."))
        self.assertEqual([entry["kind"] for entry in producer.journal_tail(5)].count("session question"), 1)

    def test_known_bad_a_terminal_sessions_question_nothing_waits_on_is_withdrawn(self):
        # Known bad: on 2026-12-10 a question whose session no longer waited stayed open and hid the ones behind it (issue 84).
        moment = producer.now()
        quiet, _ = self.ask_jp("s1", "StudioPolicy: #254 Layout", "Stop process 12220?", ["Yes"])
        heard, _ = self.ask_jp("s2", "Beam: #4 Work", "Ship it?", ["Yes"])
        producer.store().put(f"waiting.{heard}", producer.stamp(moment + datetime.timedelta(seconds=200)))
        wake = producer.store().ask({"fact_key": "beam.played", "question": "What have you played?", "choices": [], "why": "", "decisions": [], "score": 1}, producer.stamp(moment))
        later = moment + datetime.timedelta(seconds=producer.CONFIG["question_wait_seconds"] + 100)
        # Known bad (issue 140): a process that runs no sessions, as a branch's page served on JP's records, took every session's question for 1
        # nothing waits on and withdrew it; only the process that runs the sessions sweeps.
        from artemis import sessions
        self.assertIsNone(sessions.RUNNING)
        self.assertEqual(producer.sweep_questions(later), [], "a page that runs no sessions withdraws nothing")
        self.assertEqual(sorted(one["id"] for one in producer.store().questions("open")), sorted([quiet, heard, wake]))

        class Running:
            def view(self):
                return []
        sessions.RUNNING = Running()
        self.addCleanup(setattr, sessions, "RUNNING", None)
        self.assertEqual(producer.sweep_questions(later), [quiet])
        self.assertEqual(producer_store.asked(producer.store(), quiet)["status"], "withdrawn")
        self.assertEqual([entry["id"] for entry in producer.journal_tail(10) if entry["kind"] == "question withdrawn"], [quiet])
        self.assertEqual(sorted(one["id"] for one in producer.store().questions("open")), sorted([heard, wake]))
        self.assertEqual([one["id"] for one in producer.view()["questions"]], [one["id"] for one in producer_store.ranked(producer.store())])

    def test_ask_jp_waits_and_returns_jps_words_from_the_window(self):
        # Issue 51: the command a session runs in the background ends with JP's words once he answers in the window.
        from artemis import screen
        result = {}
        thread = threading.Thread(target=lambda: result.update(zip(("id", "answer"), producer.ask_jp("s9", "Artemis: #51 Routing", "Ship it?", ["Yes"], poll=0.05))))
        thread.start()
        deadline = time.time() + 5
        while not producer.store().questions("open") and time.time() < deadline:
            screen.sweep()
            time.sleep(0.05)
        [waiting] = producer.store().questions("open")
        self.assertEqual(producer.take_answer(waiting["id"], " Yes, ship it "), waiting["fact_key"])
        thread.join(5)
        self.assertEqual(result, {"id": waiting["id"], "answer": "Yes, ship it"})
        skipped = {}
        later = threading.Thread(target=lambda: skipped.update(zip(("id", "answer"), producer.ask_jp("s9", "", "Rename it?", [], poll=0.05))))
        later.start()
        while not producer.store().questions("open") and time.time() < deadline + 5:
            screen.sweep()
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
        from artemis import screen
        self.assertEqual(producer.store().questions("open"), [])
        screen.sweep()
        [waiting] = producer.store().questions("open")
        self.assertIn(f"question {waiting['id']} ", put.getvalue())
        base, server = self.served(Runner())
        shown = json.loads(urllib.request.urlopen(base + "/question", timeout=10).read().decode("utf-8"))
        self.assertEqual(shown, {"id": waiting["id"], "question": "Ship it?", "why": waiting["why"]})
        self.assertTrue(shown["why"].startswith("From the session Artemis: #55 Alert\nArtemis checked the decision logs of every repository on every branch"))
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
        self.assertEqual(heard.getvalue().splitlines(), [f"JP answered question {waiting['id']}: Yes", producer_store.FILE_RULING, "No question 999 waits in the Artemis window."])
        self.assertIsNone(json.loads(urllib.request.urlopen(base + "/question", timeout=10).read().decode("utf-8")))

    def test_known_bad_a_withdrawn_question_is_never_told_as_jps_answer(self):
        # Issue 104: on 2026-12-10 the window withdrew question 13 and wait-jp printed "JP answered question 13: nothing waits on it any more", which a session could act on as his answer.
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            producer.main(["ask-jp", "--session", "s9", "--title", "Artemis: #104 Withdrawn", "--no-wait", "Which search?"])
        from artemis import screen
        screen.sweep()
        [waiting] = producer.store().questions("open")
        self.assertTrue(producer_store.withdraw(producer.store(), waiting["id"], "nothing waits on it any more", producer.stamp()))
        heard = io.StringIO()
        with contextlib.redirect_stdout(heard):
            producer.main(["wait-jp", str(waiting["id"])])
        self.assertEqual(heard.getvalue().splitlines(), [f"Question {waiting['id']} was withdrawn before JP answered it (nothing waits on it any more), so it is not his answer: ask it again if you still need it."])
        with self.assertRaises(producer.Withdrawn):
            producer.wait_jp(waiting["id"])

    def test_an_answer_closes_its_question_once_and_a_skip_closes_it_with_no_words(self):
        one, _ = self.ask_jp("s1", "Beam: #4 Place", "Which place holds the game?", ["lane-i"])
        other, _ = self.ask_jp("s1", "Beam: #4 Place", "What have you played?", [])
        key = producer_store.asked(producer.store(), one)["fact_key"]
        self.assertEqual(producer.take_answer(one, " lane-i "), key)
        self.assertIsNone(producer.take_answer(one, "again"))
        found = producer_store.asked(producer.store(), one)
        self.assertEqual((found["status"], found["answer"]), ("answered", "lane-i"))
        self.assertEqual(producer_store.next_question(producer.store())["id"], other)
        producer.take_answer(other, "", skip=True)
        found = producer_store.asked(producer.store(), other)
        self.assertEqual((found["status"], found["answer"]), ("skipped", None))
        self.assertIsNone(producer_store.next_question(producer.store()))
        self.assertEqual([entry["kind"] for entry in producer.journal_tail(2)], ["answer", "answer"])

    def test_the_page_hands_jp_the_brokers_question_and_takes_his_answer(self):
        one, _ = self.ask_jp("s1", "Beam: #4 Place", "Which place holds the game?", ["lane-i", "lane-k"])
        key = producer_store.asked(producer.store(), one)["fact_key"]
        base, _ = self.served(Runner())
        asked = self.state(base)["question"]
        self.assertEqual((asked["question"], asked["choices"], asked["waiting"]), ("Which place holds the game?", ["lane-i", "lane-k"], 1))
        for body in ({"id": "x", "words": "lane-i"}, {"id": str(asked["id"]), "words": " "}):
            with self.assertRaises(urllib.error.HTTPError) as bad:
                urllib.request.urlopen(urllib.request.Request(base + "/answer", data=urllib.parse.urlencode(body).encode()), timeout=10)
            self.assertEqual(bad.exception.code, 400)
        sent = urllib.request.urlopen(urllib.request.Request(base + "/answer", data=urllib.parse.urlencode({"id": asked["id"], "words": "lane-i"}).encode()), timeout=10)
        self.assertEqual(sent.read().decode("utf-8"), f"Held as {key}.")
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

    def test_what_jp_sets_holds_for_the_next_run_and_bad_values_change_nothing(self):
        self.assertEqual(producer.settings(), {"model": "", "effort": ""})
        good = {"model": "sonnet", "effort": "high"}
        self.assertEqual(producer.set_settings(good), "")
        self.assertEqual(producer.settings(), {"model": "sonnet", "effort": "high"})
        self.engine()
        options = producer.agent_options()
        self.assertEqual((options["model"], options["effort"]), ("sonnet", "high"))
        for bad, word in (({**good, "effort": "most"}, "1 of"), ({**good, "model": "a model; rm"}, "cannot")):
            self.assertIn(word, producer.set_settings(bad), bad)
        self.assertEqual(producer.settings(), {"model": "sonnet", "effort": "high"})
        [entry] = [entry for entry in producer.journal_tail(10) if entry["kind"] == "settings"]
        self.assertEqual(entry["changed"]["model"], ["", "sonnet"])
        # Every effort level the Agent SDK takes, and a model by its exact ID.
        for level in ("xhigh", "max"):
            self.assertEqual(producer.set_settings({**good, "effort": level, "model": "claude-opus-5-5"}), "")
            self.assertEqual((producer.settings()["effort"], producer.settings()["model"]), (level, "claude-opus-5-5"))

    def test_the_activity_lists_each_run_with_its_cost_and_the_cost_of_each_day(self):
        producer.chat("Where is Aimia?", Runner())
        producer.ask("Where is it?", Runner("Here.", cost=0.25))
        with self.assertRaises(RuntimeError):
            producer.ask("And now?", Runner(error=RuntimeError("limit reached")))
        seen = producer.activity()
        self.assertEqual([(run["kind"], run["cost_usd"], run["error"]) for run in seen["runs"]][::-1], [("chat", 0.5, None), ("ask", 0.25, None), ("ask", None, "RuntimeError: limit reached")])
        self.assertEqual(len(seen["days"]), 7)
        self.assertEqual((seen["days"][0]["runs"], seen["days"][0]["cost_usd"], seen["days"][1]["runs"]), (3, 0.75, 0))

    def test_the_spend_shown_adds_up_every_run_whatever_its_kind(self):
        # Issue 46: every kind of run has a cost, and the day's spend and the 7-day activity show each one beside the chat.
        producer.ask("Where is it?", Runner(cost=0.5))
        producer.run("plan", "the prompt", Runner("No gap.", cost=1.25))
        producer.chat("Where is Aimia?", Runner("At step 3.", cost=0.25))
        kinds = sorted(run["kind"] for run in producer.store().runs(10))
        self.assertEqual(kinds, ["ask", "chat", "plan"])
        spent = round(sum(run["cost_usd"] for run in producer.store().runs(10)), 2)
        self.assertEqual(producer.spend_today(), (3, spent))
        self.assertEqual((producer.activity()["days"][0]["runs"], producer.activity()["days"][0]["cost_usd"]), (3, spent))
        self.assertEqual(producer.view()["meta"], f"Today: 3 runs, {spent} US dollars.")

    def test_the_status_line_names_the_last_pass_the_open_questions_and_the_days_spend(self):
        # The install check prints it from the installed package (DEFINITION_OF_DONE.md, step 4 Install).
        self.assertEqual(producer.status(), "Last pass: none. Open questions: 0. Today: 0 runs, 0 US dollars.")
        producer.write_atomic(producer.POLL, json.dumps({"polled": "2026-12-10T09:00:00-08:00"}) + "\n")
        self.ask_jp("s1", "", "Ship it?", [])
        producer.ask("Where is it?", Runner(cost=0.25))
        self.assertEqual(producer.status(), "Last pass: 2026-12-10T09:00:00-08:00. Open questions: 1. Today: 1 runs, 0.25 US dollars.")

    def test_a_write_succeeds_while_another_thread_holds_the_file_open_to_read_it(self):
        # Issue 149: on Windows a reader's handle without delete sharing, as open() takes one, refuses the swap of the write; the write retries the
        # swap until the reader lets go, within its bounded time, and leaves no part file behind. Issue 224: the reader lets go on the test's
        # signal, given at the first refused swap, and the next try waits until it has closed the file, so no late wake of a thread under load
        # spends the write's deadline.
        path = os.path.join(self.root, "coordinator.json")
        producer.write_atomic(path, "old\n")
        opened, release, closed, wrote, refused = threading.Event(), threading.Event(), threading.Event(), [], []
        swap = os.replace

        def read():
            try:
                with open(path, encoding="utf-8") as held:
                    opened.set()
                    release.wait(30)
                    held.read()
            finally:
                closed.set()

        def replace(old, new):
            if refused:
                closed.wait(30)
            try:
                return swap(old, new)
            except PermissionError:
                refused.append(True)
                release.set()
                raise

        reader = threading.Thread(target=read)
        reader.start()
        self.assertTrue(opened.wait(30))
        try:
            with unittest.mock.patch.object(producer.os, "replace", replace):
                producer.write_atomic(path, "new\n")
            wrote.append(True)
        finally:
            release.set()
            reader.join()
        self.assertEqual((refused, wrote), ([True], [True]))
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "new\n")
        self.assertEqual([name for name in os.listdir(self.root) if name.endswith(".part")], [])

    def test_a_write_the_swap_keeps_refusing_raises_after_its_bounded_time_and_leaves_no_part_file(self):
        # Issue 198: the bound is read on a clock the test drives, since under the load of a full run Windows woke a sleep of 0.25 s up to 2.86 s
        # late, and a bound on the wall clock failed with no change to the code. The swap is still refused by a real reader holding the file open.
        path = os.path.join(self.root, "coordinator.json")
        producer.write_atomic(path, "old\n")
        now, slept = [0.0], []

        def sleep(seconds):
            slept.append(seconds)
            now[0] += seconds

        clock = types.SimpleNamespace(monotonic=lambda: now[0], sleep=sleep)
        with open(path, encoding="utf-8"), unittest.mock.patch.object(producer, "time", clock):
            with self.assertRaises(PermissionError):
                producer.write_atomic(path, "new\n")
        limit, wait = producer.SWAP_RETRY
        # It retries the swap through its whole bound and gives up at the first refusal once the bound has passed.
        self.assertEqual(slept, [wait] * round(limit / wait))
        self.assertEqual(now[0], limit)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "old\n")
        self.assertEqual([name for name in os.listdir(self.root) if name.endswith(".part")], [])

    def test_the_page_is_served_from_its_own_files_and_no_other_file_of_the_folder(self):
        base, _ = self.served(Runner())
        shown = urllib.request.urlopen(base + "/", timeout=10).read().decode("utf-8")
        for name in ("icons.js", "workbench.js"):
            self.assertIn(f'<script src="/ui/{name}"></script>', shown)
        self.assertNotIn("{name}", shown)
        style = urllib.request.urlopen(base + "/ui/workbench.css", timeout=10)
        self.assertEqual(style.headers["Content-Type"], "text/css; charset=utf-8")
        script = urllib.request.urlopen(base + "/ui/workbench.js", timeout=10)
        self.assertIn("EventSource", script.read().decode("utf-8"))
        # The old window's files are gone from the folder and from what it serves (issue 140).
        for name in ("index.html", "..%2Fartemis.json", "app.js", "app.css"):
            with self.assertRaises(urllib.error.HTTPError) as missing:
                urllib.request.urlopen(base + "/ui/" + name, timeout=10)
            self.assertEqual(missing.exception.code, 404)
        self.assertEqual(json.loads(urllib.request.urlopen(base + "/settings", timeout=10).read())["effort"], "")
        self.assertEqual(len(json.loads(urllib.request.urlopen(base + "/activity", timeout=10).read())["days"]), 7)

    def test_an_open_event_stream_reads_through_1_kept_connection_and_lets_go_of_it_when_it_ends(self):
        # Issue 216: opening the store's file stalled for seconds at times on this PC, so the stream's quarter-second reads and the window
        # app's fetch of the question it announces open no file while the stream runs, and still see each question as it is written.
        base, _ = self.served(Runner())
        stream = urllib.request.urlopen(base + "/events", timeout=10)
        self.addCleanup(stream.close)
        self.assertEqual(json.loads(stream.readline().decode("utf-8")[len("data: "):])["questions"], 0)
        kept = producer.reader()
        self.assertIsInstance(kept, producer_store.Kept)
        opened, connect = [], producer_store.sqlite3.connect

        def counted(*args, **kwargs):
            opened.append(threading.current_thread().name)
            return connect(*args, **kwargs)

        producer_store.sqlite3.connect = counted
        self.addCleanup(setattr, producer_store.sqlite3, "connect", connect)
        time.sleep(1)
        self.assertEqual(opened, [], "the stream opened the store's file for its reads")
        producer_store.sqlite3.connect = connect
        one = producer_store.ask_for_session(producer_store.Store(producer.file("artemis.db")), "s-1", "Artemis: #7 A session", "May I push?", ["Allow", "Deny"], producer.stamp())
        beats = []
        for _ in range(40):
            line = stream.readline().decode("utf-8")
            if line.startswith("data: "):
                beats.append(json.loads(line[len("data: "):])["questions"])
                if beats[-1] == 1:
                    break
        self.assertEqual(beats[-1], 1, beats)
        producer_store.sqlite3.connect = counted
        self.assertEqual(producer.next_asked()["id"], one)
        self.assertEqual(json.loads(urllib.request.urlopen(base + "/question", timeout=10).read())["id"], one)
        self.assertEqual(opened, [], "the fetch of the next question opened the store's file")
        producer_store.sqlite3.connect = connect
        stream.close()
        for _ in range(100):
            if not producer.KEPT:
                break
            time.sleep(0.05)
        self.assertEqual(producer.KEPT, {})
        self.assertNotIsInstance(producer.reader(), producer_store.Kept)
        # The kept connection is closed, so it holds the file no more. Deleting the file proves nothing here: on Windows another program may
        # open a file for a moment just after it is closed, and the delete then fails with WinError 32 (issue 216, 2 of 10 full runs).
        self.assertEqual((kept.closed, kept.db), (True, None))

    def test_the_kept_store_sees_each_write_and_reads_per_call_once_closed(self):
        path = producer.file("artemis.db")
        kept = producer_store.Kept(path)
        self.assertEqual(kept.questions("open"), [])
        one = producer_store.ask_for_session(producer_store.Store(path), "s-1", "Artemis: #7 A session", "May I push?", ["Allow", "Deny"], producer.stamp())
        self.assertEqual([question["id"] for question in kept.questions("open")], [one])
        kept.close()
        self.assertEqual(producer_store.next_question(kept)["id"], one)
        self.assertIsNone(kept.db)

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

    def test_the_move_of_the_data_folder_and_a_failed_one_are_journaled_in_the_folder_kept(self):
        # Known bad (issue 29): on 2026-12-05 Artemis's records sat for 34 minutes where the new Artemis did not read them, and the move itself left no entry.
        with tempfile.TemporaryDirectory() as root:
            old, new = os.path.join(root, "old"), os.path.join(root, "new")
            os.makedirs(old)
            self.assertEqual(producer.data_folder(old, new), new)
            [entry] = producer_store.Store(os.path.join(new, "artemis.db")).journal_tail(5)
            self.assertEqual((entry["kind"], entry["from"], entry["to"]), ("data moved", old, new))
        with tempfile.TemporaryDirectory() as root:
            old, new = os.path.join(root, "old"), os.path.join(root, "new")
            os.makedirs(old)
            held = open(os.path.join(old, "coordinator.json"), "w", encoding="utf-8")
            try:
                self.assertEqual(producer.data_folder(old, new), old)
            finally:
                held.close()
            [entry] = producer_store.Store(os.path.join(old, "artemis.db")).journal_tail(5)
            self.assertEqual((entry["kind"], entry["to"]), ("data_move_failed", new))


class ActionsListCase(unittest.TestCase):
    # Issue 29 (JP's ruling of 2026-12-05, docs/DECISIONS.md:14): docs/ACTIONS.md lists each function of
    # src/artemis that changes something outside Artemis's own process, with the journal entry it writes and the test that proves it. A call that
    # changes something, in a function the list does not name, fails this case, so a new action cannot reach a release unlisted.
    SOURCE = os.path.join(HERE, "..", "src", "artemis")
    LIST = os.path.join(HERE, "..", "docs", "ACTIONS.md")
    # The calls that change something outside the process: a program started, GitHub, git, a session, a file, a question to JP, the PC's sleep,
    # an Allow of a call and the guard's decision on one.
    PATTERNS = (
        r"subprocess\.Popen", r'"gh",\s*"issue"', r"(?<!def )\brun_text\)?\(", r'"worktree",\s*"add"', r'"fetch"', r'"commit"', r'"push"',
        r'"pip",\s*"install"', r"archive_session", r"\.interrupt\(", r"\.query\(", r"run_coroutine_threadsafe\(", r"\.send\(", r"\.stop\(",
        r"\.archive\(", r"\.resume\(", r"\.rename\(", r"os\.replace\(", r'\bopen\([^)]*,\s*"(?:w|wb|a)"', r"(?<!def )\bwrite_atomic\(",
        r"(?<!def )\bask_for_session\(", r"SetThreadExecutionState", r"PermissionResultAllow\(", r'"permissionDecision"',
    )

    @staticmethod
    def units(text):
        # Each top-level function and each method of a top-level class, as (name, its code with the comments taken out); a function nested in
        # another counts as part of it.
        import ast
        import io
        import tokenize
        tree = ast.parse(text)
        found = [(node.name, node) for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
        found += [(f"{node.name}.{one.name}", one) for node in tree.body if isinstance(node, ast.ClassDef) for one in node.body if isinstance(one, (ast.FunctionDef, ast.AsyncFunctionDef))]
        out = []
        for name, node in found:
            source = ast.get_source_segment(text, node)
            tokens = [token for token in tokenize.generate_tokens(io.StringIO(source).readline) if token.type != tokenize.COMMENT]
            out.append((name, tokenize.untokenize(tokens)))
        return out

    def unlisted(self, file_name, text, listed):
        # The functions of 1 source file that hold a call of PATTERNS and are not listed, each with the patterns it holds.
        return [(f"{file_name}:{name}", hits) for name, code in self.units(text) for hits in [[one for one in self.PATTERNS if re.search(one, code)]] if hits and f"{file_name}:{name}" not in listed]

    def listed(self):
        # The list's rows: each function named in the first cell, with its section and the tests the row names.
        rows, section = [], ""
        with open(self.LIST, encoding="utf-8") as f:
            for line in f:
                if line.startswith("## "):
                    section = line[3:].strip()
                found = re.match(r"\| `([\w.]+\.py:[\w.]+)`", line)
                if found:
                    rows.append((found.group(1), section, re.findall(r"`(test_\w+\.py):(test_\w+)`", line)))
        return rows

    def sources(self):
        return {name: open(os.path.join(self.SOURCE, name), encoding="utf-8").read() for name in sorted(os.listdir(self.SOURCE)) if name.endswith(".py")}

    def test_every_call_that_changes_something_sits_in_a_listed_function(self):
        listed = {name for name, _, _ in self.listed()}
        missing = [one for file_name, text in self.sources().items() for one in self.unlisted(file_name, text, listed)]
        self.assertEqual(missing, [], "docs/ACTIONS.md lists no row for these actions")

    def test_known_bad_an_unlisted_call_is_caught(self):
        # The control: a function that starts a program, sends a session a message and closes an issue, named in no row, is caught, while the same calls in a listed function are not.
        text = 'import subprocess\n\n\ndef sneaky(running):\n    # Starts a program.\n    subprocess.Popen(["x"])\n    running.send("id", "go")\n    return ["gh", "issue", "close", "1"]\n\n\ndef launch(folder):\n    subprocess.Popen([folder])\n'
        listed = {name for name, _, _ in self.listed()}
        caught = self.unlisted("coordinator.py", text, listed)
        self.assertEqual([name for name, _ in caught], ["coordinator.py:sneaky"])
        self.assertEqual(caught[0][1], [r"subprocess\.Popen", r'"gh",\s*"issue"', r"\.send\("])
        # A call named only in a comment is not a call.
        self.assertEqual(self.unlisted("coordinator.py", "def quiet():\n    # subprocess.Popen([...]) is not run here.\n    return 1\n", listed), [])

    def test_each_listed_function_exists_and_each_action_names_a_test_that_exists(self):
        functions = {f"{file_name}:{name}" for file_name, text in self.sources().items() for name, _ in self.units(text)}
        rows = self.listed()
        self.assertGreater(len(rows), 0)
        for name, section, tests in rows:
            with self.subTest(row=name):
                self.assertIn(name, functions)
                if section == "Actions":
                    self.assertTrue(tests, "an action row names the test that proves its journal entry")
                for file_name, test in tests:
                    with open(os.path.join(HERE, file_name), encoding="utf-8") as f:
                        self.assertRegex(f.read(), rf"\n    def {test}\(self")


class NoConsoleWindowCase(unittest.TestCase):
    # The service runs windowless under pythonw.exe, so every console program it starts opens a visible window unless it is started with CREATE_NO_WINDOW (Microsoft, Process Creation Flags; issue 107).
    CALLS = ("run", "Popen", "call", "check_call", "check_output")

    def test_every_child_process_in_the_source_starts_with_no_window(self):
        import ast
        missing = []
        for name in ("producer.py", "coordinator.py"):
            path = os.path.join(HERE, "..", "src", "artemis", name)
            tree = ast.parse(open(path, encoding="utf-8").read())
            for function in ast.walk(tree):
                if not isinstance(function, ast.FunctionDef):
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
        producer.gh_json("pr", "list")
        try:
            producer.assistant()
        except Exception:
            pass
        for name, stand_in in (("assistant", lambda: "tool"), ("sdk", lambda: types.SimpleNamespace(__version__="0")), ("DATA", os.path.realpath(tempfile.mkdtemp()))):
            self.addCleanup(setattr, producer, name, getattr(producer, name))
            setattr(producer, name, stand_in)
        producer.setup()
        programs = [args[0] if args[0] != sys.executable else args[2] for args, _ in started]
        self.assertEqual(programs[:2], ["gh", "git"])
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
