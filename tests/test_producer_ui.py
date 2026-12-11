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
REPORT = "# Morning report\n\n# Beam\n" + "\n".join(f"- **Merged:** change {n} of the day (`docs/DECISIONS.md:{400 + n}`)" for n in range(60)) + "\n- **Blocked:** the rig waits on JP since 2026-11-28\n- **Next:** the Moth\n"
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

    def patch(self, owner, name, value):
        self.addCleanup(setattr, owner, name, getattr(owner, name))
        setattr(owner, name, value)

    def setUp(self):
        from artemis import company, places, projects, supervisor, workspace
        data, producer.DATA = producer.DATA, os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(setattr, producer, "DATA", data)
        self.addCleanup(producer.WORKING.clear)
        # The catalog, the slugs and GitHub are stand-ins, so no test reads JP's folders; every call to GitHub is recorded (docs/DECISIONS.md:51).
        self.catalog = [{"name": "Beam", "folder": "C:/o/Games/Beam", "active": True}, {"name": "SlowLight", "folder": "C:/o/Games/SlowLight", "active": False},
                        {"name": "Artemis", "folder": "C:/o/Studio/Artemis", "active": True}]
        self.patch(projects, "catalog", lambda repos=None, parked=None: [dict(one) for one in self.catalog])
        self.patch(workspace, "slug_of", lambda folder: "o/" + folder.rsplit("/", 1)[-1].lower() if folder else None)
        # The user's checkouts and the parked projects (C10, folders.py), from the same stand-ins.
        from artemis import folders
        self.patch(folders, "checkouts", lambda folders=None, owned=None: [(workspace.slug_of(one["folder"]), one["folder"]) for one in self.catalog])
        self.patch(folders, "parked", lambda: {one["name"].lower() for one in self.catalog if not one["active"]})
        self.patch(workspace, "pull_of", lambda repo, branch, **given: None)
        self.github = []
        self.patch(producer, "gh_json", lambda *words, **given: self.github.append(words))
        self.patch(supervisor, "open_issues", lambda slug, *rest, **given: self.github.append(("open_issues", slug)))
        self.patch(company, "waiting", lambda *words, **given: self.github.append(("waiting",)) or {"issues": []})
        self.patch(places, "read_merge", lambda folder: {"at": producer.stamp(), "title": "Light the moth (#19)"} if folder.endswith("Beam") else None)
        places.MERGES.clear()
        producer.save(places.SNAPSHOT, {"at": producer.stamp(), "decisions": {"o/beam": 2}, "repos": {
            "o/beam": {"issues": [{"number": 15, "title": "A crash", "labels": ["bug", "in progress"]}, {"number": 16, "title": "Moths", "labels": ["do"]}],
                       "pulls": [{"number": 20, "title": "Fix the crash", "isDraft": True, "url": "https://example.invalid/20"}],
                       "check": {"conclusion": "success", "status": "completed", "workflowName": "CI"}, "release": {"tagName": "v0.4.0", "publishedAt": "2026-12-09T10:00:00Z"}},
            "o/artemis": {"issues": [], "pulls": [], "check": {"conclusion": "failure", "status": "completed", "workflowName": "CI"}, "release": {"tagName": "v1.3.0", "publishedAt": "2026-12-08T10:00:00Z"}}}})
        self.agent = Agent()
        producer.write_atomic(producer.file("report.md"), REPORT)
        # The screen (issue 153) runs no model here: nothing decides these questions, so each opens to JP once the screen takes it.
        from artemis import screen
        self.patch(screen, "settle", lambda question, choices, repos=None, run=None: screen.unsettled("JP's own choice, which no standard makes"))
        for session, title, question, choices in ASKED:
            producer.ask_jp(session, title, question, choices, wait=False)
        screen.sweep()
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
        self.page.wait_for_selector("#main .conv .opening h1")

    def main(self, selector):
        # A part of the conversation open in the main area.
        return "#main .conv " + selector

    def place(self, name):
        self.page.click(f".place[data-place='{name}']")
        self.assertEqual(self.page.get_attribute(f".place[data-place='{name}']", "aria-current"), "true")

    def violations(self):
        found = Axe().run(self.page, options={"runOnly": {"type": "tag", "values": AXE_TAGS}, "resultTypes": ["violations"]}).response["violations"]
        return [(one["id"], len(one["nodes"])) for one in found]

    def test_the_window_opens_on_the_master_chat_with_what_changed_and_every_question(self):
        self.assertEqual(self.page.title(), "Artemis")
        # The window opens in Conversations on the master chat, its fixed, shaded first row (docs/WINDOW.md; docs/DECISIONS.md:49).
        self.assertEqual(self.page.get_attribute(".place[data-place='conversations']", "aria-current"), "true")
        self.assertEqual(self.page.get_attribute("#list-body button.row.master", "aria-current"), "true")
        self.assertEqual(self.page.inner_text(self.main(".rename-start")), "Master chat")
        # It opens with a short summary and a link to the report, which is a place of its own (issue 127).
        self.assertIn("What changed", self.page.inner_text(self.main(".opening")))
        self.assertNotIn("change 59 of the day", self.page.inner_text(self.main(".opening")))
        asked = self.page.inner_text(self.main(".asked"))
        self.assertIn("Which place holds the game?", asked)
        self.assertIn("Beam #4 asks", asked)
        self.assertIn("1 of 2", asked)
        self.assertEqual(self.page.locator(self.main(".asked .choices button")).all_inner_texts(), ["lane-i", "lane-k", "game-build"])
        # The answer box spans the card, with Answer, Reply and Skip on the row below it, wide or narrow (the second review of draft 4, fix 3).
        for width in (1280, 420):
            self.page.set_viewport_size({"width": width, "height": 900})
            box = self.page.evaluate("""(() => { const f = document.querySelector('#main .asked .own'), t = f.querySelector('.words'), b = f.querySelector('button');
                const r = f.getBoundingClientRect(), w = t.getBoundingClientRect(), a = b.getBoundingClientRect();
                return {spare: r.width - w.width, below: a.top >= w.bottom - 1}; })()""")
            self.assertLess(box["spare"], 4, width)
            self.assertTrue(box["below"], width)
        self.page.set_viewport_size({"width": 1100, "height": 860})
        self.assertTrue(self.page.evaluate("document.activeElement.classList.contains('box')"))
        # No row of the list repeats a question (docs/DECISIONS.md:40), and the panel is hidden while the master chat is open here.
        self.assertNotIn("Which place holds the game?", self.page.inner_text("#list-body"))
        self.assertIn("gone", self.page.get_attribute("#panel", "class"))
        self.page.click(self.main(".to-report"))
        self.page.wait_for_function("document.querySelector('#main .page-body') && document.querySelector('#main .page-body').innerText.includes('change 59 of the day')")
        for part in ("Beam", "60 merged; 1 blocked", "the rig waits on JP", "Next: the Moth"):
            self.assertIn(part, self.page.inner_text("#main .page-body"))
        # The reports are listed by their day, today's first, even when the build that wrote the newest kept no day (draft 4, Report).
        self.assertIn("today", self.page.inner_text("#list-body .row[data-day]"))
        self.assertNotIn("The newest report", self.page.inner_text("#main .page-body"))
        self.assertEqual(self.page.get_attribute(".place[data-place='report']", "aria-current"), "true")
        # The message box says only "Ask or tell Artemis"; its keys are in its tooltip (the master's review of draft 4, fix 3).
        self.place("conversations")
        self.page.wait_for_selector(self.main(".box"))
        self.assertEqual(self.page.get_attribute(self.main(".box"), "placeholder"), "Ask or tell " + producer.TITLE)
        self.assertIn("Shift+Enter", self.page.get_attribute(self.main(".box"), "title"))
        # The question card sits inside the conversation's scroll, so it grows to fit and its buttons are never hidden (fix 2).
        self.assertTrue(self.page.evaluate("!!document.querySelector('#main .conv .scroll .asked')"))
        # A session's run of tool calls reads in plain words, as draft 4 draws it (fix 1).
        said = self.page.evaluate("""stepsSummary([{kind: "tool", text: "Bash: git status"}, {kind: "allowed", text: "Bash: git status"}, {kind: "tool", text: "Bash: ls"},
                                                    {kind: "tool", text: "Read: a.py"}, {kind: "tool", text: "Grep: Open in"}, {kind: "denied", text: "Bash: rm"},
                                                    {kind: "tool", text: "AskUserQuestion: {}"}])""")
        self.assertEqual(said, "Ran 2 commands, read 1 file, searched for Open in, asked you 1 question, 1 call refused")
        self.assertEqual(self.errors, [])

    def test_the_message_box_stays_inside_the_window_at_every_size_and_nothing_scrolls_sideways(self):
        for width, height in SIZES:
            self.page.set_viewport_size({"width": width, "height": height})
            box = self.page.evaluate("(() => { const r = document.querySelector('#main .conv .box').getBoundingClientRect(); const s = document.querySelector('#main .conv .send').getBoundingClientRect(); const bar = document.getElementById('status').getBoundingClientRect(); return {top: r.top, bottom: Math.max(r.bottom, s.bottom), inner: bar.top, right: Math.max(r.right, s.right), width: window.innerWidth, wide: document.documentElement.scrollWidth - document.documentElement.clientWidth, page: document.documentElement.scrollHeight - window.innerHeight}; })()")
            self.assertLessEqual(box["right"], box["width"], (width, height))
            self.assertGreater(box["top"], 0, (width, height))
            self.assertLessEqual(box["bottom"], box["inner"], (width, height))
            self.assertLessEqual(box["wide"], 0, (width, height))
            self.assertLessEqual(box["page"], 0, (width, height))

    def test_a_typed_message_shows_as_it_is_written_and_then_as_the_answer(self):
        self.agent.gate = threading.Event()
        self.page.fill(self.main(".box"), "Where is <Aimia>?")
        self.page.keyboard.press("Enter")
        self.page.wait_for_function("document.querySelector('#main .writing') && document.querySelector('#main .writing').innerText.includes('step 2')")
        self.assertEqual(self.page.inner_text(self.main(".log .q")), "Where is <Aimia>?")
        self.assertEqual(self.page.inner_html(self.main(".writing")), "<p>Aimia stands at <strong>step 2</strong></p>")
        self.assertEqual(self.page.inner_text(self.main(".send")), "Stop")
        self.assertEqual(self.page.input_value(self.main(".box")), "")
        self.agent.gate.set()
        self.page.wait_for_selector(self.main(".log .a table"))
        self.assertIsNone(self.page.query_selector(self.main(".writing")))
        self.assertIn("her master locked", self.page.inner_text(self.main(".log .a")))
        self.assertEqual(self.page.locator(self.main(".log .a td")).all_inner_texts(), ["Aimia", "2"])
        self.assertFalse(self.page.is_disabled(self.main(".send")))
        self.assertEqual(self.page.inner_text(self.main(".send")), "Send")
        self.assertTrue(self.page.evaluate("(() => { const b = document.querySelector('#main .conv .scroll'); return b.scrollHeight - b.scrollTop - b.clientHeight < 80; })()"))
        # New chat opens an empty chat; the master chat stays the first row and opens again with 1 click (issue 129; docs/DECISIONS.md:49).
        self.page.click("#list-body button[data-new]")
        self.page.wait_for_function("document.querySelector('#main .conv .log') && document.querySelector('#main .conv .log').innerText.includes('No message yet')")
        self.assertEqual(self.page.get_attribute("#list-body button.row.master", "aria-current"), "false")
        self.assertNotIn("gone", self.page.get_attribute("#panel", "class"), "the master chat panel shows once the master chat is not open")
        self.page.click("#list-body button.row.master")
        self.page.wait_for_selector(self.main(".log .a table"))
        self.assertEqual(self.errors, [])

    def test_a_slow_earlier_read_of_the_state_never_puts_an_older_state_back(self):
        self.agent.gate = threading.Event()
        self.page.fill(self.main(".box"), "Where is Aimia?")
        self.page.keyboard.press("Enter")
        self.page.wait_for_selector(self.main(".writing"))
        # The window's own reads settle first, so the read held is the one this test asks for.
        self.page.wait_for_function("refreshing === null")
        self.page.wait_for_timeout(300)
        # 1 read of the state is taken while the answer is still in flight and held back, as a slow one would be.
        held = []

        def hold(route):
            if held:
                return route.continue_()
            held.append((route, route.fetch()))

        self.page.route("**/state?*", hold)
        self.page.evaluate("void convs.main.load()")
        for _ in range(100):
            if held:
                break
            self.page.wait_for_timeout(50)
        self.assertTrue(held)
        self.assertEqual(json.loads(held[0][1].text())["working"], "Where is Aimia?")
        self.agent.gate.set()
        self.page.wait_for_selector(self.main(".log .a table"))
        held[0][0].fulfill(response=held[0][1])
        self.page.wait_for_timeout(400)
        self.assertIsNone(self.page.query_selector(self.main(".writing")))
        self.assertEqual(self.page.locator(self.main(".log .a td")).all_inner_texts(), ["Aimia", "2"])
        self.assertFalse(self.page.is_disabled(self.main(".send")))
        self.assertEqual(self.errors, [])

    def answers(self):
        # JP's answer to each question, by its words, as the session that asked reads it.
        return {one["question"]: one["answer"] for one in producer.store().questions() if one["status"] == "answered"}

    def test_a_tapped_choice_and_typed_words_answer_the_questions_and_the_next_question_shows(self):
        self.page.click(self.main(".asked .choices button:has-text('lane-k')"))
        self.page.wait_for_function("document.querySelector('#main .asked').innerText.includes('What have you played?')")
        self.page.fill(self.main(".asked .words"), "Race on the Workshop map")
        self.page.click(self.main(".asked .own button:has-text('Answer')"))
        self.page.wait_for_function("document.querySelector('#main .asked').hidden")
        # Each answer is kept in the master chat with the question it answers (#137).
        self.page.wait_for_function("document.querySelector('#main .log').innerText.includes('Race on the Workshop map')")
        self.assertEqual(self.answers(), {"Which place holds the game?": "lane-k", "What have you played?": "Race on the Workshop map"})
        self.assertIsNone(producer_store.next_question(producer.store()))
        self.assertEqual(self.errors, [])

    def test_known_bad_every_open_question_is_reachable_and_counted(self):
        # Known bad: on 2026-12-10 the window showed 1 open question and hid the ones behind it (issue 84).
        self.assertIn("1 of 2", self.page.inner_text(self.main(".asked .card-head")))
        self.page.click(self.main(".asked .next"))
        self.page.wait_for_function("document.querySelector('#main .asked').innerText.includes('What have you played?')")
        self.assertIn("2 of 2", self.page.inner_text(self.main(".asked .card-head")))
        self.page.click(self.main(".asked .previous"))
        self.page.wait_for_function("document.querySelector('#main .asked').innerText.includes('Which place holds the game?')")
        self.page.click(self.main(".asked .next"))
        self.page.fill(self.main(".asked .words"), "Race on the Workshop map")
        self.page.click(self.main(".asked .own button:has-text('Answer')"))
        self.page.wait_for_function("document.querySelector('#main .asked').innerText.includes('Which place holds the game?') && !document.querySelector('#main .asked .next')")
        self.assertEqual(self.answers(), {"What have you played?": "Race on the Workshop map"})
        self.assertEqual(self.errors, [])

    def test_the_studios_usage_and_cost_shows_each_run_and_the_status_bar_the_days_cost(self):
        # Usage and cost is a page of the Studio (docs/WINDOW.md, Studio); today's cost is in the status bar in every place.
        self.place("studio")
        self.page.click("#main .pv[data-tab='usage']")
        self.assertIsNone(self.page.query_selector("#main .conv"), "the Studio owns the main area")
        self.page.wait_for_selector("#main table.grid >> nth=1 >> tbody tr")
        runs = self.page.locator("#main table.grid").nth(1)
        row = runs.locator("tbody tr", has=self.page.locator("td", has_text="plan")).first.locator("td").all_inner_texts()
        self.assertEqual((row[1], row[3], row[4], row[5]), ("plan", "4", "1.25", "done"))
        days = self.page.locator("#main table.grid").nth(0)
        # Every run of the day counts toward its spend (issue 46).
        self.assertEqual(days.locator("tbody tr").first.locator("td").all_inner_texts()[1:], ["1", "1.25"])
        self.assertEqual(days.locator("tbody tr").count(), 7)
        # The figure is what the day costs at API prices, not a charge on a subscription plan, and says so (the master's review of draft 4, fix 9).
        self.assertEqual(self.page.inner_text("#status-cost"), "Today: $1.25 at API prices")
        self.assertIn("not billed per token", self.page.get_attribute("#status-cost", "title"))
        # The page picked is kept: the Studio opens on it again after a reload.
        self.page.reload()
        self.page.wait_for_selector("#main .pv[data-tab='usage'][aria-selected='true']")
        self.assertEqual(self.errors, [])

    def test_known_bad_an_open_page_reloads_itself_once_a_new_version_runs(self):
        # Issue 131. Known bad: on 2026-12-10 JP's window ran from 2026-12-09 through the installs of 2.2.0 to 2.4.0 and showed none of them.
        self.addCleanup(setattr, producer, "RUNNING_VERSION", producer.RUNNING_VERSION)
        self.page.evaluate("window.loadedBefore = true")
        # The control: while the service runs the version the page was loaded from, the page stays as it is.
        producer.save(producer.CHATS_CHANGED, 41)
        self.page.wait_for_timeout(1500)
        self.assertTrue(self.page.evaluate("window.loadedBefore === true"))
        # A service of another version, as after an install, and the page loads itself again with it.
        producer.RUNNING_VERSION = "9.9.9"
        self.page.wait_for_function("window.loadedBefore === undefined && document.querySelector('meta[name=\"artemis-version\"]').content === '9.9.9'", timeout=10000)
        self.page.wait_for_selector(self.main(".opening h1"))
        self.assertEqual(self.page.inner_text("#status-version"), "Artemis 9.9.9")
        self.assertEqual(self.errors, [])

    def test_known_bad_escape_stops_the_answer_and_escape_again_takes_back_the_message(self):
        # Issue 136. Known bad: until issue 136 the page handled no Escape, so an answer in flight could not be stopped nor a message taken back.
        self.agent.gate = threading.Event()
        self.addCleanup(self.agent.gate.set)
        writing = "document.querySelector('#main .writing')"
        self.page.fill(self.main(".box"), "Where is Aimia?")
        self.page.keyboard.press("Enter")
        self.page.wait_for_function(f"{writing} && {writing}.innerText.includes('step 2')")
        self.page.keyboard.press("Escape")
        self.page.wait_for_function(f"!{writing} && document.querySelector('#main .send').innerText === 'Send'")
        self.assertIn("(JP stopped this answer.)", self.page.inner_text(self.main(".log")))
        self.assertEqual(producer.WORKING, {})
        self.page.keyboard.press("Escape")
        self.page.wait_for_function("document.querySelector('#main .box').value === 'Where is Aimia?'")
        self.page.wait_for_function("!document.querySelector('#main .log').innerText.includes('Where is Aimia?')")
        # The next turn tells the agent to disregard the message taken back.
        self.agent.gate.set()
        self.page.fill(self.main(".box"), "Where is the Moth?")
        self.page.keyboard.press("Enter")
        self.page.wait_for_selector(self.main(".log .a table"))
        self.assertIn("JP took back his message \"Where is Aimia?\"", self.agent.prompts[-1])
        # The control: Escape with words in the box takes nothing back.
        self.page.fill(self.main(".box"), "Half typed")
        self.page.keyboard.press("Escape")
        self.page.wait_for_timeout(500)
        self.assertEqual(self.page.input_value(self.main(".box")), "Half typed")
        self.assertIn("Where is the Moth?", self.page.inner_text(self.main(".log")))
        self.assertEqual(self.errors, [])

    def test_the_settings_view_keeps_what_jp_sets_and_refuses_what_is_out_of_bounds(self):
        self.place("settings")
        self.page.wait_for_function("document.getElementById('effort') && document.getElementById('effort').options.length > 1")
        # Settings is the 1 place with no master chat panel (docs/WINDOW.md).
        self.assertIn("gone", self.page.get_attribute("#panel", "class"))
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

    def test_known_bad_portfolio_and_studio_open_from_the_snapshot_with_no_github_call(self):
        # JP, 2026-12-10, docs/DECISIONS.md:51. Known bad: until issue 140 the Company view read GitHub for every repository while it opened, 29
        # seconds on JP's records. Each place opens from the snapshot and the local checkouts, and the test fails on any GitHub call while it opens.
        # A project with no repository on GitHub, which no read will ever give: its card says so, never "not read yet".
        from artemis import workspace
        self.catalog.append({"name": "Notes", "folder": "C:/o/Tools/Notes", "active": False})
        slug_of = workspace.slug_of
        self.patch(workspace, "slug_of", lambda folder: None if folder and folder.endswith("Notes") else slug_of(folder))
        self.github.clear()
        started = time.monotonic()
        self.place("portfolio")
        self.page.wait_for_selector("#main .pcard[data-project='Beam']")
        self.assertLess(time.monotonic() - started, 1.0)
        beam = self.page.inner_text("#main .pcard[data-project='Beam']")
        for words in ("Game", "In progress: #15 A crash", "2 issues wait for your decision"):
            self.assertIn(words, beam)
        # The studio's repositories are not in the portfolio (docs/DECISIONS.md:46), and the parked projects are under Inactive, by name.
        self.assertEqual(self.page.locator("#main .pcard[data-project]").evaluate_all("cards => cards.map(c => c.dataset.project)"), ["Beam", "Notes", "SlowLight"])
        self.assertIn("No repository on GitHub", self.page.inner_text("#main .pcard[data-project='Notes']"))
        self.assertNotIn("not read yet", self.page.inner_text("#main .pcard[data-project='Notes']"))
        self.assertIn("GitHub read at", self.page.inner_text("#main .read-at"))
        # The master chat panel sits collapsed on the right with the count of the questions waiting (docs/DECISIONS.md:49).
        self.assertIn("slim", self.page.get_attribute("#panel", "class"))
        self.assertEqual(self.page.inner_text("#panel-count"), "2")
        started = time.monotonic()
        self.place("studio")
        self.page.wait_for_selector("#main tr[data-repo='Artemis']")
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertEqual(self.page.locator("#main tr[data-repo]").evaluate_all("rows => rows.map(r => r.dataset.repo)"), ["Artemis"])
        self.assertIn("1", self.page.inner_text("#main .tile.red"))
        self.page.click("#main tr[data-repo='Artemis']")
        self.page.wait_for_selector("#main .facts")
        self.assertEqual(self.page.locator("#main .crumbs > *").all_inner_texts()[0], "Studio")
        self.assertIn("v1.3.0", self.page.inner_text("#main .facts"))
        self.page.keyboard.press("Alt+ArrowLeft")
        self.page.wait_for_selector("#main tr[data-repo='Artemis']")
        self.assertEqual(self.github, [], "a place called GitHub while it opened")
        self.assertEqual(self.errors, [])

    def test_a_projects_page_shows_its_facts_and_parks_removes_and_adds_through_studio_operations(self):
        # A project's page inside Portfolio, with a breadcrumb back (docs/WINDOW.md, Portfolio). Each change goes to projects.request_change, which
        # opens a pull request into StudioOperations through a session or queues its issue (issue 16; docs/DECISIONS.md:36); a stand-in answers here.
        from artemis import projects
        asked = []

        def change(action, name):
            asked.append((action, name))
            if name == "Nothing":
                raise ValueError("The catalog holds no project named Nothing.")
            return {"action": action, "name": name, "repo": "orrerium-studios/StudioOperations", "issue": 70, "queued": action == "remove", "session": None if action == "remove" else "StudioOperations: #70 A change"}
        self.patch(projects, "request_change", change)
        producer.write_atomic(producer.file("report.md"), "# Morning report\n\n# Beam\n- **Next:** the moth\n")
        self.github.clear()
        self.place("portfolio")
        self.page.click("#main .pcard[data-project='Beam']")
        self.page.wait_for_selector("#main .facts")
        self.assertEqual(self.page.locator("#main .crumbs > *").all_inner_texts(), ["Portfolio", "›", "Beam"])
        facts = self.page.inner_text("#main .facts")
        for words in ("#15 A crash", "1 issue decided \"do\"", "2 issues are assigned to you", "Fix the crash", "Light the moth (#19)", "v0.4.0"):
            self.assertIn(words, facts)
        self.page.click("#main details.steps summary")
        self.assertIn("Next: the moth", self.page.inner_text("#main .facts"))
        # Focus puts the project in focus in the list; the window keeps it.
        self.page.click("#focus-toggle")
        self.page.wait_for_selector("#focus-toggle[aria-pressed='true']")
        self.assertEqual(self.page.evaluate("JSON.parse(localStorage.getItem('artemis.layout')).focus"), ["Beam"])
        self.page.click("#project-more")
        self.page.click("#menu button:has-text('Park')")
        self.page.wait_for_function("document.querySelector('#main .page-body').innerText.includes('the session StudioOperations: #70 A change makes its pull request')")
        self.page.click("#project-more")
        self.page.click("#menu button:has-text('Remove')")
        self.page.wait_for_function("document.querySelector('#main .page-body').innerText.includes('Ready queue')")
        self.page.click("#main .crumb[data-crumb='0']")
        self.page.click("#add-project")
        self.page.fill(".dialog .add-name", "Nothing")
        self.page.click(".dialog button:has-text('Add')")
        self.page.wait_for_function("document.querySelector('.dialog .add-status').innerText.includes('no project named')")
        self.assertEqual(self.page.input_value(".dialog .add-name"), "Nothing")
        self.page.fill(".dialog .add-name", "Glass")
        self.page.click(".dialog button:has-text('Add')")
        self.page.wait_for_function("document.querySelector('.dialog .add-status').innerText.includes('#70')")
        self.assertEqual(asked, [("park", "Beam"), ("remove", "Beam"), ("add", "Nothing"), ("add", "Glass")])
        self.page.keyboard.press("Escape")
        for width, height in SIZES[:2]:
            self.page.set_viewport_size({"width": width, "height": height})
            self.assertEqual(self.violations(), [], width)
        self.assertEqual(self.github, [], "a page called GitHub while it opened")
        self.assertEqual(self.errors, [])

    def test_customize_cards_picks_up_to_4_facts_and_the_window_keeps_them(self):
        # Made to be arranged (docs/WINDOW.md): JP picks which 4 facts a card shows.
        self.place("portfolio")
        self.page.click("#portfolio-more")
        self.page.click("#menu button:has-text('Customize cards')")
        self.page.uncheck(".dialog input[value='decisions']")
        self.page.check(".dialog input[value='merged']")
        self.assertTrue(self.page.is_disabled(".dialog input[value='pulls']"), "a 5th fact cannot be picked")
        self.page.click(".dialog .done")
        self.page.wait_for_function("document.querySelector(\"#main .pcard[data-project='Beam']\").innerText.includes('Last merge')")
        self.page.reload()
        self.page.wait_for_selector("#main .pcard[data-project='Beam']")
        self.assertNotIn("wait for your decision", self.page.inner_text("#main .pcard[data-project='Beam']"))
        self.assertEqual(self.errors, [])

    def running(self):
        # A session Artemis runs in the studio's Artemis repository, with its ledger entry, for the Conversations list.
        import types
        from artemis import coordinator, sessions
        self.patch(producer, "sdk", lambda: types.SimpleNamespace())
        self.patch(coordinator, "project_name", lambda slug: "Artemis")
        held = coordinator.read_ledger()
        held["started"].append({"session_id": "s-3", "repo": "o/artemis", "issues": [3], "title": "Artemis: #3 A full assistant", "folder": "C:/w", "branch": "group-3", "sdk": True, "state": "running"})
        coordinator.write_ledger(held)
        running = sessions.Sessions(client_factory=lambda session: Client())
        self.addCleanup(running.close)
        self.patch(sessions, "RUNNING", running)
        running.open("C:/w", "Artemis: #3 A full assistant", session_id="s-3", prompt="Go.")
        deadline = time.monotonic() + 5
        while running.live["s-3"].state != "idle" and time.monotonic() < deadline:
            time.sleep(0.01)
        self.page.evaluate("refreshAll()")
        self.page.wait_for_selector("#list-body button.row[data-session='s-3']")
        return running

    def test_known_bad_artemis_notes_and_records_read_as_words_with_overturn_as_a_control(self):
        # The master's review of draft 4, fixes 1 to 4 and 7. Known bad: Artemis's answer to a session showed as JP's own blue message with 1 raw
        # line and typed overturn syntax; a search step showed its pattern; a session's start showed its prompt, commands and all; the report
        # showed ISO times and decision log paths.
        producer.add_to_conversation("", {"settled": {"id": 52, "title": "ProtoZoa: #192 Open work", "question": "Keep gates before install?", "answer": "Keep gates before install",
                                                      "kind": "ruling", "source": "ProtoZoa docs/DECISIONS.md:217", "quote": "every deliverable needs a passing gate"}}, producer.master_tab())
        self.page.evaluate("refreshAll()")
        note = self.main(".log .event.settled[data-question='52']")
        self.page.wait_for_selector(note)
        self.assertIn("ProtoZoa: #192 Open work’s question", self.page.inner_text(note))
        self.assertIn("Keep gates before install, from a ruling of ProtoZoa", self.page.inner_text(note))
        self.assertNotIn("overturn 52:", self.page.inner_text(note))
        self.assertNotIn("Artemis answered", " ".join(self.page.locator(self.main(".log .q")).all_inner_texts()))
        self.assertIn("every deliverable needs a passing gate", self.page.get_attribute(note + " .ref", "title"))
        self.page.click(note + " .overturn")
        self.page.fill(note + " .overturn-words", "Install without the gates this once")
        # A redraw keeps the open box and JP's words.
        self.page.evaluate("refreshAll()")
        self.page.wait_for_timeout(300)
        self.assertEqual(self.page.input_value(note + " .overturn-words"), "Install without the gates this once")
        with self.page.expect_response(lambda reply: reply.url.endswith("/chat")) as sent:
            self.page.click(note + " .overturn-form button:has-text('Send')")
        self.assertIn("overturn+52%3A+Install+without", sent.value.request.post_data)
        self.page.wait_for_function("document.querySelector('#main .conv .log').innerText.includes('is not one Artemis answered')")
        # A search names no pattern; a session's start reads as words.
        self.assertEqual(self.page.evaluate("stepsSummary([{kind: 'tool', text: 'Grep: PermissionResultDeny|can_use_tool|def .*question'}])"), "Searched the code once")
        self.assertEqual(self.page.evaluate("startedWords('Artemis started this session for o/beam, group #310. Claim it: `py -3.13 open_steps.py claim`. Then', [310])"),
                         "Artemis started this session for #310")
        self.assertEqual(self.page.evaluate("startedWords('Artemis resumed this session because the PC or its service restarted. Read `git status`', [310])"),
                         "Artemis resumed this session for #310 because the PC or its service restarted")
        # A record's time and its ruling read as words, the row in a tooltip.
        shown = self.page.evaluate("inWords('its last pass at 2026-12-11T01:54:33-08:00; question 52 from ProtoZoa docs/DECISIONS.md:217')")
        self.assertNotIn("2026-12-11T", shown)
        self.assertIn('title="ProtoZoa docs/DECISIONS.md:217">a ruling of ProtoZoa</span>', shown)
        # Known bad: a ruling of 2 rows left the second row bare, "a ruling of StudioPolicy and :224".
        shown = self.page.evaluate("inWords('every name is a ruling (StudioPolicy docs/DECISIONS.md:220 and :224; done)')")
        self.assertIn('title="StudioPolicy docs/DECISIONS.md:220 and :224">a ruling of StudioPolicy</span>; done', shown)
        # The second review, fixes 1 and 2. Known bad: the card showed a session's whole message in bold, paths and the standards line with it,
        # and the session's line above it repeated the whole question. Only the question sentence is bold; its context is plain, the standards
        # line grey, a path a ruling's words; the session's line says it asked, and what JP answered once he has.
        card = self.page.evaluate("""(() => { const d = document.createElement('div'); d.innerHTML = askedParts(
            'ProtoZoa pricing moves into its own repository (StudioPolicy docs/DECISIONS.md:32). What is the new repository named?\\nNo standard decides: PEP 8 sets only the import name.',
            'Artemis checked the decision logs.');
            return {context: d.querySelector('.context').innerText, asks: d.querySelector('.asks').innerText, grey: d.querySelector('.screened').innerText}; })()""")
        self.assertEqual(card["asks"], "What is the new repository named?")
        self.assertEqual(card["context"], "ProtoZoa pricing moves into its own repository (a ruling of StudioPolicy).")
        self.assertEqual(card["grey"], "No standard decides: PEP 8 sets only the import name. Artemis checked the decision logs.")
        self.assertEqual(self.page.evaluate("answeredWords(JSON.stringify({'Which name?': 'ModelPricing\\n\\n(Artemis: file it)'}))"), "You answered: ModelPricing")
        self.assertEqual(self.errors, [])

    def test_known_bad_a_follow_through_message_never_draws_as_jps_own_and_his_typed_words_do(self):
        # The master's review of draft 4, round 4. Known bad: Artemis's follow-through to a session drew as JP's right-aligned blue message.
        # Only words JP typed in the window draw as his; Artemis's, a step recorded before steps named their sender among them, and another
        # session's read as event lines that name who sent them.
        running = self.running()
        nudge = "Your group #3 of o/artemis is still open and its branch has no pull request. Carry on, push, and open the pull request into working that closes it."
        self.assertTrue(running.send("s-3", nudge))
        running.live["s-3"].steps.append({"at": producer.stamp(), "kind": "message", "text": "The checks of pull request #9 failed: test. Fix them, and push."})
        self.assertTrue(running.send("s-3", "Rebase on working first.", by="a session"))
        self.page.click("#list-body button.row[data-session='s-3']")
        self.page.wait_for_function("document.querySelectorAll('#main .conv .log .event.sent').length === 3")
        lines = self.page.locator(self.main(".log .event.sent")).all_inner_texts()
        self.assertIn("Artemis reminded the session: Your group #3", lines[0])
        self.assertIn("Artemis reminded the session: The checks of pull request #9 failed", lines[1])
        self.assertIn("A session told it: Rebase on working first.", lines[2])
        self.assertEqual(self.page.locator(self.main(".log .q")).count(), 0)
        self.page.fill(self.main(".box"), "Push it now.")
        self.page.keyboard.press("Enter")
        self.page.wait_for_function("[...document.querySelectorAll('#main .conv .log .q')].some(q => q.innerText === 'Push it now.')")
        self.assertEqual(self.page.locator(self.main(".log .q")).all_inner_texts(), ["Push it now."])
        self.assertEqual(self.errors, [])

    def test_jp_resumes_a_stopped_session_from_its_pane_and_a_resume_the_pace_holds_says_it_is_queued(self):
        # Issue 193: a session stopped on JP's word had no way back; Resume in its ... menu runs it again with the words he typed as its next turn.
        from artemis import coordinator, supervisor
        running = self.running()
        self.patch(supervisor, "open_issues", lambda slug: [])
        self.patch(supervisor, "cpu_load", lambda seconds=1.0: 10)
        self.addCleanup(supervisor.PACE.__setitem__, "count", 0)
        supervisor.PACE["count"] = 0
        held = coordinator.read_ledger()
        next(one for one in held["started"] if one["session_id"] == "s-3")["folder"] = producer.DATA
        coordinator.write_ledger(held)
        self.page.click("#list-body button.row[data-session='s-3']")
        running.stop("s-3", held=True)
        self.page.evaluate("refreshAll()")
        self.page.wait_for_function("document.querySelector('#main .conv .box').placeholder === 'Message to resume this session'")
        self.assertFalse(self.page.is_disabled(self.main(".send")))
        self.page.fill(self.main(".box"), "Push the branch now.")
        self.page.click(self.main("[data-act='more']"))
        self.page.click("#menu button:has-text('Resume')")
        deadline = time.monotonic() + 5
        while not getattr(running.live["s-3"], "resume", False) and time.monotonic() < deadline:
            time.sleep(0.05)
        session = running.live["s-3"]
        self.assertEqual((session.resume, session.held_as, session.steps[0]["text"]), (True, None, "Push the branch now."))
        state = lambda: next(one for one in coordinator.read_ledger()["started"] if one["session_id"] == "s-3")["state"]
        deadline = time.monotonic() + 5
        while state() != "running" and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(state(), "running")
        # Stopped again in the same pass, its resume waits for the next pass, and the pane says so under its box.
        deadline = time.monotonic() + 5
        while session.state != "idle" and time.monotonic() < deadline:
            time.sleep(0.01)
        running.stop("s-3", held=True)
        self.page.evaluate("refreshAll()")
        self.page.wait_for_function("document.querySelector('#main .conv .box').placeholder === 'Message to resume this session'")
        self.page.fill(self.main(".box"), "Again.")
        self.page.click(self.main(".send"))
        self.page.wait_for_function("document.querySelector('#main .conv .send-status').innerText.startsWith('Queued')")
        self.assertIn("the most 1 pass gives", self.page.inner_text(self.main(".send-status")))
        self.assertEqual(self.errors, [])

    def test_known_bad_a_session_opens_as_a_conversation_keeps_what_jp_types_and_hides_its_rare_actions_in_a_menu(self):
        # Issues 139 and 140 (draft 4, docs/DECISIONS.md:50). Known bad: until issue 139 the sessions were a separate view of cards, each with
        # standing Stop, Archive and Rename buttons, and each step of any session drew every card again, erasing what JP typed.
        running = self.running()
        row = "#list-body button.row[data-session='s-3']"
        # The row: a state mark, the issue and title without the project's name, the repository it is in, and never a question (docs/DECISIONS.md:40).
        self.assertIn("#3 A full assistant", self.page.inner_text(row))
        self.assertIn("Artemis", self.page.inner_text(row + " .sub"))
        self.page.click(row)
        self.page.wait_for_function("document.querySelector('#main .conv .rename-start').innerText === '#3 A full assistant'")
        self.assertEqual(self.page.get_attribute(row, "aria-current"), "true")
        self.assertEqual(self.page.locator(self.main(".chips .chip")).all_inner_texts()[0], "Artemis")
        # Its start reads as words, its prompt in the line's tooltip (the master's review of draft 4, fix 2).
        self.assertIn("Artemis started this session for #3", self.page.inner_text(self.main(".log")))
        self.assertEqual(self.page.get_attribute(self.main(".log .event"), "title"), "Go.")
        # A session and the master chat are 1 kind of conversation (docs/DECISIONS.md:48): no What changed card, and Send is the only button by the box.
        self.assertTrue(self.page.is_hidden(self.main(".opening-card")))
        self.assertEqual(self.page.locator(self.main(".composer button")).all_inner_texts(), ["Send"])
        self.assertIsNone(self.page.query_selector("#main button:has-text('Archive')"))
        # What JP types stays while the session takes steps and the list and the conversation are drawn again.
        self.page.fill(self.main(".box"), "Half a message")
        running.live["s-3"].step("text", "A new step")
        self.page.evaluate("listSeen = ''; refreshAll()")
        self.page.wait_for_function("document.querySelector('#main .conv .log').innerText.includes('A new step')")
        self.assertEqual(self.page.input_value(self.main(".box")), "Half a message")
        # What the session last said is its row's second line.
        self.page.wait_for_function(f"document.querySelector(\"{row} .sub\").innerText.includes('A new step')")
        # Rename in place: a title C129 does not set is refused with its reason, and one it sets is taken.
        self.page.click(self.main(".rename-start"))
        self.page.fill(self.main(".rename-to"), "A title of my own")
        self.page.click(self.main(".rename button:has-text('Rename')"))
        self.page.wait_for_function("document.querySelector('#main .conv .rename-status').innerText.includes('C129')")
        self.assertEqual(running.live["s-3"].name, "Artemis: #3 A full assistant")
        # Issue 157: renders the event stream starts while JP types keep his words in the title field and the reason the refusal showed.
        self.page.evaluate("Promise.all([refreshAll(), convs.main.load(), convs.main.load()])")
        self.assertEqual(self.page.input_value(self.main(".rename-to")), "A title of my own")
        self.assertIn("C129", self.page.inner_text(self.main(".rename-status")))
        self.assertEqual(self.page.input_value(self.main(".box")), "Half a message")
        self.page.fill(self.main(".rename-to"), "Artemis: #3 Manage sessions")
        self.page.click(self.main(".rename button:has-text('Rename')"))
        self.page.wait_for_function("document.querySelector('#main .conv .rename-start').innerText === '#3 Manage sessions'")
        self.page.wait_for_selector("#list-body button.row:has-text('#3 Manage sessions')")
        for width, height in SIZES[:2]:
            self.page.set_viewport_size({"width": width, "height": height})
            self.assertEqual(self.violations(), [], width)
        self.page.set_viewport_size({"width": 1100, "height": 860})
        # Archive is in the ... menu, as on a right-click of the session in the list.
        self.page.click(row, button="right")
        self.page.wait_for_selector("#menu button:has-text('Archive')")
        self.page.keyboard.press("Escape")
        self.assertTrue(self.page.is_hidden("#menu"))
        self.page.click(self.main(".head-actions [data-act='more']"))
        self.page.click("#menu button:has-text('Archive')")
        self.page.wait_for_function("document.querySelector(\"#list-body [data-fold='*studio/done']\") !== null")
        # The list shows it finished once its state is archived; the stop that follows ends a moment later.
        deadline = time.monotonic() + 10
        while running.live["s-3"].held_as != "archived" and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(running.live["s-3"].held_as, "archived")
        self.assertEqual(self.page.input_value(self.main(".box")), "Half a message")
        self.assertEqual(self.errors, [])

    def test_a_sessions_question_is_answered_from_the_master_chat_panel_and_clears_in_the_session(self):
        # JP, 2026-12-10, docs/DECISIONS.md:49: the master chat panel docks on the right of every place, so he answers from the master chat rather
        # than going to each session, and he can still answer in the session. A session shows its own question alone (docs/WINDOW.md).
        self.running()
        producer.ask_jp("s-3", "Artemis: #3 A full assistant", "Which side holds the list?", ["left", "right"], wait=False)
        from artemis import screen
        screen.sweep()
        self.page.click("#list-body button.row[data-session='s-3']")
        self.page.wait_for_function("document.querySelector('#main .conv .asked') && document.querySelector('#main .conv .asked').innerText.includes('Which side holds the list?')")
        self.assertIn("This session asks you", self.page.inner_text(self.main(".asked")))
        # Why it reached JP, as the screen found it (issue 153), is said under the question.
        self.assertIn("JP's own choice, which no standard makes", self.page.inner_text(self.main(".asked .screened")))
        self.assertIsNone(self.page.query_selector(self.main(".asked .next")), "a session shows only its own question")
        self.assertIn("slim", self.page.get_attribute("#panel", "class"))
        self.page.click("#panel-tab")
        self.page.wait_for_selector("#panel-body .conv .asked:not([hidden])")
        self.assertIn("open", self.page.get_attribute("#panel", "class"))
        for _ in range(3):
            if "Which side holds the list?" in self.page.inner_text("#panel-body .asked"):
                break
            self.page.click("#panel-body .asked .next")
        self.assertIn("Artemis #3 asks", self.page.inner_text("#panel-body .asked"))
        self.page.click("#panel-body .asked .choices button:has-text('right')")
        self.page.wait_for_function("document.querySelector('#main .conv .asked').hidden")
        self.assertEqual(self.answers().get("Which side holds the list?"), "right")
        # The panel stays open from place to place, and Ctrl+Alt+B collapses it; the window keeps both.
        self.place("portfolio")
        self.assertIn("open", self.page.get_attribute("#panel", "class"))
        self.page.keyboard.press("Control+Alt+b")
        self.assertIn("slim", self.page.get_attribute("#panel", "class"))
        self.assertFalse(self.page.evaluate("JSON.parse(localStorage.getItem('artemis.layout')).panelOpen"))
        self.assertEqual(self.errors, [])

    def test_each_group_folds_on_its_own_the_window_remembers_it_and_the_filter_finds_a_session(self):
        # JP, 2026-12-10, on the Workspace: "The tabs on the left should be collapsable and expandable, so that i can focus on one or more projects at a time."
        self.running()
        head = "#list-body [data-fold='*studio']"
        self.assertEqual(self.page.get_attribute(head, "aria-expanded"), "true")
        self.page.click(head)
        self.page.wait_for_selector(head + "[aria-expanded='false']")
        self.assertIsNone(self.page.query_selector("#list-body button.row[data-session='s-3']"))
        self.page.reload()
        self.page.wait_for_selector(head)
        self.assertEqual(self.page.get_attribute(head, "aria-expanded"), "false", "the fold is remembered across a reload")
        # The filter finds a session as JP types, and unfolds what it finds.
        self.page.fill("#find", "full assistant")
        self.page.wait_for_selector("#list-body button.row[data-session='s-3']")
        self.assertIsNone(self.page.query_selector("#list-body [data-fold='*inactive']:has-text('SlowLight')"))
        self.page.fill("#find", "")
        self.page.wait_for_selector(head + "[aria-expanded='false']")
        # Inactive holds every project not in focus, parked ones named so.
        self.page.click("#list-body [data-fold='*inactive']")
        self.page.wait_for_selector("#list-body [data-fold='SlowLight']")
        self.assertIn("SlowLight (parked)", self.page.inner_text("#list-body [data-fold='SlowLight']"))
        self.assertEqual(self.errors, [])

    def test_a_second_conversation_opens_beside_the_first_and_the_window_keeps_the_split(self):
        # Made to be arranged (docs/WINDOW.md): Ctrl+click opens a conversation beside the one open (VS Code, Open to the Side); Ctrl+W closes a side.
        self.running()
        self.page.click("#list-body button.row[data-session='s-3']", modifiers=["Control"])
        self.page.wait_for_function("[...document.querySelectorAll('#main .conv .rename-start')].map(t => t.innerText).join('|') === 'Master chat|#3 A full assistant'")
        self.page.reload()
        self.page.wait_for_function("document.querySelectorAll('#main .conv').length === 2")
        self.page.click("#main .group:nth-child(2) .conv .box")
        self.page.keyboard.press("Control+w")
        self.page.wait_for_function("[...document.querySelectorAll('#main .conv .rename-start')].map(t => t.innerText).join('|') === 'Master chat'")
        # Ctrl+B hides the list and shows it again; the command palette reaches a place by typing.
        self.page.keyboard.press("Control+b")
        self.assertIn("list-hidden", self.page.get_attribute("#workbench", "class"))
        self.page.keyboard.press("Control+b")
        self.page.keyboard.press("Control+k")
        self.page.fill("#palette-input", "Studio")
        self.page.keyboard.press("Enter")
        self.page.wait_for_selector(".place[data-place='studio'][aria-current='true']")
        self.assertTrue(self.page.is_hidden("#palette"))
        self.assertEqual(self.errors, [])

    def test_every_place_passes_the_accessibility_rules_and_the_measure_catches_a_planted_fault(self):
        self.agent.gate = None
        self.page.fill(self.main(".box"), "Where is Aimia?")
        self.page.keyboard.press("Enter")
        self.page.wait_for_selector(self.main(".log .a table"))
        # Each place in the dark and the light scheme, as the window follows Windows' choice (docs/WINDOW.md, Look).
        for scheme in ("dark", "light"):
            self.page.emulate_media(color_scheme=scheme)
            for name in ("conversations", "portfolio", "studio", "report", "settings"):
                self.place(name)
                self.page.wait_for_timeout(400)
                for width, height in SIZES[:2]:
                    self.page.set_viewport_size({"width": width, "height": height})
                    self.assertEqual(self.violations(), [], (scheme, name, width))
                self.page.set_viewport_size({"width": 1100, "height": 860})
        self.place("portfolio")
        self.page.click("#panel-tab")
        self.page.wait_for_selector("#panel-body .conv")
        self.assertEqual(self.violations(), [], "the master chat panel open")
        self.page.evaluate("document.querySelector('#main .scroll').insertAdjacentHTML('afterbegin', '<img src=\"data:image/gif;base64,R0lGODlhAQABAAAAACw=\" width=\"1\" height=\"1\">')")
        self.assertIn("image-alt", [rule for rule, _ in self.violations()])


if __name__ == "__main__":
    unittest.main(verbosity=1)
