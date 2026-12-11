# Plan: Artemis as the studio assistant

The plan JP accepted on 2026-12-10 by answering its 20 questions (`docs/DECISIONS.md`, rows of 2026-12-10). It runs as he set it: no step is added, removed, reordered or changed without his consent (C128). Its issues are the group under the milestone `Group #3`.

## What JP asked for, in his words

- 2026-12-10: "I need an assistant that is actuallly forward thinking and can keep the full project in its scope, working on all ready tasks faithfully and accurately without constant supervision. I want it to be a true studio assistant"
- StudioPolicy `docs/DECISIONS.md:220`: "it needs to bring me questions as they come with zero delay from every session. It needs to lead sessions and ensure that everything is being executed properly. it needs to ensure that my will and standards are being executed everwhere, even when I am not looking."
- The vision of the full scan (#35, branch `full-scan`): "all aspects of my company, from studio policy, to AI policy, to project coordination, to financial planning and even marketing and distribution", and "will never ask me questions about something it already knows and can access its entire knowledgebase with ease"
- 2026-12-10, on straying: his words are in `docs/DECISIONS.md`, the row of 2026-12-10 on which projects Artemis works.

## Where Artemis stood on 2026-12-10

- From 2026-12-09 22:00 to 2026-12-10 10:00 the coordinator ran 16 passes and started 0 sessions: it starts a session only after a merge and skips a repository with a group in progress.
- No session had ever run inside it: its data folder held no session record.
- Sessions lived in memory only, a session whose turn ended was never resumed, and every unapproved command waited with no limit.
- Nothing watched pull requests, wrote a morning report or proposed the next work.
- The installed 1.3.0 looked for projects under `code-orrery`, and new versions could not install until the release fixes merged.

## Acceptance tests

Artemis is finished when all 13 pass, whatever its issues say.

| # | Test | Passes when |
|---|---|---|
| T1 | Overnight | JP leaves with Ready issues queued across the projects. At the start of day, read from the morning report, each one has merged or has 1 named blocker only JP can clear, and no Ready item waited more than 5 minutes for a session while the PC and the plan's usage limit had room (issue 245). |
| T2 | Restart | JP reboots mid-run. Every session continues within 10 minutes of sign-in. |
| T3 | Questions | A session's question reaches the window within 5 seconds, every open question is visible, and JP's answer reaches the session. |
| T4 | No re-asking | A question a `DECISIONS.md` row answers is answered from that row, with the row cited, and never reaches JP. |
| T5 | Full scope | The morning report covers every active project: what merged, what runs, what is blocked, what is next, and where the work drifted from the project's goal. |
| T6 | Forward thinking | For each project Artemis finds the gaps between its goal or Definition of Done and its open issues, and files them. |
| T7 | Follow-through | A failed check gets fixed and a stalled session resumed; after 3 failed attempts the item goes to JP with the reason. |
| T8 | Record | Every action Artemis takes is in its journal. |
| T9 | Domains | For each of the 5 domains the window shows its current state, and Artemis answers a question about it from the records with the source cited. |
| T10 | Evaluation | Every case of the evaluation set passes on every release, run in CI; a release that fails 1 case does not ship. |
| T11 | Finance | The report shows budget against actual per project from ERPNext, plus Artemis's plan usage and GitHub Actions spend, with no write to the books. |
| T12 | Marketing | Each product has a distribution plan with dates, a slip shows in the morning report, and nothing is published without JP's approval. |
| T13 | Phone | JP reads the report and answers a question from his phone. |

## How it works

- **Projects.** Every active project the daily routine covers: Beam first, then StudioPolicy, StudioOperations, StudioIssues, ProjectTemplate, FrappeStack, Artemis, ProtoZoa and UserFolder.
- **What it starts.** Anything in the Ready queue: "do", bug, found and handed-off issues, defects first.
- **Sessions at once.** At most 1 group per repository (C27), and no count of sessions in total (StudioPolicy `docs/DECISIONS.md:239`; issue 245). A session starts or resumes only while the PC has room: the processors' use, averaged over the last 60 seconds, under `supervisor.cpu_target`, and memory under `supervisor.memory_load_max` (admission control on measured load; Google SRE, "Handling Overload"). What is held waits in its order, defects first, and is never refused; the plan's usage limit holds every start until its reset.
- **Compartments.** Each session runs in its own worktree of its own repository and loads only that project's rules, memory and decision log, and each project has its own lane in the window and the morning report. A session stays on its task until it merges or is blocked: a problem it finds outside its task is opened with `--hand-off` and started by Artemis as its own session, and a blocker of its own task is handed off the same way while the task waits, blocked on it, with the blocker first in the queue (Kanban: new work enters the queue as its own item; blocked items and the expedite class).
- **Permissions.** What the studio guard allows runs without asking, its refusals stay refusals, and only a call the guard would prompt for waits for JP (policy as code).
- **Questions.** A question a `DECISIONS.md` row answers is answered from that row with the row cited and listed in the morning report; every other question reaches the window at once.
- **New work.** Artemis opens the issue; defects and fixes that follow an industry standard go to the Ready queue (StudioPolicy `docs/DECISIONS.md:200`), and every other issue waits for JP's "do", "later" or "won't do".
- **Retries.** 3 attempts, then the item is blocked with its reason and reaches JP (Google SRE: retry with a limit, then escalate).
- **Usage.** No dollar cap, as the work runs on the fixed-price plan (StudioPolicy `docs/DECISIONS.md:68`); at the plan's usage limit sessions pause and resume at its reset, and the morning report shows the usage against the plan's limits.
- **Power.** Artemis keeps the PC awake while sessions run and lets it sleep when the queue is empty.
- **The master.** Once T1 passes, Artemis is the master and the session artemis-57 is retired from that role; until then artemis-57 stays master.
- **Role.** Artemis leads sessions under StudioPolicy `docs/DECISIONS.md:177`, `:195` and `:220`, which supersede StudioOperations `docs/DECISIONS.md:30`, `:31` and `:35`. JP keeps "do", "later" and "won't do" on new features, every question no ruling answers, and art and looks (C36). Its role file ships from this repository.

## Parts, in build order

The session engine first, then the domains, then the phone. This session builds the engine; Artemis then runs the sessions that build the domains.

| Part | What it delivers | Tests | Issues |
|---|---|---|---|
| 0. Clear the path | Releases on GitHub Flow, the package builder fetched from `working`, the guard's refusals named again, the studio rule changes of 2026-12-10, Artemis installed on the `Orrery` layout | | #39, and the issues of StudioPolicy and StudioOperations this plan opened |
| 1. Lean core | A file or function stays only when a test needs it | all | #87 |
| 2. Supervisor | Starts Ready work in every active project while the PC has room, in compartments, resumes after a restart, keeps the PC awake | T1, T2, T8 | #88, #29 |
| 3. Follow-through | Resumes stopped sessions, sends failed checks back, archives merged sessions, blocks after 3 attempts | T1, T7 | #89 |
| 4. Question desk and knowledge index | Every open question listed by session; answered from the decision logs when a row holds the answer; the index of every project's records, kept up to the records on each pass of the service (issue 122) and searched by domain; JP's answers filed as rulings | T3, T4 | #84, #71, #75 |
| 5. Morning report | Every active project, read at the start of day | T5, T8 | #90 |
| 6. Forward planning | Files the gaps between each project's goal and its open issues | T6 | #91 |
| 7. The rest of a full assistant | Stops, archives and renames sessions; the project catalog JP switches between | | #3, #4, #16 |
| 8. Domain register, AI policy and evaluation | Studio policy, AI policy, projects, finance, and marketing and distribution, each with its view and records; AI policy covers the studio's AI rules, the evaluation set, and the terms and model changes of the AI vendors and model licenses the studio uses (NIST AI RMF GOVERN 6; ISO/IEC 42001 Annex A.10) | T9, T10 | #74, #76 |
| 9. Finance | Read-only ERPNext budget against actual per project, the budgets JP sets, Artemis's plan usage and Actions spend, a weekly report at the Wednesday audit and alerts at 75%, 90% and 100% of a budget | T11 | #77 |
| 10. Marketing and distribution | A plan with dates per product, ProtoZoa first; drafts and tracking, with every public step waiting for JP's approval | T12 | #92 |
| 11. Phone | The report and the questions on JP's phone, after T1 to T12 pass on the PC | T13 | #93 |

Returned to the backlog by this plan: #5, #35, #42 and draft pull request #40.
