import json
import os
import re
import subprocess
import sys

# Usage: python verify_structure.py [project root]
# Fails loudly (exit 1) when the project is missing any folder or file the template provides (exact letter case), when a template placeholder was left unfilled, when the answers file Copier wrote records no template version, when the ledger or decision log lost its header, when a brief or the Definition of Done lost a section the stage gate depends on, when the stage gate's configuration is invalid, when CHANGELOG.md carries no version, when a record holds an em or en dash outside a quotation, when the project is not a git repository, or when git on a PC is not on a working branch. GitHub's runner checks out a pull request or a tag with no branch and a push to main on main, so there (GITHUB_ACTIONS is true) the branch is not read.
ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
MANIFEST = os.path.join(ROOT, "template.json")
RECORD_EXT = {".md", ".txt", ".rst"}
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "Library", "Binaries", "Intermediate", "Saved", "DerivedDataCache", "dist", "build", "obj", "bin", ".vs", "Temp", "Logs"}
DASH = re.compile("[" + chr(0x2013) + chr(0x2014) + "]")
QUOTED = re.compile("\"[^\"\n]*\"|" + chr(0x201C) + "[^" + chr(0x201D) + "\n]*" + chr(0x201D))
failures = []


def check(ok, what):
    print(f"  {'ok  ' if ok else 'FAIL'} {what}")
    if not ok:
        failures.append(what)


def exists_exact(rel):
    # Returns True when every component of the relative path exists with exactly this letter case.
    cur = ROOT
    for part in rel.replace("\\", "/").split("/"):
        if not os.path.isdir(cur) or part not in os.listdir(cur):
            return False
        cur = os.path.join(cur, part)
    return True


manifest = json.load(open(MANIFEST, encoding="utf-8")) if os.path.exists(MANIFEST) else None
check(manifest is not None, "template.json present")
for rel in (manifest or {}).get("required", []):
    check(exists_exact(rel), f"{rel} present (exact letter case)")
for rel in (manifest or {}).get("substituted", []):
    path = os.path.join(ROOT, rel)
    if os.path.exists(path):
        text = open(path, encoding="utf-8").read()
        check(not re.search(r"\{\{\s*[A-Za-z_]+\s*\}\}", text), f"{rel} has no unfilled placeholder")
answers = os.path.join(ROOT, ".copier-answers.yml")
if ".copier-answers.yml" in (manifest or {}).get("required", []) and os.path.exists(answers):
    check(re.search(r"^_commit: \S+", open(answers, encoding="utf-8").read(), re.M) is not None, ".copier-answers.yml records the template version (_commit)")
for rel, header in (("approved/LEDGER.md", "| Date | JP's words | File | SHA-256 (first 16) | What is approved |"), ("docs/DECISIONS.md", "| Date | JP's words | Ruling taken | Status |"), ("docs/PROPOSALS.md", "| Raised | Question | Options, each with its standard | Consequence | Status |")):
    path = os.path.join(ROOT, rel)
    check(os.path.exists(path) and header in open(path, encoding="utf-8").read(), f"{rel} keeps its table header")
required = (manifest or {}).get("required", [])
for rel, marker in (("docs/BUILDER_BRIEF.md", "## One stage per start"), ("docs/BUILDER_BRIEF.md", "## Stages"), ("docs/ENFORCER_BRIEF.md", "## At each gate"), ("docs/ENFORCER_BRIEF.md", "## What a defect is"), ("DEFINITION_OF_DONE.md", "reviewed_current"), ("DEFINITION_OF_DONE.md", "## Session structure"), ("DEFINITION_OF_DONE.md", "## The three gates"), ("docs/BUILDER_BRIEF.md", "`python -I`"), ("docs/BUILDER_BRIEF.md", "You never ask JP anything"), ("docs/BUILDER_BRIEF.md", "A report is a claim"), ("docs/ENFORCER_BRIEF.md", "no scan beyond the rows"), ("docs/ENFORCER_BRIEF.md", "you ask JP nothing"), ("docs/ENFORCER_BRIEF.md", "windows stay open")):
    if "scripts/stage_gate.py" in required and rel in required:
        path = os.path.join(ROOT, rel)
        check(os.path.exists(path) and marker in open(path, encoding="utf-8").read(), f"{rel} keeps {marker!r}")
if "scripts/stage_gate.py" in required and os.path.exists(os.path.join(ROOT, "scripts", "stage_gate.py")):
    gate = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "scripts", "stage_gate.py"), "--check-config"], capture_output=True, text=True)
    check(gate.returncode == 0, "gate/gate_config.json is valid: " + gate.stdout.strip()[:200])
if "scripts/ready_check.py" in required and os.path.exists(os.path.join(ROOT, "scripts", "ready_check.py")):
    ready = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "scripts", "ready_check.py"), "--check"], capture_output=True, text=True)
    check(ready.returncode == 0, "backlog.json and gate/schedule.json are valid: " + ready.stdout.strip()[-200:])
if "scripts/trace_check.py" in required and os.path.exists(os.path.join(ROOT, "scripts", "trace_check.py")):
    trace = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "scripts", "trace_check.py")], capture_output=True, text=True)
    check(trace.returncode == 0, "every specification line and backlog item is traced (ISO/IEC/IEEE 29148): " + trace.stdout.strip()[-200:])
changelog = os.path.join(ROOT, "CHANGELOG.md")
check(os.path.exists(changelog) and re.search(r"^##\s+\[?v?\d+\.\d+\.\d+\]?", open(changelog, encoding="utf-8").read(), re.M) is not None, "CHANGELOG.md carries a Semantic Versioning 2.0.0 version heading")
# Every record file in the project (paths in template.json record_check_exclusions and review/unsure excluded); a dash inside a quotation is a verbatim quote and is allowed.
skip_rel = {p.replace("\\", "/").strip("/") for p in (manifest or {}).get("record_check_exclusions", [])} | {"review/unsure"}
dashed, scanned = [], 0
for dp, dns, fns in os.walk(ROOT):
    rel_dir = os.path.relpath(dp, ROOT).replace("\\", "/")
    dns[:] = [d for d in dns if d not in SKIP_DIRS and (rel_dir + "/" + d if rel_dir != "." else d) not in skip_rel]
    for fn in fns:
        if os.path.splitext(fn)[1].lower() not in RECORD_EXT:
            continue
        rel = os.path.relpath(os.path.join(dp, fn), ROOT).replace("\\", "/")
        if rel in skip_rel:
            continue
        scanned += 1
        lines = [n for n, line in enumerate(open(os.path.join(dp, fn), encoding="utf-8", errors="replace"), 1) if DASH.search(QUOTED.sub("", line))]
        if lines:
            dashed.append(f"{rel} ({len(lines)} lines, first {lines[0]})")
check(not dashed, f"no em or en dashes outside quotations in the {scanned} record files" + (": " + "; ".join(dashed[:20]) + (f"; and {len(dashed) - 20} more files" if len(dashed) > 20 else "") if dashed else ""))
try:
    present = subprocess.run(["git", "-C", ROOT, "rev-parse", "--git-dir"], capture_output=True, text=True).returncode == 0
except FileNotFoundError:
    present = False
check(present, "git repository present")
if present and os.environ.get("GITHUB_ACTIONS") != "true":
    # Reads the branch on a PC only; on GitHub's runner, where GITHUB_ACTIONS is true, the repository alone is checked.
    branch = subprocess.run(["git", "-C", ROOT, "symbolic-ref", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
    check(branch not in ("", "main", "master"), f"git is on a working branch (found {branch or 'no branch'})")
print(f"STRUCTURE {'PASS' if not failures else 'FAIL'} | {len(failures)} failed | {ROOT}")
sys.exit(1 if failures else 0)
