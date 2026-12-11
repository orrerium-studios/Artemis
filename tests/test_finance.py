import datetime
import os
import shutil
import sys
import tempfile
import unittest

# Usage: py -3.13 tests/test_finance.py
# The finance domain's spend (issue 77): each day whose spend is higher than the median of the 7 days before it names the runs that made it,
# their kind and their cause, and no cap is built (StudioPolicy docs/DECISIONS.md:68).
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from artemis import finance

TODAY = datetime.date(2026, 12, 11)


def run(id_, day, cost, kind="chat"):
    return {"id": id_, "at": f"{day}T10:00:00+00:00", "kind": kind, "cost_usd": cost}


class Spend(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        os.makedirs(os.path.join(self.folder, "r-big"))
        with open(os.path.join(self.folder, "r-big", "prompt.md"), "w", encoding="utf-8") as prompt:
            prompt.write("JP asks you, through your page:   Where does Beam stand?\n\nAnswer him as his associate producer.")
        # 1 dollar a day for the 13 days before, then 15 dollars on the day.
        self.runs = [run(f"r-{n}", (TODAY - datetime.timedelta(days=n)).isoformat(), 1.0) for n in range(1, 14)] + [run("r-big", TODAY.isoformat(), 14.0), run("r-small", TODAY.isoformat(), 1.0, "report")]

    def test_a_day_above_the_median_names_its_runs_kinds_and_causes_costliest_first(self):
        days = finance.high_days(self.runs, TODAY, self.folder)
        self.assertEqual([(day["day"], day["total"], day["median"]) for day in days], [("2026-12-11", 15.0, 1.0)])
        self.assertEqual([(one["id"], one["kind"]) for one in days[0]["runs"]], [("r-big", "chat"), ("r-small", "report")])
        self.assertEqual(days[0]["runs"][0]["cause"], "chat: JP asks you, through your page: Where does Beam stand? Answer him as his associate producer.")
        self.assertEqual(days[0]["runs"][1]["cause"], "report: its prompt is not kept")
        self.assertEqual(finance.problems(days), [])
        line = finance.lines(days)[0]
        self.assertTrue(line.startswith("- **Spend above the median:** 2026-12-11: $15.00 against a median of $1.00 over the 7 days before, made by r-big (chat, $14.00): chat: JP asks you"), line)

    def test_known_bad_a_day_above_the_median_with_no_cause_fails(self):
        days = finance.high_days(self.runs, TODAY, self.folder)
        days[0]["runs"][0]["cause"] = ""
        self.assertEqual(finance.problems(days), ["2026-12-11: run r-big has no cause"])
        self.assertEqual(finance.problems([{"day": "2026-12-10", "total": 3.0, "median": 1.0, "runs": []}]), ["2026-12-10 is above the median with no run named"])

    def test_steady_spend_names_no_day(self):
        steady = [run(f"r-{n}", (TODAY - datetime.timedelta(days=n)).isoformat(), 1.0) for n in range(0, 14)]
        self.assertEqual(finance.high_days(steady, TODAY, self.folder), [])
        self.assertEqual(finance.lines([]), ["- **Spend:** no day of the last 7 spent more than the median of the 7 days before it (runs table)."])


if __name__ == "__main__":
    unittest.main()
