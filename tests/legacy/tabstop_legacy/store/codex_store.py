"""Keep Codex sessions in the store: read each admitted rollout in batches that each commit alone, erase by fingerprint, and
count what was read so a session's outcome never needs a second look at the file.

Launch scope: sessions, messages (you, ai, script), turns and tabstop[...] notes. No test runs and no file changes."""

from dataclasses import dataclass
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3

from tabstop_legacy.core.projects import Scope, locate, project_id, project_root
from tabstop_legacy.ingest import codex
from tabstop_legacy.ingest.transcript import OutOfTime
from tabstop_legacy.store import db as database

TOOL = "codex"


@dataclass
class Prepared:
    """One batch read, hashed and parsed outside any transaction, and what the store looked like when it was prepared."""

    adm: codex.Admission
    row: sqlite3.Row | None
    generation: int
    scope_generation: int | None
    inode: int
    seen: tuple[int, int]
    scan: object = None
    rejected: str = ""
    rewritten: bool = False
    more: bool = False
    head: str = database.EMPTY
    samples: tuple[str, str] = ("", "")
    verified_to: int = 0
    fresh: dict | None = None  # this poll's admissions of a watch, by path; None for a reader that asks the session list itself


def prepare(db: sqlite3.Connection, adm: codex.Admission, deadline: float | None = None, state: dict | None = None) -> Prepared | None:
    prepared = prepare_batch(db, adm, deadline, state)
    if prepared is not None and state:
        prepared.fresh = state.get("fresh")
    return prepared


def prepare_batch(db: sqlite3.Connection, adm: codex.Admission, deadline: float | None = None, state: dict | None = None) -> Prepared | None:
    """Read one batch with no write transaction open. The rollout is opened once, by descriptor, and that one descriptor serves the
    first record, the checks, the scan and the digests. None when there is nothing to read yet."""
    state = {} if state is None else state
    path = adm.path
    generation, scope_generation = database.meta_value(db, "rebuild_generation"), database.meta_value(db, "scope_generation")
    if not still_admitted(db, adm, state.get("fresh")):  # the generation above came first, so a change after this check makes the commit drop the batch
        return None
    listed = os.lstat(path)
    row = db.execute("SELECT * FROM sources WHERE path = ?", (path,)).fetchone()
    if row and (row["inode"], row["seen_size"], row["seen_mtime"]) == (listed.st_ino, listed.st_size, listed.st_mtime_ns):
        return None
    code = db.execute("SELECT * FROM codex_sources WHERE path = ?", (path,)).fetchone()
    with database.source_file(path) as file:
        opened = os.fstat(file.fileno())
        stamp = (opened.st_size, opened.st_mtime_ns)
        verdict, detail, originator = codex.first_record(file, adm)
        if verdict == "pending":
            return None
        if verdict == "reject":
            return Prepared(adm, row, generation, scope_generation, opened.st_ino, stamp, rejected=detail)
        start, digest, rewritten = 0, None, False
        if row and code and row["read_to"] > 0:
            if code["draining"]:  # the cursor is inside a record, so the byte before it is not a newline
                rewritten = (row["inode"] != opened.st_ino or opened.st_size < row["read_to"]
                             or (bool(row["sample_head"]) and database.samples_of(file, row["read_to"]) != (row["sample_head"], row["sample_tail"])))
            else:
                rewritten = database.sample_rewritten(row, file, opened)
            if not rewritten:
                kept = state.get("digest")
                digest = kept if kept and state.get("at") == (opened.st_ino, row["read_to"]) else database.full_digest(db, file, path, row, deadline)
                rewritten = digest is None
            if not rewritten:
                start = row["read_to"]
        scripted, session8 = (adm.originator or originator) == "codex_exec", adm.id[:8]
        if start:
            carried = codex.CodexState(code["fmt"], bool(code["draining"]), row["current_cwd"], bool(code["here_valid"]), row["turn"],
                                       row["current_root"], scripted, session8)
        else:
            here, root = locate(detail, "")
            carried = codex.CodexState("", False, here, True, 0, root, scripted, session8)
        scan = codex.scan_codex(file, start, opened.st_size, carried, deadline, database.BATCH_BYTES)
        more = scan.more and scan.settled > start
        if scan.draining:  # the cursor is inside a record: keep the digest of the verified part, take no stamp, and never hash against the deadline
            head = digest if digest else database.hashlib.sha1()
            return Prepared(adm, row, generation, scope_generation, opened.st_ino, (0, 0), scan, "", rewritten, False, head.hexdigest(),
                            database.samples_of(file, scan.settled), start)
        head = database.prefix_digest(file, scan.settled, digest.copy() if digest else None, start if digest else 0, deadline)
        state["digest"], state["at"] = head, (opened.st_ino, scan.settled)
        return Prepared(adm, row, generation, scope_generation, opened.st_ino, (0, 0) if more else stamp, scan, "", rewritten, more,
                        head.hexdigest(), database.samples_of(file, scan.settled), scan.settled)


def still_admitted(db: sqlite3.Connection, adm: codex.Admission, fresh: dict | None = None) -> bool:
    """Say whether the session list, read now, still describes this session as it did when the batch was prepared. A caller that holds
    this moment's admissions (watch) passes them, and then only membership and the home's consent are checked: the list is not read again."""
    if fresh is not None:
        return fresh.get(adm.path) == adm and codex.home_of(db, adm.path) is not None
    return adm in codex.admissions(db, only=adm.id, home_path=adm.home)


def wipe(db: sqlite3.Connection, session: str) -> None:
    """Delete what one session stored, with its search entries, notes and problems, so a rewritten file replaces it whole."""
    for ident, text in db.execute("SELECT id, text FROM event_rows WHERE session = ? AND text != ''", (session,)).fetchall():
        db.execute("INSERT INTO events_search (events_search, rowid, text) VALUES ('delete', ?, ?)", (ident, text))
    for table in ("event_rows", "note_rows", "problems"):
        db.execute(f"DELETE FROM {table} WHERE session = ?", (session,))


def commit(db: sqlite3.Connection, prepared: Prepared, now: datetime | None = None, deadline: float | None = None) -> bool:
    """Write a prepared batch in one short transaction. False, with nothing written, when the store or Codex's session list moved on
    since it was prepared: the cursor, the rebuild or scope generation, or the admission of the session itself."""
    now = now or datetime.now(timezone.utc)
    adm, scan = prepared.adm, prepared.scan
    database.begin(db, None if scan is not None and scan.draining else deadline)  # a draining batch must be able to commit its progress
    try:
        current = db.execute("SELECT read_to, inode FROM sources WHERE path = ?", (adm.path,)).fetchone()
        expected = (prepared.row["read_to"], prepared.row["inode"]) if prepared.row else None
        if ((tuple(current) if current else None) != expected or database.meta_value(db, "rebuild_generation") != prepared.generation
                or database.meta_value(db, "scope_generation") != prepared.scope_generation or not still_admitted(db, adm, prepared.fresh)):
            db.execute("ROLLBACK")
            return False
        code = db.execute("SELECT * FROM codex_sources WHERE path = ?", (adm.path,)).fetchone()
        if prepared.rejected:
            if prepared.row and prepared.row["read_to"] > 0:  # a rejection after valid content is a rewrite to an invalid file
                wipe(db, adm.session)
                db.execute("DELETE FROM codex_sources WHERE path = ?", (adm.path,))
                db.execute("DELETE FROM source_ranges WHERE path = ?", (adm.path,))
            db.execute("INSERT OR REPLACE INTO sources (path, tool, session, folder, project, current_root, current_cwd, turn, inode, head, read_to, "
                       "seen_size, seen_mtime, read_at, error) VALUES (?,?,?,?,?,?,?,0,?,?,0,?,?,?,?)",
                       (adm.path, TOOL, adm.session, adm.cwd, project_id(project_root(adm.cwd)), "", "", prepared.inode, database.EMPTY,
                        *prepared.seen, now.isoformat(), prepared.rejected))
            db.execute("INSERT OR IGNORE INTO codex_sources (path) VALUES (?)", (adm.path,))
            db.execute("COMMIT")
            return True
        erased, ignored, scope = database.erased_refs(db), database.ignored_paths(db), Scope(database.scope_folders(db))
        fingerprints = {r[0] for r in db.execute("SELECT fingerprint FROM codex_erased")}
        fresh = prepared.rewritten or not (prepared.row and code)
        if prepared.rewritten:
            wipe(db, adm.session)
        real = 0
        for number, event in enumerate(scan.events):
            if deadline is not None and not scan.draining and number % 256 == 255 and database.time.monotonic() > deadline:  # a draining batch commits fully
                raise OutOfTime
            if codex.fingerprint(adm.home_id, adm.id, codex.role_of(event.who, event.how), event.text) in fingerprints:
                continue
            database.store_event(db, adm.session, event, erased, ignored, scope)
        database.note_skips(db, Path(adm.path), scope)
        real = db.execute("SELECT COUNT(*) FROM event_rows WHERE session = ?", (adm.session,)).fetchone()[0]  # what is stored, so a repeated item counts once
        old = (0, 0, 0, 0) if fresh else (0, code["injected_messages"], code["skipped_oversized"], code["partial"])
        db.execute(
            "INSERT OR REPLACE INTO sources (path, tool, session, folder, project, current_root, current_cwd, turn, inode, head, read_to, "
            "seen_size, seen_mtime, read_at, error, verified_to, unverified, sample_head, sample_tail, n_user_texts, n_origins, "
            "n_conversation, n_bytes, from_start) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,0,0,0,0,1)",
            (adm.path, TOOL, adm.session, adm.cwd, project_id(scan.root), scan.root, scan.here, scan.turn, prepared.inode, prepared.head,
             scan.settled, *prepared.seen, now.isoformat(), "", prepared.verified_to, *prepared.samples))
        db.execute("INSERT OR REPLACE INTO codex_sources (path, fmt, draining, here_valid, real_messages, injected_messages, skipped_oversized, partial) "
                   "VALUES (?,?,?,?,?,?,?,?)",
                   (adm.path, scan.fmt, int(scan.draining), int(scan.here_valid), old[0] + real, old[1] + scan.injected,
                    old[2] + scan.skipped_oversized, int(bool(old[3] or scan.partial))))
        db.execute("DELETE FROM source_ranges WHERE path = ?", (adm.path,))
        db.execute("COMMIT")
        return True
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise


def record_failure(db: sqlite3.Connection, adm: codex.Admission, error: str, now: datetime) -> None:
    """Remember why a rollout could not be stored, so it shows. If even this fails, the next read tries again."""
    try:
        text = f"could not store: {error}"
        db.execute("UPDATE sources SET error = ?, read_at = ? WHERE path = ?", (text, now.isoformat(), adm.path))
        if not db.execute("SELECT 1 FROM sources WHERE path = ?", (adm.path,)).fetchone():
            db.execute("INSERT INTO sources (path, tool, session, folder, project, current_root, current_cwd, turn, inode, head, read_to, seen_size, "
                       "seen_mtime, read_at, error) VALUES (?,?,?,?,?,?,?,0,0,?,0,0,0,?,?)",
                       (adm.path, TOOL, adm.session, adm.cwd, project_id(project_root(adm.cwd)), "", "", database.EMPTY, now.isoformat(), text))
            db.execute("INSERT OR IGNORE INTO codex_sources (path) VALUES (?)", (adm.path,))
    except (OSError, sqlite3.Error):
        pass


def read_strict(db: sqlite3.Connection, adm: codex.Admission, now: datetime | None, deadline: float | None, state: dict | None, fresh: dict | None = None):
    """read_batch for a caller that must know what happened, with the Claude reader's outcomes: done (nothing left, or the gate no longer
    admits the session), more, busy (locked, or the store kept moving), deadline, error (a failure to open). Other errors are raised."""
    now, state = now or datetime.now(timezone.utc), {} if state is None else state
    try:
        for _ in range(8):
            if fresh is not None:
                state["fresh"] = fresh
            prepared = prepare(db, adm, deadline, state)
            if prepared is None:
                return database.Outcome(done=True)
            if commit(db, prepared, now, deadline):
                state["at"] = (prepared.inode, prepared.scan.settled if prepared.scan else 0)
                if prepared.scan is None or prepared.scan.draining:
                    state.pop("digest", None)
                return database.Outcome(done=not prepared.more, more=prepared.more)
            state.clear()
            adm = fresh.get(adm.path) if fresh is not None else codex.admission_for(db, adm.path)
            if adm is None:
                return database.Outcome(done=True)
        return database.Outcome(busy=True)
    except OutOfTime:
        return database.Outcome(deadline=True)
    except OSError as error:
        return database.Outcome(error=str(error))
    except sqlite3.OperationalError as error:
        if database.is_busy(error):
            return database.Outcome(busy=True)
        raise


def read_batch(db: sqlite3.Connection, adm: codex.Admission, now: datetime | None = None, deadline: float | None = None,
               state: dict | None = None, strict: bool = False, fresh: dict | None = None):
    """Read and store one batch, all or nothing. Returns whether it stored and whether bytes remain. Failures are stored, never raised.
    With strict=True it returns an Outcome instead (see read_strict)."""
    if strict:
        return read_strict(db, adm, now, deadline, state, fresh)
    now, state = now or datetime.now(timezone.utc), {} if state is None else state
    try:
        for _ in range(8):
            prepared = prepare(db, adm, deadline, state)
            if prepared is None:
                return False, False
            if commit(db, prepared, now, deadline):
                state["at"] = (prepared.inode, prepared.scan.settled if prepared.scan else 0)
                if prepared.scan is None or prepared.scan.draining:  # no digest was taken to this cursor, so none may be kept for it
                    state.pop("digest", None)
                return True, prepared.more
            state.clear()
            adm = codex.admission_for(db, adm.path)  # the store or the session list moved: look at the session again, from the gate
            if adm is None:
                return False, False
        return False, False
    except OSError:
        return False, False
    except sqlite3.OperationalError as error:
        if "locked" not in str(error) and "busy" not in str(error):
            record_failure(db, adm, str(error), now)
        return False, False
    except OutOfTime:
        return False, False
    except Exception as error:
        record_failure(db, adm, str(error), now)
        return False, False


def read_admitted(db: sqlite3.Connection, adm: codex.Admission, now: datetime | None = None, on_batch=None) -> bool:
    stored, state = False, {}
    while True:
        done, more = read_batch(db, adm, now, None, state)
        stored = stored or done
        if done and on_batch:
            on_batch(state.get("at", (0, 0))[1])
        if not more:
            return stored


def read_file(db: sqlite3.Connection, path, now: datetime | None = None, snap=None, mode: str = "full", on_batch=None) -> bool:
    """Read one rollout, if the gate and Codex's session list admit it. Returns whether anything was stored."""
    adm = codex.admission_for(db, path)
    return bool(adm) and read_admitted(db, adm, now, on_batch)


def read_all(db: sqlite3.Connection, now: datetime | None = None, deadline: float | None = None) -> list[str]:
    """Catch up on every admitted Codex session. Returns the lines to tell the person: one for each home whose list could not be read."""
    notes: list[str] = []
    for adm in sorted(codex.admissions(db, notes), key=lambda one: one.path):
        read_admitted(db, adm, now)
    return notes


def outcome_of(db: sqlite3.Connection, path) -> str:
    """What reading a session came to: read, partial, injected-only, empty, unsupported or unreadable. '' for an unknown source."""
    path = str(path)
    row = db.execute("SELECT s.error, c.partial, c.real_messages, c.injected_messages FROM sources s JOIN codex_sources c ON c.path = s.path "
                     "WHERE s.path = ?", (path,)).fetchone()
    return codex.outcome(row["error"], bool(row["partial"]), row["real_messages"], row["injected_messages"]) if row else ""


def erase(db: sqlite3.Connection, ref: str) -> bool:
    """Erase the Codex messages an ID names (a message, or the message a note was written in), inside the caller's transaction. Each is
    remembered by fingerprint so no later read restores it, and every identical message of the same session goes with it. False when
    the ID names no Codex message."""
    rows = db.execute("SELECT session, ref, who, how, text FROM event_rows WHERE session LIKE 'codex:%' AND text != '' "
                      "AND (ref = ? OR ref IN (SELECT event_ref FROM note_rows WHERE ref = ?))", (ref, ref)).fetchall()
    if not rows:
        return False
    doomed: dict[int, sqlite3.Row] = {}
    for row in rows:
        _, home_id, ident = row["session"].split(":", 2)
        fingerprint = codex.fingerprint(home_id, ident, codex.role_of(row["who"], row["how"]), row["text"])
        db.execute("INSERT OR IGNORE INTO codex_erased (fingerprint) VALUES (?)", (fingerprint,))
        for other in db.execute("SELECT id, session, ref, who, how, text FROM event_rows WHERE session = ?", (row["session"],)).fetchall():
            if codex.fingerprint(home_id, ident, codex.role_of(other["who"], other["how"]), other["text"]) == fingerprint:
                doomed[other["id"]] = other
    database.drop_reports(db, {one["ref"] for one in doomed.values()})
    gone: dict[str, int] = {}
    for ident, one in doomed.items():
        if one["text"]:
            db.execute("INSERT INTO events_search (events_search, rowid, text) VALUES ('delete', ?, ?)", (ident, one["text"]))
        db.execute("DELETE FROM note_rows WHERE session = ? AND event_ref = ?", (one["session"], one["ref"]))
        db.execute("DELETE FROM problems WHERE session = ? AND event_ref = ?", (one["session"], one["ref"]))
        db.execute("DELETE FROM event_rows WHERE id = ?", (ident,))
        gone[one["session"]] = gone.get(one["session"], 0) + 1
    for session, count in gone.items():
        db.execute("UPDATE codex_sources SET real_messages = (SELECT COUNT(*) FROM event_rows WHERE session = ?) "
                   "WHERE path IN (SELECT path FROM sources WHERE session = ?)", (session, session))
    db.execute("INSERT INTO events_search (events_search) VALUES ('optimize')")
    return True
