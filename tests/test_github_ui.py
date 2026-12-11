import os
import sys
import tempfile
import threading
import unittest
from axe_playwright_python.sync_playwright import Axe
from playwright.sync_api import sync_playwright

# Usage: py -3.13 tests/test_github_ui.py
# Issue 177: the window's GitHub section (ArtemisGitHub.settings) and its line in a view that needs GitHub (ArtemisGitHub.needed), driven in the
# installed Microsoft Edge, headless, against the real service with GitHub and the credential store stood in for. The sections are drawn into
# elements of the test's own, as the window's places draw them into theirs.
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
sys.path.insert(0, HERE)
from artemis import github_account, producer
from test_github_account import GitHub, TOKEN, Vault
from test_producer_ui import AXE_TAGS, accepts

SPEC = github_account.SPEC


class GitHubSectionCase(unittest.TestCase):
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
        for name in ("VAULT", "SEND", "SLEEP", "LAUNCH"):
            self.addCleanup(setattr, github_account, name, getattr(github_account, name))
        self.addCleanup(SPEC.__setitem__, "client_id", SPEC["client_id"])
        SPEC["client_id"] = "Iv1.standin"
        self.addCleanup(github_account.HELD.update, dict(github_account.HELD))
        github_account.HELD.update(pending=None, login="", choices=[], checked=0.0, problem="")
        github_account.VAULT, github_account.SEND, github_account.SLEEP = Vault(), GitHub(), lambda seconds: None
        # The approval waits until the test gives it.
        self.flows = []
        github_account.LAUNCH = self.flows.append
        server = producer.serve(None, port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        accepts(server.server_address[1])
        self.page = self.browser.new_page(viewport={"width": 1100, "height": 860})
        self.addCleanup(self.page.close)
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        # A page of the service's own origin that runs none of the window's script, so github.js alone draws on it.
        self.page.goto(f"http://127.0.0.1:{server.server_address[1]}/github")
        self.page.evaluate("""() => {
            document.documentElement.lang = "en"; document.title = "GitHub";
            document.body.innerHTML = '<main><section id="settings-github" aria-label="GitHub"></section><div id="github-needed"></div></main>';
            window.opened = []; window.places = [];
            window.open = url => { window.opened.push(url); return null; };
            window.showPlace = name => window.places.push(name);
        }""")
        self.page.add_script_tag(url="/ui/github.js")
        self.page.evaluate("() => { ArtemisGitHub.settings(document.getElementById('settings-github')); ArtemisGitHub.needed(document.getElementById('github-needed')); }")

    def violations(self):
        found = Axe().run(self.page, options={"runOnly": {"type": "tag", "values": AXE_TAGS}, "resultTypes": ["violations"]}).response["violations"]
        return [(one["id"], len(one["nodes"])) for one in found]

    def test_a_new_user_is_directed_to_sign_in_sees_the_code_and_github_opens(self):
        self.page.wait_for_selector("#github-needed .github-needed")
        self.assertIn("Sign in to GitHub to see", self.page.inner_text("#github-needed"))
        self.assertIn("Not signed in to GitHub", self.page.inner_text("#settings-github"))
        self.assertEqual(self.violations(), [])
        self.page.click("#github-needed button")
        self.page.wait_for_selector("#settings-github .github-code")
        self.assertIn("WDJB-MJHT", self.page.inner_text("#settings-github"))
        self.assertEqual(self.page.evaluate("window.places"), ["settings"])
        self.assertEqual(self.page.evaluate("window.opened"), ["https://github.com/login/device"])
        self.assertEqual(len(self.flows), 1)
        self.assertEqual(self.violations(), [])
        # GitHub approves: the sections redraw on their own as signed in, and the views' line goes.
        github_account.SEND.polls.append({"access_token": TOKEN})
        self.assertEqual(github_account.finish(self.flows[0]), "approved")
        self.page.wait_for_selector("#settings-github fieldset.github-owners", timeout=10000)
        self.assertIn("Signed in to GitHub as newcomer", self.page.inner_text("#settings-github"))
        self.assertEqual(self.page.inner_text("#github-needed"), "")
        self.assertNotIn(TOKEN, self.page.content())
        self.assertEqual(self.errors, [])

    def test_the_signed_in_user_picks_what_shows_and_signs_out(self):
        github_account.VAULT.write(SPEC["credential"], "newcomer", TOKEN)
        github_account.check(force=True)
        self.page.reload()
        self.page.evaluate("""() => {
            document.documentElement.lang = "en"; document.title = "GitHub";
            document.body.innerHTML = '<main><section id="settings-github" aria-label="GitHub"></section><div id="github-needed"></div></main>';
        }""")
        self.page.add_script_tag(url="/ui/github.js")
        self.page.evaluate("() => { ArtemisGitHub.settings(document.getElementById('settings-github')); ArtemisGitHub.needed(document.getElementById('github-needed')); }")
        self.page.wait_for_selector("#settings-github fieldset.github-owners")
        self.assertEqual(self.page.locator('input[name="github-owner"]:checked').count(), 3, "every one shows until the user picks")
        self.assertEqual(self.violations(), [])
        self.page.uncheck('input[value="beam-lab"]')
        # The service keeps the picks before it answers, so the test reads them once the answer is in, not when the box is unchecked.
        with self.page.expect_response(lambda answer: answer.url.endswith("/github/owners")) as saved:
            self.page.click('[data-github="owners"]')
        self.assertEqual(saved.value.status, 200)
        self.assertEqual(github_account.owners(), ["newcomer", "orrerium-studios"])
        self.page.wait_for_function("() => { const box = document.querySelector('#settings-github input[value=\"beam-lab\"]'); return box && !box.checked; }")
        self.page.click('[data-github="signout"]')
        self.page.wait_for_selector('[data-github="start"]')
        self.page.wait_for_selector("#github-needed .github-needed")
        self.assertIsNone(github_account.VAULT.read(SPEC["credential"]))
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
