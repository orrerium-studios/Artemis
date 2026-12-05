# Artemis: Definition of Done

A deliverable is done only when every step below has run, its gate report in `gate\` says PASS, JP has viewed it and his words are recorded against the file's hash, and it reached its destination only through the project's install or release script (Scrum Guide 2020, Definition of Done; continuous-integration quality gate).

## Steps and their pass criteria

| Step | Tool | Output | Pass criterion |
|---|---|---|---|
| 1 | (the tool that produces the deliverable) | (the file it writes) | (the measured criterion) |
| 2 Measure | (the measurement script, run on the finished file, with a known-good control measured the same way) | `gate\<name>_measure.json` | (every value inside its limit; the control proves the measure finds things) |
| 3 Gate | `scripts\gate.py <name>` | `gate\<name>.json` | every check passes; exit 1 otherwise |
| 4 JP views | JP, then `scripts\viewed.py <name> "<his words>"` | `gate\<name>.viewed.json` bound to the file's hash | JP's ruling recorded verbatim, memory updated |
| 5 Install or release | `scripts\install.py <name>` | the destination | refuses a deliverable without a passing gate, a recorded view and unchanged hashes |

## Automated tests

`python -I scripts\run_tests.py`, run from the repository root, runs every `test_*.py` git tracks or would add; its last line reads `TESTS | <count> passed, 0 failed`. The job `test` of `.github\workflows\ci.yml` runs it on every push to `working` and `main` and on every pull request that changes a file `scripts\changed_files.json` does not list as a record.

A session reports a deliverable done only with the link to the passing run of the required checks on GitHub for the commit that holds it (studio-policy `docs\DECISIONS.md:143`, proposal 5; continuous integration practice). A local run is a claim; the linked run is the evidence.

The weekly audit (`py -3.13 -m studio_jobs audit`, studio standards, section 12) runs that command once it is listed under `tests` in studio-operations `src\studio_jobs\studio_audit.json`, or for a personal project under `extra_tests` in this machine's `%LOCALAPPDATA%\OrreriumStudios\studio-operations\local.json`. Until it is listed, the audit reports this project as having no test command.

## What the gate cannot judge

Whether it looks or feels right. Step 4 exists for that and nothing reaches step 5 without it.

## Enforcement

The destination folders are written only by the install or release script; a hook denies any other write to them (see the studio standards, section 11, and the assistant's project settings).
