import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest

from axe_playwright_python.sync_playwright import Axe
from playwright.sync_api import sync_playwright

# Usage: py -3.13 tests/test_producer_ui.py
# Drives the associate producer's page in the installed Microsoft Edge, headless, against the real service with a stand-in for the agent run:
# what JP sees and does in each of its views, at the window's sizes, and the page's accessibility under the WCAG 2.2 AA rules of axe-core
# (the measure of ProtoZoa's `scripts\measure.py`).
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from artemis import producer, producer_store

AXE_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]
SIZES = ((1100, 860), (520, 480), (320, 568))
REPORT = "# Morning report\n\n## Beam\n" + "\n".join(f"- Merged: change {n} of the day (`docs/DECISIONS.md:{400 + n}`)" for n in range(60)) + "\n- Blocked: the rig waits on JP since 2026-11-28\n- Next: the Moth\n"
# The questions 2 working sessions put to JP.
ASKED = [("s1", "Beam: #4 Place", "Which place holds the game?", ["lane-i", "lane-k", "game-build"]), ("s2", "Beam: #5 Play", "What have you played?", [])]

class Agent:
    # Stands in for the agent run: writes its answer in pieces, as the real one does, and waits at a gate when the test holds one.
    def __init__(self):
        self.gate, self.prompts = None, []

    def __call__(self, prompt, resume=None):
        self.prompts.append(prompt)
        if prompt.startswith("You plan"):
            return {"text": "No gap.", "cost_usd": 1.25, "usage": {"input_tokens": 10}, "turns": 4, "session": None}
        heard = producer.STREAM.get()
        if heard:
            heard(None)
            heard("Aimia stands at ")
            heard("**step 2**")
        if self.gate:
            self.gate.wait(10)
        return {"text": "Aimia stands at **step 2**, her master locked (`approved/LEDGER.md:11`).\n\n| Bug | Step |\n|---|---|\n| Aimia | 2 |", "cost_usd": 0.5, "usage": {"input_tokens": 10}, "turns": 2, "session": "run-1"}


class ResultMessage:
    def __init__(self, result="Done."):
        self.result, self.total_cost_usd = result, 0.0


class Client:
    # Stands in for the SDK's client of 1 session: each message ends a turn at once.
    def __init__(self):
        self.turns, self.stopped = None, False

    async def connect(self):
        import asyncio
        self.turns = asyncio.Queue()

    async def query(self, prompt):
        await self.turns.put(prompt)

    async def receive_messages(self):
        while True:
            await self.turns.get()
            yield ResultMessage()

    async def interrupt(self):
        self.stopped = True

    async def disconnect(self):
        pass


def accepts(port, limit=20):
    # Waits until the server on the port the test bound accepts a connection, so the page is never opened before uvicorn listens (issue 72).
    deadline = time.monotonic() + limit
    while True:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)


class PageCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.play = sync_playwright().start()
        cls.browser = cls.play.chromium.launch(channel="msedge", headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.play.stop()

    def setUp(self):
        data, producer.DATA = producer.DATA, os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(setattr, producer, "DATA", data)
        self.addCleanup(producer.WORKING.clear)
        self.agent = Agent()
        producer.write_atomic(producer.file("report.md"), REPORT)
        for session, title, question, choices in ASKED:
            producer.ask_jp(session, title, question, choices, wait=False)
        producer.run("plan", "You plan ahead.", self.agent)
        server = producer.serve(self.agent, port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        accepts(server.server_address[1])
        self.base = f"http://127.0.0.1:{server.server_address[1]}/"
        self.page = self.browser.new_page(viewport={"width": 1100, "height": 860})
        self.addCleanup(self.page.close)
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.goto(self.base)
        self.page.wait_for_selector("#opening h1")

    def violations(self):
        found = Axe().run(self.page, options={"runOnly": {"type": "tag", "values": AXE_TAGS}, "resultTypes": ["violations"]}).response["violations"]
        return [(one["id"], len(one["nodes"])) for one in found]

    def test_the_window_opens_with_the_report_and_the_brokers_question(self):
        self.assertEqual(self.page.title(), "Artemis")
        report = self.page.inner_text("#opening")
        for part in ("Morning report", "change 59 of the day", "the rig waits on JP", "Next: the Moth"):
            self.assertIn(part, report)
        asked = self.page.inner_text("#asked")
        self.assertIn("Which place holds the game?", asked)
        self.assertIn("A question for you, 1 of 2", asked)
        self.assertEqual(self.page.locator("#choices button").all_inner_texts(), ["lane-i", "lane-k", "game-build"])
        self.assertEqual(self.page.evaluate("document.activeElement.id"), "q")
        self.assertEqual(self.errors, [])

    def test_the_message_box_stays_inside_the_window_at_every_size_and_nothing_scrolls_sideways(self):
        for width, height in SIZES:
            self.page.set_viewport_size({"width": width, "height": height})
            box = self.page.evaluate("(() => { const r = document.getElementById('q').getBoundingClientRect(); const s = document.getElementById('send').getBoundingClientRect(); return {top: r.top, bottom: Math.max(r.bottom, s.bottom), inner: window.innerHeight, wide: document.documentElement.scrollWidth - document.documentElement.clientWidth, page: document.documentElement.scrollHeight}; })()")
            self.assertGreater(box["top"], 0, (width, height))
            self.assertLessEqual(box["bottom"], box["inner"], (width, height))
            self.assertLessEqual(box["wide"], 0, (width, height))
            self.assertLessEqual(box["page"], box["inner"], (width, height))

    def test_a_typed_message_shows_as_it_is_written_and_then_as_the_answer(self):
        self.agent.gate = threading.Event()
        self.page.fill("#q", "Where is <Aimia>?")
        self.page.keyboard.press("Enter")
        self.page.wait_for_function("document.getElementById('writing') && document.getElementById('writing').innerText.includes('step 2')")
        self.assertEqual(self.page.inner_text("#log .q"), "Where is <Aimia>?")
        self.assertEqual(self.page.inner_html("#writing"), "<p>Aimia stands at <strong>step 2</strong></p>")
        self.assertTrue(self.page.is_disabled("#send"))
        self.assertEqual(self.page.input_value("#q"), "")
        self.agent.gate.set()
        self.page.wait_for_selector("#log .a table")
        self.assertIsNone(self.page.query_selector("#writing"))
        self.assertIn("her master locked", self.page.inner_text("#log .a"))
        self.assertEqual(self.page.locator("#log .a td").all_inner_texts(), ["Aimia", "2"])
        self.assertFalse(self.page.is_disabled("#send"))
        self.assertTrue(self.page.evaluate("(() => { const b = document.getElementById('scroll'); return b.scrollHeight - b.scrollTop - b.clientHeight < 80; })()"))
        self.page.click("#fresh")
        self.page.wait_for_function("document.getElementById('log').children.length === 0")
        self.assertEqual(self.errors, [])

    def test_a_slow_earlier_read_of_the_state_never_puts_an_older_state_back(self):
        self.agent.gate = threading.Event()
        self.page.fill("#q", "Where is Aimia?")
        self.page.keyboard.press("Enter")
        self.page.wait_for_selector("#writing")
        # 1 read of the state is taken while the answer is still in flight and held back, as a slow one would be.
        held = []

        def hold(route):
            if held:
                return route.continue_()
            held.append((route, route.fetch()))

        self.page.route("**/state", hold)
        self.page.evaluate("void load()")
        for _ in range(100):
            if held:
                break
            self.page.wait_for_timeout(50)
        self.assertTrue(held)
        self.assertEqual(json.loads(held[0][1].text())["working"], "Where is Aimia?")
        self.agent.gate.set()
        self.page.wait_for_selector("#log .a table")
        held[0][0].fulfill(response=held[0][1])
        self.page.wait_for_timeout(400)
        self.assertIsNone(self.page.query_selector("#writing"))
        self.assertEqual(self.page.locator("#log .a td").all_inner_texts(), ["Aimia", "2"])
        self.assertFalse(self.page.is_disabled("#send"))
        self.assertEqual(self.errors, [])

    def answers(self):
        # JP's answer to each question, by its words, as the session that asked reads it.
        return {one["question"]: one["answer"] for one in producer.store().questions() if one["status"] == "answered"}

    def test_a_tapped_choice_and_typed_words_answer_the_questions_and_the_next_question_shows(self):
        self.page.click("#choices button:has-text('lane-k')")
        self.page.wait_for_function("document.getElementById('asked').innerText.includes('What have you played?')")
        self.page.fill("#words", "Race on the Workshop map")
        self.page.click("#own button:has-text('Answer')")
        self.page.wait_for_function("document.getElementById('asked').hidden")
        self.assertEqual(self.answers(), {"Which place holds the game?": "lane-k", "What have you played?": "Race on the Workshop map"})
        self.assertIsNone(producer_store.next_question(producer.store()))
        self.assertEqual(self.errors, [])

    def test_known_bad_every_open_question_is_reachable_and_counted(self):
        # Known bad: on 2026-12-10 the window showed 1 open question and hid the ones behind it (issue 84).
        self.assertIn("1 of 2", self.page.inner_text("#asked h2"))
        self.page.click("#next")
        self.page.wait_for_function("document.getElementById('asked').innerText.includes('What have you played?')")
        self.assertIn("2 of 2", self.page.inner_text("#asked h2"))
        self.page.click("#previous")
        self.page.wait_for_function("document.getElementById('asked').innerText.includes('Which place holds the game?')")
        self.page.click("#next")
        self.page.fill("#words", "Race on the Workshop map")
        self.page.click("#own button:has-text('Answer')")
        self.page.wait_for_function("document.getElementById('asked').innerText.includes('Which place holds the game?') && !document.getElementById('next')")
        self.assertEqual(self.answers(), {"What have you played?": "Race on the Workshop map"})
        self.assertEqual(self.errors, [])

    def test_the_activity_view_shows_each_run_with_its_cost(self):
        self.page.click("nav button:has-text('Activity')")
        self.assertTrue(self.page.is_hidden("#talk"))
        self.assertEqual(self.page.get_attribute("nav button:has-text('Activity')", "aria-current"), "page")
        self.assertIsNone(self.page.get_attribute("nav button:has-text('Conversation')", "aria-current"))
        self.page.wait_for_selector("#runs tbody tr")
        row = self.page.locator("#runs tbody tr", has=self.page.locator("td", has_text="plan")).first.locator("td").all_inner_texts()
        self.assertEqual((row[1], row[3], row[4], row[5]), ("plan", "4", "1.25", "done"))
        today = self.page.locator("#days tbody tr").first.locator("td").all_inner_texts()
        # Every run of the day counts toward its spend (issue 46).
        self.assertEqual(today[1:], ["1", "1.25"])
        self.assertEqual(self.page.locator("#days tbody tr").count(), 7)
        self.assertEqual(self.errors, [])

    def test_the_settings_view_keeps_what_jp_sets_and_refuses_what_is_out_of_bounds(self):
        self.page.click("nav button:has-text('Settings')")
        self.page.wait_for_function("document.getElementById('effort').options.length > 1")
        self.assertEqual((self.page.input_value("#model"), self.page.input_value("#effort")), ("", ""))
        self.assertEqual(self.page.eval_on_selector_all("#model option", "options => options.map(o => o.value)"), ["", "claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"])
        self.assertEqual(self.page.eval_on_selector_all("#effort option", "options => options.map(o => o.value)"), ["", "low", "medium", "high", "xhigh", "max"])
        self.page.select_option("#model", "claude-sonnet-5-5")
        self.page.select_option("#effort", "medium")
        self.page.click("#settings-form button")
        self.page.wait_for_function("document.getElementById('saved').innerText.startsWith('Saved.')")
        self.assertEqual(producer.settings(), {"model": "claude-sonnet-5-5", "effort": "medium"})
        self.page.fill("#model-other", "a-model-of-its-own")
        with self.page.expect_response(lambda reply: reply.url.endswith("/settings") and reply.request.method == "POST"):
            self.page.click("#settings-form button")
        self.assertEqual(producer.settings()["model"], "a-model-of-its-own")
        self.page.fill("#model-other", "a model; rm")
        with self.page.expect_response(lambda reply: reply.url.endswith("/settings") and reply.request.method == "POST") as sent:
            self.page.click("#settings-form button")
        self.assertEqual(sent.value.status, 400)
        self.page.wait_for_function("document.getElementById('saved').innerText.includes('cannot')")
        self.assertEqual(producer.settings()["model"], "a-model-of-its-own")
        self.assertEqual(self.errors, [])

    def test_known_bad_the_catalog_moves_from_project_to_project_in_1_click(self):
        # Known bad: before issues 4 and 16 the window had no catalog of the projects and no view of 1 project, so JP could not move from one to another.
        from artemis import projects, supervisor
        from studio_jobs import jobs
        repos = ["C:/o/Games/Beam", "C:/o/Studio/StudioPolicy", "C:/o/Games/SlowLight"]
        issues = {"o/beam": [{"number": 14, "title": "The moth flies", "labels": [{"name": "do"}]}], "o/studiopolicy": [{"number": 7, "title": "A rule", "labels": [{"name": "bug"}]}]}
        for owner, name, value in ((jobs, "repositories", lambda: repos), (jobs, "routine_repositories", lambda found=None: [repo for repo in found if "SlowLight" not in repo]),
                                   (jobs, "github_slug", lambda repo: "o/" + repo.rsplit("/", 1)[-1].lower()), (supervisor, "open_issues", issues.get),
                                   (projects, "read_github", lambda slug: {"issues": issues.get(slug, []), "open": []}), (supervisor, "next_ready", lambda repo, slug: [])):
            self.addCleanup(setattr, owner, name, getattr(owner, name))
            setattr(owner, name, value)
        self.addCleanup(jobs.CONFIG["routine"].__setitem__, "parked", jobs.CONFIG["routine"]["parked"])
        jobs.CONFIG["routine"]["parked"] = ["SlowLight"]
        producer.write_atomic(producer.file("report.md"), "# Morning report\n\n# Beam\n- **Next:** the moth\n\n# StudioPolicy\n- **Merged:** the rule of 7\n")
        self.page.click("header nav button:has-text('Projects')")
        self.page.click("#board article:has-text('Beam') dl")
        self.page.wait_for_selector("#project h1")
        self.assertEqual(self.page.locator("#catalog button").all_inner_texts(), ["All projects", "Beam", "StudioPolicy", "SlowLight (parked)"])
        self.assertEqual(self.page.get_attribute("#catalog button:has-text('Beam')", "aria-current"), "true")
        beam = self.page.inner_text("#project")
        for words in ("o/beam", "#14 The moth flies", "Next: the moth", "No session of Artemis runs here"):
            self.assertIn(words, beam)
        self.page.click("#catalog button:has-text('StudioPolicy')")
        self.page.wait_for_function("document.querySelector('#project h1').innerText === 'StudioPolicy'")
        policy = self.page.inner_text("#project")
        for words in ("#7 A rule", "1 labeled `bug`", "the rule of 7"):
            self.assertIn(words, policy)
        self.assertNotIn("moth", policy)
        self.assertIsNone(self.page.get_attribute("#catalog button:has-text('Beam')", "aria-current"))
        # Each project has its own conversation with Artemis, apart from the studio's (issue 4).
        producer.save("chat", {"turns": [{"q": "Studio question", "a": "Studio answer"}]})
        producer.save(producer.chat_key("StudioPolicy"), {"turns": [{"q": "Policy question", "a": "Policy answer"}]})
        self.page.click("#talk-about")
        self.page.wait_for_function("document.querySelector('#log').innerText.includes('Policy question')")
        self.assertEqual(self.page.inner_text("#about-text"), "The conversation about StudioPolicy")
        self.assertNotIn("Studio question", self.page.inner_text("#log"))
        self.page.click("#studio-talk")
        self.page.wait_for_function("document.querySelector('#log').innerText.includes('Studio question')")
        self.assertEqual(self.page.inner_text("#about-text"), "The studio's conversation")
        self.assertTrue(self.page.locator("#studio-talk").is_hidden())
        self.page.click("header nav button:has-text('Projects')")
        self.page.click("#board button.open:has-text('StudioPolicy')")
        self.page.wait_for_selector("#project h1")
        for width, height in SIZES[:2]:
            self.page.set_viewport_size({"width": width, "height": height})
            self.assertEqual(self.violations(), [], width)
        self.assertEqual(self.errors, [])

    def test_the_window_adds_parks_and_removes_a_project_through_studio_operations(self):
        # Known bad: before issue 16 the window could not add, remove or park a project. Each change goes to projects.request_change, which opens a
        # pull request into StudioOperations through a session or queues its issue (docs/DECISIONS.md:36); here a stand-in answers for it.
        from artemis import projects, supervisor
        from studio_jobs import jobs
        asked = []

        def change(action, name):
            asked.append((action, name))
            if name == "Nothing":
                raise ValueError("The catalog holds no project named Nothing.")
            return {"action": action, "name": name, "repo": "orrerium-studios/StudioOperations", "issue": 70, "queued": action == "remove", "session": None if action == "remove" else "StudioOperations: #70 A change"}
        for owner, name, value in ((projects, "request_change", change), (jobs, "repositories", lambda: ["C:/o/Games/Beam"]), (jobs, "routine_repositories", lambda found=None: list(found)),
                                   (jobs, "github_slug", lambda repo: "o/beam"), (supervisor, "open_issues", lambda slug: []),
                                   (projects, "read_github", lambda slug: {"issues": [], "open": []}), (supervisor, "next_ready", lambda repo, slug: [])):
            self.addCleanup(setattr, owner, name, getattr(owner, name))
            setattr(owner, name, value)
        self.addCleanup(jobs.CONFIG["routine"].__setitem__, "parked", jobs.CONFIG["routine"]["parked"])
        jobs.CONFIG["routine"]["parked"] = []
        self.page.click("header nav button:has-text('Projects')")
        self.page.fill("#add-name", "Nothing")
        self.page.click("#add-project button")
        self.page.wait_for_function("document.getElementById('add-status').innerText.includes('no project named')")
        self.assertEqual(self.page.input_value("#add-name"), "Nothing")
        self.page.fill("#add-name", "Glass")
        self.page.click("#add-project button")
        self.page.wait_for_function("document.getElementById('add-name').value === ''")
        self.page.click("#board button.open:has-text('Beam')")
        self.page.wait_for_selector("#project button.change")
        self.page.click("#project button.change[data-action=park]")
        self.page.wait_for_function("document.getElementById('change-status').innerText.includes('#70')")
        self.assertIn("the session StudioOperations: #70 A change makes its pull request", self.page.inner_text("#change-status"))
        self.page.click("#project button.change[data-action=remove]")
        self.page.wait_for_function("document.getElementById('change-status').innerText.includes('Ready queue')")
        self.assertEqual(asked, [("add", "Nothing"), ("add", "Glass"), ("park", "Beam"), ("remove", "Beam")])
        for width, height in SIZES[:2]:
            self.page.set_viewport_size({"width": width, "height": height})
            self.assertEqual(self.violations(), [], width)
        self.assertEqual(self.errors, [])

    def test_known_bad_the_board_shows_every_project_at_once_and_1_click_opens_its_own_view(self):
        # Known bad: before issue 133 the Projects page showed 1 project at a time, with no portfolio board.
        from artemis import projects
        cards = [
            {"name": "Beam", "folder": "C:/o/Games/Beam", "active": True, "slug": "o/beam", "type": "Games", "state": "Active", "progress": ["#15 A crash"],
             "pulls": ["#31 Fix the crash (draft), closing #15", "#30 A", "#29 B", "#28 C"], "blocked": ["1 issue on JP, assigned to kindaginga: #16"], "next": None},
            {"name": "StudioPolicy", "folder": "C:/o/Studio/StudioPolicy", "active": True, "slug": "o/studiopolicy", "type": "Studio", "state": "Active", "progress": ["None."],
             "pulls": ["None."], "blocked": ["Nothing."], "next": None},
            {"name": "SlowLight", "folder": "C:/o/Apps/SlowLight", "active": False, "slug": "o/slowlight", "type": "Apps", "state": "Parked", "progress": ["None."],
             "pulls": ["None."], "blocked": ["Nothing."], "next": ["Parked, so Artemis starts no group here."]},
        ]
        gate, asked = threading.Event(), []

        def next_of(name):
            # Beam's next group comes after the board is drawn, as open_steps.py next takes seconds.
            asked.append(name)
            if name == "Beam":
                gate.wait(10)
            return ["#14 The moth flies"] if name == "Beam" else ["No Ready group."]
        view = lambda name: {**next(one for one in cards if one["name"] == name), "state": [], "sessions": [], "issues": [], "report": ""}
        for name, value in (("board", lambda: cards), ("next_of", next_of), ("view", view)):
            self.addCleanup(setattr, projects, name, getattr(projects, name))
            setattr(projects, name, value)
        self.addCleanup(gate.set)
        self.page.click("header nav button:has-text('Projects')")
        self.page.wait_for_function("document.querySelector('#board article:nth-child(2) dd.next')?.innerText.includes('No Ready group')")
        tiles = self.page.locator("#board article")
        self.assertEqual(tiles.count(), 3)
        beam = tiles.nth(0)
        self.assertEqual(beam.locator("h2").inner_text(), "Beam")
        self.assertEqual((beam.locator(".type").inner_text(), beam.locator(".state").inner_text()), ("Games", "Active"))
        for key, words in (("progress", "#15 A crash"), ("pulls", "#31 Fix the crash (draft), closing #15\n#30 A\n#29 B\nand 1 more"), ("blocked", "1 issue on JP, assigned to kindaginga: #16"), ("next", "Reading open_steps.py next.")):
            self.assertEqual(beam.locator("dd." + key).inner_text(), words, key)
        self.assertEqual(beam.locator("dt").all_inner_texts(), ["In progress", "Pull requests", "Blocked", "Next"])
        self.assertEqual(tiles.nth(2).locator(".state").inner_text(), "Parked")
        gate.set()
        self.page.wait_for_function("document.querySelector('#board article dd.next')?.innerText.includes('#14 The moth flies')")
        # A parked card's next group is on the card already, so only the 2 active ones are read.
        self.assertEqual(sorted(asked), ["Beam", "StudioPolicy"])
        for width, height in SIZES:
            self.page.set_viewport_size({"width": width, "height": height})
            self.assertEqual(self.violations(), [], width)
            self.assertLessEqual(self.page.evaluate("document.documentElement.scrollWidth"), width, width)
        self.page.set_viewport_size({"width": 1100, "height": 860})
        self.page.click("#board article:nth-child(3)")
        self.page.wait_for_function("document.querySelector('#project h1') && document.querySelector('#project h1').innerText === 'SlowLight (parked)'")
        self.assertTrue(self.page.locator("#board").is_hidden())
        self.page.click("#all-projects")
        self.page.wait_for_selector("#board article")
        self.assertTrue(self.page.locator("#project").is_hidden())
        self.assertEqual(self.errors, [])

    def running(self):
        # A session Artemis runs, with its ledger entry, for the Sessions view.
        import types
        from artemis import coordinator, sessions
        for owner, name, value in ((producer, "sdk", lambda: types.SimpleNamespace()), (coordinator, "project_name", lambda slug: "Artemis")):
            self.addCleanup(setattr, owner, name, getattr(owner, name))
            setattr(owner, name, value)
        held = coordinator.read_ledger()
        held["started"].append({"session_id": "s-3", "repo": "o/r", "issues": [3], "title": "Artemis: #3 A full assistant", "folder": "C:/w", "branch": "group-3", "sdk": True, "state": "running"})
        coordinator.write_ledger(held)
        running = sessions.Sessions(client_factory=lambda session: Client())
        self.addCleanup(running.close)
        self.addCleanup(setattr, sessions, "RUNNING", sessions.RUNNING)
        sessions.RUNNING = running
        running.open("C:/w", "Artemis: #3 A full assistant", session_id="s-3", prompt="Go.")
        deadline = time.monotonic() + 5
        while running.live["s-3"].state != "idle" and time.monotonic() < deadline:
            time.sleep(0.01)
        return running

    def test_jp_renames_and_archives_a_session_from_the_sessions_view(self):
        # Issue 3: each session's card takes a new title, refused with its reason when C129 does not set it, and an archive.
        running = self.running()
        self.page.click("nav button:has-text('Sessions')")
        self.page.wait_for_selector("#sessions-body article .archive")
        self.assertIn("idle", self.page.inner_text("#sessions-body article"))
        self.page.fill("#r-s-3", "A title of my own")
        self.page.click("#sessions-body .rename button")
        self.page.wait_for_function("document.querySelector('#sessions-body .rename [role=status]').innerText.includes('C129')")
        self.assertEqual(running.live["s-3"].name, "Artemis: #3 A full assistant")
        self.page.fill("#r-s-3", "Artemis: #3 Manage sessions")
        self.page.click("#sessions-body .rename button")
        self.page.wait_for_function("document.querySelector('#sessions-body h2').innerText === 'Artemis: #3 Manage sessions'")
        for width, height in SIZES[:2]:
            self.page.set_viewport_size({"width": width, "height": height})
            self.assertEqual(self.violations(), [], width)
        self.page.click("#sessions-body .archive")
        self.page.wait_for_function("document.querySelector('#sessions-body article .wait').innerText.startsWith('archived')")
        self.assertEqual(running.live["s-3"].held_as, "archived")
        self.assertEqual(self.errors, [])

    def test_every_view_passes_the_accessibility_rules_and_the_measure_catches_a_planted_fault(self):
        self.agent.gate = None
        self.page.fill("#q", "Where is Aimia?")
        self.page.keyboard.press("Enter")
        self.page.wait_for_selector("#log .a table")
        for name in ("Conversation", "Activity", "Settings"):
            self.page.click(f"nav button:has-text('{name}')")
            self.page.wait_for_timeout(300)
            for width, height in SIZES[:2]:
                self.page.set_viewport_size({"width": width, "height": height})
                self.assertEqual(self.violations(), [], (name, width))
        self.page.evaluate("document.querySelector('main section:not([hidden]) .scroll').insertAdjacentHTML('afterbegin', '<img src=\"data:image/gif;base64,R0lGODlhAQABAAAAACw=\" width=\"1\" height=\"1\">')")
        self.assertIn("image-alt", [rule for rule, _ in self.violations()])


if __name__ == "__main__":
    unittest.main(verbosity=1)
