# Runs install/install_release.ps1 and install/smoke.py on a package built from this checkout, into a virtual environment and stand-in user folders, with -NoTasks, so no real folder and no scheduled task is touched.
# Usage: py -3.13 tests/test_install_release.py (Windows; the virtual environment sees the studio-jobs this Python has, and the wheel is built with the setuptools 61.0 or later this Python has)
import importlib.util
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


def smoke_checks(path):
    # The task and port checks of smoke.py, on stand-in readings of Windows, so the scheduled task and the port of this PC are not read (issue 45).
    spec = importlib.util.spec_from_file_location("smoke", path)
    smoke = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(smoke)
    old = "C:\\WINDOWS\\pyw.exe -3.13 -m studio_jobs.producer service"
    new = "C:\\WINDOWS\\pyw.exe -3.13 -m artemis service"
    case("the task check fails when the task is not registered", smoke.task_problems(None) == [f"the task {smoke.TASK} is not registered"])
    case("the task check fails when the task runs the StudioOperations service", len(smoke.task_problems([old])) == 1 and "studio_jobs.producer" in smoke.task_problems([old])[0])
    case("the task check passes when the task runs -m artemis service", smoke.task_problems([new]) == [] and smoke.task_problems(new) == [])
    held = {"pid": 4242, "state": "Running", "command": "\"C:\\Python313\\pythonw.exe\" -m studio_jobs.producer service"}
    case("the port check fails when another program holds the page's port", len(smoke.port_problems(8765, held)) == 1 and "4242" in smoke.port_problems(8765, held)[0])
    case("the port check fails when the program on the port cannot be read", len(smoke.port_problems(8765, dict(held, command=""))) == 1)
    case("the port check passes when Artemis's service holds the port", smoke.port_problems(8765, dict(held, command="\"C:\\Python313\\pythonw.exe\" -m artemis service")) == [])
    case("the port check fails when the task runs and nothing answers on the port", len(smoke.port_problems(8765, {"pid": None, "state": "Running"})) == 1)
    case("the port check passes with nothing on the port while the task waits for its user's sign-in", smoke.port_problems(8765, {"pid": None, "state": "Ready"}) == [])
    readings = iter([{"actions": [new], "state": "Running", "pid": None, "command": ""}, {"actions": [new], "state": "Running", "pid": 7, "command": "pythonw.exe -m artemis service"}])
    case("the service check waits for the service the install just started", smoke.service_problems(8765, read=lambda port: next(readings), wait=5, pause=0) == [])
    stale = smoke.service_problems(8765, read=lambda port: {"actions": [old], "state": "Running", "pid": 4242, "command": old.replace("pyw.exe -3.13", "pythonw.exe")}, wait=0, pause=0)
    case("the service check reports both the task and the port when the old service runs (issue 45)", len(stale) == 2, str(stale))


def main():
    plan =json.loads((ROOT / "deploy" / "package.json").read_text(encoding="utf-8"))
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
        # The wheel is built from a copy of the files it is made of, so the build writes no build folder and no egg-info into the checkout, and with the
        # setuptools this Python has, so the build fetches nothing from the package index: a build that could not reach the index left the wheels folder
        # empty, and the install refused it with "holds 0 wheels of artemis" (issue 199).
        source = work / "source"
        source.mkdir()
        shutil.copyfile(ROOT / "pyproject.toml", source / "pyproject.toml")
        shutil.copytree(ROOT / "src", source / "src", ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"))
        built = run([sys.executable, "-m", "pip", "wheel", "--disable-pip-version-check", "--quiet", "--no-deps", "--no-build-isolation", "--no-index", "--wheel-dir", package / "wheels", source])
        wheels = sorted(path.name for path in (package / "wheels").glob("*.whl")) if (package / "wheels").is_dir() else []
        made_wheel = built.returncode == 0 and len(wheels) == 1 and wheels[0].startswith(f"artemis-{version}-")
        case("pip builds 1 wheel of artemis at the version of pyproject.toml", made_wheel, said(built) + str(wheels))
        if not made_wheel:
            # Every later case needs the wheel: the file stops here and its last lines are pip's own, which the runner keeps (issue 199).
            print(f"install release: stopped after {len(RESULTS)} cases, as pip wheel exited {built.returncode} with wheels {wheels}:\n{said(built)}")
            sys.exit(1)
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
        smoke_run = [python, package / "install" / "smoke.py", "--no-tasks"]
        smoke = run(smoke_run, env=smoke_env, cwd=work)
        case("smoke.py --no-tasks passes on an install made with -NoTasks", smoke.returncode == 0 and "smoke: passed" in smoke.stdout, said(smoke))
        os.rename(entry, str(entry) + ".away")
        no_entry = run(smoke_run, env=smoke_env, cwd=work)
        os.rename(str(entry) + ".away", entry)
        case("smoke.py fails when the Start menu entry of the window app is missing", no_entry.returncode == 1 and "Artemis.lnk is missing" in no_entry.stdout, said(no_entry))
        current = apps / "current"
        run(["cmd.exe", "/c", "rmdir", current])
        pointed = run(["cmd.exe", "/c", "mklink", "/J", current, apps / "0.0.1"])
        elsewhere = run(smoke_run, env=smoke_env, cwd=work)
        run(["cmd.exe", "/c", "rmdir", current])
        run(["cmd.exe", "/c", "mklink", "/J", current, apps / version])
        case("smoke.py fails when the folder current leads to another version's program (issue 45)", pointed.returncode == 0 and elsewhere.returncode == 1 and "current leads to" in elsewhere.stdout and "0.0.1" in elsewhere.stdout, said(pointed) + said(elsewhere))
        smoke_checks(package / "install" / "smoke.py")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(f"install release: {sum(RESULTS)} of {len(RESULTS)} passed")
    sys.exit(0 if all(RESULTS) else 1)


if __name__ == "__main__":
    main()
