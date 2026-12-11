# Artemis's knowledge index (docs/PLAN.md, part 4; issue 75): every active project's decision log rows, the studio's managed rules by control,
# each project's rules file and docs, and its issues, held in SQLite FTS5 with each entry's meaning as a vector from a local model, searched by
# keyword and by meaning fused by rank, filtered by domain and kind (ISO 30401:2018; hybrid retrieval as in Lewis et al., 2020). The records stay the source of truth: the index holds only what is read from them, each entry naming the
# file and line or the issue it came from (C78). It follows the records as they change, on each pass of the service (issue 122), and each update
# names on each of JP's window answers the decision log row that files it as a ruling (C121).
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import threading
import time

from artemis import producer

SPEC = producer.AUDIT["knowledge"]
BUILDING = threading.Lock()
# When this process last brought the index up to the records; the first pass after the service starts updates it.
LAST = {}
ROW = re.compile(r"^\|\s*\d{4}-\d{2}-\d{2}\s*\|")
CONTROL = re.compile(r"\((C\d+)\)\s*$")
WORD = re.compile(r"[A-Za-z0-9]{3,}")
MODEL = {}
MODEL_LOCK = threading.Lock()
# A stand-in for the model, which the tests set: a function of the texts and whether they are queries that returns 1 unit vector per text, or None.
EMBED = None


def path():
    return producer.file(SPEC["file"])


def connect(where=None):
    db = sqlite3.connect(where or path())
    db.execute("create virtual table if not exists docs using fts5(domain, kind, ref, text, tokenize='porter')")
    db.execute("create table if not exists meaning (id integer primary key, vec blob)")
    # Each entry's key, the SHA-256 of its domain, kind, ref and text, so an update finds what changed (issue 122).
    db.execute("create table if not exists keys (id integer primary key, hash text not null unique)")
    return db


def key_of(entry):
    return hashlib.sha256("\x1f".join(entry).encode("utf-8")).hexdigest()


def vectors(texts, query=False):
    # The unit vectors of the texts from the local model the settings name (BAAI/bge-small-en-v1.5 through fastembed, run on this PC with no usage),
    # loaded once per process into the data folder; None when the model cannot run here, so search keeps to keywords (JP, 2026-12-10, docs/DECISIONS.md:34).
    if EMBED:
        return EMBED(texts, query)
    with MODEL_LOCK:
        if "model" not in MODEL:
            try:
                from fastembed import TextEmbedding
                MODEL["model"] = TextEmbedding(SPEC["meaning_model"], cache_dir=producer.file(SPEC["model_folder"]))
            except Exception as error:  # A model that cannot load is journaled once; search then keeps to keywords.
                MODEL["model"] = None
                producer.journal([{"at": producer.stamp(), "kind": "knowledge meaning off", "error": f"{type(error).__name__}: {error}"[:500]}])
        model = MODEL["model"]
    if model is None:
        return None
    return list(model.query_embed(texts) if query else model.passage_embed(texts))


def domains(name, text):
    # The domains an entry belongs to: its repository's, from the settings, and each domain whose words it holds.
    found = {SPEC["repository_domains"].get(name.lower(), SPEC["default_domain"])}
    low = text.lower()
    for domain, words in SPEC["domain_words"].items():
        if any(re.search(r"\b" + re.escape(word) + r"\b", low) for word in words):
            found.add(domain)
    return " ".join(sorted(found))


def rules_name():
    # The rules file of a project and of the studio, named after the assistant, which the settings do not spell out.
    return producer.assistant().upper() + ".md"


def lines_of(file_path):
    try:
        with open(file_path, encoding="utf-8", errors="replace") as f:
            return f.read().replace("\r\n", "\n").split("\n")
    except OSError:
        return []


def git(repo, *args):
    # The output of 1 git command in the checkout, or None when it fails.
    try:
        done = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=SPEC["git_seconds"], creationflags=producer.NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None


def on_working(repo):
    # Whether the checkout knows the branch the records are read from (`origin/working`, the studio's only long-lived branch, C12).
    return git(repo, "rev-parse", "--verify", "--quiet", SPEC["records_branch"]) is not None


def record_lines(repo, relative):
    # The lines of 1 record as `working` holds it, so a checkout left on an old commit never feeds the index (issue 75); the file in the
    # checkout for a repository with no such branch; none when the record is not there.
    if on_working(repo):
        shown = git(repo, "show", f"{SPEC['records_branch']}:{relative}")
        return shown.replace("\r\n", "\n").split("\n") if shown is not None else []
    return lines_of(os.path.join(repo, *relative.split("/")))


def record_docs(repo):
    # The markdown files of the docs folder other than the decision log, as `working` holds them, or the checkout's with no such branch.
    if on_working(repo):
        listed = (git(repo, "ls-tree", "--name-only", f"{SPEC['records_branch']}:docs") or "").split()
    else:
        docs = os.path.join(repo, "docs")
        listed = os.listdir(docs) if os.path.isdir(docs) else []
    return sorted(f"docs/{one}" for one in listed if one.endswith(".md") and one != "DECISIONS.md")


def paragraphs(lines):
    # The paragraphs of a text file, each with the line it starts on.
    found, start, held = [], None, []
    for number, line in enumerate(lines + [""], 1):
        if line.strip():
            start = start or number
            held.append(line)
        elif held:
            found.append((start, "\n".join(held)))
            start, held = None, []
    return found


def entries_of(repo):
    # The entries of 1 project as `working` holds it: each decision log row by its line, and each paragraph of its rules file and docs.
    name = os.path.basename(os.path.normpath(repo))
    out = []
    for number, line in enumerate(record_lines(repo, "docs/DECISIONS.md"), 1):
        if ROW.match(line):
            out.append((domains(name, line), "ruling", f"{name} docs/DECISIONS.md:{number}", line))
    for relative in [rules_name(), "README.md", "DEFINITION_OF_DONE.md"] + record_docs(repo):
        for number, text in paragraphs(record_lines(repo, relative)):
            out.append((domains(name, text), "record", f"{name} {relative}:{number}", text[:SPEC["entry_chars"]]))
    return out


def managed_rules():
    # The studio's managed rules, 1 entry per rule, named by its control number.
    from studio_jobs import jobs
    out = []
    for line in lines_of(os.path.join(os.path.dirname(jobs.HOOKS), rules_name())):
        found = CONTROL.search(line)
        if found and line.lstrip().startswith("-"):
            out.append((domains("studiopolicy", line), "rule", found.group(1), line.strip()))
    return out


def issues_of(slug, name):
    # The repository's issues, open and closed, each by its number.
    held = producer.gh_json("issue", "list", "--repo", slug, "--state", "all", "--limit", str(SPEC["issue_limit"]), "--json", "number,title,body,state")
    if not isinstance(held, list):
        return []
    return [(domains(name, f"{one['title']} {one.get('body') or ''}"), "issue", f"{slug}#{one['number']}", f"{one['title']} ({one.get('state', '').lower()})\n{(one.get('body') or '')[:SPEC['entry_chars']]}") for one in held]


def build(repos=None, issues=None):
    # Brings the index up to the records as they stand, in 1 transaction so a search never reads half an update: adds each entry that is new or
    # changed, removes each that is gone, and gives each entry with no meaning vector its vector, so the index follows the records as they change
    # and is never rebuilt from scratch (incremental indexing, as search engines index each document when it changes; JP, 2026-12-10: "A knowledge
    # rebuild is not an industry standard workflow practice"; issue 122). An update that changes the index is journaled (issue 29). Returns the
    # count per kind of the entries the records hold.
    from studio_jobs import jobs
    repos = jobs.routine_repositories() if repos is None else repos
    entries = managed_rules()
    for repo in repos:
        git(repo, "fetch", "--quiet", "origin", "working")
        entries += entries_of(repo)
        slug = jobs.github_slug(repo)
        if slug:
            entries += (issues or issues_of)(slug, os.path.basename(os.path.normpath(repo)))
    wanted = {key_of(entry): entry for entry in entries}
    db = connect()
    with db:
        held = dict(db.execute("select hash, id from keys"))
        # An entry with no key, as an index built before issue 122 holds, is removed and indexed again from the records.
        gone = [held[key] for key in held if key not in wanted] + [rowid for (rowid,) in db.execute("select rowid from docs where rowid not in (select id from keys)")]
        for rowid in gone:
            db.execute("delete from docs where rowid = ?", (rowid,))
            db.execute("delete from meaning where id = ?", (rowid,))
            db.execute("delete from keys where id = ?", (rowid,))
        added = [key for key in wanted if key not in held]
        for key in added:
            made = db.execute("insert into docs (domain, kind, ref, text) values (?, ?, ?, ?)", wanted[key])
            db.execute("insert into keys (id, hash) values (?, ?)", (made.lastrowid, key))
        lacking = db.execute("select rowid, text from docs where rowid not in (select id from meaning)").fetchall()
        found = vectors([text for _, text in lacking]) if lacking else []
        if found:
            import numpy
            db.executemany("insert into meaning (id, vec) values (?, ?)", [(rowid, numpy.asarray(vec, dtype=numpy.float32).tobytes()) for (rowid, _), vec in zip(lacking, found)])
    db.close()
    counts = {}
    for _, kind, _, _ in entries:
        counts[kind] = counts.get(kind, 0) + 1
    if gone or added or found:
        producer.journal([{"at": producer.stamp(), "kind": "knowledge index", "entries": counts, "added": len(added), "removed": len(gone), "vectors": len(found or []), "meaning": found is not None}])
    return counts


def due(now=None):
    # Whether the index is due an update: there is none, or this process last brought it up to the records longer ago than its interval, so each
    # pass of the service updates it (issue 122).
    if not os.path.exists(path()):
        return True
    return (time.time() if now is None else now) - LAST.get("at", 0) >= SPEC["update_minutes"] * 60


def start_if_due(now=None):
    # Builds the index on a thread of its own when it is due, so the supervisor's passes go on meanwhile, and then names the rows that file
    # JP's answers; returns the thread or None.
    if BUILDING.locked() or not due(now):
        return None

    def work():
        with BUILDING:
            try:
                build()
                LAST["at"] = time.time()
                track_rulings()
            except Exception as error:  # A failed build is journaled; questions then go to JP.
                producer.journal([{"at": producer.stamp(), "kind": "knowledge_failed", "error": f"{type(error).__name__}: {error}"[:500]}])

    thread = threading.Thread(target=work, daemon=True, name="artemis-knowledge")
    thread.start()
    return thread


def where_of(domain, kinds):
    # The filter of a search by kind and domain, as SQL to follow a where clause, with its values.
    sql, values = "", []
    if kinds:
        sql += f" and kind in ({', '.join('?' for _ in kinds)})"
        values += list(kinds)
    if domain:
        sql += " and domain like ?"
        values.append(f"%{domain}%")
    return sql, values


def by_meaning(db, query, where, values, pool):
    # The entries nearest the query in meaning, nearest first, each at or above the settings' floor of cosine similarity, measured on 2026-12-10
    # on StudioPolicy's 236 rulings: related questions scored 0.67 to 0.71 at best, an unrelated one 0.47; none with no model or no vectors.
    found = vectors([query], query=True)
    if not found:
        return []
    import numpy
    held = db.execute(f"select docs.rowid, meaning.vec from docs join meaning on meaning.id = docs.rowid where 1{where}", values).fetchall()
    if not held:
        return []
    matrix = numpy.frombuffer(b"".join(vec for _, vec in held), dtype=numpy.float32).reshape(len(held), -1)
    scores = matrix @ numpy.asarray(found[0], dtype=numpy.float32)
    return [held[i][0] for i in numpy.argsort(-scores, kind="stable")[:pool] if scores[i] >= SPEC["meaning_floor"]]


def fuse(rankings, limit):
    # Reciprocal Rank Fusion (Cormack, Clarke and Buettcher, 2009): each ranking adds 1 / (k + rank) to an entry's score; best first, ties in the order met.
    score = {}
    for ranking in rankings:
        for rank, one in enumerate(ranking, 1):
            score[one] = score.get(one, 0.0) + 1.0 / (SPEC["fusion_k"] + rank)
    return sorted(score, key=lambda one: -score[one])[:limit]


def search(query, domain=None, kinds=None, limit=10):
    # The entries that best match the query, best first: its words by BM25 and its meaning by the local model, fused by rank, filtered by domain
    # and kind; none when there is no index.
    if not (query or "").strip() or not os.path.exists(path()):
        return []
    where, values = where_of(domain, kinds)
    pool = limit * SPEC["fusion_pool"]
    words = sorted({word.lower() for word in WORD.findall(query)} - set(SPEC["stop_words"]))
    db = connect()
    try:
        rankings = []
        if words:
            match = " OR ".join(f'"{word}"' for word in words)
            rankings.append([rowid for (rowid,) in db.execute(f"select rowid from docs where docs match ?{where} order by bm25(docs) limit ?", [f"text : ({match})"] + values + [pool])])
        rankings.append(by_meaning(db, query, where, values, pool))
        chosen = fuse(rankings, limit)
        if not chosen:
            return []
        held = {rowid: {"domain": d, "kind": k, "ref": r, "text": t} for rowid, d, k, r, t in db.execute(f"select rowid, domain, kind, ref, text from docs where rowid in ({', '.join('?' for _ in chosen)})", chosen)}
        return [held[one] for one in chosen]
    finally:
        db.close()


def ask_model(prompt):
    # 1 short model run with no tools, under the plan's sign-in, with the model and effort JP set for Artemis; returns its text and cost.
    import asyncio
    kit = producer.sdk()
    set_ = producer.settings()
    options = getattr(kit, producer.assistant().capitalize() + "AgentOptions")(
        allowed_tools=[], permission_mode="dontAsk", max_turns=1, cwd=producer.file("work"), env={producer.RUN_MARK: "1"},
        **({"model": set_["model"]} if set_["model"] else {}), **({"effort": set_["effort"]} if set_["effort"] else {}),
    )

    async def run():
        result = None
        async for message in kit.query(prompt=prompt, options=options):
            if type(message).__name__ == "ResultMessage":
                result = message
        return result

    os.makedirs(producer.file("work"), exist_ok=True)
    result = asyncio.run(asyncio.wait_for(run(), SPEC["answer_seconds"]))
    if result is None or result.is_error:
        raise RuntimeError(f"the run ended with no answer: {getattr(result, 'result', '')!s:.300}")
    return {"text": result.result or "", "cost_usd": result.total_cost_usd, "turns": result.num_turns, "session": result.session_id}


def current_text(ref, repos=None):
    # The words the reference names as the records hold them now: the line of a decision log as `working` holds it, or the managed rule of a control; "" when it is gone.
    from studio_jobs import jobs
    found = re.fullmatch(r"(\S+) docs/DECISIONS\.md:(\d+)", ref)
    if found:
        for repo in jobs.routine_repositories() if repos is None else repos:
            if os.path.basename(os.path.normpath(repo)).lower() == found.group(1).lower():
                lines = record_lines(repo, "docs/DECISIONS.md")
                number = int(found.group(2))
                return lines[number - 1] if 0 < number <= len(lines) else ""
        return ""
    if re.fullmatch(r"C\d+", ref):
        return next((text for _, _, one, text in managed_rules() if one == ref), "")
    return ""


def quoted(text):
    # The text in lower case with its white space collapsed and its curly quotation marks made straight, so a quotation is found as written.
    return re.sub(r"\s+", " ", re.sub(r"[“”]", '"', text or "")).strip().lower()


def ruling_row(question, repos, taken=()):
    # The decision log row that files JP's answer to the question: dated on or after the day he answered, quoting his words verbatim in quotation
    # marks, and holding the most of the question's words; None when no row holds it. A row another answer already names is passed over.
    day = str(question.get("answered") or "")[:10]
    said = quoted(f'"{question.get("answer") or ""}"')
    words = {word.lower() for word in WORD.findall(question.get("question") or "")} - set(SPEC["stop_words"])
    best, score = None, 0
    for repo in repos:
        name = os.path.basename(os.path.normpath(repo))
        for number, line in enumerate(record_lines(repo, "docs/DECISIONS.md"), 1):
            dated = re.match(r"^\|\s*(\d{4}-\d{2}-\d{2})\s*\|", line)
            ref = f"{name} docs/DECISIONS.md:{number}"
            if not dated or dated.group(1) < day or said not in quoted(line) or ref in taken:
                continue
            overlap = len(words & {word.lower() for word in WORD.findall(line)})
            if overlap > score:
                best, score = ref, overlap
    return best


def unfiled(store=None):
    # JP's answers to sessions that no decision log row is named for yet, permission requests aside (C121).
    from artemis import producer_store
    store = store or producer.store()
    return [one for one in store.questions("answered") if producer_store.from_session(one["fact_key"]) and one["choices"] != producer_store.PERMISSION and not one.get("ruling")]


def track_rulings(repos=None):
    # Names on each of JP's answers to a session the decision log row on `working` that files it as a ruling (C121; issue 75), journaling each,
    # and returns the ids no row files yet.
    from studio_jobs import jobs
    store = producer.store()
    pending = unfiled(store)
    if not pending:
        return []
    repos = jobs.routine_repositories() if repos is None else repos
    taken = {one["ruling"] for one in store.questions() if one.get("ruling")}
    left = []
    for question in pending:
        ref = ruling_row(question, repos, taken)
        if ref:
            store.set_ruling(question["id"], ref)
            taken.add(ref)
            producer.journal([{"at": producer.stamp(), "kind": "ruling filed", "id": question["id"], "ref": ref}])
        else:
            left.append(question["id"])
    return left


def flat(text):
    return re.sub(r"\s+", " ", re.sub(r"[\"“”]", "", text or "")).strip().lower()


def answer_from_rulings(question, choices, run=None, repos=None):
    # The answer a ruling gives to a session's question, as {"answer", "ref", "quote"}, or None: the model may answer only by quoting JP's words or
    # the rule from 1 entry it was shown, and the program checks that the quote is in that entry before the answer is used (issue 71).
    hits = search(f"{question} {' '.join(choices)}", kinds=("ruling", "rule"), limit=SPEC["candidates"])
    if not hits:
        return None
    shown = "\n".join(f"[{hit['ref']}] {hit['text']}" for hit in hits)
    prompt = (
        "A working session of the studio asks the question below. Decide whether 1 of the records shown answers it outright, as JP's ruling or a studio rule. "
        "Answer with only 1 JSON object: {\"answer\": the choice to take, word for word one of the choices when there are choices, else the answer, "
        "\"ref\": the record's reference in brackets, as shown, \"quote\": the words of that record that decide it, copied exactly, at least 8 words}; "
        "or {\"answer\": null} when no record decides it outright. Do not infer, combine records or fill a gap.\n\n"
        f"Question: {question}\nChoices: {json.dumps(choices)}\n\nRecords:\n{shown}"
    )
    answer = (run or (lambda text: producer.run("answer", text, runner=lambda given: ask_model(given))))(prompt)
    found = re.search(r"\{.*\}", answer.get("text") or "", re.S)
    try:
        held = json.loads(found.group(0)) if found else {}
    except ValueError:
        return None
    hit = next((one for one in hits if one["ref"] == held.get("ref")), None)
    quote, chosen = str(held.get("quote") or ""), held.get("answer")
    # The quote must be in the entry shown and, as the file holds it now, on that line of that file.
    if not hit or not chosen or len(quote.split()) < SPEC["quote_words"] or flat(quote) not in flat(hit["text"]) or flat(quote) not in flat(current_text(hit["ref"], repos)):
        return None
    if choices and chosen not in choices:
        return None
    return {"answer": chosen, "ref": hit["ref"], "quote": quote.strip()}
