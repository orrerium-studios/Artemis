"""Tests that ProjectTemplate's scripts/stamp_version.py stamps Artemis's own build files (issues 112 and 116): scripts/stamp_version.json lists pyproject.toml and the window app's package.json and package-lock.json, a copy of the real files is stamped with a release's version, and the wheel pip builds from it carries that version. scripts/test_stamp_version.py is the template's suite and stays as the template ships it; these are the checks it lacks against the real files.
Run from the repository root:
  python -I tests/test_stamp_build_files.py
The wheel is built with the setuptools 61.0 or later this Python has, with no package index.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import stamp_version

BUILD_FILES = ["pyproject.toml", "app/package.json", "app/package-lock.json"]


class Settings(unittest.TestCase):
    def test_the_settings_list_the_3_files_the_release_builds_from(self):
        self.assertEqual(stamp_version.listed(), BUILD_FILES)

    def test_the_release_stamps_before_it_builds_the_wheel_and_the_window_app(self):
        with open(os.path.join(ROOT, ".github", "workflows", "release.yml"), encoding="utf-8") as handle:
            workflow = handle.read()
        stamp = workflow.find('python scripts/stamp_version.py "${TAG#v}"')
        self.assertNotEqual(stamp, -1, "release.yml does not run scripts/stamp_version.py with the tag's version")
        self.assertLess(stamp, workflow.find("python -m pip wheel"))
        self.assertLess(stamp, workflow.find("npm run build"))


class RealFiles(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        for rel in BUILD_FILES:
            os.makedirs(os.path.dirname(os.path.join(self.root, rel)), exist_ok=True)
            shutil.copyfile(os.path.join(ROOT, rel), os.path.join(self.root, rel))
        shutil.copytree(os.path.join(ROOT, "src"), os.path.join(self.root, "src"), ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"))

    def read(self, rel):
        with open(os.path.join(self.root, rel), encoding="utf-8") as handle:
            return handle.read()

    def test_each_build_file_carries_the_release_version(self):
        self.assertEqual(stamp_version.stamp(self.root, "9.8.7", stamp_version.listed()), [])
        self.assertRegex(self.read("pyproject.toml"), r'(?m)^version = "9\.8\.7"$')
        self.assertEqual(json.loads(self.read("app/package.json"))["version"], "9.8.7")
        lock = json.loads(self.read("app/package-lock.json"))
        self.assertEqual((lock["version"], lock["packages"][""]["version"]), ("9.8.7", "9.8.7"))

    def test_only_the_versions_of_artemis_itself_change(self):
        before = self.read("pyproject.toml")
        stamp_version.stamp(self.root, "9.8.7", stamp_version.listed())
        after = self.read("pyproject.toml")
        self.assertEqual(len(after.splitlines()), len(before.splitlines()))
        self.assertEqual([line for line in after.splitlines() if line not in before.splitlines()], ['version = "9.8.7"'])
        with open(os.path.join(ROOT, "app", "package-lock.json"), encoding="utf-8") as handle:
            electron = json.load(handle)["packages"]["node_modules/electron"]["version"]
        self.assertEqual(json.loads(self.read("app/package-lock.json"))["packages"]["node_modules/electron"]["version"], electron)

    def test_the_wheel_built_after_the_stamp_carries_the_release_version(self):
        self.assertEqual(stamp_version.stamp(self.root, "9.8.7", stamp_version.listed()), [])
        out = os.path.join(self.root, "dist")
        # Built with the setuptools this Python has and no package index, as the install test builds it (issue 199): with build isolation, each build
        # started 2 more Pythons, 1 of which fetched setuptools from the index, and in a full run the build backend's Python exited 0xC0000005 before
        # it wrote a line (issue 202). The environment is passed whole, so PYTHONFAULTHANDLER, when set, reaches the backend and prints its stack.
        done = subprocess.run([sys.executable, "-m", "pip", "wheel", "--disable-pip-version-check", "--quiet", "--no-deps", "--no-build-isolation", "--no-index", "--wheel-dir", out, self.root], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(any(re.match(r"artemis-9\.8\.7-", name) for name in os.listdir(out)), os.listdir(out))


if __name__ == "__main__":
    unittest.main()
