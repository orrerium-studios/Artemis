import copy
import datetime
import json
import os
import sys
import unittest

# Usage: py -3.13 tests/test_distribution.py
# The distribution plans of the marketing and distribution domain (issue 92): each product has a plan, ProtoZoa first; a public step is never
# done before JP approves it (docs/DECISIONS.md:32); the morning report names each slipped step, each public step waiting for JP and each
# step with no date.
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
sys.path.insert(0, os.path.join(ROOT, "src"))
from artemis import distribution

with open(os.path.join(ROOT, distribution.PLANS), encoding="utf-8") as source:
    PLANS = json.load(source)
DAY = datetime.date(2026, 12, 11)


def plan(**step):
    base = {"id": "p-1", "step": "The store page", "record": "Beam ROADMAP.md:21", "public": True, "due": None, "approved": None, "done": None}
    return {"products": [{"product": "Beam", "repository": "orrerium-studios/Beam", "steps": [dict(base, **step)]}]}


class Plans(unittest.TestCase):
    def test_the_plans_hold_and_protozoa_comes_first(self):
        self.assertEqual(distribution.problems(PLANS), [])
        self.assertEqual([product["product"] for product in PLANS["products"]][:1], ["ProtoZoa"])
        self.assertTrue(all(product["steps"] for product in PLANS["products"]))

    def test_known_bad_a_public_step_done_with_no_approval_fails(self):
        self.assertEqual(distribution.problems(plan(done="Beam pull request 9")), ["Beam p-1 is a public step done with no approval from JP"])
        self.assertEqual(distribution.problems(plan(done="Beam pull request 9", approved="Artemis docs/DECISIONS.md:50")), [])

    def test_known_bad_a_date_or_an_approval_out_of_its_form_fails(self):
        self.assertIn("Beam p-1 has the date '21 December', not YYYY-MM-DD", distribution.problems(plan(due="21 December")))
        self.assertIn("Beam p-1 is approved by 'yes', which names no decision log row", distribution.problems(plan(approved="yes")))

    def test_a_step_past_its_date_is_slipped_and_a_public_one_waits_for_jp(self):
        lines = distribution.lines(plan(due="2026-12-10"), DAY)
        self.assertTrue(lines[0].startswith("- **Slipped:** Beam: The store page, due 2026-12-10, not done (distribution/plans.json, p-1; Beam ROADMAP.md:21)."), lines)
        self.assertTrue(lines[1].startswith("- **Waits for JP:** Beam: The store page is public"), lines)

    def test_a_step_with_no_date_is_named_and_a_done_one_is_not(self):
        self.assertIn("- **Undated:** Beam: The store page has no date yet (distribution/plans.json, p-1; Beam ROADMAP.md:21).", distribution.lines(plan(), DAY))
        done = plan(done="Beam pull request 9", approved="Artemis docs/DECISIONS.md:50", due="2026-12-01")
        self.assertEqual(distribution.lines(done, DAY), ["- **Slipped:** nothing (distribution/plans.json)."])

    def test_each_step_of_the_plans_names_a_record_that_holds_a_line(self):
        for product in PLANS["products"]:
            for step in product["steps"]:
                self.assertRegex(step["record"], r"^\S+ \S+:\d+$")


if __name__ == "__main__":
    unittest.main()
