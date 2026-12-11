# The domain register (issue 74): the 5 domains Artemis works in, read from domains.json, the 1 file that names each domain's record home, who
# rules in it, and the allowed tools and folders of a run in it (ISO 15489-1:2016, records classification; NIST SP 800-53 AC-6, least privilege).
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(HERE, "domains.json")


def load(path=PATH):
    with open(path, encoding="utf-8") as source:
        return json.load(source)


REGISTER = load()


def names(register=None):
    return [domain["name"] for domain in (register or REGISTER)["domains"]]


def of(name, register=None):
    # The domain of this name, or None when the register holds no such domain.
    return next((domain for domain in (register or REGISTER)["domains"] if domain["name"] == name), None)


def slug(name):
    # A domain's name as the first part of a key: lower case letters, digits and underscores.
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def problems(register=None):
    # What makes the register unfit, 1 line each; empty when every domain has a record home or the issue that gives it one, who rules in it,
    # allowed tools and folders, and every run names domains the register holds.
    register = register or REGISTER
    found, seen = [], set()
    for domain in register["domains"]:
        name = domain.get("name") or "(no name)"
        if name in seen:
            found.append(f"{name}: named twice")
        seen.add(name)
        if not domain.get("homes") and not domain.get("pending"):
            found.append(f"{name}: no record home and no issue that gives it one")
        for one in domain.get("homes", []):
            if not (one.get("repo") and one.get("path")) and not one.get("site"):
                found.append(f"{name}: a record home names neither a repository and a path nor a site")
        for one in domain.get("pending", []):
            if not re.fullmatch(r"[\w.-]+/[\w.-]+#\d+", one.get("issue") or "") or not one.get("what"):
                found.append(f"{name}: a pending record home names no issue as <owner>/<repo>#<number> or no record")
        if not domain.get("rules"):
            found.append(f"{name}: no one rules in it")
        if not domain.get("tools"):
            found.append(f"{name}: no allowed tools")
        if not domain.get("folders"):
            found.append(f"{name}: no allowed folders")
    if register.get("default") not in seen:
        found.append(f"default: {register.get('default')} is not a domain of the register")
    for kind, held in register.get("runs", {}).items():
        for name in held:
            if name not in seen:
                found.append(f"run {kind}: {name} is not a domain of the register")
    return found


def run_domains(kind, register=None):
    # The domains a run of this kind works in; a kind the register does not name works in none, and so is given no tool.
    return list((register or REGISTER).get("runs", {}).get(kind, []))


def tools(held, register=None):
    # The allowed tools of a run in these domains: every tool of each, once, in the register's order.
    out = []
    for name in held:
        for tool in of(name, register)["tools"]:
            if tool not in out:
                out.append(tool)
    return out


def folders(held, register=None):
    # The folders a run in these domains may read, once each, a folder inside another one given left out.
    every = []
    for name in held:
        for folder in of(name, register)["folders"]:
            if folder not in every:
                every.append(folder)
    inside = lambda one, other: one != other and one.startswith(other.rstrip("/") + "/")
    return [one for one in every if not any(inside(one, other) for other in every)]


def refused(given, held, register=None):
    # The tools given to a run that none of its domains allows; a run is started only when this is empty (NIST SP 800-53 AC-6).
    allowed = set(tools(held, register))
    return [tool for tool in given if tool not in allowed]


def of_repository(name, register=None):
    # The domain a repository's records belong to, by its folder name or its <owner>/<name>; the default domain for one no domain names.
    register = register or REGISTER
    low = re.sub(r"[^a-z0-9]+", "", os.path.basename(os.path.normpath(str(name or "").strip() or ".")).lower())
    return next((domain["name"] for domain in register["domains"] if low in domain.get("repositories", [])), register["default"])


def of_text(name, text, register=None):
    # The domains a record belongs to: its repository's, and each domain whose words it holds.
    register = register or REGISTER
    found = {of_repository(name, register)}
    low = (text or "").lower()
    for domain in register["domains"]:
        if any(re.search(r"\b" + re.escape(word) + r"\b", low) for word in domain.get("words", [])):
            found.add(domain["name"])
    return sorted(found)


def home_line(one):
    return f"{one['repo']} {one['path']}" if one.get("repo") else one["site"]


def told(held, register=None):
    # What a run is told of the register: each domain with its record home, who rules in it and what a run may do there, and the domains this run works in.
    register = register or REGISTER
    lines = [
        "The domain register (Artemis src/artemis/domains.json; issue 74). Each fact, question and recommendation belongs to 1 of these domains; "
        "name it, cite its record home, and leave to JP what the domain's ruler decides. A domain with no record home yet has none: say so and name the issue that gives it one, and invent none."
    ]
    for domain in register["domains"]:
        homes = "; ".join(home_line(one) for one in domain.get("homes", [])) or "none yet"
        pending = "; ".join(f"{one['what']}: none yet, {one['issue']} gives it one" for one in domain.get("pending", []))
        lines.append(f"- {domain['name']}: record home {homes}" + (f"; {pending}" if pending else "") + f". Rules: {domain['rules']}.")
    lines.append(f"This run works in: {', '.join(held) if held else 'no domain'}. It has the tools and folders of those domains alone.")
    return "\n".join(lines)
