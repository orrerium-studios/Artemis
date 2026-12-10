# Artemis scan against its goal and industry standards

Issue #35, carrying out JP's ruling of 2026-12-09 (the scan row of `docs/DECISIONS.md`). Measured 2026-12-09 between 15:00 and 16:00 on JP's PC.

JP's words for what Artemis is to be, and his words on how it compares with ProtoZoa, are in `docs/DECISIONS.md:15`. This report takes each part of them in turn: studio policy, AI policy, project coordination, financial planning, marketing and distribution, the knowledge base reached through compartmentalization and procedure, and never being asked what Artemis already knows. On ProtoZoa, JP set that Artemis is in-house only and need not match it.

## What was measured

- Code on `origin/working` at f07c4de: `src/artemis` (1,660 lines of Python, 267 of page code), `app/` (128 lines), `install/` (206 lines), `scripts/` and 5 test files. Also the open branches `poll-record` (PR #32) and `pascal-layout` (PR #38).
- The decision log (8 rows before this scan's), `DEFINITION_OF_DONE.md`, `README.md`, the 10 open issues before this scan, the checks, rulesets and the 2 releases on GitHub.
- The agent definition `associate-producer.md` in the user folder's agents folder (69 lines), which lives outside this repository.
- On JP's PC, read only:
  - the scheduled tasks under `\Orrerium\` and `\OrreriumStudios\`;
  - the program listening on port 8765;
  - `%LOCALAPPDATA%\Programs\Artemis`;
  - both data folders, `%LOCALAPPDATA%\OrreriumStudios\Artemis` and `...\studio-operations\producer`, each `artemis.db` opened with `mode=ro`;
  - the deploy logs in `C:\ProgramData\OrreriumStudios\deploy`.
- Nothing was started, stopped or changed on the PC.
- ProtoZoa's pieces were read from Project Glass Spear `origin/working` at d310511. Its scan, `docs/protozoa-scan.md`, gave this report its shape.
- Each finding names the file and line, or the command and its result. A finding marked "inferred" was read from code and not run.

## The state on this PC

The Artemis in this repository does not run. Every live behavior JP sees today comes from the older copy in studio-operations.

| Measured | Result |
|---|---|
| Task `\Orrerium\Associate producer` | Runs `C:\WINDOWS\pyw.exe -3.13 -m studio_jobs.producer service`, last started 2026-12-09 10:47:21, state Running |
| Port 8765 | Held by `pythonw.exe -m studio_jobs.producer service` (pid 9096) |
| Installed packages | `artemis` 1.0.1 and `studio-jobs` 1.27.0, both in Python 3.13 |
| `deploy\Artemis.log` | "2026-12-05T21:00:34 Installed Artemis 1.0.1 over no earlier version: 5 files, the smoke test passed" |
| `deploy\Artemis.status.json` | checked 2026-12-09T15:15:22, "up to date", 1.0.1 |
| `%LOCALAPPDATA%\Programs\Artemis` | Holds `1.26.2`, `1.27.0` and `current`, all studio-operations versions. Artemis's `1.0.1` folder is gone |
| Artemis's data folder `OrreriumStudios\Artemis` | `artemis.db` last written 2026-12-05 21:25:48: 844 journal entries, 77 runs, 13 facts |
| The old data folder `studio-operations\producer` | Written 2026-12-09 15:27: 894 journal entries since 2026-12-05 21:01, 52 runs, 1 fact, 20 events queued |
| Releases | v1.0.0 and v1.0.1, 2026-12-06 (UTC). `working` is 5 commits ahead of `main` |
| Checks | `ci` passed on `working` at f07c4de (push, 2026-12-09 10:53 UTC). Rulesets `main`, `version-tags` and `working` are active |

The knowledge is split. 13 facts Artemis read from the records before 2026-12-05 are in a store the running program does not read. Every wake since 2026-12-07 16:35 runs on the other store. The run that installed 1.0.1 reported success, and its check still says "up to date". That is defect #45.

## Answer 1: is it structured correctly?

For what it was built to be, a tracker of 1 game project with a coordinator for the studio's repositories, most of the structure is sound. These parts meet the standard they name:

| Part | Standard | Evidence |
|---|---|---|
| No step asks JP directly. A wake names what it needs with the decisions each answer changes and the records it searched. The broker drops what is held, waiting, outside the focus, changes nothing or names no search, ranks the rest and hands JP 1 question | Kanban Method pull with explicit policies (Anderson, Kanban, 2010); the question broker of Project Glass Spear | `producer_store.py:168-195`, `producer.py:366-385` |
| Before a question reaches JP, a separate run searches the records for its answer, and a question the records answer is closed as a deduced fact with its basis | `DECISIONS.md:15`; ISO 9001:2015 clause 7.5 | `producer.py:555-584`, `producer_store.py:136-149`. Measured: 14 questions deduced across both stores, 1 set aside, none answered or skipped by JP |
| Each model run keeps its prompt, every SDK message, its answer and a record with seconds, cost and tokens | OpenTelemetry semantic conventions for generative AI | `producer.py:483-552`; 79 run folders in `OrreriumStudios\Artemis\runs`, 52 in the old one |
| SQLite in WAL mode with a 15-second busy timeout, 1 transaction per call, so the service, hooks and commands share it | SQLite WAL documentation | `producer_store.py:24-45` |
| Writes of the picture and the ledger are atomic | POSIX `rename` atomicity, as `os.replace` gives on Windows | `producer.py:124-130` |
| Every recommendation names its standard and its decision log row, or it is taken out and journaled | Studio C16 | `producer.py:265-278`, `coordinator.py:43-80`. Measured: 19 refusals journaled |
| The coordinator pulls the next group when a group's pull request merges, records the session before it opens, and never starts one twice | Kanban Method (Anderson, 2010); write-ahead logging | `coordinator.py:166-174`, `:267-300` |
| A failed wake or a failed look is journaled and the service goes on, with a pause before the next try | Google SRE book, chapter 22, addressing cascading failures | `producer.py:186-201`, `:1001-1037` |
| Releases are pull requests into `main` behind required checks on a self-hosted runner, with version tags locked | Continuous Integration (Fowler, 2006); GitFlow (Driessen) | `.github/workflows/ci.yml`; `gh api repos/orrerium-studios/artemis/rulesets` |

Where it is not structured correctly is in the part of JP's words that is new, all aspects of his company. Artemis has 1 compartment, ProjectBeam. `artemis.json:10` sets `"focus": "ProjectBeam"`, and every run is told that about any other project it "state[s] no drift, recommend[s] nothing and never name[s] a need" (`producer.py:298`). Studio policy, AI policy, finance, marketing and distribution have no record home Artemis reads, no section in its picture and no key space in its facts (findings B to F). Its knowledge is 1 markdown file rewritten whole at each wake, with every fact sent into every prompt and no search (finding G). Under those sits the live state above: the program from this repository is not the one running.

## Answer 2: what is missing

Verdicts: PRESENT, PARTIAL, MISSING, DEFECT. "Covered" names the open issue that already holds the work; covered work is not proposed again.

### A. Project coordination

| # | Verdict | Finding | Evidence | Standard | Covered |
|---|---|---|---|---|---|
| A1 | PRESENT | After a merge, the coordinator starts the next group's session in a worktree of its own, titled as C129 sets, with the claim as its first message | `coordinator.py:131-174`, `:267-300` | Kanban Method (Anderson, 2010) | |
| A2 | PARTIAL | The coordinator does not run: the program on the task is the old copy, whose ledger and journal are in the old data folder | the state table above | Continuous Delivery (Humble and Farley, 2010) | studio-operations #116; #45 |
| A3 | PARTIAL | Attention goes to 1 project. Other company projects get a log line only, and no question about them reaches JP | `artemis.json:10`; `producer.py:281-300`; `producer_store.py:152-165` | Portfolio management (PMI, The Standard for Portfolio Management, 2017) | #4, #16 |
| A4 | MISSING | Artemis cannot run a command JP approves, do work itself or search the web; its tools are read only, plus `start`, `message` and filing a ruling | `artemis.json:32-56` | Studio C29 | #3 |
| A5 | PARTIAL | A session cannot tell when Artemis is not functioning: no poll is recorded | no `poll.json` written at f07c4de | Google SRE book, chapter 6, monitoring | #31 (PR #32) |
| A6 | PARTIAL | Claims and the session account | | Studio C28 | #5 |

### B. Studio policy

| # | Verdict | Finding | Evidence | Standard | Covered |
|---|---|---|---|---|---|
| B1 | PARTIAL | Artemis reads and files studio-policy rulings, and its coordinator follows C27 to C130. Nothing compares the rules in force with what sessions did: no check that a merged pull request closed a claimed issue, or that a C-numbered rule has its enforcement | `producer.py:258-263`; `grep -n "CONTROLS" src` finds nothing | ISO 9001:2015 clause 9.2, internal audit | not covered |
| B2 | MISSING | The weekly audit that does this is studio-operations' `studio_jobs audit`, outside Artemis. Artemis does not read its result into its picture | `grep -rn -i "weekly.md" src` finds nothing; the program reads only `AUDIT["weekly"]["open_projects"]`, at `producer.py:284` | ISO 9001:2015 clause 9.3, management review | not covered |

### C. AI policy

| # | Verdict | Finding | Evidence | Standard | Covered |
|---|---|---|---|---|---|
| C1 | MISSING | No AI policy exists to keep track of. In studio-policy, `git grep -i "ai policy\|acceptable use\|ISO/IEC 42001\|NIST AI"` on `origin/working` finds 1 unrelated proposal line and no policy | `docs/PROPOSALS.md:15` of studio-policy | NIST AI RMF 1.0, GOVERN 1; ISO/IEC 42001:2023 clause 5.2 | not covered |
| C2 | MISSING | No register of the AI systems the studio runs (Artemis, ProtoZoa, the local agent in `D:\LocalAI`, the sessions), their models, data and owners | no such record in any repository read | NIST AI RMF 1.0, GOVERN 1.6, inventory of AI systems | not covered |
| C3 | DEFECT | Artemis's own agent may do more than its instructions allow, and nothing but its prompt limits it: `Bash(git -C:*)` matches every git subcommand, and `Edit(~/code-orrery/**/docs/DECISIONS.md)` matches main checkouts | `artemis.json:40`, `:52`; `producer.py:251-256` (inferred: the permission match was read from the rule, not run) | OWASP Top 10 for LLM Applications 2025, LLM06 | #44 |
| C4 | DEFECT | Any web page open in JP's browser can start an agent run through the page, and read the picture through DNS rebinding | measured with Starlette's test client: a foreign `Origin` and `Host` reach the handler, and `GET /picture.md` with a foreign `Host` answers 200 | OWASP CSRF Prevention Cheat Sheet; OWASP LLM01:2025 | #43 |
| C5 | MISSING | No evaluation set checks Artemis's answers: whether it asks what the records hold, whether each line names its record, whether a recommendation passes C16. ProtoZoa has the harness for this | `ls tests` holds no evaluation set; ProtoZoa `review/glass_spear/questions.py:1-148`, `scripts/ask_platforms.py` | NIST AI 600-1, MEASURE 2.3 | not covered |
| C6 | PARTIAL | The agent's role, the 1 file that says who Artemis is, lives in the user folder, not in this repository: no release ships it and no test reads it | `producer.py:416-421`; `README.md`, "The agent" | Twelve-Factor App, I Codebase | not covered |

### D. Financial planning

| # | Verdict | Finding | Evidence | Standard | Covered |
|---|---|---|---|---|---|
| D1 | MISSING | Artemis holds no budget, revenue, cost or cash record of the company and reads none. ERPNext runs on this PC (frappe-stack, D-001 and D-002), answering `200` on `127.0.0.1:8080`, but the only use Artemis's side makes of it is the book job writing ProjectBeam tasks | `studio_audit.json:18` `book`; studio-operations `src/studio_jobs/book.py:15-18`; `grep -rn -i "financ\|budget" src skills` finds nothing | ERPNext Accounts and Budget; FinOps Framework, "Inform" phase | not covered |
| D2 | MISSING | Artemis's own spend has no limit. Measured: 129 runs for 311.85 US dollars from 2026-12-02 to 2026-12-09, up to 14.98 US dollars for 1 run, with no cap per day or per run | both stores, `runs` table; `grep -rn -i "budget\|max_cost" src` finds nothing | FinOps Framework, budgets and alerts | not covered |
| D3 | DEFECT | The day's spend shown leaves out review runs: 5 runs, 5.99 US dollars | `producer.py:711-715`, `:762-770` | FinOps Framework, cost allocation | #46 |
| D4 | PARTIAL | Cost is taken from the SDK's `total_cost_usd`, not priced from a rate table, so it cannot be checked against the provider's bill | `producer.py:525`; ProtoZoa `review/glass_spear/cost.py:16-44` prices each call from dated rates | FinOps Framework, data ingestion and normalization | not covered |

### E. Marketing and distribution

| # | Verdict | Finding | Evidence | Standard | Covered |
|---|---|---|---|---|---|
| E1 | MISSING | No record of a product's launch, its store pages, its release calendar or its channels, and no section of the picture for them. `grep -rn -i "marketing\|distribution\|steam\|store page" src skills` finds nothing | | Go-to-market plan; PMI, The Standard for Portfolio Management, 2017 | not covered |
| E2 | MISSING | The studio's 2 tools for this are not connected: ProtoZoa, a social media assistant, and Frappe CRM (frappe-stack D-007). Artemis reads neither | frappe-stack `README.md:3` | ISO 15489-1:2016, records systems identified | not covered |

### F. Compartmentalization by domain

| # | Verdict | Finding | Evidence | Standard | Covered |
|---|---|---|---|---|---|
| F1 | PARTIAL | The only compartment is the project: a fact's key starts with its project, and a question outside the focus is set aside | `producer_store.py:152-165`; `producer.py:298` | ISO 15489-1:2016, records classification | #4, #16 for projects |
| F2 | MISSING | No domain register naming, for each of studio policy, AI policy, projects, finance, and marketing and distribution, its record home, who rules in it and what Artemis may do there. The agent's tools and folders are 1 list for all | `artemis.json:26-56` | ISO 15489-1:2016, records classification; NIST SP 800-53 AC-6, least privilege | not covered |

### G. The knowledge base and retrieval

| # | Verdict | Finding | Evidence | Standard | Covered |
|---|---|---|---|---|---|
| G1 | PARTIAL | The knowledge is the records themselves, decision logs on `origin/working` and git, which the agent reads with Grep and Read at each run. That keeps 1 source of truth (C78), but there is no index: each wake searches again from nothing | `producer.py:246-249`, `:575` | ISO 30401:2018, knowledge management systems | not covered |
| G2 | PARTIAL | Every fact and every waiting question goes into every prompt as JSON, with no search and no domain filter. It holds while there are 14 facts and will not hold for every aspect of the company | `producer_store.py:126-133` | Retrieval-augmented generation (Lewis et al., 2020) | not covered |
| G3 | PARTIAL | The picture is 1 markdown file of 32,374 bytes, rewritten whole at each wake; a session's brief is cut at 10,000 characters | `producer.py:53`, `:604`; `OrreriumStudios\Artemis\picture.md` | ISO 15489-1:2016, records kept as units | not covered |
| G4 | DEFECT | The facts are split across 2 stores: 13 deduced facts in Artemis's store, which the running program does not read, and 1 in the old store | the state table above | Studio C78 | studio-operations #116; #45 |
| G5 | PARTIAL | An answer JP gives in the window is kept only as a fact in `artemis.db`, not filed in a decision log, so a ruling given there is not in the record C121 names. Measured: no fact with state `known` yet, so nothing is lost so far | `producer.py:839-844`; `producer_store.py:197-205` | Studio C79, C121 | not covered |

### H. The question broker

| # | Verdict | Finding | Evidence | Standard | Covered |
|---|---|---|---|---|---|
| H1 | PRESENT | 1 question at a time, ranked by decisions changed then age; held and waiting keys are never asked again; a skipped question is held as unknown | `producer_store.py:168-205` | Kanban Method, explicit policies | |
| H2 | PRESENT | A need with no record searched or no decision changed is set aside with its reason | `producer_store.py:177` | `DECISIONS.md:15` | |
| H3 | PARTIAL | The broker is a second implementation of ProtoZoa's `broker.py`, as its own header says, with the same mechanism and none of the code shared | `producer_store.py:6-9`; Glass Spear `review/glass_spear/broker.py:34-86` | Studio C78 | not covered |
| H4 | PARTIAL | Artemis shows its question only in the window and sends no notice; a question waits unseen while JP does not open it, with no age limit. Whether the start of day counts these questions was not measured | `producer.py:773-789` | Kanban Method, visualize the work (Anderson, 2010) | not covered |

### I. The record of every action

| # | Verdict | Finding | Evidence | Standard | Covered |
|---|---|---|---|---|---|
| I1 | PARTIAL | Wakes, reviews, chats, refusals, settings, answers, starts, looks and messages are journaled. Starting a new conversation (`POST /new`) clears the chat and journals nothing | `producer.py:928-932` | ISO 9001:2015 clause 7.5; NIST SP 800-53 AU-2, AU-12 | #29 (`DECISIONS.md:14`) |
| I2 | DEFECT | `POST /new` answers 409 without reading the request, as studio-operations 134 fixed in its copy only | `producer.py:928-930` | RFC 9110 section 15.5.10 | #36 |

### J. Reliability

| # | Verdict | Finding | Evidence | Standard | Covered |
|---|---|---|---|---|---|
| J1 | MISSING | No backup of `artemis.db`, `picture.md` or `coordinator.json`, and no tested restore. The deploy folder's `backup-Artemis-20261205-210019` holds the installed program, not the data | `grep -rn -i backup src` finds nothing; `C:\ProgramData\OrreriumStudios\deploy` | 3-2-1 backup rule; NIST SP 800-34 Rev. 1 section 3.4 | not covered |
| J2 | MISSING | No retention: the journal, run records and run folders grow with no limit. Measured: 79 run folders, 1 for each run | `grep -rn -i "retention\|prune" src` finds nothing | Twelve-Factor App, XI Logs; ISO 15489-1:2016, disposition | not covered |
| J3 | PARTIAL | The schema has no version: tables are made with `create table if not exists`, and a column added later is never applied to an existing file | `producer_store.py:10-18` | Versioned schema migrations (Ambler and Sadalage, Refactoring Databases, 2006) | not covered |
| J4 | DEFECT | The install's check passes while the task runs another program, and the release pull keeps reporting "up to date" | the state table above; `install/smoke.py:16-43` | Continuous Delivery (Humble and Farley, 2010) | #45 |
| J5 | PARTIAL | No health route and no outside probe. The task restarts the service on failure (`-RestartCount 999`), but a service that hangs is never noticed | `install/install_release.ps1:142`; routes at `producer.py:959-962` | Google SRE book, chapter 6 | #31 for the poll record |
| J6 | DEFECT | The page answers any web page | as C4 | OWASP CSRF Prevention Cheat Sheet | #43 |

### K. Tests and the release path

| # | Verdict | Finding | Evidence | Standard | Covered |
|---|---|---|---|---|---|
| K1 | PRESENT | 159 test functions over the program, the coordinator, the page in Microsoft Edge with axe-core, the packaged window and the scripts, run on every pull request on the self-hosted runner | `grep -c "def test_" tests/*.py scripts/test_*.py`; `ci.yml:126` | Continuous Integration (Fowler, 2006) | |
| K2 | MISSING | The project's test command is not under `tests` in studio-operations `studio_audit.json`, so the weekly audit reports it as a gap | `studio_audit.json:46-53` on studio-operations `origin/working` lists 6 projects, not Artemis | Studio C105 | not covered |
| K3 | PARTIAL | No coverage measure, linter, type check or dependency audit in the checks | `pyproject.toml`; `ci.yml` | ISO/IEC 25010:2023, maintainability | not covered |
| K4 | PARTIAL | The Definition of Done's step 4, "Measured run", has no gate report in `gate\`: the folder holds only `.gitkeep` | `ls gate` | Definition of Done; Scrum Guide 2020 | not covered |
| K5 | PARTIAL | 5 commits on `working` are not released; the release flow is moving to GitHub Flow | `git rev-list --count origin/main..origin/working` gives 5 | GitHub Flow | #39 |
| K6 | PARTIAL | Paths and names are moving to the PascalCase layout | PR #38 | Studio layout ruling | #37 |
| K7 | DEFECT | A second copy of the whole program, its page, its window app and its settings stays in studio-operations. Its install puts the window under `Programs\Artemis` and removed Artemis's own 1.0.1 there on 2026-12-08 14:38:03 | studio-operations `src/studio_jobs/producer.py`, `producer_store.py`, `coordinator.py`, `producer_ui/`, `app/`; `review/install/install_release.ps1:173-182`; `deploy\studio-operations.log` | Studio C78 | studio-operations #116 |

## What ProtoZoa already has

Where Artemis needs one of these, the piece is named here so it is shared, not copied a third time (C78). All are on Project Glass Spear `origin/working` at d310511 unless marked.

| Piece | Where | Generic or bound to social media | Serves finding |
|---|---|---|---|
| Question broker | `review/glass_spear/broker.py:34-86`; facts and questions in `context.py:12-25` | Mechanism generic; scopes and plan diff social | H3 |
| Evidence check: every cited ref must exist and match, every number in the words must be cited | `review/glass_spear/evidence.py:16-68`, `:95-111` | Generic; standard library only | C5, G1 |
| Cost priced from dated rates, per run and per day | `review/glass_spear/cost.py:16-44`, `:59-122` | Generic; bound to the model provider's usage format | D2, D4 |
| Run record per model call | `review/glass_spear/research.py:53-78` | Generic | already PRESENT in Artemis's own form |
| SQLite online backup, schema versions, backup before each migration, WAL | `review/glass_spear/db.py:21-116` | Generic | J1, J3 |
| Evaluation harness: model judge, rubric, injection canaries with controls | `review/glass_spear/questions.py:18-148`; `scripts/ask_platforms.py` | Harness generic; cases social | C5 |
| Platform knowledge with dated sources and a periodic refresh | `review/glass_spear/knowledge.py:23-100` | Bound to social media; the pattern is reusable | G1 |
| Keyword and meaning search with Reciprocal Rank Fusion over PostgreSQL with pgvector | the separate `C:\Users\jkpxb\code-orrery\ProtoZoa` at 6607407, `src/harness/retrieval/store.py` (local only: its 1 remote is `D:/LocalAI/harness`) | Generic | G1, G2 |

Not in ProtoZoa either: budgets or caps, a nightly backup off the PC, a health probe. Those are Glass Spear issue #143, open.

JP is to market ProtoZoa, and Artemis stays in-house, so a shared piece would come from a package both import, not from ProtoZoa's product code. Which way is a question for JP, below.

## Already covered by open issues

Artemis #3 (a full assistant: sessions, commands JP approves, its own work, web search), #4 (a catalog of active projects with full attention on each), #5 (claims and the session account), #16 (JP assigns Artemis's projects from its window), #29 (every action recorded), #31 (each poll recorded, PR #32), #36 (`/new` answers 409), #37 (the PascalCase layout, PR #38), #39 (GitHub Flow releases). Studio-operations #116 (move Artemis out of studio-operations) and #119 (Artemis as a covered project; studio-operations `studio_audit.json:31` lists Artemis since e3bbd56 while the issue stays open). None is proposed again.

## Answer 3: next steps

Defects are fixed without waiting for a decision (studio C130). Each was opened as its own issue and handed to its own session. By 2026-12-10 04:37 UTC each was closed by its pull request, as were 2 covered issues:

| Finding | Issue | Pull request |
|---|---|---|
| C4, J6: the page answers any web page | #43, closed | #48 |
| C3: the agent's allowed tools permit more than its instructions | #44, closed | #50 |
| J4, A2, G4: the install reports up to date while the old service runs | #45, closed | #49 |
| D3: the day's spend leaves out review runs | #46, closed | #47 |
| I2: `POST /new` answers 409 (covered) | #36, closed | #41 |
| A5, J5: each poll recorded (covered) | #31, closed | #32 |

The findings above stay as measured at f07c4de; these rows record what changed since.

Every other finding is a missing piece, proposed to JP 1 question at a time in this order, because each later piece builds on the earlier ones:

1. A domain register: studio policy, AI policy, projects, finance, and marketing and distribution, each with its record home, who rules in it, what Artemis may do there and a section of its picture (F1, F2, A3 beyond #4 and #16).
2. A knowledge index with search across every domain's records, facts retrieved by domain instead of sent whole, the picture kept as 1 file per domain, and JP's window answers filed in the decision log they govern (G1, G2, G3, G5).
3. A studio AI policy and a register of the studio's AI systems, held in studio-policy, that Artemis tracks; an evaluation set for Artemis's own answers; and the agent's role shipped from this repository (C1, C2, C5, C6).
4. Financial planning: budgets and actuals in ERPNext, which Artemis reads, and a daily and per-run cap on Artemis's own spend, priced from dated rates (D1, D2, D4).
5. Marketing and distribution: a launch and channel record per product, with Artemis reading Frappe CRM and ProtoZoa's plans (E1, E2).
6. Studio policy kept: Artemis reads the weekly audit and checks merged work against the rules in force (B1, B2).
7. Reliability: a nightly backup off the PC with a tested restore, retention, schema versions and a health route with an outside probe, from shared pieces (J1, J2, J3, J5).
8. Engineering upkeep: the test command in the studio audit, coverage and linting, the step 4 gate report, the broker shared with ProtoZoa and waiting questions shown at the start of day (K2, K3, K4, H3, H4).
9. Where shared pieces live: a package Artemis and ProtoZoa both import, or each keeps its own (H3 and the table above).

Each one JP decides "do" is opened as its own issue; this issue builds no fix. His answers are logged in `docs/DECISIONS.md` and listed here:

| Question | JP's words | Issue |
|---|---|---|
| 1, a domain register | `docs/DECISIONS.md:16` | #74 |
| 2, a knowledge index searched by domain | `docs/DECISIONS.md:17` | #75 |
| 3, an AI policy and register, an evaluation set, the role file shipped | `docs/DECISIONS.md:18` | studio-policy #301; #76 |
| 4, finance records in ERPNext and Artemis's spend priced and explained, no cap | `docs/DECISIONS.md:19` | frappe-stack #9; #77 |
| 4, follow-up: Artemis reads the books through a read-only, logged key | `docs/DECISIONS.md:20`; frappe-stack `docs/DECISIONS.md:92` | frappe-stack #10, pull request 11 |
