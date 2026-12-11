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

# Usage: py -3.13 tests/test_github_account.py
# Issue 177: the user's own sign-in to GitHub through GitHub's device flow (RFC 8628), with GitHub's endpoints and the credential store stood in for.
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from artemis import github_account, producer

TOKEN = "gho_" + "stand" + "in" + "0" * 32
SPEC = github_account.SPEC


class Vault:
    # Stands in for Windows Credential Manager: 1 dict in memory.
    def __init__(self, held=None):
        self.held = dict(held or {})

    def read(self, target):
        return self.held.get(target)

    def write(self, target, user, secret):
        self.held[target] = (user, secret)

    def delete(self, target):
        self.held.pop(target, None)


class GitHub:
    # Stands in for GitHub's device flow and API: each token request answers with the next of `polls`, and every request is counted.
    def __init__(self, polls=(), user=200, orgs=("orrerium-studios", "beam-lab"), code=200):
        self.polls, self.user, self.orgs, self.code, self.calls = list(polls), user, list(orgs), code, []

    def __call__(self, method, url, fields=None, token=None):
        self.calls.append((method, url, dict(fields or {}), token))
        if url == SPEC["device_code_url"]:
            if self.code != 200:
                return self.code, {"error": "device_flow_disabled"}
            return 200, {"device_code": "dev-1", "user_code": "WDJB-MJHT", "verification_uri": "https://github.com/login/device", "expires_in": 900, "interval": 5}
        if url == SPEC["token_url"]:
            return 200, self.polls.pop(0)
        if url == SPEC["api"] + "/user":
            return (200, {"login": "newcomer"}) if self.user == 200 else (self.user, {"message": "Bad credentials"})
        if url.startswith(SPEC["api"] + "/user/orgs"):
            return 200, [{"login": one} for one in self.orgs]
        return 404, None


class Base(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(setattr, producer, "DATA", producer.DATA)
        producer.DATA = self.root
        for name in ("VAULT", "SEND", "SLEEP", "LAUNCH"):
            self.addCleanup(setattr, github_account, name, getattr(github_account, name))
        self.addCleanup(github_account.SPEC.__setitem__, "client_id", SPEC["client_id"])
        SPEC["client_id"] = "Iv1.standin"
        self.addCleanup(github_account.HELD.update, dict(github_account.HELD))
        github_account.HELD.update(pending=None, login="", choices=[], checked=0.0, problem="")
        github_account.VAULT = Vault()
        self.slept = []
        github_account.SLEEP = self.slept.append
        # The wait for approval runs in the test's own thread, so each test reads how it ended.
        self.ended = []
        github_account.LAUNCH = lambda flow: self.ended.append(github_account.finish(flow))

    def signed_in(self, user="newcomer"):
        github_account.VAULT.write(SPEC["credential"], user, TOKEN)

    def no_token_anywhere(self):
        # The token is in the credential store alone: not in the state the views read, the journal or the data folder.
        self.assertNotIn(TOKEN, json.dumps(github_account.state()))
        self.assertNotIn(TOKEN, json.dumps(producer.journal_tail(50)))
        for folder, _, names in os.walk(self.root):
            for name in names:
                with open(os.path.join(folder, name), "rb") as f:
                    self.assertNotIn(TOKEN.encode(), f.read(), name)


class GitHubCase(Base):
    def test_a_user_never_signed_in_is_told_and_nothing_fails(self):
        github_account.SEND = GitHub()
        held = github_account.state()
        self.assertEqual((held["signed_in"], held["login"], held["choices"], held["pending"]), (False, "", [], None))
        self.assertIsNone(github_account.env())
        self.assertFalse(github_account.check(force=True))
        self.assertTrue(github_account.shows("anyone/anything"))
        self.assertEqual(github_account.SEND.calls, [], "no request is made for a user never signed in")
        self.assertIn("Sign in", github_account.pick(["orrerium-studios"]))
        self.assertEqual(github_account.sign_out(), "")

    def test_known_bad_with_no_app_registered_the_sign_in_says_so_and_asks_github_nothing(self):
        SPEC["client_id"] = ""
        github_account.SEND = GitHub()
        held = github_account.start()
        self.assertEqual((held["signed_in"], held["pending"], held["problem"], held["registered"]), (False, None, github_account.NO_APP, False))
        self.assertEqual(github_account.SEND.calls, [])

    def test_an_approved_device_flow_keeps_the_token_in_the_credential_store_only(self):
        github_account.SEND = GitHub(polls=[{"error": "authorization_pending"}, {"error": "slow_down", "interval": 10}, {"access_token": TOKEN, "token_type": "bearer", "scope": "repo,read:org"}])
        opened = []
        held = github_account.start(opener=opened.append)
        self.assertEqual(self.ended, ["approved"])
        self.assertEqual(opened, ["https://github.com/login/device"])
        self.assertEqual(held["pending"], None)
        device = github_account.SEND.calls[0]
        self.assertEqual((device[0], device[2]), ("POST", {"client_id": "Iv1.standin", "scope": SPEC["scopes"]}))
        polls = [call for call in github_account.SEND.calls if call[1] == SPEC["token_url"]]
        self.assertEqual([call[2]["grant_type"] for call in polls], [github_account.GRANT] * 3)
        # GitHub's interval is kept, and slow_down lengthens it (RFC 8628, section 3.5).
        self.assertEqual(self.slept, [5, 5, 10])
        self.assertEqual(github_account.VAULT.read(SPEC["credential"]), ("newcomer", TOKEN))
        held = github_account.state()
        self.assertEqual((held["signed_in"], held["login"], held["problem"]), (True, "newcomer", ""))
        self.assertEqual(held["choices"], [{"login": "newcomer", "kind": "user"}, {"login": "orrerium-studios", "kind": "org"}, {"login": "beam-lab", "kind": "org"}])
        self.assertEqual(github_account.env()["GH_TOKEN"], TOKEN)
        self.assertEqual([entry["kind"] for entry in producer.journal_tail(3)], ["github_signin_started", "github_signed_in"])
        self.no_token_anywhere()

    def test_the_code_shows_while_the_user_has_not_approved(self):
        github_account.SEND = GitHub()
        github_account.LAUNCH = lambda flow: None
        held = github_account.start()
        self.assertEqual((held["pending"]["user_code"], held["pending"]["verification_uri"], held["signed_in"]), ("WDJB-MJHT", "https://github.com/login/device", False))
        self.assertNotIn("dev-1", json.dumps(held), "the device code stays in the service")

    def test_a_denied_device_flow_signs_nobody_in_and_says_so(self):
        github_account.SEND = GitHub(polls=[{"error": "authorization_pending"}, {"error": "access_denied"}])
        held = github_account.start()
        self.assertEqual(self.ended, ["access_denied"])
        held = github_account.state()
        self.assertEqual((held["signed_in"], held["pending"], held["problem"]), (False, None, github_account.ENDED["access_denied"]))
        self.assertIsNone(github_account.VAULT.read(SPEC["credential"]))
        self.assertEqual(producer.journal_tail(1)[0]["kind"], "github_signin_ended")

    def test_a_device_flow_that_times_out_signs_nobody_in_and_says_so(self):
        # GitHub's own answer that the code expired, and the code's lifetime passing with no answer at all.
        github_account.SEND = GitHub(polls=[{"error": "authorization_pending"}, {"error": "expired_token"}])
        github_account.start()
        self.assertEqual(self.ended, ["expired_token"])
        self.assertEqual(github_account.state()["problem"], github_account.ENDED["expired_token"])
        github_account.SEND = GitHub(polls=[])
        github_account.LAUNCH = lambda flow: (flow.__setitem__("deadline", time.time() - 1), self.ended.append(github_account.finish(flow)))
        github_account.start()
        self.assertEqual(self.ended[-1], "expired_token")
        self.assertEqual([call for call in github_account.SEND.calls if call[1] == SPEC["token_url"]], [])
        self.assertFalse(github_account.state()["signed_in"])

    def test_known_bad_a_device_flow_github_refuses_to_start_says_why(self):
        github_account.SEND = GitHub(code=400)
        held = github_account.start()
        self.assertEqual((held["pending"], held["problem"]), (None, github_account.ENDED["device_flow_disabled"]))
        self.assertEqual(producer.journal_tail(1)[0]["kind"], "github_signin_failed")

    def test_a_revoked_token_is_dropped_and_the_user_told_to_sign_in_again(self):
        self.signed_in()
        github_account.SEND = GitHub(user=401)
        self.assertFalse(github_account.check(force=True))
        held = github_account.state()
        self.assertEqual((held["signed_in"], held["problem"]), (False, github_account.REVOKED))
        self.assertIsNone(github_account.VAULT.read(SPEC["credential"]))
        self.assertIsNone(github_account.env())
        self.assertEqual(producer.journal_tail(1)[0]["kind"], "github_token_refused")

    def test_github_out_of_reach_keeps_the_sign_in_and_the_check_waits_its_interval(self):
        self.signed_in()
        github_account.SEND = GitHub()
        self.assertTrue(github_account.check())
        self.assertTrue(github_account.check())
        self.assertEqual(len([call for call in github_account.SEND.calls if call[1] == SPEC["api"] + "/user"]), 1, "1 check in check_seconds")
        github_account.SEND = lambda *args, **kwargs: (0, {"error": "unreachable"})
        self.assertTrue(github_account.check(force=True))
        self.assertTrue(github_account.state()["signed_in"])

    def test_sign_out_drops_the_token_and_keeps_the_picks(self):
        self.signed_in()
        github_account.SEND = GitHub()
        github_account.check(force=True)
        self.assertEqual(github_account.pick(["orrerium-studios"]), "")
        self.assertEqual(github_account.sign_out(), "")
        held = github_account.state()
        self.assertEqual((held["signed_in"], held["login"], held["choices"], held["owners"]), (False, "", [], ["orrerium-studios"]))
        self.assertIsNone(github_account.VAULT.read(SPEC["credential"]))
        self.assertEqual(producer.journal_tail(1)[0], {**producer.journal_tail(1)[0], "kind": "github_signed_out", "login": "newcomer"})

    def test_the_picked_accounts_and_organizations_decide_which_repositories_show(self):
        self.signed_in()
        github_account.SEND = GitHub()
        github_account.check(force=True)
        self.assertIn("not among", github_account.pick(["someone-else"]))
        self.assertEqual(github_account.owners(), [])
        self.assertEqual(github_account.pick(["ORRERIUM-studios", " "]), "")
        self.assertEqual(github_account.owners(), ["orrerium-studios"])
        self.assertEqual((github_account.shows("orrerium-studios/Artemis"), github_account.shows("beam-lab/Beam"), github_account.shows(None)), (True, False, False))

    def test_setup_signs_in_at_the_terminal_and_takes_the_picks(self):
        github_account.SEND = GitHub(polls=[{"access_token": TOKEN}])
        said, opened = [], []
        out = github_account.sign_in_here(ask=lambda prompt: "beam-lab", say=said.append, opener=opened.append)
        self.assertEqual(out, "Signed in to GitHub as newcomer; Artemis shows the repositories of beam-lab.")
        self.assertIn("WDJB-MJHT", said[0])
        self.assertEqual(opened, ["https://github.com/login/device"])
        self.assertNotIn(TOKEN, " ".join(said) + out)
        # Signed in already: setup says who and asks nothing.
        self.assertEqual(github_account.sign_in_here(ask=None, say=None, opener=None), "Signed in to GitHub as newcomer.")

    def test_setup_with_no_one_at_the_terminal_shows_every_account(self):
        github_account.SEND = GitHub(polls=[{"access_token": TOKEN}])

        def nobody(prompt):
            raise EOFError

        out = github_account.sign_in_here(ask=nobody, say=lambda text: None, opener=lambda url: None)
        self.assertEqual(github_account.owners(), ["newcomer", "orrerium-studios", "beam-lab"])
        self.assertIn("Signed in to GitHub as newcomer", out)

    def test_the_views_gh_reads_use_the_users_token_and_fall_back_to_ghs_own_sign_in(self):
        import subprocess
        seen = []

        def run(args, **kwargs):
            seen.append(kwargs.get("env"))
            return types.SimpleNamespace(returncode=1 if kwargs.get("env") else 0, stdout="[]", stderr="")

        self.addCleanup(setattr, subprocess, "run", subprocess.run)
        subprocess.run = run
        producer.gh_json("issue", "list")
        self.assertEqual(seen, [None], "not signed in: gh's own sign-in")
        self.signed_in()
        seen.clear()
        producer.gh_json("issue", "list")
        self.assertEqual([None if env is None else env["GH_TOKEN"] for env in seen], [TOKEN, None], "a read the user's token cannot make falls back")


class EndpointCase(Base):
    def served(self):
        server = producer.serve(None, port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def call(self, url, fields=None):
        data = urllib.parse.urlencode(fields).encode() if fields is not None else None
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=10) as answer:
                return answer.status, answer.read().decode("utf-8")
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode("utf-8")

    def test_the_window_signs_in_picks_and_signs_out_and_reading_asks_github_nothing(self):
        github_account.SEND = GitHub(polls=[{"access_token": TOKEN}])
        base = self.served()
        status, text = self.call(base + "/github")
        self.assertEqual((status, json.loads(text)["signed_in"]), (200, False))
        self.assertEqual(github_account.SEND.calls, [], "GET /github answers from what the service holds")
        status, text = self.call(base + "/github/start", {})
        self.assertEqual(status, 200)
        held = json.loads(self.call(base + "/github")[1])
        self.assertEqual((held["signed_in"], held["login"]), (True, "newcomer"))
        asked = len(github_account.SEND.calls)
        for _ in range(3):
            self.call(base + "/github")
        self.assertEqual(len(github_account.SEND.calls), asked)
        self.assertEqual(self.call(base + "/github/owners", {"owners": "someone-else"})[0], 400)
        status, text = self.call(base + "/github/owners", {"owners": "orrerium-studios,beam-lab"})
        self.assertEqual((status, json.loads(text)["owners"]), (200, ["orrerium-studios", "beam-lab"]))
        status, text = self.call(base + "/github/signout", {})
        self.assertEqual((status, json.loads(text)["signed_in"]), (200, False))
        self.assertNotIn(TOKEN, text)
        status, text = self.call(base + "/ui/github.js")
        self.assertEqual(status, 200)
        self.assertIn("window.ArtemisGitHub", text)
        self.no_token_anywhere()


if __name__ == "__main__":
    unittest.main()
