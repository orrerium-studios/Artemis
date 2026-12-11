# The check of each ended turn of a session Artemis runs (docs/PLAN.md, part 4; issue 71, item 2): the turn's tool calls are checked against the
# studio's managed rules, the repository's decision log and its Definition of Done, as the knowledge index retrieves them. The model may name a
# breach only by quoting the record it breaks, and the program checks the quote against the record as it is now. Each breach goes back to the
# session with the record's words, and is opened as an issue claimed from the session's own worktree, which the session closes in its pull request,
# so the breach is recorded (C130) and no second session is started for it.
import json
import os
import re
import threading

from artemis import coordinator, knowledge, producer

SPEC = producer.AUDIT["knowledge"]
FINDER = "Artemis turn check"
TURN_START = ("started", "message", "turn ended")


def last_turn(steps):
    # The tool calls of the session's last ended turn, in order.
    steps = list(steps or [])
    end = max((i for i, step in enumerate(steps) if step.get("kind") == "turn ended"), default=None)
    if end is None:
        return []
    start = max((i for i, step in enumerate(steps[:end]) if step.get("kind") in TURN_START), default=-1)
    return [step["text"] for step in steps[start + 1:end] if step.get("kind") == "tool"]


def governing(name, calls):
    # The records that govern the calls: the studio rules and rulings the calls' words retrieve, and the project's Definition of Done.
    query = " ".join(calls)[:SPEC["review_query_chars"]]
    hits = knowledge.search(query, kinds=("rule", "ruling"), limit=SPEC["review_candidates"])
    done = [hit for hit in knowledge.search(query, kinds=("record",), limit=SPEC["review_candidates"] * 4) if hit["ref"].lower().startswith(f"{name.lower()} definition_of_done.md")]
    return hits + done[:SPEC["review_candidates"]]


def still_holds(ref, quote, folder):
    # Whether the record named still holds the quote: a rule or a decision log row as knowledge.current_text reads it, or a project file in the session's checkout.
    text = knowledge.current_text(ref)
    if not text:
        found = re.fullmatch(r"\S+ (\S+):\d+", ref)
        text = "\n".join(knowledge.lines_of(os.path.join(folder, *found.group(1).split("/")))) if found else ""
    return knowledge.flat(quote) in knowledge.flat(text)


def breaches(name, calls, folder, run=None):
    # The breaches the model names in the calls, each checked: its record was shown, its quote is long enough and the record holds it now.
    hits = governing(name, calls)
    if not hits:
        return []
    shown = "\n".join(f"[{hit['ref']}] {hit['text']}" for hit in hits)
    listed = "\n".join(f"{i}. {call}" for i, call in enumerate(calls, 1))
    prompt = (
        "These are the tool calls of a working session's last turn, and the records that govern its work. Name each call that breaks 1 of the records outright. "
        "Answer with only 1 JSON array: [{\"call\": the call's number, \"ref\": the record's reference in brackets, as shown, "
        "\"quote\": the words of that record the call breaks, copied exactly, at least 8 words, \"why\": 1 sentence}], or [] when no call breaks one. "
        "Do not infer, combine records or name a call that only could break one. Use no em dash or en dash.\n\n"
        f"Calls:\n{listed}\n\nRecords:\n{shown}"
    )
    answer = (run or (lambda text: producer.run("review", text, runner=lambda given: knowledge.ask_model(given))))(prompt)
    found = re.search(r"\[.*\]", answer.get("text") or "", re.S)
    try:
        items = json.loads(found.group(0)) if found else []
    except ValueError:
        return []
    refs = {hit["ref"] for hit in hits}
    kept = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or item.get("ref") not in refs:
            continue
        try:
            call = calls[int(item.get("call")) - 1]
        except (TypeError, ValueError, IndexError):
            continue
        quote = str(item.get("quote") or "").strip()
        if len(quote.split()) < SPEC["quote_words"] or not still_holds(item["ref"], quote, folder):
            continue
        kept.append({"call": call, "ref": item["ref"], "quote": quote, "why": re.sub("[\u2013\u2014]", ", ", str(item.get("why") or "")).strip()})
    return kept


def open_breach(slug, folder, title, breach, runner=None):
    # Opens the breach as an issue the session's own worktree claims, so its pull request closes it; returns its number or None.
    from studio_jobs import jobs
    work = producer.file("work")
    os.makedirs(work, exist_ok=True)
    path = os.path.join(work, f"breach-{threading.get_ident()}.md")
    producer.write_atomic(path, f"## Problem\n\nIn the session titled {title}, the call `{breach['call'][:500]}` breaks {breach['ref']}: \"{breach['quote']}\". {breach['why']}\n\n## Done when\n\n- The session's pull request undoes or corrects the call and closes this issue.\n")
    named = f"A step of {title.split(':', 1)[0]} breaks {breach['ref']}"
    # The issue opened and claimed, or the reason it was not, is journaled before the session is told (issue 29).
    try:
        code, out = (runner or coordinator.run_text)(["py", "-3.13", "-I", jobs.open_steps_script(), "open", "--repo", slug, "--title", named, "--body-file", path, "--found-by", FINDER, "--claim"], cwd=folder)
    except Exception as error:
        producer.journal([{"at": producer.stamp(), "kind": "issue_open_failed", "repo": slug, "title": named, "error": f"{type(error).__name__}: {error}"[:500]}])
        raise
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    found = re.search(r"Opened: #(\d+)", out or "")
    if not found or code:
        producer.journal([{"at": producer.stamp(), "kind": "issue_open_failed", "repo": slug, "title": named, "error": f"open_steps.py open exited {code}: {(out or '')[-300:]}"}])
        return None
    number = int(found.group(1))
    producer.journal([{"at": producer.stamp(), "kind": "issue opened", "repo": slug, "issue": number, "title": named, "by": "open_steps.py open --claim", "folder": folder}])
    return number


def check(session, running, run=None, opener=None):
    # Checks the session's last turn; sends back each breach with the issue it opened; returns the breaches.
    calls = last_turn(getattr(session, "steps", []))
    if not calls or not session.slug:
        return []
    name = session.slug.split("/")[-1]
    found = breaches(name, calls, session.folder, run)
    for breach in found:
        number = (opener or open_breach)(session.slug, session.folder, session.name, breach)
        breach["issue"] = number
        closing = f" It is issue #{number}, claimed from this worktree: fix it in this pull request and close it there." if number else ""
        running.send(session.id, f"Artemis checked your last turn: the call `{breach['call'][:300]}` breaks {breach['ref']}: \"{breach['quote']}\". {breach['why']}{closing}")
    producer.journal([{"at": producer.stamp(), "kind": "turn check", "session": session.id, "calls": len(calls), "breaches": found}])
    return found


def start(running):
    # The check the sessions run at each ended turn: on a thread of its own, so the session's loop goes on.
    def review(session):
        def work():
            try:
                check(session, running)
            except Exception as error:  # A failed check is journaled; the session goes on.
                producer.journal([{"at": producer.stamp(), "kind": "turn_check_failed", "session": session.id, "error": f"{type(error).__name__}: {error}"[:300]}])
        threading.Thread(target=work, daemon=True, name="artemis-turn-check").start()
    return review
