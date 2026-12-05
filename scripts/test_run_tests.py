"""Proves run_tests.py runs every test file git lists, in any folder, and fails the run when one fails.

Run from the repository root:
  python -I scripts/test_run_tests.py
"""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_tests

PASSING = "import sys\nsys.exit(0)\n"
FAILING = "import sys\nprint('the planted failure')\nsys.exit(1)\n"


class RunTests(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = holder.name
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)

    def write(self, rel, text):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)

    def run_all(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = run_tests.main(self.root)
        return code, out.getvalue()

    def test_a_file_in_a_nested_folder_is_run(self):
        self.write("scripts/test_top.py", PASSING)
        self.write("scripts/Tools/deep/test_nested.py", PASSING)
        code, text = self.run_all()
        self.assertEqual(code, 0, text)
        self.assertIn("PASS scripts/Tools/deep/test_nested.py", text)
        self.assertIn("TESTS | 2 passed, 0 failed", text)

    def test_a_failing_file_in_a_nested_folder_fails_the_run_with_its_output(self):
        self.write("scripts/test_top.py", PASSING)
        self.write("tools/test_broken.py", FAILING)
        code, text = self.run_all()
        self.assertEqual(code, 1, text)
        self.assertIn("FAIL tools/test_broken.py", text)
        self.assertIn("  the planted failure", text)
        self.assertIn("TESTS | 1 passed, 1 failed", text)

    def test_a_file_git_ignores_is_not_run(self):
        self.write(".gitignore", "build/\n")
        self.write("scripts/test_top.py", PASSING)
        self.write("build/test_copy.py", FAILING)
        code, text = self.run_all()
        self.assertEqual(code, 0, text)
        self.assertNotIn("build/test_copy.py", text)

    def test_a_file_not_named_as_a_test_is_not_run(self):
        self.write("scripts/test_top.py", PASSING)
        self.write("scripts/helper_test.py", FAILING)
        code, text = self.run_all()
        self.assertEqual(code, 0, text)

    def test_control_no_test_file_is_refused(self):
        self.write("scripts/tool.py", PASSING)
        code, text = self.run_all()
        self.assertEqual(code, 2, text)
        self.assertIn("REFUSED git lists no test_*.py file", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
