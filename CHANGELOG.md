# Changelog

All notable changes to Artemis are recorded here. The format follows Keep a Changelog 1.1.0, and versions follow Semantic Versioning 2.0.0. A version heading carries the date that version reached its users; each entry carries the date of its change. Initial development is 0.y.z; the version becomes 1.0.0 when the project is in production use.

## [Unreleased]

### Fixed

- 2026-12-09: `py -3.13 -m artemis start <owner>/<name> #<number>` starts the session for issues that all carry the label `found` while another group of the repository is in progress, as `open_steps.py claim` allows (C28); it refused them, so a handed-off issue could not start in the window while a group was in progress (issue 82).

## [1.3.0] - 2026-12-09

### Added

- 2026-12-09: Artemis runs each working session the coordinator starts itself, through the Agent SDK, in place of a terminal tab (studio-policy `docs/DECISIONS.md:220`; orchestrator-workers, "Building effective agents"). The SDK's permission callback puts each question (AskUserQuestion) and each permission request of a session into the question broker the moment it is asked, naming the session, the tool and its exact input, and the session waits there for JP's answer: an answer starting "Allow" or "Yes" allows a request, any other words deny it and go back to the session as his reason, and a skip denies it. The window's new **Sessions** view lists each session with its state and its newest steps, sends it a message and stops it, through the new routes `/sessions`, `/sessions/message` and `/sessions/stop`; every step is also written to `sessions\<session id>.jsonl` in the data folder (issue 69).
- 2026-12-09: the window reads the service's event stream and fetches the question the moment the count of open questions changes, so its Windows notification comes within 1 second of the question; the 5-second poll stays as the fallback while the stream is down (issue 69).
- 2026-12-09: `py -3.13 -m artemis start` hands the session to the running service through its new route `/sessions/start`, so a session another session starts also runs in the window; with no service answering it opens a terminal tab as before. Each session runs under the id Artemis records in `coordinator.json`, with `ARTEMIS_SESSION` set to that id, so studio-policy's guard leaves its questions to Artemis's permission callback (studio-policy issue 302). After each look over the repositories, every idle session whose issues are all closed is stopped and marked archived, and journaled (issue 69).
- 2026-12-09: the service rewrites `%LOCALAPPDATA%\OrreriumStudios\Artemis\poll.json` at the end of each coordinator poll that did not fail, with the poll's time in it, so studio-policy's guard can tell when Artemis is not functioning: its service not running or no poll recorded in 15 minutes (issue 31; studio-policy `docs/DECISIONS.md:210`). A failed poll leaves the record as it was, a record that cannot be written is journaled as `poll_record_failed` and the service goes on, and no record is written while the service still uses the old data folder, so the record never makes the new folder before the move.

### Fixed

- 2026-12-09: the smoke test fails when the task `\Orrerium\Associate producer` runs anything but `-m artemis service`, when the program on the page's port is not Artemis's service, and when the window app's folder `current` does not lead to the installed version; it passed while the studio-operations service ran in Artemis's place (issue 45; Continuous Delivery, Humble and Farley, 2010: the deployed state is verified, not assumed). `--no-tasks` leaves out the task and the port, for an install made with `-NoTasks`.

## [1.2.1] - 2026-12-09

### Fixed

- 2026-12-09: the task `\Orrerium\Associate producer` starts a stopped service again within 5 minutes: its sign-in trigger repeats every 5 minutes with no end, and a running service is left alone. Task Scheduler restarts a task only when it fails to start, so when the service ended with 0xC0000005 right after the 1.2.0 install started it, it stayed down until it was started by hand (issue 63).

## [1.2.0] - 2026-12-09

### Added

- 2026-12-09: the window tells JP a question arrived: every 5 seconds it reads the service's new `/question`, and a question it has not shown before raises a Windows notification, whose click opens the window, and flashes its taskbar button until the window has focus. `py -3.13 -m artemis wait-jp <id> [<id>...]` waits for his answer to a question already in the window and prints it, so studio-policy's guard can put a session's AskUserQuestion there and the session waits for the answer in the background (issue 55).

## [1.1.0] - 2026-12-09

### Added

- 2026-12-09: `py -3.13 -m artemis ask-jp --session <id> [--title <session title>] [--choice <text>]... <question>` puts a working session's question to JP in Artemis's window, ahead of Artemis's own and naming the session, and ends with his words once he answers there, so a session runs it in the background and never waits on a question in its own tab. No focus release, review or wake settles such a question, its answer adds no fact, and both are journaled (JP, 2026-12-09: "Lets get that fixed"; issue 51). The store's setup waits and tries again when another program holds the file for a moment.

### Security

- 2026-12-09: the unattended agent runs only the commands and edits its instructions name (issue 44; OWASP Top 10 for LLM Applications 2025, LLM01 Prompt Injection and LLM06 Excessive Agency). Its allowed tools name each git subcommand on its own in place of `git -C:*`, allow commit, push and worktree add only in the shape filing a ruling takes, open a pull request only from a `ruling-` branch into `working`, and edit only `~/code-orrery/*-ruling-*/docs/DECISIONS.md`, never a main checkout's decision log. Because a `*` in an allowed tool rule matches any text, spaces included, every tool call also passes `src/artemis/tool_guard.py`, a PreToolUse hook of each run that reads the command word by word and refuses what the instructions forbid, such as `git -C x push --force origin log --oneline`. `tests/test_tool_guard.py` fails when any allowed tool rule, with the guard, permits such a call.
- 2026-12-09: the page refuses with 403 every request whose `Host` is not `127.0.0.1:<port>` or `localhost:<port>` (OWASP, DNS rebinding) and every request whose `Origin` is present and is not the page's own (OWASP CSRF Prevention Cheat Sheet, "Verifying Origin With Standard Headers"), so a web page open in JP's browser can no longer start a turn through `/chat` or read `/state` and `/picture.md`; the window app and the command line still pass (issue 43).

### Fixed

- 2026-12-09: the test of the attended projects reads the studio's repositories from the installed studio-jobs, so it passes with studio-jobs 1.27.0, whose list includes Artemis, as with 1.26.0 (issue 33).
- 2026-12-09: the day's spend that the page and `status` show, and the 7-day activity, add up every run in the `runs` table whatever its kind, so the reviews of the questions waiting for JP, which the journal-based count of wakes and questions left out, are counted (FinOps Framework, cost allocation; issue 46).

## [1.0.1] - 2026-12-05

### Fixed

- 2026-12-05: `scripts/ship.py` cuts no release while `CHANGELOG.md` on `working` lists changes under `[Unreleased]`, which the package build refuses; it shipped v1.0.0 that way, with no package to install, so these changes ship as 1.0.1 (issue 25).
- 2026-12-05: every job that runs bash first puts the bash of the Git on the PATH on its own PATH through `GITHUB_PATH` when no Git bash is there, so the jobs no longer fail with `bash: command not found` on the runner `artemis-build` (JP, 2026-12-05, `docs/DECISIONS.md`; issues 7 and 9).
- 2026-12-05: `ship.yml`, `open-steps.yml` and `rerun.yml` run on the runner's own Python 3.13, `C:\artemis-runner\python313`, as `ci.yml` and `release.yml` do, in place of `actions/setup-python`, which failed on the runner `artemis-build` with "setup.ps1 cannot be loaded because running scripts is disabled on this system", so Artemis 1.0.0 can ship (issue 10).
- 2026-12-05: `ship.yml` also starts when an issue closes, which ends a release's hold by open issues, so that step no longer waits on the 15-minute schedule, which GitHub ran every 5 to 9 hours in project-template; the schedule stays as a best-effort backup (JP, 2026-12-05, `docs/DECISIONS.md`; issue 22).

## [1.0.0] - 2026-12-04

### Added

- 2026-12-04: Artemis moved here from studio-operations with its git history (studio-operations issue 116; The Twelve-Factor App, I. Codebase): the service, the coordinator, the page, the window app, their tests and the skill `associate-producer`. The package is `artemis`, run as `py -3.13 -m artemis <command>`, with its settings in `src/artemis/artemis.json`.
- 2026-12-04: the data folder is `%LOCALAPPDATA%\OrreriumStudios\Artemis` (JP, 2026-12-04, `docs/DECISIONS.md`). The service moves the folder of studio-operations 1.26.0 and earlier there once at its start; loading the package moves nothing.
- 2026-12-05: the settings view lists each model by its name and exact ID (Fable 5.2, Opus 5.5, Sonnet 5.5 and Haiku 5.5) and every effort level the Agent SDK takes (low, medium, high, xhigh, max), from `models` and `efforts` in `artemis.json` (JP, 2026-12-05: "I would like to be able to select which exact model and effort level.").
- 2026-12-05: `py -3.13 -m artemis start <owner>/<name> #<number> [#<number> ...]` starts the session for issues that already exist and that JP decided "do", which claims them at once from its worktree; it opens no issue, so its pull request closes the issues JP named (C27, C28).
- 2026-12-04: this project's own release and install: `.github/workflows/release.yml`, `deploy/package.json`, `install/install_release.ps1` and `install/smoke.py`, tested by `tests/test_install_release.py`.
- 2026-12-05: `ci.yml` and `release.yml` run on the runner's own Python 3.13, `C:\artemis-runner\python313`, which `runner/register_runner.ps1` copies there, in place of `actions/setup-python`, as the studio's other self-hosted runners do; every step that ran on Python 3.10 runs on it.

## [0.1.0] - 2026-12-04

### Added

- 2026-12-04: Project started from `project-template`.
