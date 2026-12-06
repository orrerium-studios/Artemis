# Usage: python install/smoke.py, with STUDIO_DEPLOY_CONFIG naming the settings file of the release pull
# The smoke test a release pull runs after install_release.ps1: the installed artemis is the package's version and imports, the skill is in place,
# and the window app's folder `current` and its Start menu entry lead to the program. Exits 1 with 1 line per problem.
import importlib.metadata
import json
import os
import pathlib
import re
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent


def problems(settings):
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
    for packed in sorted((ROOT / "app").glob("*.zip")):
        name = packed.stem
        programs = pathlib.Path(settings["local_app_data"]) / "Programs" / name
        entry = pathlib.Path(settings["user_profile"]) / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / f"{name}.lnk"
        for path in (programs / "current" / f"{name}.exe", programs / version / f"{name}.exe", entry):
            if not path.is_file():
                found.append(f"{path} is missing")
    return found


def main():
    settings = json.loads(pathlib.Path(os.environ["STUDIO_DEPLOY_CONFIG"]).read_text(encoding="utf-8-sig"))
    found = problems(settings)
    for line in found:
        print(f"smoke: {line}")
    print("smoke: passed" if not found else f"smoke: {len(found)} problems")
    sys.exit(1 if found else 0)


if __name__ == "__main__":
    main()
