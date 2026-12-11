import copy
import os
import sys
import unittest

# Usage: py -3.13 tests/test_domains.py
# The domain register (issue 74): 5 domains, each with a record home, a ruler and allowed actions that the producer allows; a run scoped to 1
# domain is given that domain's tools alone; a question's key starts with its domain; and the morning report has 1 section per domain.
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from artemis import domains, producer, producer_store, report

NAMES = ["studio policy", "AI policy", "projects", "finance", "marketing and distribution"]


class Register(unittest.TestCase):
    def test_the_register_names_the_5_domains_and_holds(self):
        self.assertEqual(list(domains.DOMAINS), NAMES)
        self.assertEqual(domains.problems(), [])

    def test_known_bad_a_domain_with_no_record_home_or_no_allowed_action_fails(self):
        held = copy.deepcopy(domains.DOMAINS)
        try:
            domains.DOMAINS["finance"]["homes"] = []
            domains.DOMAINS["marketing and distribution"]["tools"] = []
            found = domains.problems()
        finally:
            domains.DOMAINS.clear()
            domains.DOMAINS.update(held)
        self.assertIn("finance has no record home", found)
        self.assertIn("marketing and distribution has no allowed action", found)

    def test_known_bad_a_tool_the_producer_does_not_allow_or_no_domain_names_fails(self):
        allowed = list(producer.CONFIG["allowed_tools"])
        self.assertIn("the tool group 'web' names WebFetch, which the producer does not allow", domains.problems(allowed=[tool for tool in allowed if tool != "WebFetch"]))
        self.assertIn("no domain allows Bash(rm:*)", domains.problems(allowed=allowed + ["Bash(rm:*)"]))

    def test_a_home_not_built_yet_names_the_issue_that_gives_it_one(self):
        for domain in domains.DOMAINS.values():
            for home in domain["homes"]:
                if "issue" in home:
                    self.assertRegex(home["issue"], r"^[\w-]+/[\w-]+#\d+$")
        self.assertEqual([home["issue"] for home in domains.DOMAINS["finance"]["homes"] if "issue" in home], ["orrerium-studios/FrappeStack#9"])

    def test_a_repository_and_a_session_title_have_their_domain(self):
        self.assertEqual(domains.of_repository("orrerium-studios/StudioPolicy"), "studio policy")
        self.assertEqual(domains.of_repository("FrappeStack"), "finance")
        self.assertEqual(domains.of_repository("a-new-game"), "projects")
        self.assertEqual(domains.of_title("Artemis: #76 An evaluation set"), "studio policy")
        self.assertEqual(domains.of_title("Beam: #4 Work"), "projects")


class Runs(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(__import__("tempfile").mkdtemp())
        self.old = producer.DATA, producer.POLL
        producer.DATA, producer.POLL = self.root, os.path.join(self.root, "poll.json")
        # The role file this repository holds, as a graded run names it, so no test reads the one installed on the PC (issue 76).
        self.role = producer.ROLE_FILE.set(os.path.join(HERE, "..", "agents", "associate-producer.md"))

    def tearDown(self):
        producer.DATA, producer.POLL = self.old
        producer.ROLE_FILE.reset(self.role)

    def test_every_run_is_told_the_register(self):
        told = producer.agent_options()["system_prompt"]["append"]
        for name in NAMES:
            self.assertIn(f"- {name}: its records are", told)
        self.assertIn("orrerium-studios/FrappeStack#9 gives it", told)

    def test_a_run_of_1_domain_is_given_no_tool_its_domain_does_not_allow(self):
        for name in NAMES:
            allowed = set(domains.tools(name))
            given = producer.agent_options(domain=name)["allowed_tools"]
            # The 1 rule added beside the register's is the decision log edit of the folder new worktrees go to, part of filing a ruling.
            self.assertEqual([tool for tool in given if tool not in allowed and not tool.endswith("/*Ruling*/docs/DECISIONS.md)")], [], name)
        finance = producer.agent_options(domain="finance")["allowed_tools"]
        for tool in ("WebSearch", "Bash(py -3.13 -m artemis start:*)", "Bash(ffmpeg:*)"):
            self.assertNotIn(tool, finance)
        self.assertEqual(set(producer.agent_options()["allowed_tools"]) - {tool for tool in producer.agent_options()["allowed_tools"] if tool.endswith("/*Ruling*/docs/DECISIONS.md)")}, set(domains.tools()) - {tool for tool in domains.tools() if tool.startswith("Edit(")})

    def test_a_question_key_starts_with_its_domain_and_one_outside_the_register_is_set_aside(self):
        store = producer.store()
        one = producer_store.ask_for_session(store, "s1", "FrappeStack: #9 Finance records", "Which fiscal year?", ["2026"], producer.stamp())
        key = producer_store.asked(store, one)["fact_key"]
        self.assertTrue(key.startswith("finance.session.s1."), key)
        self.assertTrue(producer_store.from_session(key))
        self.assertTrue(producer_store.from_session("session.s1.abc"))
        self.assertIsNone(domains.domain_of_key("astrology.session.s1.abc"))
        held = copy.deepcopy(domains.REGISTER["default_domain"])
        try:
            domains.DEFAULT = "astrology"
            other = producer_store.ask_for_session(store, "s2", "Somewhere: #1 Work", "Which?", ["A"], producer.stamp())
        finally:
            domains.DEFAULT = held
        self.assertEqual(producer_store.asked(store, other)["status"], producer_store.SET_ASIDE)
        self.assertNotIn(other, [question["id"] for question in store.questions("open")])


class Picture(unittest.TestCase):
    def test_the_report_has_1_section_per_domain_in_the_shape_of_a_project(self):
        for name in NAMES:
            lines = report.domain(name, producer.now(), [])
            self.assertEqual(lines[0], f"# {report.heading(name)}")
            self.assertTrue(all(line.startswith("- **") and line.endswith(").") for line in lines[1:]), lines)
        finance = report.domain("finance", producer.now(), [])
        self.assertIn("not built yet, orrerium-studios/FrappeStack#9 gives it", " ".join(finance))
        self.assertIn("- **Evaluation:** no graded run on working (Artemis gate/evaluation.json).", report.domain("AI policy", producer.now(), []))


if __name__ == "__main__":
    unittest.main()
