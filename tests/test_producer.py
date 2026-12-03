import datetime
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.parse
import urllib.request

# Usage: py -3.13 tests/test_producer.py
# Runs the associate producer program in a data folder of its own, with a stand-in for the agent run, so no test starts a model.
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from studio_jobs import producer

PICTURE = "# Studio\n- ProjectBeam: active (studio record line 11)\n\n# ProjectBeam\n## Where it stands\n- Aimia: master locked (`approved/LEDGER.md:11`)\n\n# studio-operations\n## Where it stands\n- Version 1.15.0\n\n# Questions for JP\n- Which place is the game?\n"


class Runner:
    # Stands in for the agent run: records each prompt and answers with a set text and cost.
    def __init__(self, text=PICTURE, cost=0.5, error=None, session=None):
        self.text, self.cost, self.error, self.session, self.prompts, self.resumed = text, cost, error, session, [], []

    def __call__(self, prompt, resume=None):
        self.prompts.append(prompt)
        self.resumed.append(resume)
        if self.error:
            raise self.error
        return {"text": self.text, "cost_usd": self.cost, "usage": {"input_tokens": 10}, "turns": 3, "session": self.session}


def at(hour, minute=0):
    return datetime.datetime(2026, 12, 2, hour, minute).astimezone()


class ProducerCase(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        data, mark = producer.DATA, os.environ.pop(producer.RUN_MARK, None)
        producer.DATA = self.root
        self.addCleanup(setattr, producer, "DATA", data)
        if mark:
            self.addCleanup(os.environ.__setitem__, producer.RUN_MARK, mark)

    def hook(self, kind, session="s1", cwd=r"C:\Users\jp\code-orrery\ProjectBeam"):
        return producer.hook_event(json.dumps({"hook_event_name": kind, "session_id": session, "cwd": cwd, "transcript_path": r"C:\t\s1.jsonl"}))

    def test_a_hook_event_is_queued_as_a_file_of_its_own(self):
        path = self.hook("Stop")
        self.assertTrue(os.path.isfile(path))
        [(queued, event)] = producer.pending()
        self.assertEqual((queued, event["kind"], event["session_id"]), (path, "Stop", "s1"))
        self.assertTrue(event["at"])

    def test_a_session_outside_the_studio_queues_no_event(self):
        self.assertIsNone(self.hook("Stop", cwd=r"C:\Users\jp\code\code-modding\Starfield Walkabout"))
        self.assertIsNone(producer.hook_event(json.dumps({"hook_event_name": "Stop", "session_id": "s1"})))
        self.assertEqual(producer.pending(), [])
        self.assertTrue(self.hook("Stop", cwd=r"D:\ProjectBeam-lanes\lane-k"))

    def test_a_hook_event_the_journal_does_not_keep_is_dropped(self):
        self.assertIsNone(self.hook("PreToolUse"))
        self.assertIsNone(producer.hook_event("not json"))
        self.assertEqual(producer.pending(), [])

    def test_the_agents_own_run_queues_no_event(self):
        os.environ[producer.RUN_MARK] = "1"
        self.addCleanup(os.environ.pop, producer.RUN_MARK, None)
        self.assertIsNone(self.hook("Stop"))
        self.assertEqual(producer.pending(), [])

    def test_events_come_back_oldest_first(self):
        for session in ("a", "b", "c"):
            self.hook("Stop", session)
        self.assertEqual([event["session_id"] for _, event in producer.pending()], ["a", "b", "c"])

    def test_a_batch_folds_to_1_line_per_session(self):
        events = [{"at": "t1", "kind": "Stop", "session_id": "a", "cwd": "X", "machine": "PC"}, {"at": "t2", "kind": "Stop", "session_id": "a", "cwd": "X", "machine": "PC"}, {"at": "t3", "kind": "SessionEnd", "session_id": "a", "cwd": "X", "machine": "PC"}, {"at": "t4", "kind": "note", "session_id": "b", "cwd": "Y", "machine": "PC", "text": "pushed lane-i"}]
        lines = producer.digest(events).splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn("PC X: Stop 2, SessionEnd 1; t1 to t3", lines[0])
        self.assertIn("Notes: pushed lane-i", lines[1])

    def test_nothing_is_due_with_no_event_and_the_timer_off(self):
        self.assertEqual(producer.due({"last_wake": at(9).isoformat(), "last_nightly": "2026-12-02"}, [], at(10)), "")

    def test_events_wake_it_only_after_the_pause_since_the_last_wake(self):
        state = {"last_wake": at(10).isoformat(), "last_nightly": "2026-12-02"}
        pause = producer.CONFIG["event_pause_minutes"]
        self.assertEqual(producer.due(state, ["event"], at(10, pause - 1)), "")
        self.assertEqual(producer.due(state, ["event"], at(10, pause)), "events")
        self.assertEqual(producer.due({"last_nightly": "2026-12-02"}, ["event"], at(10)), "events")

    def test_the_nightly_check_is_due_once_past_its_hour_and_once_a_day(self):
        hour = producer.CONFIG["nightly_hour"]
        self.assertEqual(producer.due({"last_wake": at(hour).isoformat()}, [], at(hour, 1)), "nightly")
        self.assertEqual(producer.due({"last_wake": at(hour).isoformat(), "last_nightly": "2026-12-02"}, [], at(hour, 1)), "")
        self.assertEqual(producer.due({"last_wake": at(9).isoformat()}, [], at(hour - 1)), "")

    def test_the_timer_wakes_it_when_it_is_on(self):
        saved = producer.CONFIG["timer_minutes"]
        producer.CONFIG["timer_minutes"] = 60
        self.addCleanup(producer.CONFIG.__setitem__, "timer_minutes", saved)
        state = {"last_wake": at(9).isoformat(), "last_nightly": "2026-12-02"}
        self.assertEqual((producer.due(state, [], at(9, 59)), producer.due(state, [], at(10))), ("", "timer"))

    def test_the_first_wake_writes_the_picture_and_journals_the_events_and_the_cost(self):
        self.hook("Stop")
        runner = Runner()
        done = producer.wake("events", runner)
        self.assertEqual((done["reason"], done["events"], done["kept"], done["cost_usd"]), ("first", 1, True, 0.5))
        self.assertEqual(producer.read_picture(), PICTURE)
        self.assertEqual(producer.pending(), [])
        tail = producer.journal_tail(5)
        self.assertEqual([entry["kind"] for entry in tail], ["Stop", "wake"])
        self.assertEqual((tail[1]["cost_usd"], tail[1]["turns"], tail[1]["kept"]), (0.5, 3, True))
        self.assertIn("This is your first wake", runner.prompts[0])
        self.assertIn("ProjectBeam: Stop 1", runner.prompts[0])

    def test_a_later_wake_hands_the_agent_its_last_picture(self):
        producer.wake("events", Runner())
        self.hook("SessionEnd")
        runner = Runner(PICTURE.replace("1.15.0", "1.16.0"))
        self.assertEqual(producer.wake("events", runner)["reason"], "events")
        self.assertIn("Version 1.15.0", runner.prompts[0])
        self.assertIn("update only the parts of your picture those sessions touched", runner.prompts[0])
        self.assertIn("1.16.0", producer.read_picture())

    def test_an_answer_that_is_not_a_picture_leaves_the_last_picture_in_place(self):
        producer.wake("events", Runner())
        done = producer.wake("events", Runner("I could not read the records."))
        self.assertFalse(done["kept"])
        self.assertEqual(producer.read_picture(), PICTURE)
        self.assertFalse(producer.journal_tail(1)[0]["kept"])

    def test_the_nightly_wake_marks_its_day(self):
        producer.wake("events", Runner())
        producer.wake("nightly", Runner())
        state = producer.read_json("state.json", {})
        self.assertEqual(state["last_nightly"], datetime.date.today().isoformat())
        self.assertEqual(producer.due(state, [], producer.now().replace(hour=23)), "")

    def test_a_folder_is_named_to_its_project(self):
        self.assertEqual(producer.project_of(r"C:\Users\jp\code-orrery\ProjectBeam\worktrees\x"), "ProjectBeam")
        self.assertEqual(producer.project_of(r"D:\ProjectBeam-lanes\lane-k"), "ProjectBeam")
        self.assertEqual(producer.project_of(r"C:\Users\jp\code\elsewhere"), "")

    def test_a_session_is_briefed_with_its_projects_section_only(self):
        producer.wake("events", Runner())
        text = producer.brief(r"C:\Users\jp\code-orrery\ProjectBeam\worktrees\x")
        self.assertIn("Brief from the associate producer", text)
        self.assertIn("for ProjectBeam", text)
        self.assertIn("Aimia: master locked", text)
        self.assertNotIn("Version 1.15.0", text)
        self.assertNotIn("Questions for JP", text)

    def test_a_worktree_folder_beside_a_project_gets_that_projects_brief(self):
        producer.wake("events", Runner())
        text = producer.brief(r"C:\Users\jp\code-orrery\studio-operations-producer")
        self.assertIn("for studio-operations", text)
        self.assertIn("Version 1.15.0", text)

    def test_a_folder_outside_the_studio_or_with_no_picture_gets_no_brief(self):
        self.assertEqual(producer.brief(r"C:\Users\jp\code-orrery\ProjectBeam"), "")
        producer.wake("events", Runner())
        self.assertEqual(producer.brief(r"C:\Users\jp\code\elsewhere"), "")
        self.assertEqual(producer.brief(r"C:\Users\jp\code-orrery\frappe-stack"), "")

    def test_a_long_brief_is_cut_at_the_limit_of_a_hooks_text(self):
        long = PICTURE.replace("- Aimia: master locked (`approved/LEDGER.md:11`)", "\n".join(f"- line {n} of the section" for n in range(1200)))
        producer.wake("events", Runner(long))
        text = producer.brief(r"C:\Users\jp\code-orrery\ProjectBeam")
        self.assertLessEqual(len(text), producer.BRIEF_CAP)
        self.assertTrue(text.endswith("(The brief is cut here at the limit of a hook's text.)"))

    def test_the_picture_renders_as_headings_lists_and_code(self):
        out = producer.to_html("# Studio\n- **ProjectBeam**: `active` <b>\n\ntext & more")
        self.assertIn("<h1>Studio</h1>", out)
        self.assertIn("<ul><li><strong>ProjectBeam</strong>: <code>active</code> &lt;b&gt;</li>\n</ul>", out)
        self.assertIn("<p>text &amp; more</p>", out)

    def test_a_question_is_answered_with_the_picture_in_hand_and_its_cost_journaled(self):
        producer.wake("events", Runner())
        runner = Runner("Aimia's master is locked (`approved/LEDGER.md:11`).", 0.25)
        self.assertEqual(producer.ask("Where does Aimia stand?", runner), "Aimia's master is locked (`approved/LEDGER.md:11`).")
        self.assertIn("JP asks you, through your page: Where does Aimia stand?", runner.prompts[0])
        self.assertIn("Aimia: master locked", runner.prompts[0])
        self.assertEqual(producer.spend_today(), (2, 0.75))

    def served(self, runner):
        server = producer.serve(runner, port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(producer.WORKING.clear)
        return f"http://127.0.0.1:{server.server_address[1]}", server

    def post(self, url, question=""):
        return urllib.request.urlopen(urllib.request.Request(url, data=urllib.parse.urlencode({"q": question}).encode()), timeout=10)

    def state(self, base):
        return json.loads(urllib.request.urlopen(base + "/state", timeout=10).read().decode("utf-8"))

    def test_the_page_shows_the_picture_and_answers_a_question(self):
        producer.wake("events", Runner())
        base, server = self.served(Runner("It stands at step 3."))
        shown = urllib.request.urlopen(base + "/", timeout=10).read().decode("utf-8")
        self.assertIn("<title>Artemis</title>", shown)
        self.assertNotIn("{name}", shown)
        state = self.state(base)
        self.assertIn("<h1>ProjectBeam</h1>", state["picture"])
        self.assertIn("Events waiting: 0.", state["meta"])
        self.assertEqual(state["turns"], [])
        self.assertIsNone(state["working"])
        self.assertEqual(self.post(base + "/ask", "Where is it?").read().decode("utf-8"), "It stands at step 3.")
        self.assertEqual(server.server_address[0], "127.0.0.1")
        with self.assertRaises(urllib.error.HTTPError) as missing:
            urllib.request.urlopen(base + "/other", timeout=10)
        self.assertEqual(missing.exception.code, 404)
        with self.assertRaises(urllib.error.HTTPError) as empty:
            self.post(base + "/chat")
        self.assertEqual(empty.exception.code, 400)

    def test_a_conversation_hands_over_the_picture_once_and_then_resumes_the_same_run(self):
        producer.wake("events", Runner())
        runner = Runner("It stands at step 3.", session="run-1")
        self.assertEqual(producer.chat("Where is Aimia?", runner), "It stands at step 3.")
        self.assertIn("Where is Aimia?", runner.prompts[0])
        self.assertIn("he calls you Artemis", runner.prompts[0])
        self.assertIn("# ProjectBeam", runner.prompts[0])
        self.assertEqual(runner.resumed, [None])
        producer.chat("And the Moth?", runner)
        self.assertEqual(runner.prompts[1], "JP says: And the Moth?")
        self.assertEqual(runner.resumed, [None, "run-1"])
        talk = json.load(open(producer.file("chat.json"), encoding="utf-8"))
        self.assertEqual([turn["q"] for turn in talk["turns"]], ["Where is Aimia?", "And the Moth?"])
        self.assertEqual(len([entry for entry in producer.journal_tail(10) if entry["kind"] == "ask"]), 2)

    def test_a_conversation_that_cannot_be_resumed_starts_again_with_the_picture(self):
        producer.wake("events", Runner())
        producer.chat("Where is Aimia?", Runner("First.", session="run-1"))

        class Lost(Runner):
            def __call__(self, prompt, resume=None):
                if resume:
                    self.resumed.append(resume)
                    raise RuntimeError("no conversation found")
                return super().__call__(prompt)

        runner = Lost("Second.", session="run-2")
        self.assertEqual(producer.chat("And the Moth?", runner), "Second.")
        self.assertEqual(runner.resumed, ["run-1", None])
        self.assertIn("# ProjectBeam", runner.prompts[0])
        self.assertEqual(json.load(open(producer.file("chat.json"), encoding="utf-8"))["session"], "run-2")
        self.assertEqual(len([entry for entry in producer.journal_tail(10) if entry["kind"] == "chat_resume_failed"]), 1)

    def test_the_window_page_takes_a_question_shows_it_in_flight_and_then_the_answer(self):
        gate = threading.Event()

        class Slow(Runner):
            def __call__(self, prompt, resume=None):
                gate.wait(10)
                return super().__call__(prompt, resume)

        base, _ = self.served(Slow("| Bug | Step |\n|---|---|\n| Aimia | rig |", session="run-1"))
        self.assertEqual(self.post(base + "/chat", "Where is <Aimia>?").status, 202)
        self.assertEqual(self.state(base)["working"], "Where is &lt;Aimia&gt;?")
        for path in ("/chat", "/new"):
            with self.assertRaises(urllib.error.HTTPError) as busy:
                self.post(base + path, "Again?")
            self.assertEqual(busy.exception.code, 409)
        gate.set()
        for _ in range(100):
            if not producer.WORKING:
                break
            time.sleep(0.05)
        state = self.state(base)
        self.assertIsNone(state["working"])
        self.assertEqual(state["turns"], [{"q": "Where is &lt;Aimia&gt;?", "a": "<table><tr><th>Bug</th><th>Step</th></tr>\n<tr><td>Aimia</td><td>rig</td></tr>\n</table>"}])
        self.assertEqual(self.post(base + "/new").status, 200)
        self.assertEqual(self.state(base)["turns"], [])

    def test_a_turn_that_fails_is_shown_as_the_answer_and_frees_the_window(self):
        base, _ = self.served(Runner(error=RuntimeError("limit reached")))
        self.post(base + "/chat", "Where is it?")
        for _ in range(100):
            if not producer.WORKING:
                break
            time.sleep(0.05)
        turns = self.state(base)["turns"]
        self.assertEqual(len(turns), 1)
        self.assertIn("I could not answer: the run failed. RuntimeError: limit reached", turns[0]["a"])

    def test_the_opening_report_is_what_changed_what_is_stuck_the_drift_and_1_question(self):
        picture = "# Studio\n- ProjectBeam: active\n\n# ProjectBeam\n## Where it stands\n- 7 complete\n## What changed\n- Moth wings locked (`approved/LEDGER.md:30`)\n## Stuck and waiting\n- The rig waits on JP since 2026-11-28\n## Drift from the plan\n- Roadmap says maps first; work is on bugs. I would finish the Moth, then return to maps.\n## In flight\n- lane-k\n\n# frappe-stack\n## Where it stands\n- site up\n## What changed\n\n## Stuck and waiting\n- Issue 1 waits\n\n# Questions for JP\n1. Which place is the game?\n   It decides what I measure.\n2. What have you played?\n"
        report = producer.opening(picture)
        self.assertEqual(report.split("\n")[0], "# What changed")
        self.assertIn("## ProjectBeam\n- Moth wings locked (`approved/LEDGER.md:30`)", report)
        self.assertIn("# Stuck and waiting\n## ProjectBeam\n- The rig waits on JP since 2026-11-28\n## frappe-stack\n- Issue 1 waits", report)
        self.assertIn("# Drift from the plan\n## ProjectBeam\n- Roadmap says maps first", report)
        self.assertTrue(report.endswith("# A question for you\n1. Which place is the game?\n   It decides what I measure."))
        self.assertNotIn("7 complete", report)
        self.assertNotIn("lane-k", report)
        self.assertNotIn("What have you played", report)
        self.assertIn("not written my picture", producer.opening(""))

    def test_the_service_wakes_on_a_queued_event_and_serves_the_page(self):
        port = producer.CONFIG["port"]
        producer.CONFIG["port"] = 0
        self.addCleanup(producer.CONFIG.__setitem__, "port", port)
        self.hook("Stop")
        producer.service(Runner(), rounds=1, pause=0)
        self.assertTrue(os.path.isfile(producer.file("picture.md")))
        self.assertEqual(producer.pending(), [])

    def test_a_failed_wake_is_journaled_and_the_service_goes_on(self):
        port = producer.CONFIG["port"]
        producer.CONFIG["port"] = 0
        self.addCleanup(producer.CONFIG.__setitem__, "port", port)
        self.hook("Stop")
        producer.service(Runner(error=RuntimeError("the agent run printed no result")), rounds=2, pause=0)
        failed = [entry for entry in producer.journal_tail(10) if entry["kind"] == "wake_failed"]
        self.assertEqual(len(failed), 1)
        self.assertIn("printed no result", failed[0]["error"])
        self.assertEqual(len(producer.pending()), 1)

    def engine(self, result=None, missing=False):
        # Puts a stand-in for the SDK in the program: it records the options and the prompt of each run and answers with the result given.
        kit = types.SimpleNamespace(__version__="0.0.0", runs=[])

        class ToolAgentOptions:
            def __init__(self, **given):
                self.given = given

        class ResultMessage:
            def __init__(self, **given):
                self.__dict__.update(given)

        async def query(prompt, options):
            kit.runs.append((prompt, options.given))
            yield types.SimpleNamespace(text="working")
            if result is not None:
                yield ResultMessage(**result)

        kit.ToolAgentOptions, kit.query = ToolAgentOptions, query

        def sdk():
            if missing:
                raise RuntimeError("the Agent SDK is not installed; run: py -3.13 -m studio_jobs.producer setup")
            return kit

        for name, stand_in in (("assistant", lambda: "tool"), ("role", lambda: "You are the associate producer."), ("sdk", sdk)):
            self.addCleanup(setattr, producer, name, getattr(producer, name))
            setattr(producer, name, stand_in)
        return kit

    def test_the_agent_options_never_ask_and_allow_no_write_tool(self):
        self.engine()
        options = producer.agent_options()
        self.assertEqual(options["permission_mode"], "dontAsk")
        self.assertEqual(options["system_prompt"], {"type": "preset", "preset": "tool_code", "append": "You are the associate producer."})
        self.assertIn(os.path.expanduser("~/.tool/projects"), options["add_dirs"])
        self.assertEqual(options["env"], {producer.RUN_MARK: "1"})
        self.assertTrue(os.path.isdir(options["cwd"]))
        allowed = options["allowed_tools"]
        self.assertEqual([tool for tool in allowed if tool.split("(")[0] in ("Edit", "Write", "NotebookEdit")], [])
        self.assertEqual([tool for tool in allowed if tool in ("Bash", "PowerShell")], [])
        self.assertNotIn("model", options)

    def test_the_role_is_the_body_of_the_definition_file(self):
        home = os.path.join(self.root, "home")
        os.makedirs(os.path.join(home, ".tool", "agents"))
        with open(os.path.join(home, ".tool", "agents", "associate-producer.md"), "w", encoding="utf-8", newline="") as out:
            out.write("---\r\nname: associate-producer\r\ndescription: x\r\n---\r\n\r\nYou are JP's associate producer.\r\n")
        saved = producer.assistant, os.path.expanduser
        self.addCleanup(lambda: (setattr(producer, "assistant", saved[0]), setattr(os.path, "expanduser", saved[1])))
        producer.assistant, os.path.expanduser = (lambda: "tool"), (lambda path: path.replace("~", home))
        self.assertEqual(producer.role(), "You are JP's associate producer.")

    def test_a_run_goes_through_the_sdk_and_returns_text_cost_and_turns(self):
        kit = self.engine({"is_error": False, "result": PICTURE, "total_cost_usd": 0.25, "usage": {"input_tokens": 7}, "num_turns": 4, "session_id": "run-1"})
        answer = producer.run_agent("the prompt")
        self.assertEqual(answer, {"text": PICTURE, "cost_usd": 0.25, "usage": {"input_tokens": 7}, "turns": 4, "session": "run-1"})
        self.assertNotIn("resume", kit.runs[0][1])
        producer.run_agent("the next prompt", resume="run-1")
        self.assertEqual(kit.runs[1][1]["resume"], "run-1")
        self.assertEqual(len(kit.runs), 2)
        self.assertEqual(kit.runs[0][0], "the prompt")
        self.assertEqual(kit.runs[0][1]["permission_mode"], "dontAsk")

    def test_a_run_that_ends_in_an_error_or_with_no_result_raises(self):
        self.engine({"is_error": True, "result": "limit reached", "total_cost_usd": 0, "usage": {}, "num_turns": 1, "session_id": "run-1"})
        with self.assertRaisesRegex(RuntimeError, "ended in an error: limit reached"):
            producer.run_agent("the prompt")
        self.engine(None)
        with self.assertRaisesRegex(RuntimeError, "no result"):
            producer.run_agent("the prompt")

    def test_a_wake_without_the_sdk_says_how_to_install_it_and_keeps_the_events(self):
        self.engine(missing=True)
        self.hook("Stop")
        with self.assertRaisesRegex(RuntimeError, "studio_jobs.producer setup"):
            producer.wake("events")
        self.assertEqual(len(producer.pending()), 1)

    def test_the_status_line_counts_the_queue_and_the_days_spend(self):
        self.hook("Stop")
        self.assertIn("Events waiting: 1. Today: 0 runs, 0 US dollars. Picture: not written.", producer.status())


if __name__ == "__main__":
    unittest.main(verbosity=2)
