import copy
import os
import sys
import tempfile
import unittest

# Usage: py -3.13 tests/test_domains.py
# The domain register (issue 74): 5 domains, each with a record home or the issue that gives it one, who rules in it, and its own allowed tools
# and folders; each run is told the register and given the tools of its domains alone (ISO 15489-1:2016; NIST SP 800-53 AC-6).
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from artemis import domains, producer, producer_store

FIVE = ["studio policy", "ai policy", "projects", "finance", "marketing and distribution"]


class RegisterCase(unittest.TestCase):
    def test_the_register_names_the_5_domains_and_is_fit(self):
        self.assertEqual(domains.names(), FIVE)
        self.assertEqual(domains.problems(), [])

    def test_a_domain_with_no_record_home_and_no_issue_that_gives_it_one_fails(self):
        broken = copy.deepcopy(domains.REGISTER)
        broken["domains"][3]["pending"] = []
        self.assertEqual(domains.problems(broken), ["finance: no record home and no issue that gives it one"])
        broken = copy.deepcopy(domains.REGISTER)
        broken["domains"][4]["pending"] = [{"what": "a plan", "issue": "#92"}]
        self.assertEqual(domains.problems(broken), ["marketing and distribution: a pending record home names no issue as <owner>/<repo>#<number> or no record"])

    def test_a_domain_with_no_allowed_actions_or_no_ruler_fails(self):
        broken = copy.deepcopy(domains.REGISTER)
        broken["domains"][0]["tools"] = []
        broken["domains"][1]["folders"] = []
        broken["domains"][2]["rules"] = ""
        self.assertEqual(domains.problems(broken), ["studio policy: no allowed tools", "ai policy: no allowed folders", "projects: no one rules in it"])

    def test_a_run_naming_a_domain_outside_the_register_fails(self):
        broken = copy.deepcopy(domains.REGISTER)
        broken["runs"]["plan"] = ["games"]
        self.assertEqual(domains.problems(broken), ["run plan: games is not a domain of the register"])

    def test_the_domains_with_no_record_home_yet_name_the_issue_that_gives_them_one(self):
        # Finance waits on its ERPNext records and marketing on its plan; neither is invented.
        self.assertEqual(domains.of("finance")["homes"], [])
        self.assertEqual([one["issue"] for one in domains.of("finance")["pending"]], ["orrerium-studios/FrappeStack#9"])
        self.assertEqual(domains.of("marketing and distribution")["homes"], [])
        self.assertEqual([one["issue"] for one in domains.of("marketing and distribution")["pending"]], ["orrerium-studios/Artemis#92"])

    def test_least_privilege_finance_starts_no_session_and_searches_no_web(self):
        held = domains.tools(["finance"])
        self.assertFalse([tool for tool in held if "artemis start" in tool or tool in ("WebSearch", "WebFetch") or "ffmpeg" in tool])
        self.assertEqual(domains.folders(["finance"]), ["~/Orrery/Studio/FrappeStack", "~/Orrery/Worktrees", "%LOCALAPPDATA%/OrreriumStudios"])
        # A folder inside another one given is left out.
        self.assertEqual(domains.folders(["finance", "projects"]), ["%LOCALAPPDATA%/OrreriumStudios", "~/Orrery", "~/.{assistant}/projects"])

    def test_records_belong_to_their_repository_s_domain_and_to_each_domain_whose_words_they_hold(self):
        self.assertEqual(domains.of_repository("C:/x/StudioPolicy"), "studio policy")
        self.assertEqual(domains.of_repository("orrerium-studios/FrappeStack"), "finance")
        self.assertEqual(domains.of_repository("Beam"), "projects")
        self.assertEqual(domains.of_text("Beam", "the budget for the Steam store page"), ["finance", "marketing and distribution", "projects"])


class RunCase(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        for owner, name, value in ((producer, "DATA", self.root), (producer, "role", lambda: "You are the associate producer."), (producer, "assistant", lambda: "tool")):
            self.addCleanup(setattr, owner, name, getattr(owner, name))
            setattr(owner, name, value)

    def test_each_run_is_told_the_register_and_given_its_domains_tools_alone(self):
        options = producer.agent_options(held=["projects"])
        told = options["system_prompt"]["append"]
        for name in FIVE:
            self.assertIn(f"- {name}: record home", told)
        self.assertIn("orrerium-studios/FrappeStack#9 gives it one", told)
        self.assertIn("This run works in: projects.", told)
        self.assertEqual(options["allowed_tools"], domains.tools(["projects"]))
        self.assertEqual(options["add_dirs"], [os.path.expandvars(os.path.expanduser(one.replace("{assistant}", "tool"))) for one in domains.folders(["projects"])])

    def test_a_run_given_a_tool_its_domain_does_not_allow_does_not_start(self):
        with self.assertRaises(RuntimeError) as raised:
            producer.agent_options(held=["finance"], given=domains.tools(["finance"]) + ["WebSearch"])
        self.assertIn("do not allow WebSearch", str(raised.exception))
        # A run in no domain is given no tool.
        self.assertEqual(producer.agent_options(held=[])["allowed_tools"], [])

    def test_every_kind_of_run_gets_the_domains_the_register_names_for_it(self):
        seen = {}

        def runner(prompt, resume=None):
            seen["held"] = producer.DOMAINS.get()
            seen["tools"] = producer.agent_options(approving=producer.APPROVE.get())["allowed_tools"]
            return {"text": "done", "cost_usd": 0, "usage": {}, "turns": 1, "session": "s"}
        producer.run("plan", "plan", runner)
        self.assertEqual((list(seen["held"]), seen["tools"]), (["projects"], domains.tools(["projects"])))
        producer.run("chat", "hello", runner)
        self.assertEqual(list(seen["held"]), FIVE)
        self.assertEqual(producer.DOMAINS.get(), ())


class QuestionCase(unittest.TestCase):
    def setUp(self):
        self.store = producer_store.Store(os.path.join(os.path.realpath(tempfile.mkdtemp()), "artemis.db"))

    def test_a_question_s_key_starts_with_its_domain(self):
        one = producer_store.ask_for_session(self.store, "abc", "FrappeStack: #9 Finance records", "Which budget?", ["A"], "2026-12-11T00:00:00", repo="orrerium-studios/FrappeStack")
        key = producer_store.asked(self.store, one)["fact_key"]
        self.assertTrue(key.startswith("finance.session.abc."), key)
        self.assertEqual(producer_store.domain_of(key), "finance")
        self.assertTrue(producer_store.from_session(key))
        # With no repository, the project its title names gives the domain.
        other = producer_store.ask_for_session(self.store, "def", "StudioPolicy: #1 Rules", "Which?", ["A"], "2026-12-11T00:00:00")
        self.assertTrue(producer_store.asked(self.store, other)["fact_key"].startswith("studio_policy.session.def."))

    def test_a_question_is_set_aside_only_when_its_domain_is_outside_the_register(self):
        kept = producer_store.ask_for_session(self.store, "abc", "Beam: #1 Art", "Which?", ["A"], "2026-12-11T00:00:00", repo="Beam")
        old = self.store.ask({"fact_key": "session.old.123", "question": "From before the register", "choices": [], "why": "", "decisions": [], "score": 1000, "status": "open", "session": "old"}, "2026-12-10T00:00:00")
        outside = self.store.ask({"fact_key": "games.session.x.1", "question": "Outside", "choices": [], "why": "", "decisions": [], "score": 1000, "status": "open", "session": "x"}, "2026-12-10T00:00:00")
        shown = [one["id"] for one in producer_store.ranked(self.store)]
        self.assertIn(kept, shown)
        self.assertIn(old, shown)
        self.assertNotIn(outside, shown)


if __name__ == "__main__":
    unittest.main()
