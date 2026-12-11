import datetime
import json
import os
import re
import sqlite3
import threading
import time
import uuid

# The associate producer's store: 1 SQLite file in its data folder that holds the journal, the state, the conversation, the record of each run
# and the questions waiting for JP (docs/DECISIONS.md, 2026-12-02 rebuild row). The question broker follows ProtoZoa's `broker.py`: a working
# session puts its question to the broker, which ranks the open questions and hands them to JP's window.
SCHEMA = """
create table if not exists journal (id integer primary key, at text not null, kind text not null, body text not null);
create table if not exists state (key text primary key, value text not null);
create table if not exists runs (id text primary key, at text not null, kind text not null, seconds real, cost_usd real, turns integer, usage text, error text);
create table if not exists questions (id integer primary key, fact_key text not null, question text not null, choices text not null, why text not null, decisions text not null, score integer not null, status text not null, answer text, created text not null, answered text, ruling text, source text, session text, overturned text, thread text);
create index if not exists journal_at on journal (at);
"""
# The columns added to the questions table after it was first made, in the order they came.
ADDED = ("ruling", "source", "session", "overturned", "thread")
# A session's question before JP may see it (issue 153): "screening" waits for the service's screen, "checking" is being checked against the
# rulings and the standards; the window shows only "open" questions, and a question still in either state is still waited on.
SCREENING, CHECKING = "screening", "checking"
PENDING = ("open", SCREENING, CHECKING)
# A session's question held until its `session question` entry is in the journal: no reader takes it and nothing waits on it (issue 160).
HELD = "held"
MAX_CHOICES = 4
# The store files this process has set up: WAL mode, the tables and the ruling column. A later Store of a file in it opens no connection for
# the setup, which took a second connection on every call and slept 0.1 seconds on each lock it met, in the path of a session's question to JP (issue 147).
READY = set()
# The choices of a permission request a session Artemis runs puts to JP, which is not a ruling.
PERMISSION = ["Allow", "Deny"]
# The note that goes with each answer JP gives a session, so the session files it as a ruling where C121 puts it (issue 75).
FILE_RULING = ("File it as a ruling: JP's words verbatim in quotation marks, in a new row of docs/DECISIONS.md of the repository it governs, "
               "in this pull request; Artemis names that row on the question and the morning report lists an answer no row files (C121).")
# The key prefix of a question a working session puts to JP, and its rank.
SESSION = "session."
SESSION_SCORE = 1000


class Store:
    # Each call opens the file, does its work in 1 transaction and closes it, so the service, a session's hook and a command can all use it at once.
    def __init__(self, path):
        self.path = path
        if path in READY and os.path.exists(path):
            return
        os.makedirs(os.path.dirname(path), exist_ok=True)
        # Another program opening the file at the same moment holds it briefly; the setup tries again every 100 milliseconds for up to 15 seconds (SQLite, "database is locked", SQLITE_BUSY).
        for attempt in range(150):
            db = self.open()
            try:
                db.execute("pragma journal_mode = wal")
                # The tables in 1 transaction, so a new file is flushed to disk once and not once per table (issue 147).
                db.executescript(f"begin;\n{SCHEMA}\ncommit;")
                # The columns a store made before them lacks: the decision log row that files JP's answer as a ruling (issue 75); the thread of a
                # question, JP's replies and the session's question asked again (issue 135); and the ruling or standard Artemis answered a session
                # from, the session's id and JP's words overturning that answer (issue 153). Another program adding one first is no fault.
                have = [row[1] for row in db.execute("pragma table_info(questions)")]
                for column in [one for one in ADDED if one not in have]:
                    try:
                        db.execute(f"alter table questions add column {column} text")
                    except sqlite3.OperationalError as error:
                        if "duplicate column" not in str(error):
                            raise
                READY.add(path)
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

    def journal(self, entries):
        self.many("insert into journal (at, kind, body) values (?, ?, ?)", [(entry.get("at", ""), entry.get("kind", ""), json.dumps(entry, ensure_ascii=False)) for entry in entries])

    def journal_tail(self, count):
        return [json.loads(row["body"]) for row in reversed(self.rows("select body from journal order by id desc limit ?", (count,)))]

    def journal_last(self, session_id, kinds):
        # The newest journal entry of 1 session among the kinds given, or None (issue 107).
        marks = ", ".join("?" for _ in kinds)
        found = self.rows(f"select body from journal where kind in ({marks}) and json_extract(body, '$.session') = ? order by id desc limit 1", (*kinds, session_id))
        return json.loads(found[0]["body"]) if found else None

    def journal_after(self, last, limit):
        # The journal's entries after the id given, oldest first, each with its id (the conversation's feed, issue 130).
        return [(row["id"], json.loads(row["body"])) for row in self.rows("select id, body from journal where id > ? order by id limit ?", (last, limit))]

    def journal_top(self):
        found = self.rows("select max(id) as top from journal")
        return found[0]["top"] or 0

    def journal_of(self, kind, count):
        # The newest journal entries of 1 kind, newest first (issue 163: a session's start, from which a session the ledger lost is found again).
        return [json.loads(row["body"]) for row in self.rows("select body from journal where kind = ? order by id desc limit ?", (kind, count))]

    def journal_since(self, at):
        # The journal's entries whose time sorts at or after the text given, oldest first (the morning report, issue 90).
        return [json.loads(row["body"]) for row in self.rows("select body from journal where at >= ? order by id", (at,))]

    def get(self, key, default):
        found = self.rows("select value from state where key = ?", (key,))
        return json.loads(found[0]["value"]) if found else default

    def update(self, key, default, change):
        # Reads 1 value, changes it and writes it back in 1 transaction that holds the file's write lock from the read on, so the service and a
        # command adding to the same conversation never write over each other (SQLite, BEGIN IMMEDIATE; issues 130 and 137). Returns the value written.
        db = self.open()
        try:
            db.isolation_level = None
            db.execute("begin immediate")
            try:
                found = db.execute("select value from state where key = ?", (key,)).fetchone()
                value = change(json.loads(found["value"]) if found else default)
                db.execute("insert into state (key, value) values (?, ?) on conflict (key) do update set value = excluded.value", (key, json.dumps(value, ensure_ascii=False)))
                db.commit()
            except BaseException:
                db.rollback()
                raise
            return value
        finally:
            db.close()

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

    def ask(self, question, at):
        return self.run("insert into questions (fact_key, question, choices, why, decisions, score, status, created, session, thread) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (question["fact_key"], question["question"], json.dumps(question["choices"]), question["why"], json.dumps(question["decisions"]), question["score"], question.get("status") or "open", at, question.get("session"), json.dumps(question.get("thread") or [])))

    def move(self, one, was, now):
        # Moves 1 question from 1 state to another only while it is still in the first, and returns whether it moved, so 2 programs never both take it (issue 153).
        db = self.open()
        try:
            with db:
                return db.execute("update questions set status = ? where id = ? and status = ?", (now, one, was)).rowcount == 1
        finally:
            db.close()

    def settle(self, one, answer, source, at):
        # Closes a question being checked with the answer Artemis took from a ruling or a standard, naming that source; False when it was not being checked.
        db = self.open()
        try:
            with db:
                return db.execute("update questions set status = 'answered', answer = ?, source = ?, answered = ? where id = ? and status = ?", (answer, source, at, one, CHECKING)).rowcount == 1
        finally:
            db.close()

    def show(self, one, why):
        # Opens a question being checked to JP, with why no ruling or standard decides it; False when it was not being checked.
        db = self.open()
        try:
            with db:
                return db.execute("update questions set status = 'open', why = ? where id = ? and status = ?", (why, one, CHECKING)).rowcount == 1
        finally:
            db.close()

    def set_overturned(self, one, words):
        self.run("update questions set overturned = ? where id = ?", (words, one))

    def questions(self, status=None):
        found = self.rows("select * from questions where status = ? order by id", (status,)) if status else self.rows("select * from questions order by id")
        return [{**row, "choices": json.loads(row["choices"]), "decisions": json.loads(row["decisions"]), "thread": json.loads(row.get("thread") or "[]")} for row in found]

    def set_ruling(self, one, ref):
        self.run("update questions set ruling = ? where id = ?", (ref, one))

    def close_question(self, one, status, answer, at):
        self.run("update questions set status = ?, answer = ?, answered = ? where id = ?", (status, answer, at, one))


class Kept(Store):
    # A store whose reads go through 1 connection kept open, for the service's event stream and the window app's fetch of the question it
    # announces, which read the store every quarter second (issue 216). Opening the file stalled for up to 22.5 seconds at times on this PC, with
    # or without load, while the same read on a connection already open never took more than 9 milliseconds. Each read is its own statement
    # outside a transaction, so it sees every write committed before it; writes still open the file per call. Its owner closes it, after which
    # its reads open the file per call again, so a folder that held it can be deleted.
    def __init__(self, path):
        super().__init__(path)
        self.lock, self.db, self.closed = threading.Lock(), None, False

    def rows(self, sql, values=()):
        with self.lock:
            if not self.closed:
                if self.db is None:
                    self.db = sqlite3.connect(self.path, timeout=15, check_same_thread=False)
                    self.db.row_factory = sqlite3.Row
                return [dict(row) for row in self.db.execute(sql, values)]
        return super().rows(sql, values)

    def close(self):
        with self.lock:
            self.closed = True
            if self.db is not None:
                self.db.close()
                self.db = None


def norm_key(key):
    # A question's key in its stored form: lower case letters, digits, dots and underscores.
    return re.sub(r"[^a-z0-9_.]+", "_", (key or "").lower()).strip("._") or "detail"


def from_session(key):
    # Whether a question was put to JP by a working session, through `artemis ask-jp` or Artemis's own run of it (issue 51).
    return str(key or "").startswith(SESSION)


def ask_for_session(store, session, title, question, choices, at, status="open"):
    # Puts a working session's question into the broker, naming the session, and returns its id. It is JP's to answer once it is open; a
    # session's own question enters "screening" or "checking", so Artemis answers it first when a ruling or a standard decides it (issue 153). A question the same session
    # asks after JP replied to its earlier one takes that one's place in front of him, with the thread so far: the earlier question, his reply,
    # and so on (issue 135).
    prefix = f"{SESSION}{norm_key(session)}."
    thread = []
    for earlier in store.questions(REPLIED):
        if earlier["fact_key"].startswith(prefix):
            thread = earlier["thread"] + [{"asked": earlier["question"], "reply": earlier["answer"]}]
            store.close_question(earlier["id"], "superseded", earlier["answer"], at)
    key = f"{prefix}{uuid.uuid4().hex[:12]}"
    picked = [str(one).strip() for one in choices or [] if str(one).strip()][:MAX_CHOICES]
    return store.ask({"fact_key": key, "question": str(question).strip(), "choices": picked, "why": f"From the session {title}" if title else f"From the session {session}", "decisions": [title or session], "score": SESSION_SCORE, "thread": thread, "status": status, "session": session}, at)


# A question JP replied to without answering it: its session hears the reply and responds by asking again, and until then the question stays in
# front of him (issue 135).
REPLIED = "replied"


def is_reply(words):
    # Whether words JP typed to a question ask something back, so they are a reply and never his answer or a ruling (issue 135): any sentence of them ends in a question mark.
    return bool(re.search(r"\?\s*(?:$|[\"')\]]|\s)", (words or "").strip() + " "))


def reply(store, one, words, at):
    # Sends JP's reply to the question's session and keeps the question in front of him; returns the question's key, or None when it is not open.
    found = [question for question in store.questions("open") if question["id"] == one]
    if not found or not words.strip():
        return None
    store.close_question(one, REPLIED, words.strip(), at)
    return found[0]["fact_key"]


def settle(store, one, at):
    # JP says a question he replied to is answered: it leaves his window, and the session, which already heard his reply, is told nothing more.
    found = [question for question in store.questions(REPLIED) if question["id"] == one]
    if not found:
        return None
    store.close_question(one, "settled", found[0]["answer"], at)
    return found[0]["fact_key"]


def in_front(store):
    # The questions JP sees: the open ones, then those he replied to whose session has not yet asked again.
    return ranked(store) + store.questions(REPLIED)


def by_artemis(question):
    # Whether Artemis answered the question itself, from a ruling or a standard, rather than JP (issue 153).
    return bool(question.get("source"))


def asked(store, one):
    # The question with this id, whatever its state, or None.
    found = store.rows("select * from questions where id = ?", (one,))
    return found[0] if found else None


def withdraw(store, one, why, at):
    # Closes a question its asker no longer waits for, with the reason, so it leaves JP's window (issue 84); False when it was not open.
    found = asked(store, one)
    if not found or found["status"] not in PENDING:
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


def answer(store, one, words, at, skip=False):
    # Takes JP's answer to 1 question, or his skip, and closes the question. Returns the question's key, or None when the question is not open.
    found = [question for question in store.questions("open") if question["id"] == one]
    if not found or not (skip or words.strip()):
        return None
    question = found[0]
    store.close_question(one, "skipped" if skip else "answered", None if skip else words.strip(), at)
    return question["fact_key"]
