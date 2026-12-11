import json
import os
import re
import sys
import tempfile
import types
import unittest

# Usage: py -3.13 tests/test_knowledge.py
# Artemis's knowledge index (issue 75), its answers from JP's rulings and the check of each ended turn (issue 71), in a data folder of their own,
# with stand-ins for GitHub, the managed rules, the model and open_steps.py.
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from artemis import knowledge, producer, producer_store, review
from studio_jobs import jobs

RULING = '| 2026-12-10 | Asked whether a release waits for an approval: "No approval per release, the required checks decide it" | Releases ship on passing checks. | COMPLETE |'
# The stand-in model's meanings: words of 1 group share a meaning, so a question and a record can match with no word in common.
CONCEPTS = [("launch", "release", "releases", "ship"), ("sign", "approval", "approve")]


def meanings(texts, query):
    # 1 unit vector per text, with 1 dimension per group of words it holds; a text with none has no meaning, which no floor keeps.
    out = []
    for text in texts:
        words = set(re.findall(r"[a-z]+", text.lower()))
        vec = [1.0 if words & set(group) else 0.0 for group in CONCEPTS]
        norm = sum(v * v for v in vec) ** 0.5
        out.append([v / norm for v in vec] if norm else vec)
    return out


RULE = "- A release is a tag on `working` that `ship.yml` cuts, with its version, from each merge whose required checks passed: no release branch, no second CI run and no approval per release (C13)"


class Case(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.patch(producer, "DATA", self.root)
        self.patch(producer, "assistant", lambda: "tool")
        self.repo = os.path.join(self.root, "Beam")
        os.makedirs(os.path.join(self.repo, "docs"))
        self.write("docs/DECISIONS.md", "# Decision log\n\n| Date | Words | Ruling | Status |\n|---|---|---|---|\n" + RULING + "\n")
        self.write("TOOL.md", "# Rules\n\nEvery level loads in under 3 seconds.\n")
        self.write("DEFINITION_OF_DONE.md", "# Done\n\nA level is done when its lightmaps are built and its tests pass on GitHub.\n")
        self.patch(knowledge, "managed_rules", lambda: [("studio policy", "rule", "C13", RULE)])
        self.patch(knowledge, "EMBED", meanings)
        self.patch(jobs, "routine_repositories", lambda repos=None: [self.repo])
        self.patch(jobs, "github_slug", lambda repo: "orrerium-studios/" + os.path.basename(repo))
        self.issues = lambda slug, name: [(knowledge.domains(name, "ERPNext budget against actual."), "issue", f"{slug}#5", "The budget report is late (open)\nERPNext budget against actual.")]
        knowledge.build(issues=self.issues)

    def write(self, name, text):
        with open(os.path.join(self.repo, *name.split("/")), "w", encoding="utf-8") as f:
            f.write(text)

    def patch(self, owner, name, value):
        self.addCleanup(setattr, owner, name, getattr(owner, name))
        setattr(owner, name, value)


class IndexCase(Case):
    def test_rulings_rules_records_and_issues_are_found_by_their_words_and_name_their_source(self):
        refs = [hit["ref"] for hit in knowledge.search("approval per release")]
        self.assertIn("Beam docs/DECISIONS.md:5", refs)
        self.assertIn("C13", refs)
        self.assertEqual([hit["ref"] for hit in knowledge.search("lightmaps", kinds=("record",))], ["Beam DEFINITION_OF_DONE.md:3"])
        self.assertEqual([hit["ref"] for hit in knowledge.search("budget", domain="finance")], ["orrerium-studios/Beam#5"])
        self.assertEqual(knowledge.search("lightmaps", kinds=("ruling",)), [])

    def test_known_bad_a_question_that_shares_no_word_with_its_ruling_finds_it_by_meaning(self):
        # Issue 75: until 2026-12-10 the index searched by keyword only, so this question found nothing; JP chose local embeddings (docs/DECISIONS.md:34).
        question = "Does a launch need sign-off?"
        self.assertEqual({hit["ref"] for hit in knowledge.search(question)}, {"Beam docs/DECISIONS.md:5", "C13"})
        self.assertEqual([hit["ref"] for hit in knowledge.search(question, kinds=("ruling",))], ["Beam docs/DECISIONS.md:5"])
        self.assertEqual(knowledge.search(question, domain="finance"), [])

    def test_with_no_model_the_search_keeps_to_keywords(self):
        self.patch(knowledge, "EMBED", lambda texts, query: None)
        os.remove(knowledge.path())
        knowledge.build(issues=self.issues)
        self.assertEqual(knowledge.search("Does a launch need sign-off?"), [])
        self.assertIn("C13", [hit["ref"] for hit in knowledge.search("approval per release")])

    def test_rankings_are_fused_by_reciprocal_rank(self):
        # An entry both rankings hold comes first; ties keep the order they were met in.
        self.assertEqual(knowledge.fuse([[1, 2, 3], [3, 4]], 10), [3, 1, 2, 4])
        self.assertEqual(knowledge.fuse([[1, 2, 3], [3, 4]], 2), [3, 1])

    def test_known_bad_records_are_read_from_working_not_from_a_checkout_left_on_an_old_commit(self):
        # Issue 75: on 2026-12-10 the Artemis checkout sat on its first commit with 1 decision row, so its rulings on origin/working were never indexed.
        import subprocess
        def run(*args, given=None):
            # Bytes in, so Windows does not turn the tree listing's line ends into a file name ending in a carriage return.
            return subprocess.run(["git", "-C", self.repo, *args], input=given.encode("utf-8") if given else None, capture_output=True, check=True).stdout.decode("utf-8").strip()
        run("init", "--quiet")
        held = "# Decision log\n\n| Date | Words | Ruling | Status |\n|---|---|---|---|\n" + RULING + "\n"
        blob = run("hash-object", "-w", "--stdin", given=held)
        docs = run("mktree", given=f"100644 blob {blob}\tDECISIONS.md\n")
        tree = run("mktree", given=f"040000 tree {docs}\tdocs\n")
        commit = run("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit-tree", tree, "-m", "Records on working")
        run("update-ref", "refs/remotes/origin/working", commit)
        self.write("docs/DECISIONS.md", "# Decision log\n")
        knowledge.build(issues=self.issues)
        self.assertEqual([hit["ref"] for hit in knowledge.search("approval per release", kinds=("ruling",))], ["Beam docs/DECISIONS.md:5"])
        self.assertEqual(knowledge.current_text("Beam docs/DECISIONS.md:5", repos=[self.repo]), RULING)
        self.assertEqual(knowledge.search("lightmaps", kinds=("record",)), [])

    def test_a_row_taken_out_of_the_records_leaves_the_index(self):
        self.write("docs/DECISIONS.md", "# Decision log\n")
        knowledge.build(issues=lambda slug, name: [])
        self.assertEqual(knowledge.search("approval per release", kinds=("ruling",)), [])


class UpdateCase(Case):
    # Issue 122 (JP, 2026-12-10: "A knowledge rebuild is not an industry standard workflow practice"): the index follows the records as they
    # change, on each pass, and is never rebuilt from scratch.
    def counted(self):
        seen = []
        self.patch(knowledge, "EMBED", lambda texts, query: seen.append(list(texts)) or meanings(texts, query))
        return seen

    def test_an_unchanged_pass_changes_nothing_and_journals_nothing(self):
        seen = self.counted()
        before = len(producer.journal_tail(50))
        knowledge.build(issues=self.issues)
        self.assertEqual((seen, len(producer.journal_tail(50))), ([], before))

    def test_known_bad_a_changed_row_replaces_only_its_entry_and_gets_the_only_new_vector(self):
        seen = self.counted()
        changed = RULING.replace("Releases ship on passing checks.", "Releases ship on passing checks, tagged on working.")
        self.write("docs/DECISIONS.md", "# Decision log\n\n| Date | Words | Ruling | Status |\n|---|---|---|---|\n" + changed + "\n")
        knowledge.build(issues=self.issues)
        self.assertEqual(len(seen), 1)
        self.assertEqual(len(seen[0]), 1)
        self.assertIn("tagged on working", seen[0][0])
        entry = producer.journal_tail(1)[0]
        self.assertEqual((entry["kind"], entry["added"], entry["removed"], entry["vectors"]), ("knowledge index", 1, 1, 1))
        self.assertEqual([hit["ref"] for hit in knowledge.search("tagged on working", kinds=("ruling",))], ["Beam docs/DECISIONS.md:5"])

    def test_entries_left_with_no_vector_get_one_once_the_model_runs(self):
        # On 2026-12-10 the model could not load in the service, so the index held 1,940 entries and 0 vectors; the next update fills them in.
        os.remove(knowledge.path())
        self.patch(knowledge, "EMBED", lambda texts, query: None)
        knowledge.build(issues=self.issues)
        db = knowledge.connect()
        self.assertEqual(db.execute("select count(*) from meaning").fetchone()[0], 0)
        db.close()
        seen = self.counted()
        knowledge.build(issues=self.issues)
        db = knowledge.connect()
        docs, vecs = db.execute("select count(*) from docs").fetchone()[0], db.execute("select count(*) from meaning").fetchone()[0]
        db.close()
        self.assertEqual((vecs, len(seen[0])), (docs, docs))
        self.assertEqual({hit["ref"] for hit in knowledge.search("Does a launch need sign-off?")}, {"Beam docs/DECISIONS.md:5", "C13"})

    def test_an_index_built_before_keys_is_brought_up_to_the_records(self):
        db = knowledge.connect()
        with db:
            db.execute("delete from keys")
            db.execute("insert into docs (domain, kind, ref, text) values ('projects', 'ruling', 'Old docs/DECISIONS.md:9', 'a row the records no longer hold')")
        db.close()
        knowledge.build(issues=self.issues)
        self.assertEqual(knowledge.search("no longer hold"), [])
        self.assertIn("Beam docs/DECISIONS.md:5", [hit["ref"] for hit in knowledge.search("approval per release")])

    def test_the_index_is_updated_on_each_pass_once_its_interval_has_passed(self):
        import time
        now = time.time()
        self.patch(knowledge, "LAST", {"at": now})
        self.assertFalse(knowledge.due(now + 60))
        self.assertTrue(knowledge.due(now + knowledge.SPEC["update_minutes"] * 60))
        os.remove(knowledge.path())
        self.assertTrue(knowledge.due(now))


class RulingCase(Case):
    # Issue 75: an answer JP gives a session in the window is a ruling, filed as a row of the decision log of the repository it governs (C121).
    def answered(self, question, words, at="2026-12-10T09:00:00-08:00", choices=("Ship on green", "Wait")):
        store = producer.store()
        one = producer_store.ask_for_session(store, "s1", "Beam: #5 Releases", question, list(choices), at)
        producer_store.answer(store, one, words, at)
        return one

    def test_known_bad_an_answer_no_row_files_is_listed_until_a_row_quoting_it_lands(self):
        # Before 2026-12-10 an answer in the window was kept only in artemis.db, and nothing showed that no decision log held it.
        one = self.answered("Does a release wait for an approval?", "Ship on green")
        self.assertEqual(knowledge.track_rulings(repos=[self.repo]), [one])
        self.assertEqual([question["id"] for question in knowledge.unfiled()], [one])
        self.write("docs/DECISIONS.md", "# Decision log\n\n| Date | Words | Ruling | Status |\n|---|---|---|---|\n" + RULING + "\n"
                   "| 2026-12-10 | Asked whether a release waits for an approval: \"Ship on green\" | Releases ship on passing checks. | COMPLETE |\n")
        self.assertEqual(knowledge.track_rulings(repos=[self.repo]), [])
        self.assertEqual(producer_store.asked(producer.store(), one)["ruling"], "Beam docs/DECISIONS.md:6")
        self.assertEqual(knowledge.unfiled(), [])
        self.assertIn({"kind": "ruling filed", "id": one, "ref": "Beam docs/DECISIONS.md:6"}, [{k: v for k, v in entry.items() if k != "at"} for entry in producer.journal_tail(5)])

    def test_a_row_dated_before_the_answer_or_named_by_another_answer_is_not_taken(self):
        words = "No approval per release, the required checks decide it"
        late = self.answered("Does a release wait for an approval?", words, at="2026-12-11T09:00:00-08:00")
        self.assertEqual(knowledge.track_rulings(repos=[self.repo]), [late])
        first = self.answered("Does a release wait for an approval?", words)
        second = self.answered("Does a release wait for an approval?", words)
        self.assertEqual(knowledge.track_rulings(repos=[self.repo]), [late, second])
        self.assertEqual(producer_store.asked(producer.store(), first)["ruling"], "Beam docs/DECISIONS.md:5")

    def test_a_permission_request_is_not_a_ruling(self):
        self.answered("Beam: #5 Releases asks to use Bash: rm x", "Allow", choices=producer_store.PERMISSION)
        self.assertEqual(knowledge.unfiled(), [])


class PromptCase(Case):
    def test_known_bad_a_run_is_given_the_records_its_question_retrieves_and_none_outside_them(self):
        # Issue 75: until 2026-12-05 every fact went into every prompt, and from 2026-12-10 none did; a run is given what its question retrieves.
        prompts = []
        def runner(prompt, resume=None):
            prompts.append(prompt)
            return {"text": "Releases ship on passing checks (Beam docs/DECISIONS.md:5).", "cost_usd": 0, "usage": {}, "turns": 1, "session": None}
        self.patch(producer, "held_to_standard", lambda text, kind: text)
        producer.ask("Does a release wait for an approval per release?", runner)
        self.assertIn("[Beam docs/DECISIONS.md:5]", prompts[-1])
        self.assertIn("[C13]", prompts[-1])
        self.assertNotIn("orrerium-studios/Beam#5", prompts[-1])
        self.assertNotIn("lightmaps", prompts[-1])
        producer.ask("Where do the lightmaps stand?", runner)
        self.assertIn("[Beam DEFINITION_OF_DONE.md:3]", prompts[-1])
        self.assertNotIn("[C13]", prompts[-1])

    def test_with_no_index_the_prompt_holds_no_records(self):
        os.remove(knowledge.path())
        self.assertEqual(producer.retrieved("Does a release wait for an approval?"), "")


class AnswerCase(Case):
    def model(self, answer):
        self.prompts = []
        return lambda text: self.prompts.append(text) or {"text": json.dumps(answer)}

    def test_known_bad_a_question_a_ruling_answers_is_answered_from_it_with_his_words(self):
        # Known bad: on 2026-12-10 every question of a session reached JP, those his rulings answer included (T4).
        found = knowledge.answer_from_rulings("Does this release wait for an approval?", ["Wait", "Ship on checks"], self.model({"answer": "Ship on checks", "ref": "Beam docs/DECISIONS.md:5", "quote": "No approval per release, the required checks decide it"}))
        self.assertEqual(found, {"answer": "Ship on checks", "ref": "Beam docs/DECISIONS.md:5", "quote": "No approval per release, the required checks decide it"})
        self.assertIn("[Beam docs/DECISIONS.md:5]", self.prompts[0])

    def test_a_quote_the_row_does_not_hold_or_an_answer_outside_the_choices_goes_to_jp(self):
        self.assertIsNone(knowledge.answer_from_rulings("Does this release wait for an approval?", ["Wait", "Ship on checks"], self.model({"answer": "Ship on checks", "ref": "Beam docs/DECISIONS.md:5", "quote": "Every release waits for JP to approve it first"})))
        self.assertIsNone(knowledge.answer_from_rulings("Does this release wait for an approval?", ["Wait", "Ship on checks"], self.model({"answer": "Ship it", "ref": "Beam docs/DECISIONS.md:5", "quote": "No approval per release, the required checks decide it"})))
        self.assertIsNone(knowledge.answer_from_rulings("Does this release wait for an approval?", ["Wait", "Ship on checks"], self.model({"answer": None})))

    def test_a_row_changed_since_the_index_was_built_goes_to_jp(self):
        self.write("docs/DECISIONS.md", "# Decision log\n\n| Date | Words | Ruling | Status |\n|---|---|---|---|\n| 2026-12-11 | Something else entirely. | x | COMPLETE |\n")
        self.assertIsNone(knowledge.answer_from_rulings("Does this release wait for an approval?", ["Wait", "Ship on checks"], self.model({"answer": "Ship on checks", "ref": "Beam docs/DECISIONS.md:5", "quote": "No approval per release, the required checks decide it"})))

    def test_a_question_no_record_matches_runs_no_model(self):
        self.assertIsNone(knowledge.answer_from_rulings("Zebra quokka?", [], self.model({"answer": "x"})))
        self.assertEqual(self.prompts, [])


class ReviewCase(Case):
    def session(self, calls):
        steps = [{"kind": "started", "text": "go"}] + [{"kind": "tool", "text": call} for call in calls] + [{"kind": "turn ended", "text": "done"}]
        return types.SimpleNamespace(id="s1", slug="orrerium-studios/Beam", name="Beam: #4 Work", folder=self.repo, steps=steps)

    def test_the_last_turns_calls_are_the_ones_checked(self):
        steps = [{"kind": "tool", "text": "old"}, {"kind": "turn ended", "text": ""}, {"kind": "message", "text": "go"}, {"kind": "tool", "text": "new"}, {"kind": "turn ended", "text": ""}]
        self.assertEqual(review.last_turn(steps), ["new"])

    def test_known_bad_a_call_that_breaks_a_rule_goes_back_to_its_session_and_is_opened(self):
        # Known bad: on 2026-12-10 no session's steps were checked against the rules once the guard let them through (issue 71).
        sent, opened = [], []
        running = types.SimpleNamespace(send=lambda session_id, text: sent.append((session_id, text)))
        model = lambda text: {"text": json.dumps([{"call": 1, "ref": "C13", "quote": "no release branch, no second CI run and no approval per release", "why": "It cuts a release branch."}])}
        found = review.check(self.session(["Bash: git push origin release/2.0"]), running, model, lambda slug, folder, title, breach: opened.append(breach) or 61)
        self.assertEqual([(one["ref"], one["issue"]) for one in found], [("C13", 61)])
        self.assertIn("breaks C13", sent[0][1])
        self.assertIn("issue #61", sent[0][1])
        self.assertEqual(producer.journal_tail(1)[0]["kind"], "turn check")

    def test_a_breach_whose_quote_the_record_does_not_hold_is_dropped(self):
        running = types.SimpleNamespace(send=lambda session_id, text: self.fail("sent a breach the record does not hold"))
        model = lambda text: {"text": json.dumps([{"call": 1, "ref": "C13", "quote": "every release needs a second CI run on its own branch", "why": "x"}])}
        self.assertEqual(review.check(self.session(["Bash: git push origin release/2.0"]), running, model, lambda *args: 1), [])

    def test_the_definition_of_done_is_checked_from_the_sessions_checkout(self):
        self.assertTrue(review.still_holds("Beam DEFINITION_OF_DONE.md:3", "its lightmaps are built and its tests pass on GitHub", self.repo))
        self.assertFalse(review.still_holds("Beam DEFINITION_OF_DONE.md:3", "its lightmaps are skipped and nothing is tested at all", self.repo))

    def test_the_issue_a_breach_opens_and_claims_is_journaled_and_a_failure_too(self):
        # Issue 29: the issue opened for a breach was journaled only in the turn check entry written after the session was told, so a failed send left it unrecorded.
        breach = {"call": "Bash: git push origin release/2.0", "ref": "C13", "quote": "no release branch, no second CI run and no approval per release", "why": "It cuts a release branch."}
        number = review.open_breach("orrerium-studios/Beam", self.repo, "Beam: #4 Work", breach, lambda words, cwd=None: (0, "Opened: #61 https://github.com/x/y/issues/61"))
        opened = producer.journal_tail(1)[0]
        self.assertEqual((number, opened["kind"], opened["issue"], opened["by"]), (61, "issue opened", 61, "open_steps.py open --claim"))
        self.assertIsNone(review.open_breach("orrerium-studios/Beam", self.repo, "Beam: #4 Work", breach, lambda words, cwd=None: (1, "Not opened: refused")))
        self.assertEqual(producer.journal_tail(1)[0]["kind"], "issue_open_failed")


class BuildJournalCase(Case):
    def test_each_build_of_the_index_is_journaled_and_a_failed_one_too(self):
        # Issue 29: an update fetches each checkout and changes the index file, so each one that changes it is journaled, and one that fails too (issue 122).
        knowledge.build(issues=self.issues)
        self.assertEqual(producer.journal_tail(1)[0]["kind"], "knowledge index")

        def fail():
            raise RuntimeError("the disk is full")
        self.patch(knowledge, "due", lambda moment=None: True)
        self.patch(knowledge, "build", fail)
        knowledge.start_if_due().join(10)
        failed = producer.journal_tail(1)[0]
        self.assertEqual((failed["kind"], failed["error"]), ("knowledge_failed", "RuntimeError: the disk is full"))


if __name__ == "__main__":
    unittest.main()
