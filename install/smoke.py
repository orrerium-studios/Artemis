# Usage: python install/smoke.py [--no-tasks], with STUDIO_DEPLOY_CONFIG naming the settings file of the release pull
# The smoke test a release pull runs after install_release.ps1, and again on each pull that finds the version unchanged: the installed artemis is
# the package's version and imports, the skill is in place, the role file is the package's, the window app's folder `current` leads to the installed version and its Start menu
# entry to the program, the task \Orrerium\Associate producer runs `-m artemis service`, and the program on the page's port is Artemis's
# (issue 45: the deployed state is verified, not assumed; Continuous Delivery, Humble and Farley, 2010). --no-tasks leaves out the task and the
# port, for an install made with -NoTasks. Exits 1 with 1 line per problem.
import importlib.metadata
import importlib.util
import json
import os
import pathlib
import re
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
TASK = "\\Orrerium\\Associate producer"
# The service's command line, as install_release.ps1 registers it: `pyw -3.13 -m artemis service`, which runs as `pythonw.exe -m artemis service`.
SERVICE = re.compile(r"(?:^|\s)-m\s+artemis\s+service(?:\s|$)")
# How long the smoke test waits for the service the install just started to answer on its port.
WAIT_SECONDS = 30
# Reads the task's actions and state and the command line of the program listening on the port, as 1 JSON object.
DEPLOYED = r"""
$task = Get-ScheduledTask -TaskPath '\Orrerium\' -TaskName 'Associate producer' -ErrorAction SilentlyContinue
$listen = @(Get-NetTCPConnection -LocalPort {port} -State Listen -ErrorAction SilentlyContinue)
$owner = if ($listen.Count) { Get-CimInstance Win32_Process -Filter "ProcessId=$($listen[0].OwningProcess)" } else { $null }
[ordered]@{
    actions = if ($task) { @($task.Actions | ForEach-Object { "$($_.Execute) $($_.Arguments)" }) } else { $null }
    state = if ($task) { "$($task.State)" } else { '' }
    pid = if ($listen.Count) { [int]$listen[0].OwningProcess } else { $null }
    command = if ($owner) { "$($owner.CommandLine)" } else { '' }
} | ConvertTo-Json -Compress
"""


def task_problems(actions):
    # The task must exist and every action of it must run Artemis's service; `actions` is None when the task is not registered.
    if actions is None:
        return [f"the task {TASK} is not registered"]
    actions = [actions] if isinstance(actions, str) else list(actions)
    if not actions or any(not SERVICE.search(action) for action in actions):
        return [f"the task {TASK} runs {'; '.join(actions) or 'nothing'}, not -m artemis service"]
    return []


def port_problems(port, seen):
    # The program listening on the page's port must be Artemis's service. Nothing listening is a problem only while the task runs:
    # a task whose user is not signed in starts the service at the next sign-in.
    if seen.get("pid") is None:
        return [f"the task {TASK} runs and nothing answers on port {port}"] if seen.get("state") == "Running" else []
    if not SERVICE.search(seen.get("command") or ""):
        return [f"port {port} is held by process {seen['pid']}, {seen.get('command') or 'whose command line cannot be read'}, not Artemis's service"]
    return []


def current_problems(programs, version):
    # The folder `current` must lead to the installed version's folder, not only to some folder that holds the program.
    current, wanted = programs / "current", programs / version
    if not current.exists():
        return []
    if os.path.realpath(current) != os.path.realpath(wanted):
        return [f"{current} leads to {os.path.realpath(current)}, not {wanted}"]
    return []


def read_deployed(port):
    # The task and the port's listener as Windows reports them, through Windows PowerShell.
    shell = [os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "System32", "WindowsPowerShell", "v1.0", "powershell.exe"), "-NoProfile", "-NonInteractive", "-Command", DEPLOYED.replace("{port}", str(int(port)))]
    done = subprocess.run(shell, capture_output=True, text=True)
    if done.returncode != 0 or not done.stdout.strip():
        raise RuntimeError(f"reading the task and port {port} failed: {(done.stderr.strip().splitlines() or [''])[-1]}")
    return json.loads(done.stdout)


def service_problems(port, read=read_deployed, wait=WAIT_SECONDS, pause=2):
    # Checks the task, then waits up to `wait` seconds for Artemis's service to answer on the port, since the install has just started it.
    try:
        seen = read(port)
    except RuntimeError as error:
        return [str(error)]
    found = task_problems(seen.get("actions"))
    deadline = time.monotonic() + wait
    while port_problems(port, seen) and time.monotonic() < deadline:
        time.sleep(pause)
        try:
            seen = read(port)
        except RuntimeError as error:
            return found + [str(error)]
    return found + port_problems(port, seen)


def installed_port():
    # The port the installed artemis serves its page on, from the artemis.json beside the package.
    spec = importlib.util.find_spec("artemis")
    return json.loads((pathlib.Path(spec.origin).parent / "artemis.json").read_text(encoding="utf-8"))["producer"]["port"]


def problems(settings, tasks=True):
    os.environ["LOCALAPPDATA"] = settings["local_app_data"]
    wheels = [re.match(r"artemis-(\d+\.\d+\.\d+)-", path.name) for path in (ROOT / "wheels").glob("artemis-*.whl")]
    wheels = [match.group(1) for match in wheels if match]
    if len(wheels) != 1:
        return [f"{ROOT / 'wheels'} holds {len(wheels)} wheels of artemis, not 1"]
    version, found = wheels[0], []
    installed = importlib.metadata.version("artemis")
    if installed != version:
        found.append(f"the installed artemis is {installed}, not {version}")
    loaded = subprocess.run([sys.executable, "-I", "-c", "import artemis.producer, artemis.coordinator"], capture_output=True, text=True, cwd=settings["local_app_data"])
    if loaded.returncode != 0:
        found.append(f"artemis does not import: {(loaded.stderr.strip().splitlines() or [''])[-1]}")
    from studioissues import layout
    local = json.loads(pathlib.Path(layout.operations_file("local")).read_text(encoding="utf-8"))
    tool = json.loads((pathlib.Path(local["signoff_file"]).parent / "tool.json").read_text(encoding="utf-8-sig"))
    skills = pathlib.Path(settings["user_profile"]) / tool["user_dir"] / "skills"
    for skill in sorted(path.name for path in (ROOT / "skills").iterdir() if path.is_dir()):
        if not (skills / skill / "SKILL.md").is_file():
            found.append(f"{skills / skill / 'SKILL.md'} is missing")
    # The role file must hold what the package carries, word for word, so a role edited in place or left from an earlier release fails (issue 76).
    agents = pathlib.Path(settings["user_profile"]) / tool["user_dir"] / "agents"
    for role in sorted((ROOT / "agents").glob("*.md")):
        installed_role = agents / role.name
        if not installed_role.is_file():
            found.append(f"{installed_role} is missing")
        elif installed_role.read_bytes() != role.read_bytes():
            found.append(f"{installed_role} differs from the role file of this release")
    for packed in sorted((ROOT / "app").glob("*.zip")):
        name = packed.stem
        programs = pathlib.Path(settings["local_app_data"]) / "Programs" / name
        entry = pathlib.Path(settings["user_profile"]) / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / f"{name}.lnk"
        for path in (programs / "current" / f"{name}.exe", programs / version / f"{name}.exe", entry):
            if not path.is_file():
                found.append(f"{path} is missing")
        found += current_problems(programs, version)
    if tasks:
        found += service_problems(installed_port())
    return found


def main():
    settings = json.loads(pathlib.Path(os.environ["STUDIO_DEPLOY_CONFIG"]).read_text(encoding="utf-8-sig"))
    found = problems(settings, tasks="--no-tasks" not in sys.argv[1:])
    for line in found:
        print(f"smoke: {line}")
    print("smoke: passed" if not found else f"smoke: {len(found)} problems")
    sys.exit(1 if found else 0)


if __name__ == "__main__":
    main()
