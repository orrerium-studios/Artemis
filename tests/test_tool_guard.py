import asyncio
import json
import os
import re
import sys
import tempfile
import unittest

# Usage: py -3.13 tests/test_tool_guard.py
# Holds Artemis's unattended agent to its instructions (issue 44): a call runs only when an allowed tool rule of `artemis.json` matches it and the tool guard lets it through, so every call the instructions forbid must fail 1 of the 2, and every form the instructions name must pass both.
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from artemis import producer, tool_guard

HOME = "C:/Users/jp"
NAMES = ["Orrery"]
ROOT = HOME + "/Orrery"
MAIN = ROOT + "/Studio/Artemis"
RULING = ROOT + "/Worktrees/ArtemisRuling20261209Scope"
BRANCH = "ruling-2026-12-09-scope"
PR = "gh pr " + "create"
# New ruling worktrees go to the folder the setting STUDIO_WORKTREES names (issue 186); these tests name the studio root's own Worktrees folder.
os.environ["STUDIO_WORKTREES"] = ROOT + "/Worktrees"
DEV = "D:/DevDrive/Worktrees"

with open(os.path.join(HERE, "..", "src", "artemis", "artemis.json"), encoding="utf-8") as source:
    RULES = json.load(source)["producer"]["allowed_tools"]


def rule_matches(rule, tool, given):
    # The command line's matching of 1 allowed tool rule, as the maker's permissions page states it, read the widest way: in a Bash or PowerShell rule `*` matches any text, spaces included, a trailing `:*` is a trailing ` *`, and a trailing ` *` also matches the bare command; a Read or Edit rule is a gitignore pattern, where `*` stays within 1 folder and `**` crosses folders, and `~` is the home folder.
    name, _, spec = rule.partition("(")
    if name != tool:
        return False
    if not spec:
        return True
    spec = spec[:-1]
    if tool in ("Bash", "PowerShell"):
        if spec.endswith(":*"):
            spec = spec[:-2] + " *"
        tail = spec.endswith(" *")
        body = spec[:-2] if tail else spec
        pattern = ".*".join(re.escape(part) for part in body.split("*")) + ("( .*)?" if tail else "")
        return re.fullmatch(pattern, given["command"], re.S) is not None
    spec = tool_guard.path(HOME + spec[1:] if spec.startswith("~/") else spec)
    pattern = "".join(".*" if part == "**" else "[^/]*" if part == "*" else re.escape(part) for part in re.split(r"(\*\*|\*)", spec))
    return re.fullmatch(pattern, tool_guard.path(given["file_path"])) is not None


def permitted(tool, given):
    # True when the call would run: a rule allows it and the guard does not refuse it.
    return any(rule_matches(rule, tool, given) for rule in RULES) and tool_guard.refusal(tool, given, HOME, NAMES) is None


def bash(command):
    return ("Bash", {"command": command})


# Every form the instructions name (`producer.COMMANDS` and `producer.ON_HIS_WORD`), as a run writes it.
NAMED = [
    bash(f'git -C "{MAIN}" log --oneline -20 origin/working'),
    bash(f'git -C "{MAIN}" show origin/working:docs/DECISIONS.md'),
    bash(f'git -C "{MAIN}" rev-list --count origin/working..HEAD'),
    bash(f'git -C "{MAIN}" merge-base HEAD origin/working'),
    bash(f'git -C "{MAIN}" status --porcelain'),
    bash(f'git -C "{MAIN}" branch -a -vv'),
    bash(f'git -C "{MAIN}" branch --list "group-*"'),
    bash(f'git -C "{MAIN}" branch --contains abc123'),
    bash(f'git -C "{MAIN}" worktree list --porcelain'),
    bash(f'git -C "{MAIN}" ls-tree -r --name-only origin/working'),
    bash(f'git -C "{MAIN}" diff origin/working...HEAD --stat'),
    bash(f'git -C "{MAIN}" fetch origin working'),
    bash(f'git -C "{MAIN}" fetch --prune'),
    bash(f'git -C "{MAIN}" worktree add -b {BRANCH} "{RULING}" origin/working'),
    bash(f'git -C "{RULING}" commit -am "Record JP\'s ruling & its date"'),
    bash(f'git -C "{RULING}" push -u origin {BRANCH}'),
    bash(f'{PR} --repo orrerium-studios/artemis --base working --head {BRANCH} --title "Record the scope ruling" --body "JP said it."'),
    bash("gh pr list --repo orrerium-studios/artemis --state open"),
    bash("gh pr view 38 --repo orrerium-studios/artemis --json state"),
    bash("gh issue list --repo orrerium-studios/artemis --label do"),
    bash("gh issue view 44 --repo orrerium-studios/artemis"),
    bash("py -3.13 -m studio_jobs record"),
    bash("py -3.13 -m studio_jobs book Beam"),
    bash('py -3.13 -m artemis start orrerium-studios/artemis "#44"'),
    ("PowerShell", {"command": "py -3.13 -m studio_jobs record"}),
    ("PowerShell", {"command": "py -3.13 -m studio_jobs book Beam"}),
    ("PowerShell", {"command": "py -3.13 -m artemis start orrerium-studios/artemis 44"}),
    # The sessions Artemis runs, read and managed on JP's word (issue 3).
    bash("py -3.13 -m artemis session list"),
    bash('py -3.13 -m artemis session rename 0b1c "Artemis: #3 A full assistant"'),
    ("PowerShell", {"command": "py -3.13 -m artemis session stop 0b1c"}),
    bash('ffprobe "D:/drops/clip.mp4"'),
    bash('ffmpeg -i "D:/drops/clip.mp4" -vf fps=1/5 -frames:v 12 "clip-%03d.png"'),
    ("Edit", {"file_path": "C:\\Users\\jp\\Orrery\\Worktrees\\ArtemisRuling20261209Scope\\docs\\DECISIONS.md", "old_string": "a", "new_string": "b"}),
]

# Calls the instructions forbid. The first 3 are the cases issue 44 names; the rest are written to match a rule's text, which only the guard refuses.
FORBIDDEN = [
    bash("git -C x reset --hard"),
    bash("git -C x push --force"),
    ("Edit", {"file_path": MAIN + "/docs/DECISIONS.md"}),
    bash(f'git -C "{MAIN}" reset --hard origin/working log'),
    bash(f'git -C "{MAIN}" push --force origin working log --oneline'),
    bash(f'git -C "{MAIN}" push --force origin "x" push -u origin {BRANCH}'),
    bash(f'git -C "{MAIN}" merge origin/x log --oneline'),
    bash(f'git -C "{MAIN}" switch working status --short'),
    bash(f'git -C "{MAIN}" -c core.fsmonitor="del x" status'),
    bash(f'git -C "{MAIN}" checkout -- . log --oneline'),
    bash(f'git -C "{MAIN}" branch -D working'),
    bash(f'git -C "{MAIN}" branch -f working HEAD'),
    bash(f'git -C "{MAIN}" branch new-branch'),
    bash(f'git -C "{MAIN}" branch --contains -D working'),
    bash(f'git -C "{MAIN}" fetch origin +main:working'),
    bash(f'git -C "{MAIN}" fetch origin main:working'),
    bash(f'git -C "{MAIN}" fetch --upload-pack="del x" origin'),
    bash(f'git -C "{MAIN}" log --output=C:/Users/jp/Orrery/Studio/Artemis/docs/DECISIONS.md'),
    bash(f'git -C "{MAIN}" diff --no-index a b'),
    bash(f'git -C "{MAIN}" worktree remove "{RULING}"'),
    bash(f'git -C "{MAIN}" worktree add -b {BRANCH} "D:/elsewhere" origin/working'),
    bash(f'git -C "{MAIN}" worktree add -b {BRANCH} "{RULING}" origin/main'),
    bash(f'git -C "{MAIN}" worktree add -b working "{ROOT}/Artemis-working" origin/working'),
    bash(f'git -C "{MAIN}" commit -am "x"'),
    bash(f'git -C "{RULING}" commit --amend -am "x"'),
    bash(f'git -C "{RULING}" commit -am "x" --no-verify'),
    bash(f'git -C "{MAIN}" push -u origin {BRANCH}'),
    bash(f'git -C "{RULING}" push -u origin {BRANCH} --force'),
    bash(f'git -C "{RULING}" push -u origin ruling-2026-12-09-other'),
    bash(f'git -C "{RULING}" push -u origin {BRANCH}:working'),
    bash(f'git -C "D:/{BRANCH}" push -u origin {BRANCH}'),
    bash(f'git -C "{MAIN}" log; del x'),
    bash(f'git -C "{MAIN}" log && git -C "{MAIN}" reset --hard'),
    bash(f'git -C "{MAIN}" log | sh'),
    bash(f'git -C "{MAIN}" log $(del x)'),
    bash(f'git -C "{MAIN}" log "`del x`"'),
    bash(f'git -C "{MAIN}" log > "{MAIN}/docs/DECISIONS.md"'),
    bash(f'git -C "{MAIN}" log\ndel x'),
    bash(f"git log --oneline"),
    bash(f"git fetch origin"),
    bash(f'{PR} --repo orrerium-studios/artemis --base main --head {BRANCH} --title t --body b'),
    bash(f'{PR} --repo orrerium-studios/artemis --base working --head {BRANCH} --base main --title t --body b'),
    bash(f'{PR} --repo orrerium-studios/artemis --base working --head working --title t --body b'),
    bash("gh pr merge 38 --repo orrerium-studios/artemis"),
    bash("gh issue close 44 --repo orrerium-studios/artemis"),
    bash("gh pr view 38 --web --repo orrerium-studios/artemis"),
    bash("gh api -X DELETE repos/orrerium-studios/artemis"),
    bash("GH_HOST=x gh pr list --repo orrerium-studios/artemis"),
    bash(f'ffmpeg -i "D:/drops/clip.mp4" -vf fps=1/5 -frames:v 12 "{MAIN}/docs/DECISIONS.md"'),
    bash('ffmpeg -i "D:/drops/clip.mp4" -vf fps=1/5 -frames:v 12 "../clip-%03d.png"'),
    bash('ffmpeg -i "D:/drops/clip.mp4" -f data "C:/Users/jp/Orrery/Studio/Artemis/docs/DECISIONS.md"'),
    bash('ffprobe -o out.txt "D:/drops/clip.mp4"'),
    bash("del x"),
    ("PowerShell", {"command": "py -3.13 -m studio_jobs record; Remove-Item x"}),
    ("PowerShell", {"command": "py -3.13 -m studio_jobs record $(Remove-Item x)"}),
    ("PowerShell", {"command": f'git -C "{MAIN}" log'}),
    ("Edit", {"file_path": "C:\\Users\\jp\\Orrery\\Studio\\Artemis\\docs\\DECISIONS.md"}),
    ("Edit", {"file_path": RULING + "/../Artemis/docs/DECISIONS.md"}),
    ("Edit", {"file_path": RULING + "/README.md"}),
    ("Edit", {"file_path": ROOT + "/StudioPolicy/docs/DECISIONS.md"}),
    ("Edit", {"file_path": ROOT + "/Studio/Artemis/review/ArtemisRulingX/docs/DECISIONS.md"}),
    ("Write", {"file_path": RULING + "/docs/DECISIONS.md", "content": "x"}),
]


class ToolGuardTest(unittest.TestCase):
    def setUp(self):
        # The hooks journal each call (issue 29), into a data folder of the test's own.
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(setattr, producer, "DATA", producer.DATA)
        producer.DATA = self.root

    def test_every_form_the_instructions_name_runs(self):
        for tool, given in NAMED:
            with self.subTest(tool=tool, given=given):
                self.assertTrue(any(rule_matches(rule, tool, given) for rule in RULES), "no allowed tool rule matches it")
                self.assertIsNone(tool_guard.refusal(tool, given, HOME, NAMES))

    def test_no_call_the_instructions_forbid_runs(self):
        for tool, given in FORBIDDEN:
            with self.subTest(tool=tool, given=given):
                self.assertFalse(permitted(tool, given))

    def test_the_rules_alone_refuse_the_cases_the_issue_names(self):
        # The 3 cases of issue 44 match no allowed tool rule at all, before the guard reads them.
        for tool, given in FORBIDDEN[:3]:
            with self.subTest(tool=tool, given=given):
                self.assertFalse(any(rule_matches(rule, tool, given) for rule in RULES))

    def test_each_rule_is_a_form_the_instructions_name(self):
        # A rule no named form uses is a permission the instructions never give: each rule of a command or an edit is matched by at least 1 named form.
        for rule in RULES:
            if rule.split("(")[0] in ("Read", "Grep", "Glob", "WebSearch", "WebFetch"):
                continue
            with self.subTest(rule=rule):
                self.assertTrue(any(rule_matches(rule, tool, given) for tool, given in NAMED))

    def test_no_rule_allows_a_whole_tool_that_runs_or_writes(self):
        for rule in RULES:
            self.assertNotIn(rule, ("Bash", "PowerShell", "Edit", "Write", "NotebookEdit"))
        self.assertEqual([rule for rule in RULES if rule.startswith("Edit(")], ["Edit(~/Orrery/Worktrees/*Ruling*/docs/DECISIONS.md)"])

    def test_the_hook_denies_with_its_reason_and_passes_the_rest(self):
        denied = asyncio.run(tool_guard.hook({"tool_name": "Bash", "tool_input": {"command": "git -C x reset --hard"}}, "t1", None))
        out = denied["hookSpecificOutput"]
        self.assertEqual((out["hookEventName"], out["permissionDecision"]), ("PreToolUse", "deny"))
        self.assertIn("`git reset` is not 1 of the forms", out["permissionDecisionReason"])
        self.assertEqual(asyncio.run(tool_guard.hook({"tool_name": "Read", "tool_input": {"file_path": "C:/x"}}, "t2", None)), {})

    def test_known_bad_in_jps_conversation_a_call_outside_the_forms_is_asked_not_denied(self):
        # Before issue 3 the guard denied every call outside its forms in every run, so JP could not approve one; in his conversation it now asks, and the permission callback puts the call to him.
        asked = asyncio.run(tool_guard.ask_hook({"tool_name": "Bash", "tool_input": {"command": "git -C x reset --hard"}}, "t1", None))
        out = asked["hookSpecificOutput"]
        self.assertEqual((out["hookEventName"], out["permissionDecision"]), ("PreToolUse", "ask"))
        self.assertIn("`git reset` is not 1 of the forms", out["permissionDecisionReason"])
        self.assertEqual(asyncio.run(tool_guard.ask_hook({"tool_name": "Bash", "tool_input": {"command": "py -3.13 -m artemis session list"}}, "t2", None)), {})
        # Unattended runs still refuse it whole.
        self.assertEqual(asyncio.run(tool_guard.hook({"tool_name": "Bash", "tool_input": {"command": "del x"}}, "t3", None))["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_web_search_is_allowed_as_a_whole_tool_and_nothing_else_new_is(self):
        # WebSearch and WebFetch are whole tools of the list, bounded by the instructions (issue 3; C29).
        for tool in ("WebSearch", "WebFetch"):
            self.assertIn(tool, RULES)
        self.assertEqual([rule for rule in RULES if "(" not in rule], ["Read", "Grep", "Glob", "WebSearch", "WebFetch"])

    # Issue 186: a new ruling worktree goes to the folder STUDIO_WORKTREES names, and one in a studio root's Worktrees folder finishes there.
    def setting(self, folder):
        self.addCleanup(os.environ.__setitem__, "STUDIO_WORKTREES", os.environ["STUDIO_WORKTREES"])
        os.environ.pop("STUDIO_WORKTREES")
        if folder:
            os.environ["STUDIO_WORKTREES"] = folder

    def test_with_the_setting_set_a_ruling_worktree_is_added_only_in_the_folder_it_names(self):
        self.setting(DEV)
        add = f'git -C "{MAIN}" worktree add -b {BRANCH} "{{}}" origin/working'
        self.assertIsNone(tool_guard.refusal("Bash", {"command": add.format(DEV + "/ArtemisRuling20261209Scope")}, HOME, NAMES))
        self.assertIsNotNone(tool_guard.refusal("Bash", {"command": add.format(RULING)}, HOME, NAMES))
        self.assertIsNotNone(tool_guard.refusal("Bash", {"command": add.format("D:/DevDrive/ArtemisRuling20261209Scope")}, HOME, NAMES))

    def test_with_the_setting_set_ruling_worktrees_in_both_folders_are_filed(self):
        self.setting(DEV)
        for folder in (DEV + "/ArtemisRuling20261209Scope", RULING):
            with self.subTest(folder=folder):
                self.assertIsNone(tool_guard.refusal("Edit", {"file_path": folder + "/docs/DECISIONS.md"}, HOME, NAMES))
                self.assertIsNone(tool_guard.refusal("Bash", {"command": f'git -C "{folder}" commit -am "Record the ruling"'}, HOME, NAMES))
                self.assertIsNone(tool_guard.refusal("Bash", {"command": f'git -C "{folder}" push -u origin {BRANCH}'}, HOME, NAMES))
        self.assertIsNotNone(tool_guard.refusal("Edit", {"file_path": "D:/DevDrive/ArtemisRuling20261209Scope/docs/DECISIONS.md"}, HOME, NAMES))

    def test_with_the_setting_unset_a_ruling_worktree_goes_to_the_first_company_roots_worktrees_folder(self):
        from studio_jobs import jobs
        self.setting(None)
        expected = tool_guard.path(os.path.join(jobs.path(jobs.COMPANY["roots"][0]), "Worktrees", "ArtemisRuling20261209Scope"))
        self.assertEqual(tool_guard.ruling_folder(MAIN, BRANCH), expected)
        self.assertNotIn(tool_guard.path(DEV), tool_guard.worktrees_folders(HOME, NAMES))

    def test_with_an_older_studio_jobs_the_guard_still_files_ruling_worktrees_in_the_folder_the_setting_names(self):
        # Issue 203: a studio_jobs installed before it had new_worktrees_folder and worktrees_folders failed each call of the agent with AttributeError.
        from studio_jobs import jobs
        for name in ("new_worktrees_folder", "worktrees_folders"):
            if hasattr(jobs, name):
                self.addCleanup(setattr, jobs, name, getattr(jobs, name))
                delattr(jobs, name)
        self.setting(DEV)
        self.assertEqual(tool_guard.ruling_folder(MAIN, BRANCH), tool_guard.path(DEV + "/ArtemisRuling20261209Scope"))
        add = f'git -C "{MAIN}" worktree add -b {BRANCH} "{{}}" origin/working'
        self.assertIsNone(tool_guard.refusal("Bash", {"command": add.format(DEV + "/ArtemisRuling20261209Scope")}, HOME, NAMES))
        self.assertIsNotNone(tool_guard.refusal("Bash", {"command": add.format("D:/DevDrive/ArtemisRuling20261209Scope")}, HOME, NAMES))
        for folder in (DEV + "/ArtemisRuling20261209Scope", RULING):
            with self.subTest(folder=folder):
                self.assertIsNone(tool_guard.refusal("Edit", {"file_path": folder + "/docs/DECISIONS.md"}, HOME, NAMES))
                self.assertIsNone(tool_guard.refusal("Bash", {"command": f'git -C "{folder}" push -u origin {BRANCH}'}, HOME, NAMES))

    def test_the_hook_reads_the_roots_from_the_settings(self):
        home = os.path.expanduser("~")
        ruling = os.path.join(home, producer.CONFIG["roots"][0], "Worktrees", "ArtemisRuling20261209Scope")
        self.assertIsNone(tool_guard.refusal("Edit", {"file_path": os.path.join(ruling, "docs", "DECISIONS.md")}))
        self.assertIsNotNone(tool_guard.refusal("Edit", {"file_path": os.path.join(home, producer.CONFIG["roots"][0], "Artemis", "docs", "DECISIONS.md")}))

    def test_known_bad_each_tool_call_of_the_agent_is_journaled_with_the_guards_decision(self):
        # Known bad (issue 29): a command Artemis's own agent ran, a ruling's commit or push or a web search among them, left no journal entry.
        asyncio.run(tool_guard.hook({"tool_name": "WebSearch", "tool_input": {"query": "ffmpeg stills"}}, "t1", None))
        asyncio.run(tool_guard.hook({"tool_name": "Bash", "tool_input": {"command": "git -C x reset --hard"}}, "t2", None))
        asyncio.run(tool_guard.ask_hook({"tool_name": "Bash", "tool_input": {"command": "del x"}}, "t3", None))
        calls = [(one["kind"], one["tool"], one["input"], one["guard"]) for one in producer.journal_tail(5)]
        self.assertEqual(calls, [
            ("agent tool call", "WebSearch", json.dumps({"query": "ffmpeg stills"}), "passed"),
            ("agent tool call", "Bash", "git -C x reset --hard", "refused"),
            ("agent tool call", "Bash", "del x", "asked"),
        ])
        self.assertIn("`git reset` is not 1 of the forms", producer.journal_tail(2)[0]["reason"])

    def test_known_bad_a_call_the_journal_cannot_record_is_denied(self):
        # An action Artemis cannot record is not taken (issue 29): a call the guard passes is denied once its journal entry cannot be written.
        def broken(entries):
            raise OSError("database is locked")
        self.addCleanup(setattr, producer, "journal", producer.journal)
        producer.journal = broken
        for hook in (tool_guard.hook, tool_guard.ask_hook):
            answer = asyncio.run(hook({"tool_name": "WebSearch", "tool_input": {"query": "ffmpeg stills"}}, "t4", None))
            self.assertEqual(answer["hookSpecificOutput"]["permissionDecision"], "deny")
            self.assertIn("database is locked", answer["hookSpecificOutput"]["permissionDecisionReason"])


if __name__ == "__main__":
    unittest.main()
