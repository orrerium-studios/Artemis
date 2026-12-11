import datetime
import json
import os
import sys
import tempfile
import unittest

# Usage: py -3.13 tests/test_planner.py
# Artemis's forward planning (issue 91) in a data folder of its own, with stand-ins for GitHub, the model and open_steps.py, so no test opens an issue.
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from artemis import planner, producer
from studio_jobs import jobs

ANSWER = json.dumps([
    {"title": "The loader crashes on an empty save", "problem": "DEFINITION_OF_DONE.md says saves load; none covers an empty one.", "done_when": "An empty save loads.", "kind": "defect", "standard": ""},
    {"title": "Version the save format", "problem": "README.md names no save version.", "done_when": "Each save names its format version.", "kind": "standard", "standard": "Semantic Versioning 2.0.0"},
    {"title": "A photo mode", "problem": "ROADMAP.md lists a photo mode \u2014 no issue covers it.", "done_when": "The game has a photo mode.", "kind": "feature", "standard": ""},
    {"title": "A standard fix that names no standard", "problem": "p", "done_when": "d", "kind": "standard", "standard": ""},
    {"title": "Something else", "problem": "p", "done_when": "d", "kind": "wish"},
])


class Case(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.patch(producer, "DATA", self.root)
        self.patch(producer, "assistant", lambda: "tool")
        self.repo = os.path.join(self.root, "Beam")
        os.makedirs(self.repo)
        with open(os.path.join(self.repo, "DEFINITION_OF_DONE.md"), "w", encoding="utf-8") as f:
            f.write("Saves load.\n")
        self.patch(jobs, "github_slug", lambda repo: "orrerium-studios/" + os.path.basename(repo))
        self.patch(producer, "gh_json", lambda *words: [{"number": 3, "title": "Open work", "labels": [{"name": "do"}]}])
        self.prompts, self.opened = [], []

    def patch(self, owner, name, value):
        self.addCleanup(setattr, owner, name, getattr(owner, name))
        setattr(owner, name, value)

    def run_model(self, kind, text):
        self.prompts.append(text)
        return {"text": "Here they are:\n" + ANSWER, "run": "r1", "cost_usd": 0.5}

    def opener(self, repo, slug, gap):
        self.opened.append(gap)
        return 100 + len(self.opened)


class PlanCase(Case):
    def test_known_bad_each_gap_between_the_goal_and_the_open_issues_is_opened(self):
        # Known bad: on 2026-12-10 Artemis found no work on its own; the gaps were found only when JP asked (T6).
        done = planner.plan_one(self.repo, "orrerium-studios/Beam", self.run_model, self.opener)
        self.assertEqual([gap["kind"] for gap in self.opened], ["defect", "standard", "feature", "feature"])
        self.assertEqual([one["issue"] for one in done["opened"]], [101, 102, 103, 104])
        self.assertIn("Saves load.", self.prompts[0])
        self.assertIn("#3 Open work [do]", self.prompts[0])
        self.assertNotIn("\u2014", self.opened[2]["problem"])

    def test_a_defect_and_a_standard_fix_are_handed_off_and_the_rest_waits_for_jp(self):
        commands = [planner.command("orrerium-studios/Beam", gap["title"], "C:/b.md", gap) for gap in planner.gaps(ANSWER)]
        self.assertEqual(commands[0][-3:], ["--label", "bug", "--hand-off"])
        self.assertEqual(commands[1][-1], "--hand-off")
        self.assertEqual(commands[2][-1], "--propose")
        self.assertTrue(all(command[command.index("--found-by") + 1] == planner.FINDER for command in commands))

    def test_an_answer_with_no_json_or_naming_the_assistant_opens_nothing(self):
        self.assertEqual(planner.gaps("I found nothing to add."), [])
        self.assertEqual(planner.gaps(json.dumps([{"title": "Ask tool about it", "problem": "p", "done_when": "d", "kind": "defect"}])), [])

    def test_a_project_with_no_goal_record_is_passed_over_with_no_model_run(self):
        os.remove(os.path.join(self.repo, "DEFINITION_OF_DONE.md"))
        done = planner.plan_one(self.repo, "orrerium-studios/Beam", self.run_model, self.opener)
        self.assertEqual(done["did"], "passed over")
        self.assertEqual(self.prompts, [])

    def test_a_gap_that_cannot_be_opened_leaves_the_others_going(self):
        def opener(repo, slug, gap):
            if gap["kind"] == "defect":
                raise RuntimeError("GitHub refused")
            return self.opener(repo, slug, gap)
        done = planner.plan_one(self.repo, "orrerium-studios/Beam", self.run_model, opener)
        self.assertEqual(len(done["opened"]), 3)
        self.assertEqual(done["failed"][0]["title"], "The loader crashes on an empty save")

    def test_the_opened_issue_comes_from_the_open_steps_output(self):
        gap = planner.gaps(ANSWER)[0]
        seen = []
        number = planner.open_gap(self.repo, "orrerium-studios/Beam", gap, lambda words, cwd=None: seen.append(words) or (0, "Opened: #77 https://github.com/x/y/issues/77"))
        self.assertEqual(number, 77)
        with self.assertRaises(RuntimeError):
            planner.open_gap(self.repo, "orrerium-studios/Beam", gap, lambda words, cwd=None: (1, "Not opened: refused"))

    def test_each_issue_a_gap_opens_is_journaled_and_a_failure_too(self):
        # Issue 29: an issue the night's planning opened was journaled only in the plan entry written after its whole project, so a pass that ended early left it unrecorded.
        gap = planner.gaps(ANSWER)[0]
        planner.open_gap(self.repo, "orrerium-studios/Beam", gap, lambda words, cwd=None: (0, "Opened: #77 https://github.com/x/y/issues/77"))
        opened = producer.journal_tail(1)[0]
        self.assertEqual((opened["kind"], opened["repo"], opened["issue"], opened["gap"]), ("issue opened", "orrerium-studios/Beam", 77, "defect"))
        with self.assertRaises(RuntimeError):
            planner.open_gap(self.repo, "orrerium-studios/Beam", gap, lambda words, cwd=None: (1, "Not opened: refused"))
        failed = producer.journal_tail(1)[0]
        self.assertEqual((failed["kind"], failed["title"]), ("issue_open_failed", gap["title"]))
        self.assertIn("Not opened: refused", failed["error"])


class NightCase(Case):
    def test_planning_is_due_once_a_night_from_the_nightly_hour(self):
        hour = producer.CONFIG["nightly_hour"]
        before = datetime.datetime.now().astimezone().replace(hour=hour, minute=0, second=0, microsecond=0) - datetime.timedelta(minutes=30)
        after = before + datetime.timedelta(hours=1)
        self.assertTrue(planner.due({}, after))
        self.assertFalse(planner.due({"planned": after.isoformat()}, after + datetime.timedelta(minutes=5)))
        self.assertTrue(planner.due({"planned": (before - datetime.timedelta(days=1)).isoformat()}, before))

    def test_a_night_is_marked_first_and_every_project_journaled(self):
        moment = datetime.datetime.now().astimezone()
        done = planner.plan([self.repo, os.path.join(self.root, "Empty")], self.run_model, self.opener, moment)
        self.assertEqual(producer.load("planner", {})["planned"], moment.isoformat())
        self.assertEqual([one["repo"] for one in done], ["orrerium-studios/Beam", "orrerium-studios/Empty"])
        self.assertEqual([one["kind"] for one in producer.journal_tail(5)], ["plan", "plan"])
        self.assertIsNone(planner.start_if_due(moment))


if __name__ == "__main__":
    unittest.main()
