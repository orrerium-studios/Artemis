# The domain register (issue 74): the 5 domains of domains.json, each with its record home, who rules in it and what Artemis may read and do there
# (ISO 15489-1:2016, records classification; NIST SP 800-53 AC-6, least privilege). Every run is told the register; a run scoped to 1 domain is given
# only that domain's tools and folders; a question's key starts with its domain, and a question whose domain is not in the register is set aside.
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "domains.json"), encoding="utf-8") as _source:
    REGISTER = json.load(_source)
DOMAINS = {domain["name"]: domain for domain in REGISTER["domains"]}
DEFAULT = REGISTER["default_domain"]


def key_of(name):
    # A domain's name as the start of a key: lower case letters and underscores.
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


KEYS = {key_of(name): name for name in DOMAINS}


def tools(name=None, allowed=None):
    # The allowed tool rules of 1 domain, or of every domain when no name is given, in the order of the producer's allowed list.
    from artemis import producer
    allowed = list(producer.CONFIG["allowed_tools"] if allowed is None else allowed)
    chosen = [DOMAINS[name]] if name else list(DOMAINS.values())
    mine = {tool for domain in chosen for group in domain["tools"] for tool in REGISTER["tool_groups"][group]}
    return [tool for tool in allowed if tool in mine]


def folders(name=None, given=None):
    # The folders a run of 1 domain may reach, or of every domain, in the order of the producer's list.
    from artemis import producer
    given = list(producer.CONFIG["add_dirs"] if given is None else given)
    chosen = [DOMAINS[name]] if name else list(DOMAINS.values())
    mine = {folder for domain in chosen for folder in domain["folders"]}
    return [folder for folder in given if folder in mine]


def of_repository(name):
    # The domain a repository's records belong to, by its name; every repository the register does not name is in the default domain.
    name = (name or "").lower().split("/")[-1]
    return next((domain["name"] for domain in REGISTER["domains"] if name in domain["repositories"]), DEFAULT)


def of_title(title):
    # The domain of a session, from its title `<Project>: ...` (C129), whose project names its repository.
    project = (title or "").split(":", 1)[0].strip()
    return of_repository(project) if project else DEFAULT


def words(name):
    return DOMAINS[name]["words"]


def keyed(name, rest):
    # A question's key, which starts with its domain.
    return f"{key_of(name)}.{rest}"


def domain_of_key(key):
    # The domain a question's key starts with, or None when it starts with no domain of the register.
    return KEYS.get(str(key or "").split(".", 1)[0])


def problems(allowed=None, given=None):
    # Each domain with no record home, no ruler or no allowed action, each tool group that names a rule the producer does not allow, and each
    # allowed rule or folder no domain names: empty when the register holds.
    from artemis import producer
    allowed = list(producer.CONFIG["allowed_tools"] if allowed is None else allowed)
    given = list(producer.CONFIG["add_dirs"] if given is None else given)
    found = []
    for name, domain in DOMAINS.items():
        if not [home for home in domain.get("homes") or [] if home.get("record")]:
            found.append(f"{name} has no record home")
        if not domain.get("rules"):
            found.append(f"{name} names no one who rules in it")
        if not domain.get("tools") or not tools(name, allowed):
            found.append(f"{name} has no allowed action")
        found += [f"{name} names the tool group {group!r}, which the register does not hold" for group in domain.get("tools") or [] if group not in REGISTER["tool_groups"]]
        found += [f"{name} names the folder {folder}, which the producer does not reach" for folder in domain.get("folders") or [] if folder not in given]
    for group, rules in REGISTER["tool_groups"].items():
        found += [f"the tool group {group!r} names {rule}, which the producer does not allow" for rule in rules if rule not in allowed]
    named = set(tools(None, allowed))
    found += [f"no domain allows {rule}" for rule in allowed if rule not in named]
    return found


def told():
    # The register as every run is told it: 1 line per domain with its record home, who rules and what Artemis may do there.
    lines = ["The domains you work in, from your domain register (`src/artemis/domains.json`; issue 74). Each statement you make belongs to 1 of them, and in a picture each has its own section:"]
    for name, domain in DOMAINS.items():
        homes = "; ".join(home["record"] + (f" (not built yet: {home['issue']} gives it)" if home.get("issue") else "") for home in domain["homes"])
        lines.append(f"- {name}: its records are {homes}. Who rules: {domain['rules']}. You may: {', '.join(domain['tools'])}.")
    return "\n".join(lines)
