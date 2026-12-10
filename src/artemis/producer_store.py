import datetime
import json
import os
import re
import sqlite3
import time
import uuid

# The associate producer's store: 1 SQLite file beside its picture that holds the event queue, the journal, the wake state, the conversation,
# the record of each run, the facts JP has given and the questions waiting for him (docs/DECISIONS.md, 2026-12-02 rebuild row). The fact store
# and the question broker follow ProtoZoa's `context.py` and `broker.py`: no step asks JP anything directly; a wake names the facts
# it is missing and the decisions each one changes, and the broker drops what is held or waiting, ranks the rest and hands JP 1 question.
SCHEMA = """
create table if not exists events (id integer primary key, body text not null);
create table if not exists journal (id integer primary key, at text not null, kind text not null, body text not null);
create table if not exists state (key text primary key, value text not null);
create table if not exists runs (id text primary key, at text not null, kind text not null, seconds real, cost_usd real, turns integer, usage text, error text);
create table if not exists facts (key text primary key, label text not null, value text not null, state text not null, source text not null, updated text not null);
create table if not exists questions (id integer primary key, fact_key text not null, question text not null, choices text not null, why text not null, decisions text not null, score integer not null, status text not null, answer text, created text not null, answered text);
create index if not exists journal_at on journal (at);
"""
MAX_CHOICES = 4
# The key prefix of a question a working session puts to JP, and its rank above every wake's question, whose score is its count of decisions.
SESSION = "session."
SESSION_SCORE = 1000


class Store:
    # Each call opens the file, does its work in 1 transaction and closes it, so the service, a session's hook and a command can all use it at once.
    def __init__(self, path):
        self.path = path
        os.makedirs(os.path.dirname(path), exist_ok=True)
        # Another program opening the file at the same moment holds it briefly; the setup tries again every 100 milliseconds for up to 15 seconds (SQLite, "database is locked", SQLITE_BUSY).
        for attempt in range(150):
            db = self.open()
            try:
                db.execute("pragma journal_mode = wal")
                db.executescript(SCHEMA)
                return
            except sqlite3.OperationalError as error:
                if "locked" not in str(error) or attempt == 149:
                    raise
            finally:
                db.close()
            time.sleep(0.1)

    def open(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        return db

    def run(self, sql, values=()):
        db = self.open()
        try:
            with db:
                return db.execute(sql, values).lastrowid
        finally:
            db.close()

    def rows(self, sql, values=()):
        db = self.open()
        try:
            return [dict(row) for row in db.execute(sql, values)]
        finally:
            db.close()

    def many(self, sql, values):
        db = self.open()
        try:
            with db:
                db.executemany(sql, values)
        finally:
            db.close()

    def add_event(self, event):
        return self.run("insert into events (body) values (?)", (json.dumps(event, ensure_ascii=False),))

    def events(self):
        # The queued events, oldest first, each with its id.
        return [(row["id"], json.loads(row["body"])) for row in self.rows("select id, body from events order by id")]

    def drop_events(self, ids):
        self.many("delete from events where id = ?", [(one,) for one in ids])

    def journal(self, entries):
        self.many("insert into journal (at, kind, body) values (?, ?, ?)", [(entry.get("at", ""), entry.get("kind", ""), json.dumps(entry, ensure_ascii=False)) for entry in entries])

    def journal_tail(self, count):
        return [json.loads(row["body"]) for row in reversed(self.rows("select body from journal order by id desc limit ?", (count,)))]

    def journal_since(self, at):
        # The journal's entries whose time sorts at or after the text given, oldest first (the morning report, issue 90).
        return [json.loads(row["body"]) for row in self.rows("select body from journal where at >= ? order by id", (at,))]

    def get(self, key, default):
        found = self.rows("select value from state where key = ?", (key,))
        return json.loads(found[0]["value"]) if found else default

    def put(self, key, value):
        self.run("insert into state (key, value) values (?, ?) on conflict (key) do update set value = excluded.value", (key, json.dumps(value, ensure_ascii=False)))

    def add_run(self, run):
        self.run("insert or replace into runs (id, at, kind, seconds, cost_usd, turns, usage, error) values (?, ?, ?, ?, ?, ?, ?, ?)",
                 (run["id"], run["at"], run["kind"], run.get("seconds"), run.get("cost_usd"), run.get("turns"), json.dumps(run.get("usage")), run.get("error")))

    def runs(self, limit):
        return [{**row, "usage": json.loads(row["usage"] or "null")} for row in self.rows("select * from runs order by rowid desc limit ?", (limit,))]

    def runs_of_day(self, day):
        # Every run of the day, whatever its kind, so the shown spend attributes every cost (FinOps Framework, cost allocation; issue 46).
        return self.rows("select id, kind, cost_usd from runs where at like ? order by rowid", (day + "%",))

    def set_fact(self, key, label, value, state, source, at):
        # Holds 1 fact: `known` when JP said it, `unknown` when he skipped the question, so it is worked without and not asked again.
        self.run("insert into facts (key, label, value, state, source, updated) values (?, ?, ?, ?, ?, ?) on conflict (key) do update set label = excluded.label, value = excluded.value, state = excluded.state, source = excluded.source, updated = excluded.updated",
                 (key, label, value, state, source, at))

    def facts(self):
        return self.rows("select key, label, value, state, source, updated from facts order by key")

    def ask(self, question, at):
        return self.run("insert into questions (fact_key, question, choices, why, decisions, score, status, created) values (?, ?, ?, ?, ?, ?, 'open', ?)",
                        (question["fact_key"], question["question"], json.dumps(question["choices"]), question["why"], json.dumps(question["decisions"]), question["score"], at))

    def questions(self, status=None):
        found = self.rows("select * from questions where status = ? order by id", (status,)) if status else self.rows("select * from questions order by id")
        return [{**row, "choices": json.loads(row["choices"]), "decisions": json.loads(row["decisions"])} for row in found]

    def close_question(self, one, status, answer, at):
        self.run("update questions set status = ?, answer = ?, answered = ? where id = ?", (status, answer, at, one))


def norm_key(key):
    # The fact key in its stored form: lower case letters, digits, dots and underscores.
    return re.sub(r"[^a-z0-9_.]+", "_", (key or "").lower()).strip("._") or "detail"


def from_session(key):
    # Whether a question was put to JP by a working session through `artemis ask-jp`, not by a wake (issue 51).
    return str(key or "").startswith(SESSION)


def ask_for_session(store, session, title, question, choices, at):
    # Puts a working session's question into the broker ahead of every wake's, naming the session, and returns its id. It is JP's to answer: no focus release, review or wake settles it.
    key = f"{SESSION}{norm_key(session)}.{uuid.uuid4().hex[:12]}"
    picked = [str(one).strip() for one in choices or [] if str(one).strip()][:MAX_CHOICES]
    return store.ask({"fact_key": key, "question": str(question).strip(), "choices": picked, "why": f"From the session {title}" if title else f"From the session {session}", "decisions": [title or session], "score": SESSION_SCORE}, at)


def asked(store, one):
    # The question with this id, whatever its state, or None.
    found = store.rows("select * from questions where id = ?", (one,))
    return found[0] if found else None


def settled_keys(store):
    # Every key JP must not be asked about now: a fact already held, known or skipped, and a question already waiting.
    return {fact["key"] for fact in store.facts()} | {question["fact_key"] for question in store.questions("open")}


def facts_text(store):
    # What every run is told JP has already given, and the rules for naming what it still needs from him.
    held = [{"key": fact["key"], "about": fact["label"], "value": fact["value"], "state": fact["state"], "source": fact["source"]} for fact in store.facts() if not from_session(fact["key"])]
    waiting = [{"key": question["fact_key"], "question": question["question"]} for question in store.questions("open") if not from_session(question["fact_key"])]
    return (
        f"Facts you hold (state known: JP said it, with where and when; unknown: he skipped the question, so work without it; deduced: you read it from the records its source names, he has not said it, and his word or a newer record outranks it): {json.dumps(held, ensure_ascii=False)}\n"
        f"Questions already waiting on him: {json.dumps(waiting, ensure_ascii=False)}\n"
    )


def settle(store, settled, at):
    # Closes each waiting question the agent now answers from the records: the reading is held as a deduced fact with the records it rests on, and JP is no longer asked. An entry with no answer or no basis, or for a key that is not waiting, changes nothing. Returns the keys settled.
    done = []
    for one in settled if isinstance(settled, list) else []:
        if not isinstance(one, dict):
            continue
        key, answer, basis = norm_key(one.get("key")), str(one.get("answer") or "").strip(), str(one.get("basis") or "").strip()
        found = [question for question in store.questions("open") if question["fact_key"] == key and not from_session(key)]
        if not found or not answer or not basis:
            continue
        store.set_fact(key, found[0]["question"], answer, "deduced", basis, at)
        store.close_question(found[0]["id"], "deduced", answer, at)
        done.append(key)
    return done


def outside(key, focus):
    # Whether a fact key belongs to a project outside the ones the associate producer's attention is on, given as a list of project names. A key's project is its part before the first dot, compared by letters and digits alone. With no list, no key is outside.
    bare = lambda text: re.sub(r"[^a-z0-9]+", "", str(text).lower())
    return bool(focus) and not from_session(key) and bare(norm_key(key).split(".")[0]) not in {bare(one) for one in focus}


def release(store, focus, at):
    # Closes each waiting question about a project outside the focus, so it never reaches JP. Returns the keys released.
    done = []
    for question in store.questions("open"):
        if outside(question["fact_key"], focus):
            store.close_question(question["id"], "set_aside", "", at)
            done.append(question["fact_key"])
    return done


def submit(store, needs, at, focus=None):
    # Puts what a wake needs from JP to the broker and returns (question ids, set aside with reasons): a need is set aside when its fact is already held or waiting, when it names no decision, when it names no record it searched for the answer, when it is about a project other than the focus, or when it repeats another need of the batch.
    asked, aside, seen = [], [], settled_keys(store)
    for need in needs if isinstance(needs, list) else []:
        if not isinstance(need, dict) or not str(need.get("question") or "").strip():
            continue
        key = norm_key(need.get("key"))
        decisions = [str(one).strip() for one in need.get("decisions") or [] if str(one).strip()]
        searched = [str(one).strip() for one in need.get("searched") or [] if str(one).strip()]
        why = "it is about a project outside the focus" if outside(key, focus) else "already held or already waiting on JP" if key in seen else "it changes no decision" if not decisions else "it names no record searched for the answer" if not searched else None
        if why:
            aside.append({"key": key, "question": need["question"], "why": why})
            continue
        seen.add(key)
        choices = [str(one).strip() for one in need.get("choices") or [] if str(one).strip()][:MAX_CHOICES]
        asked.append(store.ask({"fact_key": key, "question": str(need["question"]).strip(), "choices": choices, "why": str(need.get("why") or "").strip(), "decisions": decisions, "score": len(decisions)}, at))
    return asked, aside


def withdraw(store, one, why, at):
    # Closes a question its asker no longer waits for, with the reason, so it leaves JP's window (issue 84); False when it was not open.
    found = asked(store, one)
    if not found or found["status"] != "open":
        return False
    store.close_question(one, "withdrawn", why, at)
    return True


def stale(store, live, seconds, moment):
    # The open questions of working sessions that nothing waits on: neither a session Artemis runs now nor a `wait-jp` that looked within the seconds (issue 84).
    found = []
    for question in store.questions("open"):
        key = question["fact_key"]
        if not from_session(key):
            continue
        if any(key.startswith(f"{SESSION}{norm_key(one)}.") for one in live):
            continue
        last = store.get(f"waiting.{question['id']}", None) or question["created"]
        try:
            age = (moment - datetime.datetime.fromisoformat(str(last).replace("Z", "+00:00"))).total_seconds()
        except ValueError:
            continue
        if age > seconds:
            found.append(question["id"])
    return found


def ranked(store):
    # The open questions in the order JP sees them: the most decisions settled first, then the oldest.
    return sorted(store.questions("open"), key=lambda question: (-question["score"], question["id"]))


def next_question(store):
    found = ranked(store)
    return found[0] if found else None


def answer(store, one, words, source, at, skip=False):
    # Takes JP's answer to 1 question: the fact is held with his words and their source, or held as skipped, and the question is closed. Returns the fact's key, or None when the question is not open.
    found = [question for question in store.questions("open") if question["id"] == one]
    if not found or not (skip or words.strip()):
        return None
    question = found[0]
    if not from_session(question["fact_key"]):
        store.set_fact(question["fact_key"], question["question"], "" if skip else words.strip(), "unknown" if skip else "known", source, at)
    store.close_question(one, "skipped" if skip else "answered", None if skip else words.strip(), at)
    return question["fact_key"]
