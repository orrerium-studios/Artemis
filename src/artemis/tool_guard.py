# The check every tool call of Artemis's unattended agent passes before it runs (issue 44). The allowed tools in `artemis.json` are text patterns whose `*` matches any text, spaces included (the maker's permissions page, section "Wildcard patterns"), so `git -C * log:*` alone also matches `git -C x push --force origin log --oneline`; this check reads each command word by word and refuses every one the instructions (`producer.COMMANDS` and `producer.ON_HIS_WORD`) do not name. It holds against injected instructions where a prompt does not (OWASP Top 10 for LLM Applications 2025, LLM01 Prompt Injection and LLM06 Excessive Agency).
import os
import posixpath
import re
import shlex

# The git subcommands a run reads with and that change nothing whatever their options, but for those of READ_REFUSED; `branch`, `fetch` and `worktree list` are checked option by option below.
READS = {"log", "show", "rev-list", "merge-base", "ls-tree", "diff", "status"}
# Options that make a read write a file or run a program.
READ_REFUSED = ("--output", "--ext-diff", "--textconv", "--exec", "--no-index", "-o")
BRANCH_FLAGS = {"-a", "--all", "-r", "--remotes", "-v", "-vv", "--verbose", "--list", "-l", "--show-current", "--no-color", "--color", "--ignore-case", "-i", "--omit-empty"}
BRANCH_VALUES = {"--contains", "--no-contains", "--merged", "--no-merged", "--points-at", "--sort", "--format"}
FETCH_FLAGS = {"--prune", "-p", "--all", "--quiet", "-q", "--tags", "--no-tags", "--verbose", "-v"}
WORKTREE_LIST_FLAGS = {"--porcelain", "-v", "--verbose", "-z"}
GH_READS = {("pr", "list"), ("pr", "view"), ("issue", "list"), ("issue", "view")}
GH_CREATE_VALUES = {"--repo": "repo", "-R": "repo", "--base": "base", "-B": "base", "--head": "head", "-H": "head", "--title": "title", "-t": "title", "--body": "body", "-b": "body"}
PY_JOBS = {("studio_jobs", "record"), ("studio_jobs", "book"), ("artemis", "start"), ("artemis", "session")}
RULING = re.compile(r"ruling-[A-Za-z0-9._-]+\Z")
WRITE_TOOLS = ("Write", "NotebookEdit", "MultiEdit")


def roots(home=None, names=None):
    # The studio roots under the home folder, from `roots` in `artemis.json`, as POSIX paths: a ruling worktree sits directly in 1 of them.
    from artemis import producer

    home = home or os.path.expanduser("~")
    return [path(os.path.join(home, name)) for name in (names if names is not None else producer.CONFIG["roots"])]


def path(text):
    # A path as POSIX, with `..` resolved, no trailing slash and lower case, so 2 spellings of 1 Windows folder compare equal.
    text = text.replace("\\", "/")
    if text == "~" or text.startswith("~/"):
        text = os.path.expanduser("~").replace("\\", "/") + text[1:]
    drive = re.match(r"\A/([A-Za-z])/", text)
    if drive:
        text = drive.group(1) + ":/" + text[3:]
    return posixpath.normpath(text).rstrip("/").lower()


def pascal(text):
    # A branch name in PascalCase, the way a worktree folder carries it (JP, 2026-12-09, StudioPolicy docs/DECISIONS.md; issue 254).
    return "".join(word[:1].upper() + word[1:] for word in re.split(r"[^0-9A-Za-z]+", text) if word)


def worktrees_folders(home=None, names=None):
    # Every folder a ruling worktree sits directly in, as path() spells it: each folder StudioOperations reads worktrees from, the one new
    # worktrees go to (from the setting STUDIO_WORKTREES) first, and each studio root's Worktrees folder, where earlier ones finish (issues 186 and 203).
    from artemis import coordinator

    found = [path(folder) for folder in coordinator.worktrees_folders()] + [root + "/worktrees" for root in roots(home, names)]
    return list(dict.fromkeys(found))


def ruling_folder(checkout, branch):
    # The worktree a ruling of the checkout `<root>/<Type>/<Name>` is filed in: `<Name><Branch in PascalCase>` in the folder new worktrees go
    # to (issue 186), as path() spells it.
    from artemis import coordinator

    return posixpath.join(path(coordinator.worktrees_folder()), posixpath.basename(path(checkout)) + pascal(branch).lower())


def ruling_worktree(folder, home=None, names=None):
    # True for a folder `<Name>Ruling<yyyymmdd><Word>` directly in a worktrees folder, the only place a run commits or pushes.
    folder = path(folder)
    parent, name = posixpath.split(folder)
    return parent in worktrees_folders(home, names) and "ruling" in name


def unquoted_operator(command, shell):
    # The first character that makes a command more than 1 plain command: a separator, a pipe, a redirect, a substitution or a subshell outside single quotes; None when there is none. PowerShell expands `$` and `(` inside double quotes as well, so there every such character counts.
    if shell == "PowerShell":
        found = re.search(r"[;&|<>$`(){}\r\n]", command)
        return found.group(0) if found else None
    quote, escaped = None, False
    for char in command:
        if escaped:
            escaped = False
        elif quote == "'":
            quote = None if char == "'" else quote
        elif char == "\\":
            escaped = True
        elif quote == '"':
            if char in "$`":
                return char
            quote = None if char == '"' else quote
        elif char in "'\"":
            quote = char
        elif char in ";&|<>()$`\r\n":
            return char
    return "an unclosed quote" if quote else None


def git_refusal(words, home=None, names=None):
    # Why a git command is refused, or None when it is 1 of the forms: `git -C <folder> <subcommand> ...`, read subcommands anywhere, and commit, push and worktree add only in the shape filing a ruling takes.
    if len(words) < 4 or words[1] != "-C":
        return "git runs only as `git -C \"<folder>\" <subcommand> ...`"
    folder, sub, rest = words[2], words[3], words[4:]
    if sub in READS:
        bad = [word for word in rest if word.split("=", 1)[0] in READ_REFUSED or word.startswith("-O")]
        return f"`git {sub}` may not take {bad[0]}" if bad else None
    if sub == "branch":
        # Every option is a listing option, a value option's value never starts with `-`, and a name is a pattern only beside `--list`: `git branch <name>` makes a branch.
        plain, index = [], 0
        while index < len(rest):
            word = rest[index]
            if word.split("=", 1)[0] in BRANCH_VALUES and "=" not in word:
                index += 1
                if index >= len(rest) or rest[index].startswith("-"):
                    return f"`git branch` {word} needs a value"
            elif word.startswith("-") and word not in BRANCH_FLAGS and word.split("=", 1)[0] not in BRANCH_VALUES:
                return "`git branch` only lists branches"
            elif not word.startswith("-"):
                plain.append(word)
            index += 1
        return None if not plain or "--list" in rest or "-l" in rest else "`git branch` with a name makes a branch; list with `--list`"
    if sub == "fetch":
        for word in rest:
            if word.startswith("-"):
                if word not in FETCH_FLAGS:
                    return f"`git fetch` may not take {word}"
            elif ":" in word or word.startswith("+"):
                return "`git fetch` may not write a local branch"
        return None
    if sub == "worktree":
        if rest[:1] == ["list"]:
            return None if all(word in WORKTREE_LIST_FLAGS for word in rest[1:]) else "`git worktree list` takes only its listing options"
        if len(rest) == 5 and rest[:2] == ["add", "-b"] and RULING.match(rest[2]) and rest[4] == "origin/working":
            if path(rest[3]) == ruling_folder(folder, rest[2]) and ruling_worktree(rest[3], home, names):
                return None
        return "`git worktree` only lists, and adds `<worktrees folder>/<Name>Ruling<yyyymmdd><Word>` on branch `ruling-<yyyy-mm-dd>-<word>` from `origin/working`"
    if sub in ("commit", "push"):
        if not ruling_worktree(folder, home, names):
            return f"`git {sub}` runs only in a ruling worktree"
        if sub == "commit":
            return None if len(rest) == 2 and rest[0] == "-am" or len(rest) == 3 and rest[:2] == ["-a", "-m"] else "`git commit` runs only as `commit -am \"<message>\"`"
        if len(rest) == 3 and rest[:2] == ["-u", "origin"] and RULING.match(rest[2]) and path(folder).endswith(pascal(rest[2]).lower()):
            return None
        return "`git push` runs only as `push -u origin <the worktree's ruling branch>`"
    return f"`git {sub}` is not 1 of the forms"


def gh_refusal(words):
    # Why a gh command is refused, or None for `gh pr list`, `gh pr view`, `gh issue list` and `gh issue view` with `--repo`, and `gh pr create` from a ruling branch into `working`.
    pair = tuple(words[1:3])
    if pair in GH_READS:
        if "--web" in words or "-w" in words:
            return "gh runs here without opening a browser"
        return None if any(word == "--repo" or word.startswith("--repo=") or word == "-R" for word in words) else "gh runs only with `--repo <owner>/<name>`"
    if pair == ("pr", "create"):
        given, index, rest = {}, 0, words[3:]
        while index < len(rest):
            word = rest[index]
            name, _, inline = word.partition("=")
            if name == "--draft" or name == "-d":
                index += 1
                continue
            if name not in GH_CREATE_VALUES or GH_CREATE_VALUES[name] in given:
                return f"`gh pr create` may not take {word}"
            if not inline:
                index += 1
                if index >= len(rest):
                    return f"`gh pr create` {name} needs a value"
                inline = rest[index]
            given[GH_CREATE_VALUES[name]] = inline
            index += 1
        if given.get("base") == "working" and RULING.match(given.get("head", "")) and {"repo", "title", "body"} <= set(given):
            return None
        return "`gh pr create` runs only with `--repo`, `--base working`, `--head ruling-<yyyy-mm-dd>-<word>`, `--title` and `--body`"
    return "gh runs only as `gh pr list`, `gh pr view`, `gh issue list`, `gh issue view` or `gh pr create`"


def ffmpeg_refusal(words):
    # Why an ffmpeg or ffprobe command is refused: ffprobe only reads, and ffmpeg writes stills only by a bare file name, so into the run's own work folder.
    if words[0] == "ffprobe":
        return "`ffprobe` may not write a file" if any(word == "-o" or word.startswith("-report") for word in words) else None
    shape = ["-i", None, "-vf", None, "-frames:v", None, None]
    rest = [word for word in words[1:] if word != "-hide_banner"]
    if len(rest) != len(shape) or any(want is not None and word != want for want, word in zip(shape, rest)):
        return "`ffmpeg` runs only as `ffmpeg -i \"<path>\" -vf fps=1/<seconds> -frames:v 12 \"<name>-%03d.png\"`"
    out = rest[-1]
    if re.search(r"[\\/:]", out) or not out.endswith(".png") or not re.fullmatch(r"fps=1/\d+(\.\d+)?", rest[3]) or not rest[5].isdigit() or int(rest[5]) > 12:
        return "`ffmpeg` writes at most 12 stills, by a bare `.png` name, into the run's work folder"
    return None


def command_refusal(command, shell="Bash", home=None, names=None):
    # Why 1 command of the Bash or PowerShell tool is refused, or None when it is 1 of the forms the instructions name.
    operator = unquoted_operator(command, shell)
    if operator:
        return f"a command is 1 plain command: it may not hold {operator}"
    try:
        words = shlex.split(command, posix=True)
    except ValueError as error:
        return f"the command does not parse: {error}"
    if not words:
        return "the command is empty"
    if words[:3] == ["py", "-3.13", "-m"] and tuple(words[3:5]) in PY_JOBS:
        return None
    if shell != "Bash":
        return "PowerShell runs only the jobs `studio_jobs record`, `studio_jobs book`, `artemis start` and `artemis session`"
    if words[0] == "git":
        return git_refusal(words, home, names)
    if words[0] == "gh":
        return gh_refusal(words)
    if words[0] in ("ffmpeg", "ffprobe"):
        return ffmpeg_refusal(words)
    return f"`{words[0]}` is not 1 of the forms"


def decision_log(file_path, home=None, names=None):
    # True for the `docs/DECISIONS.md` of a ruling worktree, the 1 file a run edits.
    folder = path(file_path)
    if not folder.endswith("/docs/decisions.md"):
        return False
    return ruling_worktree(folder[: -len("/docs/decisions.md")], home, names)


def refusal(tool, given, home=None, names=None):
    # Why 1 tool call is refused, or None to leave it to the allowed tools: commands and edits are checked here, and no run writes or makes a file.
    if tool in ("Bash", "PowerShell"):
        return command_refusal(given.get("command", ""), tool, home, names)
    if tool == "Edit":
        return None if decision_log(given.get("file_path", ""), home, names) else "a run edits only the `docs/DECISIONS.md` of a ruling worktree, `<worktrees folder>/<Name>Ruling<yyyymmdd><Word>`"
    if tool in WRITE_TOOLS:
        return "a run writes no file"
    return None


def journaled(given, guard, reason):
    # Journals 1 tool call of Artemis's own agent with the guard's decision, before the call runs, so every command, edit and web search the agent makes is in the journal (issue 29). "passed" leaves the call to the allowed tools; "asked" puts it to JP, whose answer the permission callback journals.
    # Returns None once the entry is written, or why it could not be, and the hooks then deny the call: an action Artemis cannot record is not taken (docs/DECISIONS.md:14).
    from artemis import producer, sessions
    tool = given.get("tool_name", "")
    try:
        producer.journal([{"at": producer.stamp(), "kind": "agent tool call", "tool": tool, "input": sessions.detail(tool, given.get("tool_input") or {}), "guard": guard, "reason": reason}])
    except Exception as error:
        return f"the journal could not record this call ({type(error).__name__}: {error})"[:300]
    return None


async def hook(given, tool_use_id, context):
    # The PreToolUse hook of every run: a refused call is denied with its reason, which the agent reads and writes its command again by; any other call goes on to the allowed tools.
    reason = refusal(given.get("tool_name", ""), given.get("tool_input") or {})
    unrecorded = journaled(given, "passed" if reason is None else "refused", reason)
    if unrecorded:
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "Refused: " + unrecorded + "."}}
    if reason is None:
        return {}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "Refused by Artemis's tool guard (issue 44): " + reason + "."}}


async def ask_hook(given, tool_use_id, context):
    # The PreToolUse hook of JP's conversation (issue 3): a call the guard refuses is not denied but asked, so the permission callback puts it to JP in the window and it runs only on his Allow; any other call goes on to the allowed tools.
    reason = refusal(given.get("tool_name", ""), given.get("tool_input") or {})
    unrecorded = journaled(given, "passed" if reason is None else "asked", reason)
    if unrecorded:
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "Refused: " + unrecorded + "."}}
    if reason is None:
        return {}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask", "permissionDecisionReason": "Outside the forms of Artemis's tool guard (issue 44), so JP approves it: " + reason + "."}}
