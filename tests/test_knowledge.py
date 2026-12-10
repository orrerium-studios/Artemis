import json
import os
import sys
import tempfile
import types
import unittest

# Usage: py -3.13 tests/test_knowledge.py
# Artemis's knowledge index (issue 75), its answers from JP's rulings and the check of each ended turn (issue 71), in a data folder of their own,
# with stand-ins for GitHub, the managed rules, the model and open_steps.py.
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from artemis import knowledge, producer, review
from studio_jobs import jobs

RULING = '| 2026-12-10 | Asked whether a release waits for an approval: "No approval per release, the required checks decide it" | Releases ship on passing checks. | COMPLETE |'
RULE = "- A release is a tag on `working` that `ship.yml` cuts, with its version, from each merge whose required checks passed: no release branch, no second CI run and no approval per release (C13)"


class Case(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.patch(producer, "DATA", self.root)
        self.patch(producer, "assistant", lambda: "tool")
        self.repo = os.path.join(self.root, "Beam")
        os.makedirs(os.path.join(self.repo, "docs"))
        self.write("docs/DECISIONS.md", "# Decision log\n\n| Date | Words | Ruling | Status |\n|---|---|---|---|\n" + RULING + "\n")
        self.write("TOOL.md", "# Rules\n\nEvery level loads in under 3 seconds.\n")
        self.write("DEFINITION_OF_DONE.md", "# Done\n\nA level is done when its lightmaps are built and its tests pass on GitHub.\n")
        self.patch(knowledge, "managed_rules", lambda: [("studio policy", "rule", "C13", RULE)])
        self.patch(jobs, "routine_repositories", lambda repos=None: [self.repo])
        self.patch(jobs, "github_slug", lambda repo: "orrerium-studios/" + os.path.basename(repo))
        self.issues = lambda slug, name: [(knowledge.domains(name, "ERPNext budget against actual."), "issue", f"{slug}#5", "The budget report is late (open)\nERPNext budget against actual.")]
        knowledge.build(issues=self.issues)

    def write(self, name, text):
        with open(os.path.join(self.repo, *name.split("/")), "w", encoding="utf-8") as f:
            f.write(text)

    def patch(self, owner, name, value):
        self.addCleanup(setattr, owner, name, getattr(owner, name))
        setattr(owner, name, value)


class IndexCase(Case):
    def test_rulings_rules_records_and_issues_are_found_by_their_words_and_name_their_source(self):
        refs = [hit["ref"] for hit in knowledge.search("approval per release")]
        self.assertIn("Beam docs/DECISIONS.md:5", refs)
        self.assertIn("C13", refs)
        self.assertEqual([hit["ref"] for hit in knowledge.search("lightmaps", kinds=("record",))], ["Beam DEFINITION_OF_DONE.md:3"])
        self.assertEqual([hit["ref"] for hit in knowledge.search("budget", domain="finance")], ["orrerium-studios/Beam#5"])
        self.assertEqual(knowledge.search("lightmaps", kinds=("ruling",)), [])

    def test_a_rebuild_replaces_the_whole_index(self):
        self.write("docs/DECISIONS.md", "# Decision log\n")
        knowledge.build(issues=lambda slug, name: [])
        self.assertEqual(knowledge.search("approval per release", kinds=("ruling",)), [])


class AnswerCase(Case):
    def model(self, answer):
        self.prompts = []
        return lambda text: self.prompts.append(text) or {"text": json.dumps(answer)}

    def test_known_bad_a_question_a_ruling_answers_is_answered_from_it_with_his_words(self):
        # Known bad: on 2026-12-10 every question of a session reached JP, those his rulings answer included (T4).
        found = knowledge.answer_from_rulings("Does this release wait for an approval?", ["Wait", "Ship on checks"], self.model({"answer": "Ship on checks", "ref": "Beam docs/DECISIONS.md:5", "quote": "No approval per release, the required checks decide it"}))
        self.assertEqual(found, {"answer": "Ship on checks", "ref": "Beam docs/DECISIONS.md:5", "quote": "No approval per release, the required checks decide it"})
        self.assertIn("[Beam docs/DECISIONS.md:5]", self.prompts[0])

    def test_a_quote_the_row_does_not_hold_or_an_answer_outside_the_choices_goes_to_jp(self):
        self.assertIsNone(knowledge.answer_from_rulings("Does this release wait for an approval?", ["Wait", "Ship on checks"], self.model({"answer": "Ship on checks", "ref": "Beam docs/DECISIONS.md:5", "quote": "Every release waits for JP to approve it first"})))
        self.assertIsNone(knowledge.answer_from_rulings("Does this release wait for an approval?", ["Wait", "Ship on checks"], self.model({"answer": "Ship it", "ref": "Beam docs/DECISIONS.md:5", "quote": "No approval per release, the required checks decide it"})))
        self.assertIsNone(knowledge.answer_from_rulings("Does this release wait for an approval?", ["Wait", "Ship on checks"], self.model({"answer": None})))

    def test_a_row_changed_since_the_index_was_built_goes_to_jp(self):
        self.write("docs/DECISIONS.md", "# Decision log\n\n| Date | Words | Ruling | Status |\n|---|---|---|---|\n| 2026-12-11 | Something else entirely. | x | COMPLETE |\n")
        self.assertIsNone(knowledge.answer_from_rulings("Does this release wait for an approval?", ["Wait", "Ship on checks"], self.model({"answer": "Ship on checks", "ref": "Beam docs/DECISIONS.md:5", "quote": "No approval per release, the required checks decide it"})))

    def test_a_question_no_record_matches_runs_no_model(self):
        self.assertIsNone(knowledge.answer_from_rulings("Zebra quokka?", [], self.model({"answer": "x"})))
        self.assertEqual(self.prompts, [])


class ReviewCase(Case):
    def session(self, calls):
        steps = [{"kind": "started", "text": "go"}] + [{"kind": "tool", "text": call} for call in calls] + [{"kind": "turn ended", "text": "done"}]
        return types.SimpleNamespace(id="s1", slug="orrerium-studios/Beam", name="Beam: #4 Work", folder=self.repo, steps=steps)

    def test_the_last_turns_calls_are_the_ones_checked(self):
        steps = [{"kind": "tool", "text": "old"}, {"kind": "turn ended", "text": ""}, {"kind": "message", "text": "go"}, {"kind": "tool", "text": "new"}, {"kind": "turn ended", "text": ""}]
        self.assertEqual(review.last_turn(steps), ["new"])

    def test_known_bad_a_call_that_breaks_a_rule_goes_back_to_its_session_and_is_opened(self):
        # Known bad: on 2026-12-10 no session's steps were checked against the rules once the guard let them through (issue 71).
        sent, opened = [], []
        running = types.SimpleNamespace(send=lambda session_id, text: sent.append((session_id, text)))
        model = lambda text: {"text": json.dumps([{"call": 1, "ref": "C13", "quote": "no release branch, no second CI run and no approval per release", "why": "It cuts a release branch."}])}
        found = review.check(self.session(["Bash: git push origin release/2.0"]), running, model, lambda slug, folder, title, breach: opened.append(breach) or 61)
        self.assertEqual([(one["ref"], one["issue"]) for one in found], [("C13", 61)])
        self.assertIn("breaks C13", sent[0][1])
        self.assertIn("issue #61", sent[0][1])
        self.assertEqual(producer.journal_tail(1)[0]["kind"], "turn check")

    def test_a_breach_whose_quote_the_record_does_not_hold_is_dropped(self):
        running = types.SimpleNamespace(send=lambda session_id, text: self.fail("sent a breach the record does not hold"))
        model = lambda text: {"text": json.dumps([{"call": 1, "ref": "C13", "quote": "every release needs a second CI run on its own branch", "why": "x"}])}
        self.assertEqual(review.check(self.session(["Bash: git push origin release/2.0"]), running, model, lambda *args: 1), [])

    def test_the_definition_of_done_is_checked_from_the_sessions_checkout(self):
        self.assertTrue(review.still_holds("Beam DEFINITION_OF_DONE.md:3", "its lightmaps are built and its tests pass on GitHub", self.repo))
        self.assertFalse(review.still_holds("Beam DEFINITION_OF_DONE.md:3", "its lightmaps are skipped and nothing is tested at all", self.repo))


if __name__ == "__main__":
    unittest.main()
