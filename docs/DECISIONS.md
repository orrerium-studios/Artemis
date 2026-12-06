# Decision log

Rulings JP made for this project, newest last. Each entry: date, JP's words verbatim, the ruling taken (minimal reading, with any alternative named), status COMPLETE, IN PROGRESS, NOT STARTED or BLOCKED.

| Date | JP's words | Ruling taken | Status |
|---|---|---|---|
| 2026-12-04 | (project started from project-template) | folders, ledger, Definition of Done skeleton and branches as in `README.md` | COMPLETE |
| 2026-12-04 | "can you tell me where my artemis project is stored", then "that needs to be corrected", then "Its own project (Recommended)" | Artemis is this project, moved from studio-operations with its history (studio-operations `docs/DECISIONS.md`, 2026-12-04, issue 116). | IN PROGRESS |
| 2026-12-04 | Asked where Artemis's data folder lives once Artemis is its own project, with the options "Move to Artemis (Recommended)" and "Leave it where it is": "Move to Artemis (Recommended)" | The data folder is `%LOCALAPPDATA%\OrreriumStudios\Artemis\` (Microsoft, Windows app data guidance: LocalAppData, company, app). The service moves the old folder there once at its first start. | IN PROGRESS |
| 2026-12-05 | "so the runner gets bash on its path if it needs it.", then, asked which fix carries that out, with the options "Add bash to job PATH (Recommended)", "Full path in workflows" and "Runner PATH on this PC": "Add bash to job PATH (Recommended)" | Each job's first step adds the `bin` folder of the Git found on the PATH to that job's PATH through `GITHUB_PATH` (GitHub Actions, "Adding a system path") when no Git bash is on it already. Not taken: naming `C:/PROGRA~1/Git/bin/bash.exe` in every step (the unmerged commit 247316c), and adding Git's `bin` to this PC's machine PATH. Covers issues 7 and 9 here and project-template issue 86. | IN PROGRESS |
