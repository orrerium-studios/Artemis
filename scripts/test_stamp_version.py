<<<<<<< before updating
"""Tests of scripts/stamp_version.py (issue 112): a copy of the repository's build files is stamped with a release's version, and the wheel pip builds from it carries that version.
Run from the repository root:
  python scripts/test_stamp_version.py
"""
import json
import os
import re
=======
"""Tests of scripts/stamp_version.py (ProjectTemplate issue 109): the files a build reads its version from are stamped with a release's version, and the wheel pip builds and installs from them carries that version.
Run from the repository root:
  python -I scripts/test_stamp_version.py
"""
import contextlib
import importlib.metadata
import io
import json
import os
>>>>>>> after updating
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
<<<<<<< before updating
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import stamp_version

=======
sys.path.insert(0, HERE)
import stamp_version

PYPROJECT = '[build-system]\nrequires = ["setuptools>=61.0"]\nbuild-backend = "setuptools.build_meta"\n\n[project]\nname = "stamp-demo"\nversion = "1.0.0"\n\n[tool.setuptools]\npackages = ["stamp_demo"]\n\n[tool.other]\nversion = "5.5.5"\n'
PACKAGE = {"name": "stamp-demo-app", "version": "1.0.0", "dependencies": {"left-pad": "1.3.0"}}
LOCK = {"name": "stamp-demo-app", "version": "1.0.0", "lockfileVersion": 3, "packages": {"": {"name": "stamp-demo-app", "version": "1.0.0"}, "node_modules/left-pad": {"version": "1.3.0"}}}

>>>>>>> after updating

class StampCase(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
<<<<<<< before updating
        for rel in ("pyproject.toml", "app/package.json", "app/package-lock.json"):
            os.makedirs(os.path.dirname(os.path.join(self.root, rel)), exist_ok=True)
            shutil.copyfile(os.path.join(ROOT, rel), os.path.join(self.root, rel))
        shutil.copytree(os.path.join(ROOT, "src"), os.path.join(self.root, "src"), ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"))

    def read(self, rel):
        with open(os.path.join(self.root, rel), encoding="utf-8") as handle:
            return handle.read()

    def test_each_build_file_carries_the_release_version(self):
        self.assertEqual(stamp_version.stamp(self.root, "9.8.7"), [])
=======
        self.write("pyproject.toml", PYPROJECT)
        self.write("app/package.json", json.dumps(PACKAGE, indent=2) + "\n")
        self.write("app/package-lock.json", json.dumps(LOCK, indent=2) + "\n")
        self.write("stamp_demo/__init__.py", "")

    def write(self, rel, text):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)

    def read(self, rel):
        with open(os.path.join(self.root, rel), encoding="utf-8", newline="") as handle:
            return handle.read()


class Stamp(StampCase):
    def test_each_listed_file_carries_the_release_version(self):
        self.assertEqual(stamp_version.stamp(self.root, "9.8.7", ["pyproject.toml", "app/package.json", "app/package-lock.json"]), [])
>>>>>>> after updating
        self.assertRegex(self.read("pyproject.toml"), r'(?m)^version = "9\.8\.7"$')
        self.assertEqual(json.loads(self.read("app/package.json"))["version"], "9.8.7")
        lock = json.loads(self.read("app/package-lock.json"))
        self.assertEqual((lock["version"], lock["packages"][""]["version"]), ("9.8.7", "9.8.7"))

<<<<<<< before updating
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

=======
    def test_only_the_version_of_the_project_table_changes(self):
        stamp_version.stamp(self.root, "9.8.7", ["pyproject.toml"])
        self.assertEqual(self.read("pyproject.toml"), PYPROJECT.replace('version = "1.0.0"', 'version = "9.8.7"'))
        self.assertIn('version = "5.5.5"', self.read("pyproject.toml"))

    def test_a_dependency_in_the_lock_keeps_its_version(self):
        stamp_version.stamp(self.root, "9.8.7", ["app/package.json", "app/package-lock.json"])
        self.assertEqual(json.loads(self.read("app/package-lock.json"))["packages"]["node_modules/left-pad"]["version"], "1.3.0")
        self.assertEqual(json.loads(self.read("app/package.json"))["dependencies"], {"left-pad": "1.3.0"})

    def test_a_file_with_windows_line_ends_is_stamped(self):
        self.write("pyproject.toml", PYPROJECT.replace("\n", "\r\n"))
        self.assertEqual(stamp_version.stamp(self.root, "9.8.7", ["pyproject.toml"]), [])
        self.assertIn('version = "9.8.7"\r\n', self.read("pyproject.toml"))

    def test_known_bad_a_pyproject_with_no_project_version_is_not_stamped(self):
        self.write("pyproject.toml", '[project]\nname = "stamp-demo"\ndynamic = ["version"]\n\n[tool.other]\nversion = "1.0.0"\n')
        self.assertEqual(stamp_version.stamp(self.root, "9.8.7", ["pyproject.toml"]), ["pyproject.toml holds no version to stamp"])
        self.assertIn('version = "1.0.0"', self.read("pyproject.toml"))

    def test_known_bad_a_missing_file_stops_every_stamp(self):
        problems = stamp_version.stamp(self.root, "9.8.7", ["pyproject.toml", "app/missing/package.json"])
        self.assertEqual(problems, ["app/missing/package.json is missing"])
        self.assertEqual(self.read("pyproject.toml"), PYPROJECT)

    def test_known_bad_a_file_of_no_known_kind_is_named(self):
        self.write("setup.cfg", "[metadata]\nversion = 1.0.0\n")
        problems = stamp_version.stamp(self.root, "9.8.7", ["setup.cfg"])
        self.assertEqual(len(problems), 1)
        self.assertTrue(problems[0].startswith("setup.cfg is of no kind"), problems)

    def test_known_bad_a_package_with_no_version_or_no_json_is_named(self):
        self.write("app/package.json", "{\"name\": \"stamp-demo-app\"}\n")
        self.write("app/package-lock.json", "not json\n")
        problems = stamp_version.stamp(self.root, "9.8.7", ["app/package.json", "app/package-lock.json"])
        self.assertEqual(problems[0], "app/package.json holds no version to stamp")
        self.assertTrue(problems[1].startswith("app/package-lock.json is not valid JSON"), problems)

    def test_known_bad_an_empty_list_stamps_nothing_and_says_so(self):
        self.assertEqual(stamp_version.stamp(self.root, "9.8.7", []), ["scripts/stamp_version.json lists no file under `files`"])


class Command(StampCase):
    def run_main(self, args, files):
        settings = os.path.join(self.root, "stamp_version.json")
        with open(settings, "w", encoding="utf-8") as handle:
            json.dump({"files": files}, handle)
        with contextlib.redirect_stdout(io.StringIO()):
            stamp_version.main(args, root=self.root, settings=settings)

    def test_the_command_stamps_the_files_its_settings_list(self):
        self.run_main(["2.3.4"], ["pyproject.toml", "app/package.json"])
        self.assertRegex(self.read("pyproject.toml"), r'(?m)^version = "2\.3\.4"$')
        self.assertEqual(json.loads(self.read("app/package.json"))["version"], "2.3.4")
        self.assertEqual(json.loads(self.read("app/package-lock.json"))["version"], "1.0.0")

    def test_the_command_exits_1_when_a_file_cannot_be_stamped(self):
        with self.assertRaises(SystemExit) as raised:
            self.run_main(["2.3.4"], ["pyproject.toml", "missing/pyproject.toml"])
        self.assertEqual(raised.exception.code, 1)
        self.assertEqual(self.read("pyproject.toml"), PYPROJECT)

    def test_the_command_refuses_a_version_that_is_not_x_y_z(self):
        done = subprocess.run([sys.executable, "-I", os.path.join(HERE, "stamp_version.py"), "v2.2.0"], capture_output=True, text=True)
        self.assertEqual(done.returncode, 1)
        self.assertIn("Usage", done.stderr)

    def test_the_settings_the_template_ships_list_pyproject(self):
        self.assertEqual(stamp_version.listed(), ["pyproject.toml"])


class Wheel(StampCase):
    def test_the_wheel_built_after_the_stamp_installs_at_the_release_version(self):
        self.assertEqual(stamp_version.stamp(self.root, "9.8.7", ["pyproject.toml"]), [])
        out, target = os.path.join(self.root, "dist"), os.path.join(self.root, "installed")
        built = subprocess.run([sys.executable, "-m", "pip", "wheel", "--disable-pip-version-check", "--quiet", "--no-deps", "--wheel-dir", out, self.root], capture_output=True, text=True)
        self.assertEqual(built.returncode, 0, built.stderr)
        wheels = os.listdir(out)
        self.assertEqual([name.split("-")[:2] for name in wheels], [["stamp_demo", "9.8.7"]], wheels)
        installed = subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--quiet", "--no-deps", "--no-index", "--target", target, os.path.join(out, wheels[0])], capture_output=True, text=True)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        self.assertEqual([dist.version for dist in importlib.metadata.distributions(path=[target])], ["9.8.7"])

>>>>>>> after updating

if __name__ == "__main__":
    unittest.main()
