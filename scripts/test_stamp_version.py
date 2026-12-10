"""Tests of scripts/stamp_version.py (issue 112): a copy of the repository's build files is stamped with a release's version, and the wheel pip builds from it carries that version.
Run from the repository root:
  python scripts/test_stamp_version.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import stamp_version


class StampCase(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        for rel in ("pyproject.toml", "app/package.json", "app/package-lock.json"):
            os.makedirs(os.path.dirname(os.path.join(self.root, rel)), exist_ok=True)
            shutil.copyfile(os.path.join(ROOT, rel), os.path.join(self.root, rel))
        shutil.copytree(os.path.join(ROOT, "src"), os.path.join(self.root, "src"), ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"))

    def read(self, rel):
        with open(os.path.join(self.root, rel), encoding="utf-8") as handle:
            return handle.read()

    def test_each_build_file_carries_the_release_version(self):
        self.assertEqual(stamp_version.stamp(self.root, "9.8.7"), [])
        self.assertRegex(self.read("pyproject.toml"), r'(?m)^version = "9\.8\.7"$')
        self.assertEqual(json.loads(self.read("app/package.json"))["version"], "9.8.7")
        lock = json.loads(self.read("app/package-lock.json"))
        self.assertEqual((lock["version"], lock["packages"][""]["version"]), ("9.8.7", "9.8.7"))

    def test_only_the_project_table_version_changes(self):
        before = self.read("pyproject.toml")
        stamp_version.stamp(self.root, "9.8.7")
        after = self.read("pyproject.toml")
        self.assertEqual(len(after.splitlines()), len(before.splitlines()))
        self.assertEqual([line for line in after.splitlines() if line not in before.splitlines()], ['version = "9.8.7"'])
        with open(os.path.join(ROOT, "app/package-lock.json"), encoding="utf-8") as handle:
            electron = json.load(handle)["packages"]["node_modules/electron"]["version"]
        self.assertEqual(json.loads(self.read("app/package-lock.json"))["packages"]["node_modules/electron"]["version"], electron)

    def test_the_wheel_built_after_the_stamp_carries_the_release_version(self):
        stamp_version.stamp(self.root, "9.8.7")
        out = os.path.join(self.root, "dist")
        done = subprocess.run([sys.executable, "-m", "pip", "wheel", "--disable-pip-version-check", "--quiet", "--no-deps", "--wheel-dir", out, self.root], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(any(re.match(r"artemis-9\.8\.7-", name) for name in os.listdir(out)), os.listdir(out))

    def test_known_bad_a_pyproject_with_no_project_version_is_not_stamped(self):
        with open(os.path.join(self.root, "pyproject.toml"), "w", encoding="utf-8") as handle:
            handle.write('[project]\nname = "artemis"\n\n[tool.other]\nversion = "1.0.0"\n')
        self.assertEqual(stamp_version.stamp(self.root, "9.8.7"), ["pyproject.toml holds no version to stamp"])
        self.assertIn('version = "1.0.0"', self.read("pyproject.toml"))

    def test_the_command_refuses_a_version_that_is_not_x_y_z(self):
        done = subprocess.run([sys.executable, os.path.join(HERE, "stamp_version.py"), "v2.2.0"], capture_output=True, text=True)
        self.assertEqual(done.returncode, 1)
        self.assertIn("Usage", done.stderr)


if __name__ == "__main__":
    unittest.main()
