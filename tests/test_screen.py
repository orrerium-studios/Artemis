import json
import os
import subprocess
import sys
import unittest

# Usage: py -3.13 tests/test_screen.py
# Artemis's screen of each question and permission request a session puts to JP (issue 153): a question a ruling settles, one an industry
# standard settles, and one that reaches JP, each with its known-bad control, and JP overturning an answer from his conversation. It runs in a
# data folder of its own, on the fixture of tests/test_knowledge.py, with a stand-in for the model.
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
sys.path.insert(0, HERE)
from artemis import knowledge, producer, producer_store, screen, sessions
from test_knowledge import RULING, Case

QUESTION = "Does this release wait for an approval?"
CHOICES = ["Wait", "Ship on checks"]
QUOTE = "No approval per release, the required checks decide it"
BRANCH_RULING = '| 2026-12-11 | Asked how an issue whose fix and test shipped is closed: "Close it with the pull request that shipped it named" | Close it, naming the fix. | COMPLETE |'


class ScreenCase(Case):
    def setUp(self):
        super().setUp()
        self.prompts = []
        self.reply = {}
        self.patch(screen, "RUN", lambda text: self.prompts.append(text) or {"text": json.dumps(self.reply)})

    def settle(self, reply, question=QUESTION, choices=CHOICES):
        self.reply = reply
        return screen.settle(question, choices, repos=[self.repo])

    def asked(self, question=QUESTION, choices=CHOICES):
        # A session's question put as StudioPolicy's guard puts it, with `ask-jp`, then taken by the service's screen.
        one, _ = producer.ask_jp("s-9", "Beam: #9 Releases", question, choices, wait=False)
        self.assertEqual(producer_store.asked(producer.store(), one)["status"], producer_store.SCREENING)
        self.assertIsNone(producer_store.next_question(producer.store()))
        self.assertEqual(screen.sweep(), [one])
        return producer_store.asked(producer.store(), one)

    def chat_lines(self):
        # The master chat, where Artemis's own lines go (docs/WINDOW.md, Conversations).
        return producer.conversation("", producer.master_tab()).get("turns", [])


class RulingCase(ScreenCase):
    def test_known_bad_a_question_a_ruling_settles_is_answered_from_it_and_never_reaches_jp(self):
        # Known bad: on 2026-12-11 Artemis #117 asked JP a question a ruling settled, through `ask-jp`, which no check stood in front of.
        self.reply = {"settled_by": "ruling", "answer": "Ship on checks", "ref": "Beam docs/DECISIONS.md:5", "quote": QUOTE, "reason": "Releases ship on passing checks.", "checked": []}
        found = self.asked()
        self.assertEqual((found["status"], found["source"]), ("answered", "Beam docs/DECISIONS.md:5"))
        self.assertIn("[Beam docs/DECISIONS.md:5]", self.prompts[0])
        self.assertTrue(found["answer"].startswith(f'Ship on checks (answered by Artemis from the ruling Beam docs/DECISIONS.md:5 ("{QUOTE}")'))
        self.assertIsNone(producer_store.next_question(producer.store()))
        # The session waiting with `wait-jp` reads Artemis's answer and its source, never as JP's words.
        self.assertEqual(producer.told(found["id"]), f"Artemis answered question {found['id']}, which never reached JP: {found['answer']}")
        # The answer is journaled with its source, and JP reads it as 1 line in his conversation, with how to overturn it.
        [entry] = [one for one in producer.journal_tail(20) if one["kind"] == "answered by Artemis"]
        self.assertEqual((entry["id"], entry["by"], entry["source"], entry["quote"]), (found["id"], "ruling", "Beam docs/DECISIONS.md:5", QUOTE))
        # Known bad (the master's review of draft 4, fixes 3 and 4): it was written as JP's message with 1 raw line and typed overturn syntax. It
        # is a note of Artemis's own with its parts apart, which the window shows in short words with Overturn as a control.
        [turn] = self.chat_lines()
        self.assertNotIn("q", turn)
        self.assertEqual(turn["settled"], {"id": found["id"], "title": "Beam: #9 Releases", "question": QUESTION, "answer": "Ship on checks", "kind": "ruling",
                                           "source": "Beam docs/DECISIONS.md:5", "quote": QUOTE})
        shown = producer.view("", producer.master_tab())["turns"][-1]
        self.assertEqual((shown["settled"]["answer"], shown["settled"]["source"]), ("Ship on checks", "Beam docs/DECISIONS.md:5"))
        # The conversation's model is told of it in words.
        self.assertIn(f'Artemis answered question {found["id"]} of Beam: #9 Releases', producer.since_last_answer(producer.conversation("", producer.master_tab())))
        # A note written before as 1 line reads back as the same parts.
        old = {"q": f"Artemis answered question {found['id']}", "a": f'Artemis answered question {found["id"]} of Beam: #9 Releases, "{QUESTION}", with "Ship on checks", from the ruling Beam docs/DECISIONS.md:5. To overturn it, write here: overturn {found["id"]}: <your words>'}
        self.assertEqual(producer.shown_turn(old)["settled"]["source"], "Beam docs/DECISIONS.md:5")
        # Artemis's own answer is no answer of JP's for a decision log row to file (C121).
        self.assertEqual(knowledge.unfiled(), [])

    def test_known_bad_a_ruling_whose_quote_is_not_on_its_line_reaches_jp(self):
        # The control: the same reply quoting words the row does not hold, an answer outside the choices, and a row changed since the index was built.
        self.reply = {"settled_by": "ruling", "answer": "Ship on checks", "ref": "Beam docs/DECISIONS.md:5", "quote": "Every release waits for JP to approve it first", "reason": "x"}
        found = self.asked()
        self.assertEqual((found["status"], found["source"]), ("open", None))
        self.assertIn("whose words it quoted are not on that line now", found["why"])
        self.assertFalse(self.settle({"settled_by": "ruling", "answer": "Ship it", "ref": "Beam docs/DECISIONS.md:5", "quote": QUOTE, "reason": "x"})["settled"])
        self.write("docs/DECISIONS.md", "# Decision log\n\n| Date | Words | Ruling | Status |\n|---|---|---|---|\n| 2026-12-11 | Something else entirely. | x | COMPLETE |\n")
        self.assertFalse(self.settle({"settled_by": "ruling", "answer": "Ship on checks", "ref": "Beam docs/DECISIONS.md:5", "quote": QUOTE, "reason": "x"})["settled"])
        self.assertEqual(self.chat_lines(), [])

    def test_a_ruling_on_a_branch_not_merged_yet_settles_its_question(self):
        # The decision logs are read on every branch: a ruling filed in a pull request not merged yet is shown to the check, named with its branch.
        def git(*args, given=None):
            return subprocess.run(["git", "-C", self.repo, *args], input=given.encode("utf-8") if given else None, capture_output=True, check=True).stdout.decode("utf-8").strip()

        def commit(text, ref):
            blob = git("hash-object", "-w", "--stdin", given=text)
            docs = git("mktree", given=f"100644 blob {blob}\tDECISIONS.md\n")
            tree = git("mktree", given=f"040000 tree {docs}\tdocs\n")
            git("update-ref", ref, git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit-tree", tree, "-m", "Records"))

        git("init", "--quiet")
        held = "# Decision log\n\n| Date | Words | Ruling | Status |\n|---|---|---|---|\n" + RULING + "\n"
        commit(held, "refs/remotes/origin/working")
        commit(held + BRANCH_RULING + "\n", "refs/remotes/origin/ruling-117")
        question, choices = "How is an issue closed once its fix and test shipped?", ["Close it naming the fix", "Ask JP"]
        rows = screen.branch_rows(f"{question} {' '.join(choices)}", [self.repo])
        self.assertEqual(rows, [{"ref": "Beam docs/DECISIONS.md:6 on origin/ruling-117", "text": BRANCH_RULING}])
        ruled = self.settle({"settled_by": "ruling", "answer": "Close it naming the fix", "ref": "Beam docs/DECISIONS.md:6 on origin/ruling-117", "quote": "Close it with the pull request that shipped it named", "reason": "x"}, question, choices)
        self.assertEqual((ruled["settled"], ruled["source"]), (True, "Beam docs/DECISIONS.md:6 on origin/ruling-117"))
        self.assertIn("[Beam docs/DECISIONS.md:6 on origin/ruling-117]", self.prompts[-1])
        # The control: the same row named on a line it is not on.
        self.assertFalse(self.settle({"settled_by": "ruling", "answer": "Close it naming the fix", "ref": "Beam docs/DECISIONS.md:5 on origin/ruling-117", "quote": "Close it with the pull request that shipped it named", "reason": "x"}, question, choices)["settled"])


class StandardCase(ScreenCase):
    QUESTION = "The fix changes no public interface. Which version number does the release take?"
    CHOICES = ["Patch: 1.4.1", "Minor: 1.5.0"]

    def test_known_bad_a_question_a_standard_settles_is_answered_from_it_and_never_reaches_jp(self):
        # Known bad: before issue 153 no question was checked against an industry standard, so one Semantic Versioning settles reached JP.
        self.reply = {"settled_by": "standard", "answer": "Patch: 1.4.1", "standard": "Semantic Versioning 2.0.0, item 6", "reason": "A backward compatible bug fix increments the patch version.", "checked": ["Semantic Versioning 2.0.0"]}
        found = self.asked(self.QUESTION, self.CHOICES)
        self.assertEqual((found["status"], found["source"]), ("answered", "Semantic Versioning 2.0.0, item 6"))
        self.assertEqual(found["answer"], "Patch: 1.4.1 (answered by Artemis from the standard Semantic Versioning 2.0.0, item 6: A backward compatible bug fix increments the patch version.)")
        self.assertIsNone(producer_store.next_question(producer.store()))
        [entry] = [one for one in producer.journal_tail(20) if one["kind"] == "answered by Artemis"]
        self.assertEqual((entry["by"], entry["source"]), ("standard", "Semantic Versioning 2.0.0, item 6"))
        self.assertEqual((self.chat_lines()[0]["settled"]["kind"], self.chat_lines()[0]["settled"]["source"]), ("standard", "Semantic Versioning 2.0.0, item 6"))

    def test_known_bad_a_standard_with_no_name_or_an_answer_outside_the_choices_reaches_jp(self):
        # The control: a reply that names no standard, one with no reason, and one whose answer is not a choice each go to JP.
        for reply, why in (
            ({"settled_by": "standard", "answer": "Patch: 1.4.1", "standard": "", "reason": "x"}, "named no standard"),
            ({"settled_by": "standard", "answer": "Patch: 1.4.1", "standard": "Semantic Versioning 2.0.0", "reason": ""}, "named no standard"),
            ({"settled_by": "standard", "answer": "1.4.1", "standard": "Semantic Versioning 2.0.0", "reason": "x"}, "not 1 of the choices"),
        ):
            with self.subTest(reply=reply):
                found = self.settle(reply, self.QUESTION, self.CHOICES)
                self.assertFalse(found["settled"])
                self.assertIn(why, found["why"])
        found = self.asked(self.QUESTION, self.CHOICES)
        self.assertEqual(found["status"], "open")


class ToJPCase(ScreenCase):
    def test_a_question_nothing_settles_reaches_jp_naming_the_standards_checked_and_why_none_decides(self):
        self.reply = {"settled_by": None, "checked": ["ITIL 4, change enablement", "Kanban"], "why_none": "which project comes first is JP's priority, which no standard sets"}
        found = self.asked("Which project comes first next week?", ["Beam", "ProtoZoa"])
        self.assertEqual((found["status"], found["source"]), ("open", None))
        self.assertEqual(found["why"], "From the session Beam: #9 Releases\n" + screen.note({"checked": ["ITIL 4, change enablement", "Kanban"], "why": "which project comes first is JP's priority, which no standard sets"}))
        self.assertIn("Standards checked: ITIL 4, change enablement; Kanban. None decides it: which project comes first is JP's priority, which no standard sets.", found["why"])
        # Known bad: a reason that ended in its own period read "decide.." under the card.
        self.assertTrue(screen.note({"checked": [], "why": "so JP has to decide."}).endswith("so JP has to decide."))
        self.assertEqual(producer_store.next_question(producer.store())["id"], found["id"])
        [entry] = [one for one in producer.journal_tail(20) if one["kind"] == "question to JP"]
        self.assertEqual(entry["checked"], ["ITIL 4, change enablement", "Kanban"])
        self.assertEqual(self.chat_lines(), [])

    def test_known_bad_a_check_that_fails_never_answers_and_sends_the_question_to_jp(self):
        # The control: a model run that fails, and a reply that is not JSON, open the question to JP saying so, and answer nothing.
        def failing(text):
            raise RuntimeError("limit reached")

        self.patch(screen, "RUN", failing)
        found = self.asked()
        self.assertEqual((found["status"], found["source"]), ("open", None))
        self.assertIn("the check failed (RuntimeError)", found["why"])
        self.assertEqual([one["kind"] for one in producer.journal_tail(20) if one["kind"] in ("screen_failed", "answered by Artemis")], ["screen_failed"])
        self.patch(screen, "RUN", lambda text: {"text": "No JSON here."})
        self.assertIn("no answer Artemis could read", screen.settle(QUESTION, CHOICES, repos=[self.repo])["why"])

    def test_a_question_withdrawn_while_it_is_checked_stays_withdrawn(self):
        one, _ = producer.ask_jp("s-9", "Beam: #9 Releases", QUESTION, CHOICES, wait=False)
        self.assertTrue(producer.store().move(one, producer_store.SCREENING, producer_store.CHECKING))
        self.assertTrue(producer_store.withdraw(producer.store(), one, "the session stopped", producer.stamp()))
        screen.finish(one, screen.unsettled("x"), "s-9", "Beam: #9 Releases", QUESTION)
        screen.finish(one, {"settled": True, "kind": "standard", "answer": "Wait", "source": "x", "quote": "", "reason": "x"}, "s-9", "Beam: #9 Releases", QUESTION)
        self.assertEqual(producer_store.asked(producer.store(), one)["status"], "withdrawn")

    def test_a_check_a_stopped_service_left_half_done_starts_again(self):
        one, _ = producer.ask_jp("s-9", "Beam: #9 Releases", QUESTION, CHOICES, wait=False)
        producer.store().move(one, producer_store.SCREENING, producer_store.CHECKING)
        self.reply = {"settled_by": None, "checked": [], "why_none": "x"}
        import threading
        stop = threading.Event()
        self.addCleanup(stop.set)
        screen.watch(stop)
        for _ in range(200):
            if producer_store.asked(producer.store(), one)["status"] == "open":
                break
            stop.wait(0.05)
        self.assertEqual(producer_store.asked(producer.store(), one)["status"], "open")


class Running:
    # Stands in for the sessions Artemis runs: it holds 1 session and records each message sent to it.
    def __init__(self, held):
        self.held, self.sent = held, []

    def send(self, session_id, text, timeout=30):
        if session_id not in self.held:
            return False
        self.sent.append((session_id, text))
        return True


class OverturnCase(ScreenCase):
    def test_jp_overturns_an_answer_from_his_conversation_and_his_words_reach_the_session(self):
        self.reply = {"settled_by": "ruling", "answer": "Ship on checks", "ref": "Beam docs/DECISIONS.md:5", "quote": QUOTE, "reason": "x"}
        found = self.asked()
        self.patch(sessions, "RUNNING", Running({"s-9"}))
        self.assertTrue(producer.start_chat(f"overturn {found['id']}: wait for my look at the trailer first"))
        [(session_id, text)] = sessions.RUNNING.sent
        self.assertEqual(session_id, "s-9")
        self.assertIn("His words: wait for my look at the trailer first", text)
        self.assertIn(producer_store.FILE_RULING, text)
        self.assertEqual(producer_store.asked(producer.store(), found["id"])["overturned"], "wait for my look at the trailer first")
        [entry] = [one for one in producer.journal_tail(20) if one["kind"] == "answer overturned"]
        self.assertEqual((entry["id"], entry["sent"]), (found["id"], True))
        self.assertEqual(self.chat_lines()[-1]["a"], f"Sent to Beam: #9 Releases: your words overturn Artemis's answer to question {found['id']}.")

    def test_known_bad_only_an_answer_artemis_gave_can_be_overturned_and_other_words_go_to_the_model(self):
        # The control: an answer JP gave himself is not overturned and nothing is sent; words that are no overturn are not taken as one.
        self.reply = {"settled_by": None, "checked": [], "why_none": "x"}
        found = self.asked()
        producer_store.answer(producer.store(), found["id"], "Wait", producer.stamp())
        self.patch(sessions, "RUNNING", Running({"s-9"}))
        self.assertEqual(screen.overturn(f"overturn {found['id']}: ship it"), f"Question {found['id']} is not one Artemis answered, so there is no answer of Artemis's to overturn.")
        self.assertEqual(sessions.RUNNING.sent, [])
        self.assertIsNone(screen.overturn("What did Artemis overturn today?"))

    def test_an_overturn_for_a_session_artemis_does_not_run_is_recorded_and_says_it_was_not_sent(self):
        self.reply = {"settled_by": "ruling", "answer": "Ship on checks", "ref": "Beam docs/DECISIONS.md:5", "quote": QUOTE, "reason": "x"}
        found = self.asked()
        self.patch(sessions, "RUNNING", Running(set()))
        self.assertTrue(screen.overturn(f"overturn #{found['id']} wait").startswith("Recorded, not sent: Beam: #9 Releases is not a session Artemis runs now"))
        self.assertEqual(producer_store.asked(producer.store(), found["id"])["overturned"], "wait")


if __name__ == "__main__":
    unittest.main()
