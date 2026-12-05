# Decision log

Rulings JP made for this project, newest last. Each entry: date, JP's words verbatim, the ruling taken (minimal reading, with any alternative named), status COMPLETE, IN PROGRESS, NOT STARTED or BLOCKED.

| Date | JP's words | Ruling taken | Status |
|---|---|---|---|
| 2026-12-04 | (project started from project-template) | folders, ledger, Definition of Done skeleton and branches as in `README.md` | COMPLETE |
| 2026-12-04 | "can you tell me where my artemis project is stored", then "that needs to be corrected", then "Its own project (Recommended)" | Artemis is this project, moved from studio-operations with its history (studio-operations `docs/DECISIONS.md`, 2026-12-04, issue 116). | IN PROGRESS |
| 2026-12-04 | Asked where Artemis's data folder lives once Artemis is its own project, with the options "Move to Artemis (Recommended)" and "Leave it where it is": "Move to Artemis (Recommended)" | The data folder is `%LOCALAPPDATA%\OrreriumStudios\Artemis\` (Microsoft, Windows app data guidance: LocalAppData, company, app). The service moves the old folder there once at its first start. | IN PROGRESS |
