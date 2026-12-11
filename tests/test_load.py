"""Tests of the processors' load as the supervisor reads it (issue 245): the average over the last 60 seconds, and the record made when it stays
at or over the target for 5 minutes.

Run from the repository root:
  python -I -B tests/test_load.py
"""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from artemis import load, producer  # noqa: E402


class Case(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(setattr, producer, "DATA", producer.DATA)
        producer.DATA = self.root
        # The processors' times as Windows counts them: every second adds 100 units of total time, and self.use of them is not idle.
        self.at, self.idle, self.total, self.use, self.journal = 0.0, 0, 0, 0, []
        self.meter = load.Meter(lambda: (self.idle, self.total), lambda: self.at, self.journal.extend)

    def run_for(self, seconds, use):
        # The processors run at `use` percent for the seconds given, read once every cpu_sample_seconds; returns the last average.
        value = None
        for _ in range(int(seconds / load.SPEC["cpu_sample_seconds"])):
            self.at += load.SPEC["cpu_sample_seconds"]
            self.total += 100 * load.SPEC["cpu_sample_seconds"]
            self.idle += (100 - use) * load.SPEC["cpu_sample_seconds"]
            value = self.meter.sample()
        return value

    def kinds(self):
        return [one["kind"] for one in self.journal]


class AverageCase(Case):
    def test_there_is_no_average_before_2_readings(self):
        self.assertIsNone(self.meter.average())
        self.assertIsNone(self.meter.sample())
        self.assertEqual(self.run_for(5, 40), 40)

    def test_known_bad_the_average_is_over_the_last_60_seconds_and_not_the_last_second(self):
        # Known bad (issue 245): the load was 1 second of the processors, so 1 quiet second between 2 test runs let a session start at 100%.
        self.meter.sample()
        self.run_for(55, 100)
        self.assertEqual(self.run_for(5, 0), 92)
        # 30 seconds at 100% and 30 at 20% average 60%.
        self.run_for(300, 100)
        self.assertEqual(self.run_for(30, 20), 60)

    def test_readings_older_than_60_seconds_leave_the_average(self):
        self.meter.sample()
        self.run_for(120, 100)
        self.assertEqual(self.run_for(60, 10), 10)
        self.assertEqual(self.run_for(30, 100), 55)
        # The readings kept span the 60 seconds and no more.
        kept = [at for at, _ in self.meter.samples]
        self.assertEqual((kept[-1] - kept[0], len(kept)), (60, 60 // load.SPEC["cpu_sample_seconds"] + 1))

    def test_a_reading_windows_cannot_give_is_passed_over(self):
        def broken():
            raise OSError("GetSystemTimes failed")
        self.meter.reader = broken
        self.assertIsNone(self.meter.sample())
        self.assertEqual(len(self.meter.samples), 0)

    def test_cpu_load_is_the_average_once_2_readings_are_kept(self):
        self.addCleanup(setattr, load, "METER", load.METER)
        self.addCleanup(setattr, load, "start", load.start)
        load.METER, load.start = self.meter, lambda: None
        self.meter.sample()
        self.run_for(60, 83)
        self.assertEqual(load.cpu_load(), 83)


class OverCase(Case):
    def test_5_minutes_at_or_over_the_target_are_journaled_once_and_shown_in_the_status_line(self):
        self.addCleanup(setattr, load, "METER", load.METER)
        load.METER = self.meter
        self.meter.sample()
        # The first average at or over the target comes 5 seconds in, and the 5 minutes count from it.
        self.run_for(300, 96)
        self.assertEqual((self.journal, load.status()), ([], ""))
        self.run_for(5, 96)
        self.assertEqual(self.kinds(), ["processors over target"])
        self.assertEqual({key: self.journal[0][key] for key in ("percent", "target", "minutes")}, {"percent": 96, "target": 70, "minutes": 5})
        self.assertEqual(load.status(), "Processors: 96% in use over the last 60 seconds, at or over the 70% target for 5 minutes, so Artemis starts and resumes no session.")
        # It is journaled once however long it lasts, and the status line counts the minutes.
        self.run_for(240, 100)
        self.assertEqual(self.kinds(), ["processors over target"])
        self.assertEqual(load.status(), "Processors: 100% in use over the last 60 seconds, at or over the 70% target for 9 minutes, so Artemis starts and resumes no session.")
        # Under the target again: journaled once, and the status line is clear.
        self.run_for(60, 10)
        self.assertEqual(self.kinds(), ["processors over target", "processors under target"])
        self.assertEqual(load.status(), "")
        self.run_for(600, 10)
        self.assertEqual(len(self.journal), 2)

    def test_a_dip_under_the_target_starts_the_5_minutes_again(self):
        self.meter.sample()
        self.run_for(240, 90)
        self.run_for(90, 10)
        self.run_for(240, 90)
        self.assertEqual(self.journal, [])
        self.run_for(120, 90)
        self.assertEqual(self.kinds(), ["processors over target"])

    def test_the_page_shows_it_in_its_status_line(self):
        self.addCleanup(setattr, load, "METER", load.METER)
        load.METER = self.meter
        self.assertEqual(producer.view()["meta"], "Today: 0 runs, 0 US dollars.")
        self.meter.sample()
        self.run_for(305, 96)
        self.assertEqual(producer.view()["meta"], "Today: 0 runs, 0 US dollars. Processors: 96% in use over the last 60 seconds, at or over the 70% target for 5 minutes, so Artemis starts and resumes no session.")


if __name__ == "__main__":
    unittest.main()
