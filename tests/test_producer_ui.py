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
# what JP sees and does in each of the 4 views, at the window's sizes, and the page's accessibility under the WCAG 2.2 AA rules of axe-core
# (the measure of ProtoZoa's `scripts\measure.py`).
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from artemis import producer, producer_store

AXE_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]
SIZES = ((1100, 860), (520, 480), (320, 568))
PICTURE = "# Studio\n- Beam: active (studio record line 13)\n\n# Beam\n## Where it stands\n- Aimia: master locked (`approved/LEDGER.md:11`)\n## What changed\n" + "\n".join(f"- Change {n} of the day (`docs/DECISIONS.md:{400 + n}`)" for n in range(60)) + "\n## Stuck and waiting\n- The rig waits on JP since 2026-11-28\n## Drift from the plan\n- The roadmap says maps first and the work is on bugs. I would finish the Moth, then return to maps.\n"
NEEDS = [{"key": "beam.game_place", "question": "Which place holds the game?", "choices": ["lane-i", "lane-k", "game-build"], "why": "The book measures 2 places.", "searched": ["docs/DECISIONS.md"], "decisions": ["what the book measures", "what I call the build"]},
         {"key": "beam.played", "question": "What have you played?", "choices": [], "why": "", "searched": ["docs/DECISIONS.md"], "decisions": ["which steps are complete"]}]


class Agent:
    # Stands in for the agent run: writes its answer in pieces, as the real one does, and waits at a gate when the test holds one.
    def __init__(self):
        self.gate, self.prompts = None, []

    def __call__(self, prompt, resume=None):
        self.prompts.append(prompt)
        if prompt.startswith("You are woken"):
            return {"text": PICTURE + "\n```needs\n" + json.dumps(NEEDS) + "\n```", "cost_usd": 1.25, "usage": {"input_tokens": 10}, "turns": 4, "session": None}
        heard = producer.STREAM.get()
        if heard:
            heard(None)
            heard("Aimia stands at ")
            heard("**step 2**")
        if self.gate:
            self.gate.wait(10)
        return {"text": "Aimia stands at **step 2**, her master locked (`approved/LEDGER.md:11`).\n\n| Bug | Step |\n|---|---|\n| Aimia | 2 |", "cost_usd": 0.5, "usage": {"input_tokens": 10}, "turns": 2, "session": "run-1"}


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
        # The page tests ask neither GitHub nor the real repositories for stale work, plans or places.
        for measure, empty in (("stale", lambda moment=None: []), ("plans", lambda: []), ("places", lambda project, folder=None: "")):
            self.addCleanup(setattr, producer, measure, getattr(producer, measure))
            setattr(producer, measure, empty)
        self.addCleanup(setattr, producer, "DATA", data)
        self.addCleanup(producer.WORKING.clear)
        self.agent = Agent()
        producer.wake("events", self.agent)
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
        for part in ("What changed", "Change 59 of the day", "Stuck and waiting", "Drift from the plan"):
            self.assertIn(part, report)
        self.assertNotIn("Where it stands", report)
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

    def test_a_tapped_choice_and_typed_words_become_facts_and_the_next_question_shows(self):
        self.page.click("#choices button:has-text('lane-k')")
        self.page.wait_for_function("document.getElementById('asked').innerText.includes('What have you played?')")
        self.page.fill("#words", "Race on the Workshop map")
        self.page.click("#own button:has-text('Answer')")
        self.page.wait_for_function("document.getElementById('asked').hidden")
        facts = {fact["key"]: (fact["value"], fact["state"]) for fact in producer.store().facts()}
        self.assertEqual(facts, {"beam.game_place": ("lane-k", "known"), "beam.played": ("Race on the Workshop map", "known")})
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
        facts = {fact["key"]: fact["value"] for fact in producer.store().facts()}
        self.assertEqual(facts, {"beam.played": "Race on the Workshop map"})
        self.assertEqual(self.errors, [])

    def test_the_picture_and_the_activity_views_show_the_whole_picture_and_each_run_with_its_cost(self):
        self.page.click("nav button:has-text('Picture')")
        self.assertTrue(self.page.is_hidden("#talk"))
        self.assertIn("Where it stands", self.page.inner_text("#picture"))
        self.assertEqual(self.page.get_attribute("nav button:has-text('Picture')", "aria-current"), "page")
        self.assertIsNone(self.page.get_attribute("nav button:has-text('Conversation')", "aria-current"))
        self.page.click("nav button:has-text('Activity')")
        self.page.wait_for_selector("#runs tbody tr")
        row = self.page.locator("#runs tbody tr", has=self.page.locator("td", has_text="wake")).first.locator("td").all_inner_texts()
        self.assertEqual((row[1], row[3], row[4], row[5]), ("wake", "4", "1.25", "done"))
        today = self.page.locator("#days tbody tr").first.locator("td").all_inner_texts()
        # The wake (1.25) and the review of the questions it asked (0.5) are both runs of the day (issue 46).
        self.assertEqual(today[1:], ["2", "1.75"])
        self.assertEqual(self.page.locator("#days tbody tr").count(), 7)
        self.assertEqual(self.errors, [])

    def test_the_settings_view_keeps_what_jp_sets_and_refuses_what_is_out_of_bounds(self):
        self.page.click("nav button:has-text('Settings')")
        self.page.wait_for_function("document.getElementById('event_pause_minutes').value !== ''")
        self.assertEqual((self.page.input_value("#event_pause_minutes"), self.page.input_value("#timer_minutes"), self.page.input_value("#nightly_hour"), self.page.input_value("#model")), ("30", "0", "22", ""))
        self.assertEqual(self.page.eval_on_selector_all("#model option", "options => options.map(o => o.value)"), ["", "claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"])
        self.assertEqual(self.page.eval_on_selector_all("#effort option", "options => options.map(o => o.value)"), ["", "low", "medium", "high", "xhigh", "max"])
        self.page.select_option("#model", "claude-sonnet-5-5")
        self.page.select_option("#effort", "medium")
        self.page.fill("#event_pause_minutes", "45")
        self.page.fill("#timer_minutes", "120")
        self.page.click("#settings-form button")
        self.page.wait_for_function("document.getElementById('saved').innerText.startsWith('Saved.')")
        self.assertEqual(producer.settings(), {"model": "claude-sonnet-5-5", "effort": "medium", "event_pause_minutes": 45, "timer_minutes": 120, "nightly_hour": 22})
        self.page.fill("#model-other", "a-model-of-its-own")
        with self.page.expect_response(lambda reply: reply.url.endswith("/settings") and reply.request.method == "POST"):
            self.page.click("#settings-form button")
        self.assertEqual(producer.settings()["model"], "a-model-of-its-own")
        self.page.evaluate("document.getElementById('nightly_hour').removeAttribute('max')")
        self.page.fill("#nightly_hour", "31")
        with self.page.expect_response(lambda reply: reply.url.endswith("/settings") and reply.request.method == "POST") as sent:
            self.page.click("#settings-form button")
        self.assertEqual(sent.value.status, 400)
        self.page.wait_for_function("document.getElementById('saved').innerText.includes('whole number from 0 to 23')")
        self.assertEqual(producer.settings()["nightly_hour"], 22)
        self.assertEqual(self.errors, [])

    def test_every_view_passes_the_accessibility_rules_and_the_measure_catches_a_planted_fault(self):
        self.agent.gate = None
        self.page.fill("#q", "Where is Aimia?")
        self.page.keyboard.press("Enter")
        self.page.wait_for_selector("#log .a table")
        for name in ("Conversation", "Picture", "Activity", "Settings"):
            self.page.click(f"nav button:has-text('{name}')")
            self.page.wait_for_timeout(300)
            for width, height in SIZES[:2]:
                self.page.set_viewport_size({"width": width, "height": height})
                self.assertEqual(self.violations(), [], (name, width))
        self.page.evaluate("document.querySelector('main section:not([hidden]) .scroll').insertAdjacentHTML('afterbegin', '<img src=\"data:image/gif;base64,R0lGODlhAQABAAAAACw=\" width=\"1\" height=\"1\">')")
        self.assertIn("image-alt", [rule for rule, _ in self.violations()])


if __name__ == "__main__":
    unittest.main(verbosity=1)
