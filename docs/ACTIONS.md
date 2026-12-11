# Actions Artemis takes and the journal entry each writes

Issue 29 carries out JP's ruling of 2026-12-05, `docs/DECISIONS.md:14`. An action is a call of `src/artemis` that changes something outside Artemis's own process: a session started, messaged, stopped, archived or renamed; a call of a session or of Artemis's own agent allowed or refused; an issue opened, closed or claimed; a worktree made or removed; a program started; a file written; the PC's sleep held. Each one writes its entry to the `journal` table of `artemis.db` through `producer.journal`, once it is done, and an action that fails writes its `_failed` entry before it raises.

`tests/test_producer.py`, `ActionsListCase`, reads this file: every function of `src/artemis` that holds a call changing something outside the process must have a row here, every row must name a function that exists, and every row under Actions must name a test that exists. A function with a new action and no row fails the suite.

## Actions

| Function | What it changes | Journal kinds | Test |
|---|---|---|---|
| `coordinator.py:worktree` | Fetches `origin/working` in the checkout, removes a clean worktree an earlier start left for the branch, and adds the session's worktree on a new branch or on that branch again (issue 111) | `worktree added`, `worktree removed`, `worktree_add_failed` | `test_coordinator.py:test_a_branch_left_with_no_commits_of_its_own_is_cut_again_from_the_base` |
| `coordinator.py:rebuild` | Fetches a session's branch from GitHub and adds its removed worktree again on that branch (issue 156) | `worktree added`, `worktree_add_failed` | `test_coordinator.py:test_a_removed_worktree_is_made_again_at_its_branch_on_github` |
| `projects.py:request_change` | Starts the session for 1 change JP makes to the project list in the window, or queues its issue (issue 16) | `project change` | `test_projects.py:test_each_change_starts_a_session_for_a_pull_request_into_studio_operations_and_is_journaled` |
| `projects.py:queue_change` | Opens the issue of 1 change to the project list and records JP's "do" on it with `open_steps.py decide` | `issue opened`, `decided`, `decide_failed` | `test_projects.py:test_queue_change_records_jps_do_with_open_steps_decide` |
| `coordinator.py:launch` | Starts a terminal tab that runs the session, when no service runs it | `launched`, `launch_failed` | `test_coordinator.py:test_a_terminal_tab_launched_and_one_that_fails_are_journaled` |
| `coordinator.py:record_and_launch` | Opens the session of every start, on JP's word or in the supervisor's pass | `start`, `start_failed` | `test_coordinator.py:test_each_start_is_journaled_once_its_session_opens_and_a_failed_one_too` |
| `coordinator.py:start` | The supervisor's start of a group: its worktree, then its session | `worktree added`, `start` | `test_coordinator.py:test_the_supervisors_start_journals_its_worktree_and_its_start` |
| `coordinator.py:open_issue` | Opens an issue on GitHub (`gh issue create`) | `issue opened`, `issue_open_failed` | `test_coordinator.py:test_an_issue_opened_on_github_and_one_that_fails_are_journaled` |
| `coordinator.py:close_issue` | Closes on GitHub an issue whose session could not start | `issue closed`, `issue_close_failed` | `test_coordinator.py:test_an_issue_closed_on_github_and_one_that_fails_are_journaled` |
| `coordinator.py:claim_issues` | Claims issues with `open_steps.py claim`, which labels them `in progress` | `claim`, `claim_failed` | `test_coordinator.py:test_a_claim_and_one_that_fails_are_journaled` |
| `coordinator.py:cleaned` | Records the worktrees and branches `open_steps.py next` removed before it named the next group | `cleanup` | `test_coordinator.py:test_the_cleanup_open_steps_next_names_is_journaled_and_no_cleanup_writes_nothing` |
| `coordinator.py:open_and_start` | The start on JP's word of new work: its issue, worktree, claim and session, and the issue closed again when the claim fails | `cleanup`, `issue opened`, `worktree added`, `claim`, `start`; `claim_failed`, `issue closed` | `test_coordinator.py:test_each_step_of_a_start_on_jps_word_is_journaled_in_order` |
| `coordinator.py:start_existing` | The start on JP's word of issues that exist | `cleanup`, `start` | `test_coordinator.py:test_a_start_of_existing_issues_and_its_cleanup_are_journaled` |
| `knowledge.py:build` | Fetches `origin/working` in each checkout and brings the knowledge index up to the records: adds new and changed entries, removes gone ones, fills missing vectors (issue 122) | `knowledge index`, `knowledge_failed` | `test_knowledge.py:test_each_build_of_the_index_is_journaled_and_a_failed_one_too` |
| `knowledge.py:ask_model` | A model run with no tools, always through `producer.run` | `agent run`, `agent_run_failed` | `test_producer.py:test_a_model_run_with_no_tools_is_journaled` |
| `knowledge.py:track_rulings` | Names on JP's answer the decision log row that files it | `ruling filed` | `test_knowledge.py:test_known_bad_an_answer_no_row_files_is_listed_until_a_row_quoting_it_lands` |
| `planner.py:open_gap` | Opens a gap's issue with `open_steps.py open` | `issue opened`, `issue_open_failed` | `test_planner.py:test_each_issue_a_gap_opens_is_journaled_and_a_failure_too` |
| `planner.py:plan` | The night's forward planning of each project | `plan`, `plan_failed` | `test_planner.py:test_a_night_is_marked_first_and_every_project_journaled` |
| `producer.py:data_folder` | Moves the data folder of StudioOperations 1.26.0 and earlier to Artemis's own | `data moved`, `data_move_failed` | `test_producer.py:test_the_move_of_the_data_folder_and_a_failed_one_are_journaled_in_the_folder_kept` |
| `producer.py:setup` | Installs the Agent SDK with pip | `setup`, `setup_failed` | `test_producer.py:test_the_install_of_the_agent_sdk_is_journaled_and_a_failed_one_too` |
| `producer.py:run` | 1 run of the model in its run folder, whatever its kind | `agent run`, `agent_run_failed` | `test_producer.py:test_each_run_of_the_model_is_journaled_and_a_failed_one_too` |
| `producer.py:run_agent` | Runs the agent with its tools; each tool call passes the tool guard's hook | `agent tool call`, `agent run` | `test_producer.py:test_a_run_of_the_agent_journals_each_tool_call_and_the_run` |
| `producer.py:approve` | Allows or denies, on JP's word, a call of his conversation outside the allowed list | `approval asked`, `approval` | `test_producer.py:test_known_bad_in_jps_conversation_a_call_outside_the_list_waits_for_his_approval` |
| `producer.py:put_question` | Puts a session's question in the broker, held until its journal entry is written, then in the state asked (issue 160) | `session question` | `test_sessions.py:test_known_bad_a_sessions_question_is_journaled_before_any_reader_can_take_it_from_the_broker` |
| `producer.py:ask_jp` | Puts a session's question in the broker for the service's screen, which answers it or opens it to JP (issue 153) | `session question` | `test_producer.py:test_a_sessions_question_reaches_the_broker_naming_the_session` |
| `producer.py:save_pasted` | Writes a picture JP pasted to the work folder | `pasted` | `test_producer.py:test_a_pasted_picture_is_journaled_with_its_path` |
| `producer.py:set_settings` | Keeps the model and effort JP set | `settings` | `test_producer.py:test_what_jp_sets_holds_for_the_next_run_and_bad_values_change_nothing` |
| `producer.py:take_answer` | Closes a question with JP's answer, which the session waiting on it reads | `answer` | `test_producer.py:test_an_answer_closes_its_question_once_and_a_skip_closes_it_with_no_words` |
| `producer.py:ask` | Answers JP's question with a run of the agent | `ask` | `test_producer.py:test_a_question_is_answered_with_the_record_and_its_cost_journaled` |
| `producer.py:chat` | 1 turn of JP's conversation, resumed or started again | `ask`, `chat_resume_failed` | `test_producer.py:test_a_conversation_resumes_the_same_run`, `test_producer.py:test_a_conversation_that_cannot_be_resumed_starts_again` |
| `producer.py:sweep_questions` | Withdraws a question nothing waits on | `question withdrawn` | `test_producer.py:test_known_bad_a_terminal_sessions_question_nothing_waits_on_is_withdrawn` |
| `producer.py:look_over` | Runs the supervisor's pass and rewrites `poll.json`, which StudioPolicy's guard reads | `poll`, `poll_record_failed`, `coordinate_failed` | `test_coordinator.py:test_each_write_of_the_poll_record_is_journaled`, `test_coordinator.py:test_a_poll_record_that_cannot_be_written_does_not_stop_the_service` |
| `producer.py:site` | The window's routes: each calls 1 action of this list, which writes its entry | `session message`, `session stopped` and the kinds of the actions it calls | `test_sessions.py:test_the_window_lists_messages_and_stops_sessions` |
| `report.py:make` | Writes the morning report to `report.md` | `report`, `report_failed` | `test_report.py:test_each_build_is_journaled`, `test_report.py:test_a_build_that_fails_is_journaled_and_the_service_goes_on` |
| `places.py:refresh_apart` | Starts `python -m artemis places`, the refresh of the Portfolio and Studio snapshot of GitHub, in a process of its own (issue 140) | `places refresh started`, `places_refresh_failed` | `test_places.py:test_known_bad_the_refresh_runs_in_a_process_of_its_own_one_at_a_time_and_is_journaled` |
| `report.py:keep_day` | Writes the report as its day's report in the `reports` folder and removes the days past `days_kept`, which the Report place lists (issue 140) | `report kept`, `report_keep_failed` | `test_report.py:test_each_day_is_kept_and_the_days_past_the_number_kept_are_dropped_and_journaled` |
| `review.py:open_breach` | Opens and claims a breach's issue with `open_steps.py open --claim` | `issue opened`, `issue_open_failed` | `test_knowledge.py:test_the_issue_a_breach_opens_and_claims_is_journaled_and_a_failure_too` |
| `review.py:check` | Checks a turn and sends the session each breach, through `Sessions.send` | `turn check`, `session message` | `test_knowledge.py:test_known_bad_a_call_that_breaks_a_rule_goes_back_to_its_session_and_is_opened` |
| `sessions.py:Session.put` | Puts a session's question or permission request in JP's window | `session question` | `test_sessions.py:test_each_allow_and_deny_of_a_sessions_call_is_journaled_with_who_decided` |
| `sessions.py:Session.permission` | Allows or denies a session's call, by the guard in sign-off mode auto, by Artemis from a ruling or a standard, or on JP's word, and answers its question from a ruling or a standard | `session permission`, `answered by Artemis` | `test_sessions.py:test_each_allow_and_deny_of_a_sessions_call_is_journaled_with_who_decided`, `test_sessions.py:test_known_bad_a_question_a_ruling_answers_never_reaches_jp` |
| `sessions.py:Session.screened` | Checks a session's question or permission request against the rulings and the standards before JP sees it (issue 153) | `session question`, `screen_failed`, and the kinds of `screen.py:finish` | `test_sessions.py:test_known_bad_a_question_a_ruling_answers_never_reaches_jp`, `test_sessions.py:test_known_bad_a_permission_request_a_standard_decides_is_allowed_or_denied_by_artemis` |
| `screen.py:finish` | Answers a session's question from the ruling or the standard that decides it, writing 1 line in JP's conversation, or opens it to JP with the standards checked (issue 153) | `answered by Artemis`, `question to JP` | `test_screen.py:test_known_bad_a_question_a_ruling_settles_is_answered_from_it_and_never_reaches_jp`, `test_screen.py:test_known_bad_a_question_a_standard_settles_is_answered_from_it_and_never_reaches_jp`, `test_screen.py:test_a_question_nothing_settles_reaches_jp_naming_the_standards_checked_and_why_none_decides` |
| `screen.py:check` | Checks 1 question the guard put and finishes it; a failed check opens it to JP | `screen_failed`, and the kinds of `screen.py:finish` | `test_screen.py:test_known_bad_a_check_that_fails_never_answers_and_sends_the_question_to_jp` |
| `screen.py:overturn` | Sends JP's words overturning an answer Artemis gave to the session that asked, through `Sessions.send` | `answer overturned`, `session message` | `test_screen.py:test_jp_overturns_an_answer_from_his_conversation_and_his_words_reach_the_session` |
| `sessions.py:Session.run` | Starts the session's program with its first message, and closes the program of a session that fails (issue 172) | `session started`, `session failed` | `test_sessions.py:test_a_session_started_and_one_resumed_are_journaled`, `test_sessions.py:test_known_bad_a_session_that_fails_closes_its_program` |
| `sessions.py:Session.send` | Sends the session its next message, through `Sessions.send` | `session message` | `test_sessions.py:test_a_message_sent_and_one_that_fails_are_journaled` |
| `sessions.py:Session.stop` | Interrupts and closes the session's program, through `Sessions.stop` | `session stopped` | `test_sessions.py:test_every_stop_is_journaled_held_or_not_and_a_failed_stop_too` |
| `sessions.py:Sessions.open` | Opens a session or resumes one under its own id, and opens none that a session of Artemis or a live process of the session program still runs (issue 172) | `session started`, `session resumed`, `session not opened` | `test_sessions.py:test_a_session_started_and_one_resumed_are_journaled`, `test_sessions.py:test_known_bad_a_resume_while_the_first_process_still_runs_opens_no_second_one` |
| `sessions.py:Sessions.resume` | Resumes a session a restart or follow-through ended; archives it when its issues are closed, and makes its removed worktree again from its branch on GitHub or blocks it (issue 156) | `session resumed`, `session archived`, `worktree added`, `session question` | `test_sessions.py:test_a_session_started_and_one_resumed_are_journaled`, `test_sessions.py:test_known_bad_a_session_whose_issues_are_closed_is_archived_and_never_resumed`, `test_sessions.py:test_known_bad_a_missing_folder_with_no_branch_on_github_blocks_the_item_and_does_not_fail` |
| `sessions.py:Sessions.send` | Sends a session a message from JP, follow-through or the turn check | `session message`, `session_message_failed` | `test_sessions.py:test_a_message_sent_and_one_that_fails_are_journaled` |
| `sessions.py:Sessions.stop` | Stops a session, held on JP's word or not | `session stopped`, `session_stop_failed` | `test_sessions.py:test_every_stop_is_journaled_held_or_not_and_a_failed_stop_too` |
| `sessions.py:Sessions.interrupt` | Stops the turn a session is writing at JP's Stop or Escape and leaves the session running | `session interrupted`, `session_stop_failed` | `test_sessions.py:test_an_interrupt_stops_the_turn_keeps_the_session_and_is_journaled` |
| `sessions.py:Sessions.archive` | Stops a session and marks it archived | `session archived` | `test_sessions.py:test_an_idle_session_whose_issues_are_closed_is_archived_and_one_with_an_open_issue_runs_on` |
| `sessions.py:Sessions.rename` | Gives a session a new title | `session renamed` | `test_sessions.py:test_a_session_is_renamed_only_to_a_title_c129_sets_and_resumes_under_it` |
| `sessions.py:Sessions.close` | Stops every session as the service stops | `session stopped` | `test_sessions.py:test_the_service_stopping_journals_each_session_it_stops` |
| `sessions.py:Sessions.tidy` | Archives each idle session whose issues are closed | `session archived` | `test_sessions.py:test_an_idle_session_whose_issues_are_closed_is_archived_and_one_with_an_open_issue_runs_on` |
| `supervisor.py:next_ready` | Runs `open_steps.py next`, which first removes the checkout's finished worktrees and branches | `cleanup` | `test_supervisor.py:test_the_worktrees_and_branches_open_steps_next_removes_are_journaled` |
| `supervisor.py:keep_awake` | Holds the PC awake while a session runs, or lets it sleep | `keep awake` | `test_supervisor.py:test_each_change_of_the_hold_on_the_pcs_sleep_is_journaled` |
| `supervisor.py:block` | Stops a blocked item's session and puts its reason to JP | `session stopped`, `session question` | `test_sessions.py:test_a_blocked_item_journals_its_stop_and_the_question_put_to_jp` |
| `supervisor.py:nudge` | Sends a session what remains of its group | `session message` | `test_sessions.py:test_follow_through_journals_the_message_it_sends` |
| `supervisor.py:resumed` | Resumes a session through `Sessions.resume` and reports whether it resumed, was archived or was blocked (issue 156), or passes over one a live process still runs (issue 172); a session of a split group milestone takes the whole group, or is archived when another session of it runs (issue 162) | `session resumed`, `session archived`, `supervise` | `test_sessions.py:test_follow_through_archives_a_stopped_session_whose_issues_closed`, `test_supervisor.py:test_known_bad_a_session_a_live_process_still_runs_is_not_resumed_and_spends_no_attempt` |
| `supervisor.py:retire` | Archives a session of a group milestone that a split start left, once another session of the group works the whole group (issue 162), through `Sessions.archive`, or in the ledger and the journal when no process runs it | `session archived` | `test_supervisor.py:test_a_restart_resumes_1_session_of_a_split_group` |
| `supervisor.py:set_aside` | Archives a session whose group in progress a session outside Artemis's ledger runs, so it is never resumed beside it (issue 163) | `session archived` | `test_supervisor.py:test_a_session_on_part_of_a_group_another_session_holds_is_set_aside` |
| `supervisor.py:adopt` | Gives a group in progress that no session holds 1 session under its claim: resumes the session Artemis last started for it from its conversation, found again in the journal when the ledger lost it, or starts a new one through `coordinator.start_claimed` (issue 163) | `session resumed`, `start`, `supervise` | `test_supervisor.py:test_known_bad_a_session_the_ledger_lost_is_resumed_from_its_conversation` |
| `supervisor.py:follow` | Resumes a session that stopped or failed, or whose blocker closed | `session resumed`, `supervise` | `test_sessions.py:test_follow_through_journals_the_resume_of_a_stopped_session` |
| `supervisor.py:supervise` | 1 pass: resumes, starts and holds sessions | `supervise`, and the kinds of the actions it calls | `test_supervisor.py:test_known_bad_ready_work_starts_with_no_merge` |
| `tool_guard.py:hook` | Passes or refuses each tool call of an unattended run of the agent | `agent tool call` | `test_tool_guard.py:test_known_bad_each_tool_call_of_the_agent_is_journaled_with_the_guards_decision` |
| `tool_guard.py:ask_hook` | Passes each tool call of JP's conversation, or puts it to him | `agent tool call` | `test_tool_guard.py:test_known_bad_each_tool_call_of_the_agent_is_journaled_with_the_guards_decision` |

## Records

These write Artemis's own records, not actions on anything else; the action each record belongs to is journaled by its row above.

| Function | Record it writes |
|---|---|
| `coordinator.py:write_ledger` | `coordinator.json`, the sessions Artemis started, which StudioPolicy's guard reads; it keeps each entry written after the copy it writes was read (issue 163) |
| `sessions.py:mark` | A session's fields in `coordinator.json` |
| `sessions.py:Session.step` | The session's own record, `sessions\<id>.jsonl` |
| `producer.py:write_atomic` | Any file its caller names, whole or not at all; each caller is a row above or here |
| `producer.py:trace` | A run's `messages.jsonl` in its run folder |
| `producer.py:standard_streams` | Nothing on disk: it opens the null device as `sys.stdout` and `sys.stderr` when they are None under `pythonw.exe` (issue 110) |

## Checks

These name commands to judge them and run none.

| Function | What it reads |
|---|---|
| `tool_guard.py:git_refusal` | The words of a git command the agent asks to run |
