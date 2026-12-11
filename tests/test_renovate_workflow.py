import os
import re
import unittest

# Usage: py -3.13 tests/test_renovate_workflow.py
# The workflow renovate runs Renovate, and copier under it, with the runner's temp folder, a long path, as its temp folder (issue 141; ProjectTemplate issue 114):
# the account's default temp folder reached Node in its 8.3 short form, copier resolved it to its long form and copier update failed its subpath check.
# It reads the workflow as text, so it needs no YAML library.
HERE = os.path.dirname(os.path.abspath(__file__))
WORKFLOW = os.path.join(HERE, "..", ".github", "workflows", "renovate.yml")
ANSWERS = os.path.join(HERE, "..", ".copier-answers.yml")


def step(text, name):
    # The lines of the step named `name`, from its `- name:` line up to the next step or the end of the file; None when no step has that name.
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if re.fullmatch(rf"\s*- name: {re.escape(name)}\s*", line):
            indent = len(line) - len(line.lstrip())
            end = index + 1
            while end < len(lines) and not (lines[end].strip() and len(lines[end]) - len(lines[end].lstrip()) <= indent):
                end += 1
            return lines[index:end]
    return None


def env(lines):
    # The variables the `env:` block of a step's lines sets, as a dict of name and value.
    found = {}
    for index, line in enumerate(lines):
        if line.strip() == "env:":
            indent = len(line) - len(line.lstrip())
            for item in lines[index + 1:]:
                if item.strip() and len(item) - len(item.lstrip()) <= indent:
                    break
                match = re.fullmatch(r"\s*([A-Za-z_][A-Za-z0-9_]*):\s*(.*?)\s*", item)
                if match:
                    found[match.group(1)] = match.group(2)
    return found


class RenovateWorkflow(unittest.TestCase):
    def setUp(self):
        with open(WORKFLOW, encoding="utf-8") as handle:
            self.text = handle.read()

    def test_the_template_update_runs_with_the_runners_temp_folder(self):
        lines = step(self.text, "Template update")
        self.assertIsNotNone(lines, "renovate.yml has no step named Template update")
        variables = env(lines)
        for name in ("TEMP", "TMP"):
            self.assertEqual(variables.get(name), "${{ runner.temp }}", f"the step Template update leaves {name} to the account's default temp folder")

    def test_known_bad_a_step_that_leaves_the_temp_folder_to_the_account_fails(self):
        bad = re.sub(r"(?m)^\s*(TEMP|TMP): .*\n", "", self.text)
        self.assertNotIn("TEMP:", bad)
        variables = env(step(bad, "Template update"))
        self.assertNotIn("TEMP", variables)
        self.assertNotIn("TMP", variables)
        self.assertEqual(variables.get("RENOVATE_CONFIG_FILE"), ".github/renovate-global.json")

    def test_the_answers_file_holds_only_what_copier_writes(self):
        with open(ANSWERS, encoding="utf-8") as handle:
            lines = [line for line in handle.read().splitlines() if line.strip()]
        self.assertTrue(lines[0].startswith("# Written by Copier"), lines[0])
        for line in lines[1:]:
            self.assertRegex(line, r"^[A-Za-z_][A-Za-z0-9_]*: ", f"a line copier did not write: {line!r}")


if __name__ == "__main__":
    unittest.main()
