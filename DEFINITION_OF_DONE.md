# Artemis: Definition of Done

A deliverable is done only when every step below has run, its gate report in `gate\` says PASS, JP has viewed it and his words are recorded against the file's hash, and it reached its destination only through the project's install or release script (Scrum Guide 2020, Definition of Done; continuous-integration quality gate).

## Steps and their pass criteria

| Step | Tool | Output | Pass criterion |
|---|---|---|---|
| 1 Tests | `python -I scripts\run_tests.py` | its last line | `TESTS: <count> passed, 0 failed`, with `tests\test_producer_app.py` run against the window app `npm run build` made in `app` |
| 2 Required checks | the job `test` of `ci` on GitHub | the run on the pull request's commit | passed; its link is the evidence |
| 3 Install | studio-policy `deploy\pull_release.ps1`, running `install\install_release.ps1` and `install\smoke.py` | `%ProgramData%\OrreriumStudios\deploy\Artemis.log` | `smoke: passed`, and `py -3.13 -m artemis status` answers from the installed package |
| 4 Measured run | the service after a pull request that closes an issue merges | the coordinator's ledger and the session it opens | Artemis starts the next group's session, titled as C129 sets |
| 5 JP views | JP, in the window | his words in `docs\DECISIONS.md` | a change to how the window or the page looks reaches a release only after he has seen it |

## Automated tests

`python -I scripts\run_tests.py`, run from the repository root, runs every `test_*.py` git tracks or would add; its last line reads `TESTS | <count> passed, 0 failed`. The job `test` of `.github\workflows\ci.yml` runs it on every push to `working` and `main` and on every pull request that changes a file `scripts\changed_files.json` does not list as a record.

A session reports a deliverable done only with the link to the passing run of the required checks on GitHub for the commit that holds it (studio-policy `docs\DECISIONS.md:143`, proposal 5; continuous integration practice). A local run is a claim; the linked run is the evidence.

The weekly audit (`py -3.13 -m studio_jobs audit`, studio standards, section 12) runs that command once it is listed under `tests` in studio-operations `src\studio_jobs\studio_audit.json`, or for a personal project under `extra_tests` in this machine's `%LOCALAPPDATA%\OrreriumStudios\studio-operations\local.json`. Until it is listed, the audit reports this project as having no test command.

## What the gate cannot judge

Whether it looks or feels right. Step 4 exists for that and nothing reaches step 5 without it.

## Enforcement

The destination folders are written only by the install or release script; a hook denies any other write to them (see the studio standards, section 11, and the assistant's project settings).
