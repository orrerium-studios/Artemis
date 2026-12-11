# Artemis's screen of every question and permission request a session puts to JP (issue 153; C16). Before the broker shows one to JP, Artemis
# checks it against JP's rulings in the decision log of every repository, on every branch, against the studio's rules, and against established
# industry standards. When a ruling or a standard decides it, Artemis answers the session itself, names the row or the standard, journals the
# answer and its source, and writes 1 line of it into JP's conversation, where he can overturn it; only a question nothing decides reaches him,
# stating the standards checked and why none decides it (ITIL 4, service desk: a request a known answer settles is fulfilled at the first line
# and only the rest is escalated). The program, not the model, checks that a ruling's quote is on that line of that file now.
import json
import os
import re
import threading

from artemis import knowledge, producer, producer_store

SPEC = producer.AUDIT["screen"]
# The lines of a decision log as 1 commit holds it, by repository and commit, so a branch is read once until it moves.
BRANCH_LINES = {}
# A stand-in for the model, which the tests set: a function of the prompt that returns {"text": ...}.
RUN = None
# The service's screen thread, while 1 runs.
WATCHING = {}
OVERTURN = re.compile(r"^\s*overturn\s+#?(\d+)\s*[:,.-]?\s*(.+)$", re.I | re.S)


def keywords(text):
    return {word.lower() for word in knowledge.WORD.findall(text or "")} - set(knowledge.SPEC["stop_words"])


def branches(repo):
    # Each branch of the checkout, local and on GitHub, but the records branch and the remote's HEAD, as (short name, commit).
    listed = knowledge.git(repo, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads", "refs/remotes") or ""
    found = []
    for line in listed.splitlines():
        ref, _, commit = line.strip().partition(" ")
        short = re.sub(r"^refs/(heads|remotes)/", "", ref)
        if not commit or short.endswith("/HEAD") or short in (knowledge.SPEC["records_branch"], knowledge.SPEC["records_branch"].split("/")[-1]):
            continue
        found.append((short, commit))
    return found


def branch_lines(repo, commit):
    held = BRANCH_LINES.get((repo, commit))
    if held is None:
        shown = knowledge.git(repo, "show", f"{commit}:docs/DECISIONS.md")
        held = BRANCH_LINES[(repo, commit)] = shown.replace("\r\n", "\n").split("\n") if shown is not None else []
    return held


def branch_rows(text, repos):
    # The decision log rows on any branch other than `working` that `working` does not hold yet, which share the most words with the text: JP's
    # rulings filed in a pull request not merged yet (StudioPolicy docs/DECISIONS.md, every branch). Each names its line and its branch.
    words = keywords(text)
    found, seen = [], set()
    for repo in repos:
        name = producer.project_of(repo)
        merged = set(knowledge.record_lines(repo, "docs/DECISIONS.md"))
        for short, commit in branches(repo):
            for number, row in enumerate(branch_lines(repo, commit), 1):
                if not knowledge.ROW.match(row) or row in merged or row in seen:
                    continue
                overlap = len(words & keywords(row))
                if overlap >= SPEC["branch_overlap"]:
                    seen.add(row)
                    found.append((overlap, {"ref": f"{name} docs/DECISIONS.md:{number} on {short}", "text": row}))
    found.sort(key=lambda one: -one[0])
    return [one for _, one in found[:SPEC["branch_candidates"]]]


def current(ref, repos):
    # The words the reference names as the records hold them now: a row on its branch, or what knowledge.current_text reads from `working` or the rules.
    on = re.fullmatch(r"(\S+) docs/DECISIONS\.md:(\d+) on (\S+)", ref)
    if not on:
        return knowledge.current_text(ref, repos)
    for repo in repos:
        if producer.project_of(repo).lower() == on.group(1).lower():
            commit = dict(branches(repo)).get(on.group(3))
            lines = branch_lines(repo, commit) if commit else []
            number = int(on.group(2))
            return lines[number - 1] if 0 < number <= len(lines) else ""
    return ""


def prompt_of(question, choices, records):
    shown = "\n".join(f"[{one['ref']}] {one['text']}" for one in records) or "(no record matched)"
    return (
        "A working session of the studio puts the question or the permission request below to JP. Before it reaches him, decide whether it is already decided:\n"
        "1. by 1 of the records shown, JP's ruling or a studio rule, which decides it outright; or else\n"
        "2. by an established industry standard: a published standard, specification or widely recognized practice (such as ISO, IEC, NIST, ITIL, IETF RFCs, "
        "Semantic Versioning, Keep a Changelog, GitHub Flow, the Scrum Guide, Kanban, the twelve-factor app), whose own text decides it outright.\n"
        "Neither decides a question of JP's own taste, priority, budget, scope or plan, a choice between options the standard leaves open, or leave to publish "
        "anything, spend money or act outside the session's task: such a question goes to JP.\n"
        "Answer with only 1 JSON object: {\"settled_by\": \"ruling\", \"standard\" or null, \"answer\": the choice to take, word for word one of the choices when there are "
        "choices, \"ref\": for a ruling, the record's reference as shown in brackets, \"quote\": for a ruling, the record's words that decide it, copied exactly, at least "
        f"{knowledge.SPEC['quote_words']} words, \"standard\": for a standard, its name and the clause or practice that decides it, \"reason\": 1 sentence on how it decides "
        "the question, \"checked\": the names of the standards you checked, \"why_none\": with null, why no record and no standard decides it}. "
        "Do not infer, combine records or fill a gap.\n\n"
        f"Question: {question}\nChoices: {json.dumps(choices)}\n\nRecords:\n{shown}"
    )


def records_for(question, choices, repos):
    # The rulings and rules the index holds on `working` for the question, and the rows of other branches; the index failing leaves the branches.
    text = f"{question} {' '.join(choices)}"
    try:
        found = knowledge.search(text, kinds=("ruling", "rule"), limit=knowledge.SPEC["candidates"])
    except Exception as error:  # A missing or broken index is journaled; the branches and the standards are still checked.
        producer.journal([{"at": producer.stamp(), "kind": "knowledge_failed", "error": f"{type(error).__name__}: {error}"[:500]}])
        found = []
    return [{"ref": one["ref"], "text": one["text"]} for one in found] + branch_rows(text, repos)


def unsettled(why, checked=()):
    return {"settled": False, "checked": [str(one).strip() for one in checked if str(one).strip()], "why": why}


def judge(held, records, choices, repos):
    # Holds the model's reply to the program's checks: a ruling's quote must be in the record shown and on that line now, a standard must be
    # named with its reason, and an answer must be 1 of the choices. A reply that fails a check sends the question to JP, saying which.
    by, chosen = held.get("settled_by"), str(held.get("answer") or "").strip()
    checked = held.get("checked") if isinstance(held.get("checked"), list) else []
    if by not in ("ruling", "standard"):
        return unsettled(str(held.get("why_none") or "").strip() or "the check gave no reason", checked)
    if not chosen or (choices and chosen not in choices):
        return unsettled(f"the check answered {chosen!r}, which is not 1 of the choices", checked)
    reason = str(held.get("reason") or "").strip()
    if by == "standard":
        standard = str(held.get("standard") or "").strip()
        if not standard or not reason:
            return unsettled("the check named no standard and clause that decides it", checked)
        return {"settled": True, "kind": "standard", "answer": chosen, "source": standard, "quote": "", "reason": reason}
    record = next((one for one in records if one["ref"] == held.get("ref")), None)
    quote = str(held.get("quote") or "").strip()
    if not record or len(quote.split()) < knowledge.SPEC["quote_words"] or knowledge.flat(quote) not in knowledge.flat(record["text"]) or knowledge.flat(quote) not in knowledge.flat(current(record["ref"], repos)):
        return unsettled(f"the check named {held.get('ref')!r}, whose words it quoted are not on that line now", checked)
    return {"settled": True, "kind": "ruling", "answer": chosen, "source": record["ref"], "quote": quote, "reason": reason}


def settle(question, choices, repos=None, run=None):
    # Whether a ruling or a standard decides the question: {"settled": True, "kind", "answer", "source", "quote", "reason"}, or
    # {"settled": False, "checked", "why"}. A check that fails sends the question to JP.
    from studio_jobs import jobs
    repos = jobs.routine_repositories() if repos is None else repos
    records = records_for(question, choices, repos)
    asked = run or RUN or (lambda text: producer.run("screen", text, runner=lambda given: knowledge.ask_model(given)))
    reply = asked(prompt_of(question, choices, records))
    found = re.search(r"\{.*\}", reply.get("text") or "", re.S)
    try:
        held = json.loads(found.group(0)) if found else {}
    except ValueError:
        held = {}
    if not isinstance(held, dict) or not held:
        return unsettled("the check gave no answer Artemis could read")
    return judge(held, records, choices, repos)


def note(result):
    # The words JP reads under a question that reaches him: what was checked and why nothing decides it (issue 153).
    standards = "; ".join(result.get("checked") or []).rstrip(". ") or "none that bears on it"
    why = str(result.get("why") or "").strip().rstrip(".") or "no reason given"
    return (f"Artemis checked the decision logs of every repository on every branch and the studio's rules: no ruling decides it. "
            f"Standards checked: {standards}. None decides it: {why}.")


def told(result):
    # The answer a session reads when Artemis answered it, with its source.
    said = f" (\"{result['quote']}\")" if result.get("quote") else ""
    return f"{result['answer']} (answered by Artemis from {'the ruling ' if result['kind'] == 'ruling' else 'the standard '}{result['source']}{said}: {result['reason']})"


def line(one, title, question, result):
    # The 1 line JP reads in his conversation for an answer Artemis gave, and how he overturns it.
    return (f"Artemis answered question {one} of {title}, \"{question.strip()[:300]}\", with \"{result['answer']}\", from the {result['kind']} {result['source']}. "
            f"To overturn it, write here: overturn {one}: <your words>")


def finish(one, result, session, title, question):
    # Closes the question with Artemis's answer, journaled with its source and written as 1 line in JP's conversation, or opens it to JP with what
    # was checked; returns the result when Artemis answered it, else None. A question withdrawn meanwhile stays withdrawn.
    if result.get("settled"):
        if not producer.store().settle(one, told(result), result["source"], producer.stamp()):
            return None
        producer.journal([{"at": producer.stamp(), "kind": "answered by Artemis", "id": one, "session": session, "title": title, "question": question,
                           "answer": result["answer"], "by": result["kind"], "source": result["source"], "quote": result.get("quote"), "reason": result.get("reason")}])
        # JP reads it as a note of Artemis's own, its parts kept apart so the window shows them in short words with Overturn as a control (the
        # master's review of draft 4, fixes 3 and 4).
        producer.add_to_conversation("", {"settled": {"id": one, "title": title, "question": question.strip(), "answer": result["answer"], "kind": result["kind"],
                                                      "source": result["source"], "quote": result.get("quote") or ""}}, producer.master_tab())
        return result
    found = producer_store.asked(producer.store(), one)
    if found and producer.store().show(one, f"{found['why']}\n{note(result)}"):
        producer.journal([{"at": producer.stamp(), "kind": "question to JP", "id": one, "session": session, "checked": result.get("checked"), "why": result.get("why")}])
    return None


def check(one, question, choices, session, title):
    # Settles 1 question in the "checking" state and finishes it; a check that fails or runs out of time opens it to JP, saying so.
    try:
        result = settle(question, choices)
    except Exception as error:  # A failed check never answers the session: the question goes to JP with the reason.
        producer.journal([{"at": producer.stamp(), "kind": "screen_failed", "id": one, "session": session, "error": f"{type(error).__name__}: {error}"[:300]}])
        result = unsettled(f"the check failed ({type(error).__name__})")
    return finish(one, result, session, title, question)


def taken(store):
    # The questions waiting in "screening", the ones StudioPolicy's guard put with `ask-jp`, each moved to "checking" by this call alone, with its session's title.
    for found in store.questions(producer_store.SCREENING):
        if store.move(found["id"], producer_store.SCREENING, producer_store.CHECKING):
            yield found["id"], found["question"], found["choices"], found.get("session") or "", (found["decisions"] or [""])[0]


def sweep():
    # Checks each question waiting in "screening" in turn and returns their ids.
    done = []
    for one in taken(producer.store()):
        check(*one)
        done.append(one[0])
    return done


def watch(stop=None):
    # The service's screen: a check a stopped service left half done starts again, then every look the questions waiting are checked, each on
    # its own thread so 1 slow check holds no other. Returns the thread.
    store = producer.store()
    for found in store.questions(producer_store.CHECKING):
        store.move(found["id"], producer_store.CHECKING, producer_store.SCREENING)
    stop = stop or threading.Event()

    def loop():
        while not stop.is_set():
            for one in taken(store):
                threading.Thread(target=check, args=one, daemon=True).start()
            stop.wait(SPEC["look_seconds"])

    thread = threading.Thread(target=loop, daemon=True)
    thread.start()
    WATCHING.update(thread=thread, stop=stop)
    return thread


def overturn(text):
    # JP's words in his conversation that overturn an answer Artemis gave, "overturn <id>: <words>": sent to the session that asked, with the
    # note to file them as a ruling, and journaled. Returns the reply he reads, or None when the words are not an overturn.
    from artemis import sessions
    said = OVERTURN.match(text or "")
    if not said:
        return None
    one, words = int(said.group(1)), said.group(2).strip()
    found = producer_store.asked(producer.store(), one)
    if not found or not producer_store.by_artemis(found):
        return f"Question {one} is not one Artemis answered, so there is no answer of Artemis's to overturn."
    title = (json.loads(found["decisions"]) if isinstance(found["decisions"], str) else found["decisions"] or [""])[0]
    message = (f"JP overturns Artemis's answer to your question \"{found['question']}\", which was: {found['answer']}. His words: {words}\n\n"
               f"{producer_store.FILE_RULING}")
    sent = bool(sessions.RUNNING and found.get("session") and sessions.RUNNING.send(found["session"], message))
    producer.store().set_overturned(one, words)
    producer.journal([{"at": producer.stamp(), "kind": "answer overturned", "id": one, "session": found.get("session"), "words": words, "sent": sent}])
    if sent:
        return f"Sent to {title}: your words overturn Artemis's answer to question {one}."
    return (f"Recorded, not sent: {title} is not a session Artemis runs now, so Artemis cannot reach it. "
            f"Your words overturn Artemis's answer to question {one} in its records.")
