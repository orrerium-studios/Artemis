# Runs install/install_release.ps1 and install/smoke.py on a package built from this checkout, into a virtual environment and stand-in user folders, with -NoTasks, so no real folder and no scheduled task is touched.
# Usage: py -3.13 tests/test_install_release.py (Windows; the virtual environment sees the studio-jobs this Python has)
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
POWERSHELL = shutil.which("powershell.exe") or "powershell.exe"
RESULTS = []


def case(name, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + ("" if ok or not detail else f"\n      {detail[:600]}"))
    RESULTS.append(bool(ok))


def run(args, **kwargs):
    return subprocess.run([str(arg) for arg in args], capture_output=True, text=True, stdin=subprocess.DEVNULL, **kwargs)


def said(done):
    return (done.stdout + done.stderr).strip()


def main():
    plan = json.loads((ROOT / "deploy" / "package.json").read_text(encoding="utf-8"))
    version = next(line.split('"')[1] for line in (ROOT / "pyproject.toml").read_text(encoding="utf-8").splitlines() if line.startswith("version"))
    case("every file deploy/package.json lists is in the repository", not [rel for rel in plan["files"] if not (ROOT / rel).is_file()])
    case("the install script and the smoke test are among its files", plan["install"][0] in plan["files"] and plan["smoke"][0] in plan["files"])
    case("deploy/package.json names the window app as a built file", "app/Artemis.zip" in plan.get("built", {}))
    # Issue 63: Task Scheduler restarts a task only when it fails to start, so the service task's sign-in trigger repeats every 5 minutes with no end. The script's own trigger lines are run, with no task registered, and the trigger they build is read.
    script_text = (ROOT / "install" / "install_release.ps1").read_text(encoding="utf-8")
    trigger_lines = [line for line in script_text.splitlines() if line.startswith("$trigger")]
    built_trigger = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", "$User = \"$env:USERDOMAIN\\$env:USERNAME\"; " + "; ".join(trigger_lines) + "; 'interval=' + $trigger.Repetition.Interval + ' duration=[' + $trigger.Repetition.Duration + '] ' + $trigger.CimClass.CimClassName"])
    case("the service task's sign-in trigger repeats every 5 minutes with no end, and the task is registered with it", "interval=PT5M duration=[] MSFT_TaskLogonTrigger" in built_trigger.stdout and "-Trigger $trigger " in script_text and "-MultipleInstances IgnoreNew" in script_text, said(built_trigger))
    work = pathlib.Path(tempfile.mkdtemp(prefix="artemis-install-"))
    try:
        package = work / "package"
        for rel in plan["files"]:
            (package / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / rel, package / rel)
        built = run([sys.executable, "-m", "pip", "wheel", "--disable-pip-version-check", "--quiet", "--no-deps", "--wheel-dir", package / "wheels", ROOT])
        wheels = sorted(path.name for path in (package / "wheels").glob("*.whl")) if (package / "wheels").is_dir() else []
        case("pip builds 1 wheel of artemis at the version of pyproject.toml", built.returncode == 0 and len(wheels) == 1 and wheels[0].startswith(f"artemis-{version}-"), said(built) + str(wheels))
        made = run([sys.executable, "-m", "venv", "--system-site-packages", work / "venv"])
        python = work / "venv" / "Scripts" / "python.exe"
        case("a virtual environment stands in for the PC's Python 3.13", made.returncode == 0 and python.is_file(), said(made))
        profile, local_app_data, hooks = work / "profile", work / "local", work / "studio" / "hooks"
        for folder in (profile, local_app_data, hooks):
            folder.mkdir(parents=True)
        (hooks / "tool.json").write_text(json.dumps({"assistant": "Helper", "user_dir": ".helper"}), encoding="utf-8")
        env = dict(os.environ, LOCALAPPDATA=str(local_app_data))
        where = run([python, "-I", "-c", "from studioissues import layout; print(layout.operations_file('local'))"], env=env)
        local_file = pathlib.Path(where.stdout.strip())
        case("the local configuration is looked up under the stand-in local application data folder", where.returncode == 0 and str(local_app_data).lower() in str(local_file).lower(), said(where))
        local_file.parent.mkdir(parents=True, exist_ok=True)
        local_file.write_text(json.dumps({"signoff_file": (hooks / "signoff.txt").as_posix()}), encoding="utf-8")
        settings = {"name": "Artemis", "python": str(python), "user": "PC\\someone", "user_profile": str(profile), "documents": str(profile / "Documents"), "local_app_data": str(local_app_data)}
        config = work / "Artemis.json"
        config.write_text(json.dumps(settings), encoding="utf-8")
        script = [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", package / "install" / "install_release.ps1"]

        missing_app = run(script + ["-Config", config, "-NoTasks"])
        case("a package without the window app is refused", missing_app.returncode != 0 and "Artemis.zip" in said(missing_app), said(missing_app))
        (package / "app").mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(package / "app" / "Artemis.zip", "w") as packed:
            packed.writestr("Artemis.exe", "stand-in program")
            packed.writestr("resources/app.asar", "stand-in archive")

        done = run(script + ["-Config", config, "-NoTasks"])
        case("install_release.ps1 exits 0 on the package", done.returncode == 0, said(done))
        found = run([python, "-I", "-c", "import importlib.metadata, os, artemis; print(importlib.metadata.version('artemis')); print(os.path.abspath(artemis.__file__))"], env=env, cwd=work)
        lines = found.stdout.split()
        case("the wheel is installed into the configured Python at the package's version", lines[:1] == [version] and str(work / "venv").lower() in found.stdout.lower(), said(found))
        skill = profile / ".helper" / "skills" / "associate-producer" / "SKILL.md"
        case("the skill associate-producer is written into the named user's profile", skill.is_file() and skill.read_text(encoding="utf-8") == (ROOT / "skills" / "associate-producer" / "SKILL.md").read_text(encoding="utf-8"))
        case("with -NoTasks the script says it left the scheduled task alone", "left as it is" in done.stdout, said(done))
        apps = local_app_data / "Programs" / "Artemis"
        entry = profile / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Artemis.lnk"
        case("the window app is unpacked into a folder of its version, and the folder current leads to its program", (apps / version / "Artemis.exe").read_text() == "stand-in program" and (apps / "current" / "Artemis.exe").is_file())
        case("the Start menu of the named user has the app's entry", entry.is_file() and entry.stat().st_size > 0, said(done))
        case("the install moves no data folder: only the service does, at its start", not (local_app_data / "OrreriumStudios" / "Artemis").exists())
        for old in ("0.0.1", "0.0.2"):
            (apps / old).mkdir()
            (apps / old / "Artemis.exe").write_text("an earlier program")
        held = open(apps / "0.0.1" / "Artemis.exe", "rb")
        try:
            later = run(script + ["-Config", config, "-NoTasks"])
        finally:
            held.close()
        case("a later install keeps an earlier version whose program is open, removes one that is not, and leaves the current version in place", later.returncode == 0 and (apps / "0.0.1" / "Artemis.exe").is_file() and not (apps / "0.0.2").exists() and (apps / "current" / "Artemis.exe").is_file(), said(later))

        smoke_env = dict(os.environ, STUDIO_DEPLOY_CONFIG=str(config))
        smoke = run([python, package / "install" / "smoke.py"], env=smoke_env, cwd=work)
        case("smoke.py passes on the install", smoke.returncode == 0 and "smoke: passed" in smoke.stdout, said(smoke))
        os.rename(entry, str(entry) + ".away")
        no_entry = run([python, package / "install" / "smoke.py"], env=smoke_env, cwd=work)
        os.rename(str(entry) + ".away", entry)
        case("smoke.py fails when the Start menu entry of the window app is missing", no_entry.returncode == 1 and "Artemis.lnk is missing" in no_entry.stdout, said(no_entry))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(f"install release: {sum(RESULTS)} of {len(RESULTS)} passed")
    sys.exit(0 if all(RESULTS) else 1)


if __name__ == "__main__":
    main()
