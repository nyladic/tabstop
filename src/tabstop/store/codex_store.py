"""Keep Codex sessions in the store: read each admitted rollout in batches that each commit alone,
erase by fingerprint, and count what was read so a session's outcome never needs a second look at
the file.

Scope: sessions, messages (you, ai, script), turns and tabstop[...] notes, and, for a main thread,
the test runs and file changes its rollout records (ingest/codextools.py)."""

import os
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from tabstop.core.projects import Scope, locate, project_id, project_root
from tabstop.ingest import codex, evidence
from tabstop.ingest.transcript import OutOfTime
from tabstop.store import (
    actions,
    checkpoint,
    ingest,
    meta,
    paths,
    privacy,
    reader,
    runcodex,
    runs,
    sources,
    states,
    transactions,
)
from tabstop.store import evidence as stored_evidence
from tabstop.store import scope as store_scope

TOOL = "codex"


@dataclass
class Prepared:
    """One batch read, hashed and parsed outside any transaction, and what the store looked like
    when it was prepared."""

    adm: codex.Admission
    row: sqlite3.Row | None
    generation: int | None
    scope_generation: int | None
    inode: int
    seen: tuple[int, int]
    scan: codex.CodexScan | None = None
    rejected: str = ""
    rewritten: bool = False
    more: bool = False
    head: str = sources.EMPTY
    samples: tuple[str, str] = ("", "")
    verified_to: int = 0
    # this poll's admissions of a watch, by path; None for a reader that asks the list itself
    fresh: dict | None = None
    evidence: "evidence.Batch | None" = None
    ignored: int = 0  # privacy.stamp when the batch was read
    again: bool = False  # read from the start because a folder is no longer ignored


def prepare(
    db: sqlite3.Connection,
    adm: codex.Admission,
    deadline: float | None = None,
    state: dict | None = None,
) -> Prepared | None:
    prepared = prepare_batch(db, adm, deadline, state)
    if prepared is not None and state:
        prepared.fresh = state.get("fresh")
    return prepared


def prepare_batch(
    db: sqlite3.Connection,
    adm: codex.Admission,
    deadline: float | None = None,
    state: dict | None = None,
) -> Prepared | None:
    """Read one batch with no write transaction open. The rollout is opened once, by descriptor, and
    that one descriptor serves the first record, the checks, the scan and the digests. None when
    there is nothing to read yet."""
    state = {} if state is None else state
    path = adm.path
    # the generations are read first, so a change after the check makes the commit drop the batch
    generation = meta.meta_value(db, "rebuild_generation")
    scope_generation = meta.meta_value(db, "scope_generation")
    if not still_admitted(db, adm, state.get("fresh")):
        return None
    listed = os.lstat(path)
    row = db.execute("SELECT * FROM sources WHERE path = ?", (path,)).fetchone()
    ignored, again = privacy.stamp(db), privacy.lifted(db, adm.session)
    if (
        not again
        and row
        and (row["inode"], row["seen_size"], row["seen_mtime"])
        == (
            listed.st_ino,
            listed.st_size,
            listed.st_mtime_ns,
        )
    ):
        return None
    code = db.execute("SELECT * FROM codex_sources WHERE path = ?", (path,)).fetchone()
    with sources.source_file(path) as file:
        opened = os.fstat(file.fileno())
        stamp = (opened.st_size, opened.st_mtime_ns)
        verdict, detail, originator = codex.first_record(file, adm)
        if verdict == "pending":
            return None
        if verdict == "reject":
            return Prepared(
                adm, row, generation, scope_generation, opened.st_ino, stamp, rejected=detail
            )
        start, digest, rewritten = resume_point(db, file, opened, row, code, state, adm, deadline)
        if again:
            start, digest = 0, None
        carried = carried_state(adm, row, code, start, detail, originator)
        previous, ended = (
            (None, False)
            if rewritten or again
            else stored_evidence.previous_turn(db, adm.session, start)
        )
        watch = privacy.exclusions(db) if ignored else None

        def capture(upto, limit=0):
            return evidence.scan(
                file,
                "codex",
                start,
                upto,
                previous=previous,
                ended=ended,
                limit=limit,
                deadline=deadline,
                watch=watch,
            )

        def records(limit, upto, skip=()):
            return codex.scan_codex(file, start, upto, carried, deadline, limit, skip=skip)

        captured = None
        if watch is None or adm.subagent:
            scan = records(sources.BATCH_BYTES, opened.st_size)
            if not adm.subagent:
                captured = capture(scan.settled)
        else:  # a turn is judged whole, before any of it is kept
            captured = capture(opened.st_size, sources.BATCH_BYTES)
            scan = records(0, captured.end, captured.private())
            scan.more = captured.more
        more = scan.more and scan.settled > start
        hashed = sources.prefix_digest(
            file,
            scan.settled,
            digest.copy() if digest else None,
            start if digest else 0,
            deadline,
        )
        state["digest"], state["at"] = hashed, (opened.st_ino, scan.settled)
        head, verified_to = hashed.hexdigest(), scan.settled
        seen = (0, 0) if more else stamp
        return Prepared(
            adm,
            row,
            generation,
            scope_generation,
            opened.st_ino,
            seen,
            scan,
            "",
            rewritten,
            more,
            head,
            sources.samples_of(file, scan.settled),
            verified_to,
            evidence=captured,
            ignored=ignored,
            again=again,
        )


def resume_point(db, file, opened, row, code, state, adm, deadline):
    """Where to read from: (start byte, digest of the verified prefix, whether the file was
    rewritten since the last read)."""
    if not (row and code and row["read_to"] > 0):
        return 0, None, False
    rewritten = sources.sample_rewritten(row, file, opened)
    if rewritten:
        return 0, None, True
    kept = state.get("digest")
    if kept and state.get("at") == (opened.st_ino, row["read_to"]):
        digest = kept
    else:
        digest = sources.full_digest(db, file, adm.path, row, deadline)
    if digest is None:
        return 0, None, True
    return row["read_to"], digest, False


def carried_state(adm, row, code, start, detail, originator) -> codex.CodexState:
    """The scanner's state at the start byte: carried from the stored cursor, or fresh."""
    scripted, session8 = (adm.originator or originator) == "codex_exec", adm.id[:8]
    if start:
        return codex.CodexState(
            code["fmt"],
            row["current_cwd"],
            bool(code["here_valid"]),
            row["turn"],
            row["current_root"],
            scripted,
            session8,
            bool(code["draining"]),
        )
    here, root = locate(detail, "")
    return codex.CodexState("", here, True, 0, root, scripted, session8)


def still_admitted(db: sqlite3.Connection, adm: codex.Admission, fresh: dict | None = None) -> bool:
    """Say whether the session list, read now, still describes this session as it did when the batch
    was prepared.
    """
    if fresh is not None:
        return fresh.get(adm.path) == adm and codex.home_of(db, adm.path) is not None
    return adm in codex.admissions(db, only=adm.id, home_path=adm.home)


def wipe(db: sqlite3.Connection, session: str, path: str) -> None:
    """Delete what one session stored, with its search entries, notes, problems, file changes and
    test runs, so a rewritten file replaces it whole.
    """
    for ident, text in db.execute(
        "SELECT id, text FROM event_rows WHERE session = ? AND text != ''", (session,)
    ).fetchall():
        db.execute(
            "INSERT INTO events_search (events_search, rowid, text) VALUES ('delete', ?, ?)",
            (ident, text),
        )
    for table in (
        "event_rows",
        "note_rows",
        "problems",
        "turn_evidence",
        "attribution_turns",
        "work",
    ):
        db.execute(f"DELETE FROM {table} WHERE session = ?", (session,))
    for table in ("test_runs", "pending_tests"):
        db.execute(
            f"DELETE FROM {table} WHERE session = ? AND source = ? AND agent = ''", (session, path)
        )


def commit(
    db: sqlite3.Connection,
    prepared: Prepared,
    now: datetime | None = None,
    deadline: float | None = None,
) -> bool:
    """Write a prepared batch in one short transaction. False, with nothing written, when the store
    or Codex's session list moved on since it was prepared: the cursor, the rebuild or scope
    generation, or the admission of the session itself.
    """
    now = now or datetime.now(timezone.utc)
    transactions.begin(db, deadline)
    try:
        if store_moved(db, prepared):
            db.execute("ROLLBACK")
            return False
        if prepared.rejected:
            store_rejection(db, prepared, now)
        else:
            store_scan(db, prepared, now, deadline)
        db.execute("COMMIT")
        if prepared.ignored:
            checkpoint.settle(db)  # a turn taken back may owe the journal a clean-up
        return True
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise


def store_moved(db: sqlite3.Connection, prepared: Prepared) -> bool:
    """Whether the cursor, a generation or the session's admission changed since the batch was
    prepared."""
    adm = prepared.adm
    current = db.execute(
        "SELECT read_to, inode FROM sources WHERE path = ?", (adm.path,)
    ).fetchone()
    expected = (prepared.row["read_to"], prepared.row["inode"]) if prepared.row else None
    return (
        (tuple(current) if current else None) != expected
        or meta.meta_value(db, "rebuild_generation") != prepared.generation
        or meta.meta_value(db, "scope_generation") != prepared.scope_generation
        or (not prepared.rejected and privacy.stamp(db) != prepared.ignored)
        or not still_admitted(db, adm, prepared.fresh)
    )


def store_rejection(db: sqlite3.Connection, prepared: Prepared, now: datetime) -> None:
    """Record that the file is not a usable rollout."""
    adm = prepared.adm
    if prepared.row and prepared.row["read_to"] > 0:
        # a rejection after valid content is a rewrite to an invalid file
        wipe(db, adm.session, adm.path)
        db.execute("DELETE FROM codex_sources WHERE path = ?", (adm.path,))
        db.execute("DELETE FROM source_ranges WHERE path = ?", (adm.path,))
    db.execute(
        "INSERT OR REPLACE INTO sources (path, tool, session, folder, project, "
        "current_root, current_cwd, turn, inode, head, read_to, "
        "seen_size, seen_mtime, read_at, error) VALUES (?,?,?,?,?,?,?,0,?,?,0,?,?,?,?)",
        (
            adm.path,
            TOOL,
            adm.session,
            adm.cwd,
            project_id(project_root(adm.cwd)),
            "",
            "",
            prepared.inode,
            sources.EMPTY,
            *prepared.seen,
            now.isoformat(),
            prepared.rejected,
        ),
    )
    db.execute("INSERT OR IGNORE INTO codex_sources (path) VALUES (?)", (adm.path,))


def store_events(db: sqlite3.Connection, prepared: Prepared, deadline: float | None) -> int:
    """Store the scanned events, skipping erased fingerprints, and return how many messages the
    session now holds."""
    adm, scan = prepared.adm, prepared.scan
    assert scan is not None  # only a rejected batch has no scan, and it is not stored here
    erased, ignored, scope = (
        states.erased_refs(db),
        store_scope.ignored_paths(db),
        Scope(store_scope.scope_folders(db)),
    )
    if prepared.rewritten:
        wipe(db, adm.session, adm.path)
    fresh = stored_evidence.new_events(db, adm.session, scan.events)
    stamp = sources.Stamp(db, len(scan.events))
    for number, event in enumerate(scan.events):
        if deadline is not None and number % 256 == 255 and time.monotonic() > deadline:
            raise OutOfTime
        ingest.store_event(db, adm.session, event, erased, ignored, scope, stamp)
    if prepared.evidence is not None:
        stored_evidence.store(
            db, adm.session, "codex", prepared.evidence, scan.events, adm.cwd, fresh
        )
        privacy.remember(
            db,
            adm.session,
            bool(prepared.evidence.private()),
            prepared.again or prepared.rewritten or prepared.row is None,
        )
    stamp.flush()
    store_scope.note_skips(db, Path(adm.path), scope)
    # what is stored, so a repeated item counts once
    return db.execute(
        "SELECT COUNT(*) FROM event_rows WHERE session = ?", (adm.session,)
    ).fetchone()[0]


def store_tools(db: sqlite3.Connection, adm: codex.Admission, scan) -> None:
    """Store the file changes, commits and test runs a batch found, as the Claude reader does. A
    subagent thread's go to its own run under its agent id, and its conversation and its project
    changes are not kept, as for a Claude Code subagent."""
    if not (scan.work or scan.calls or scan.results or scan.runs.edits or scan.runs.commit_calls):
        return
    erased, ignored, scope = (
        states.erased_refs(db),
        store_scope.ignored_paths(db),
        Scope(store_scope.scope_folders(db)),
    )
    stamp = sources.Stamp(db, 0 if adm.subagent else len(scan.work))
    for work in [] if adm.subagent else scan.work:
        ingest.store_work(db, adm.session, work, ignored, scope, stamp, erased)
    if scan.calls or scan.results:
        paths.testruns_module().keep(
            db,
            adm.session,
            adm.path,
            scan,
            erased,
            ignored,
            scope,
            None if adm.subagent else stamp,
            agent=adm.id if adm.subagent else "",
        )
    stamp.flush()
    if db.execute("SELECT 1 FROM agent_runs WHERE run_id = ?", (f"codex:{adm.id}",)).fetchone():
        runs.keep_edits(db, f"codex:{adm.id}", scan.runs, erased, ignored, scope)
        runs.keep_commits(db, f"codex:{adm.id}", scan.runs, erased)


def store_scan(
    db: sqlite3.Connection, prepared: Prepared, now: datetime, deadline: float | None
) -> None:
    """Store a scanned batch: its events, the source row and the Codex counters."""
    adm, scan = prepared.adm, prepared.scan
    assert scan is not None  # only a rejected batch has no scan, and it is not stored here
    code = db.execute("SELECT * FROM codex_sources WHERE path = ?", (adm.path,)).fetchone()
    fresh = prepared.rewritten or prepared.again or not (prepared.row and code)
    real = 0 if adm.subagent else store_events(db, prepared, deadline)
    runcodex.keep_codex(db, adm, scan, fresh, store_scope.ignored_paths(db))
    store_tools(db, adm, scan)
    old = (
        (0, 0, 0, 0)
        if fresh
        else (0, code["injected_messages"], code["skipped_oversized"], code["partial"])
    )
    db.execute(
        "INSERT OR REPLACE INTO sources (path, tool, session, folder, project, current_root, "
        "current_cwd, turn, inode, head, read_to, "
        "seen_size, seen_mtime, read_at, error, verified_to, unverified, sample_head, "
        "sample_tail, n_user_texts, n_origins, "
        "n_conversation, n_bytes, from_start) VALUES "
        "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,0,0,0,0,1)",
        (
            adm.path,
            TOOL,
            adm.session,
            adm.cwd,
            project_id(scan.root),
            scan.root,
            scan.here,
            scan.turn,
            prepared.inode,
            prepared.head,
            scan.settled,
            *prepared.seen,
            now.isoformat(),
            "",
            prepared.verified_to,
            *prepared.samples,
        ),
    )
    db.execute(
        "INSERT OR REPLACE INTO codex_sources (path, fmt, draining, here_valid, real_messages, "
        "injected_messages, skipped_oversized, partial) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (
            adm.path,
            scan.fmt,
            int(scan.draining),
            int(scan.here_valid),
            old[0] + real,
            old[1] + scan.injected,
            old[2] + scan.skipped,  # the column's name is old: it counts every record not read
            int(bool(old[3] or scan.partial)),
        ),
    )
    db.execute("DELETE FROM source_ranges WHERE path = ?", (adm.path,))


def record_failure(db: sqlite3.Connection, adm: codex.Admission, error: str, now: datetime) -> None:
    """Remember why a rollout could not be stored, so it shows. If even this fails, the next read
    tries again.
    """
    try:
        text = f"could not store it ({error})"
        db.execute(
            "UPDATE sources SET error = ?, read_at = ? WHERE path = ?",
            (text, now.isoformat(), adm.path),
        )
        if not db.execute("SELECT 1 FROM sources WHERE path = ?", (adm.path,)).fetchone():
            db.execute(
                "INSERT INTO sources (path, tool, session, folder, project, current_root, "
                "current_cwd, turn, inode, head, read_to, seen_size, "
                "seen_mtime, read_at, error) VALUES (?,?,?,?,?,?,?,0,0,?,0,0,0,?,?)",
                (
                    adm.path,
                    TOOL,
                    adm.session,
                    adm.cwd,
                    project_id(project_root(adm.cwd)),
                    "",
                    "",
                    sources.EMPTY,
                    now.isoformat(),
                    text,
                ),
            )
            db.execute("INSERT OR IGNORE INTO codex_sources (path) VALUES (?)", (adm.path,))
    except (OSError, sqlite3.Error):
        pass


def read_strict(
    db: sqlite3.Connection,
    adm: codex.Admission,
    now: datetime | None,
    deadline: float | None,
    state: dict | None,
    fresh: dict | None = None,
):
    """read_batch for a caller that must know what happened, with the Claude reader's outcomes: done
    (nothing left, or the gate no longer admits the session), more, busy (locked, or the store kept
    moving), deadline, error (a failure to open). Other errors are raised.
    """
    now, state = now or datetime.now(timezone.utc), {} if state is None else state
    try:
        for _ in range(8):
            if fresh is not None:
                state["fresh"] = fresh
            prepared = prepare(db, adm, deadline, state)
            if prepared is not None and commit(db, prepared, now, deadline):
                note_progress(state, prepared)
                return reader.Outcome(done=not prepared.more, more=prepared.more)
            later = None
            if prepared is not None:
                state.clear()
                later = (
                    fresh.get(adm.path) if fresh is not None else codex.admission_for(db, adm.path)
                )
            if prepared is None or later is None:
                return reader.Outcome(done=True)
            adm = later
        return reader.Outcome(busy=True)
    except OutOfTime:
        return reader.Outcome(deadline=True)
    except OSError as error:
        return reader.Outcome(error=str(error))
    except sqlite3.OperationalError as error:
        if transactions.is_busy(error):
            return reader.Outcome(busy=True)
        raise


def note_progress(state: dict, prepared: Prepared) -> None:
    """Remember where a committed batch ended, for the next batch of the same read."""
    state["at"] = (prepared.inode, prepared.scan.settled if prepared.scan else 0)
    if prepared.scan is None:
        state.pop("digest", None)


def read_batch(
    db: sqlite3.Connection,
    adm: codex.Admission,
    now: datetime | None = None,
    deadline: float | None = None,
    state: dict | None = None,
    strict: bool = False,
    fresh: dict | None = None,
):
    """Read and store one batch, all or nothing. Returns whether it stored and whether bytes remain.
    Failures are stored, never raised. With strict=True it returns an Outcome instead (see
    read_strict)."""
    if strict:
        return read_strict(db, adm, now, deadline, state, fresh)
    now, state = now or datetime.now(timezone.utc), {} if state is None else state
    try:
        stored, more = commit_next(db, adm, now, deadline, state)
    except (OSError, OutOfTime):
        return False, False
    except sqlite3.OperationalError as error:
        if "locked" not in str(error) and "busy" not in str(error):
            record_failure(db, adm, str(error), now)
        return False, False
    except Exception as error:
        record_failure(db, adm, str(error), now)
        return False, False
    return stored, more


def commit_next(db, adm, now, deadline, state) -> tuple[bool, bool]:
    """Prepare and commit one batch, trying again from the gate when the store moved. Returns
    (stored, more)."""
    for _ in range(8):
        prepared = prepare(db, adm, deadline, state)
        if prepared is None:
            return False, False
        if commit(db, prepared, now, deadline):
            note_progress(state, prepared)
            return True, prepared.more
        state.clear()
        # the store or the session list moved: look at the session again, from the gate
        adm = codex.admission_for(db, adm.path)
        if adm is None:
            return False, False
    return False, False


def read_admitted(
    db: sqlite3.Connection, adm: codex.Admission, now: datetime | None = None, on_batch=None
) -> bool:
    stored = False
    state: dict = {}
    while True:
        done, more = read_batch(db, adm, now, None, state)
        stored = stored or done
        if done and on_batch:
            on_batch(state.get("at", (0, 0))[1])
        if not more:
            return stored


def read_file(
    db: sqlite3.Connection,
    path,
    now: datetime | None = None,
    snap=None,  # noqa: ARG001 (same signature as the Claude reader's read_file)
    mode: str = "full",  # noqa: ARG001
    on_batch=None,
) -> bool:
    """Read one rollout, if the gate and Codex's session list admit it. Returns whether anything was
    stored.
    """
    adm = codex.admission_for(db, path)
    return adm is not None and read_admitted(db, adm, now, on_batch)


def read_all(
    db: sqlite3.Connection,
    now: datetime | None = None,
    deadline: float | None = None,  # noqa: ARG001 (same signature as the Claude reader's read_all)
) -> list[str]:
    """Catch up on every admitted Codex session. Returns the lines to tell the person: one for each
    home whose list could not be read.
    """
    notes: list[str] = []
    for adm in sorted(codex.admissions(db, notes), key=lambda one: one.path):
        read_admitted(db, adm, now)
    return notes


# two lookups by the ref index, joined, so an erase costs its own rows and not a pass over every
# message of the store (an OR across them is a full scan)
DOOMED_ROWS = (
    "SELECT session, ref, who, how, text FROM event_rows WHERE ref = ?1 "
    "AND session LIKE 'codex:%' AND text != '' UNION "
    "SELECT session, ref, who, how, text FROM event_rows WHERE ref IN "
    "(SELECT event_ref FROM note_rows WHERE ref = ?2) AND session LIKE 'codex:%' AND text != ''"
)


def doomed_for(db: sqlite3.Connection, ref: str) -> tuple[list, dict]:
    """The Codex messages an ID names, and every identical message of the same session (by
    fingerprint, whatever project each carries: one session can span projects after a cd). The
    only place that decides which rows an erase of this ID takes."""
    rows = db.execute(DOOMED_ROWS, (ref, ref)).fetchall()
    doomed: dict[int, sqlite3.Row] = {}
    for row in rows:
        _, home_id, ident = row["session"].split(":", 2)
        fingerprint = codex.fingerprint(
            home_id, ident, codex.role_of(row["who"], row["how"]), row["text"]
        )
        for other in db.execute(
            "SELECT id, session, ref, who, how, text FROM event_rows WHERE session = ?",
            (row["session"],),
        ).fetchall():
            if (
                codex.fingerprint(
                    home_id, ident, codex.role_of(other["who"], other["how"]), other["text"]
                )
                == fingerprint
            ):
                doomed[other["id"]] = other
    return rows, doomed


def remember(db: sqlite3.Connection, rows) -> None:
    """Remember these Codex rows by fingerprint, before their text is blanked, so no later read
    brings them back under any ID. The one writer of `codex_erased`."""
    for row in rows:
        if not row["text"] or not row["session"].startswith("codex:"):
            continue
        _, home_id, ident = row["session"].split(":", 2)
        fingerprint = codex.fingerprint(
            home_id, ident, codex.role_of(row["who"], row["how"]), row["text"]
        )
        db.execute("INSERT OR IGNORE INTO codex_erased (fingerprint) VALUES (?)", (fingerprint,))


def remember_messages(db: sqlite3.Connection, event_refs) -> None:
    """`remember` for the Codex messages these message IDs name, and their identical siblings."""
    for ref in event_refs:
        rows, doomed = doomed_for(db, ref)
        remember(db, [*rows, *doomed.values()])


def erase(db: sqlite3.Connection, ref: str) -> bool:
    """Erase the Codex messages an ID names (a message, or the message a note was written in),
    inside the caller's transaction. Each is remembered by fingerprint so no later read restores it,
    and every identical message of the same session goes with it. False when the ID names no Codex
    message."""
    rows, doomed = doomed_for(db, ref)
    if not rows:
        return False
    remember(db, rows)
    actions.drop_reports(db, {one["ref"] for one in doomed.values()})
    gone: dict[str, int] = {}
    for ident, one in doomed.items():
        if one["text"]:
            db.execute(
                "INSERT INTO events_search (events_search, rowid, text) VALUES ('delete', ?, ?)",
                (ident, one["text"]),
            )
        db.execute(
            "DELETE FROM note_rows WHERE session = ? AND event_ref = ?",
            (one["session"], one["ref"]),
        )
        db.execute(
            "DELETE FROM problems WHERE session = ? AND event_ref = ?", (one["session"], one["ref"])
        )
        db.execute("DELETE FROM event_rows WHERE id = ?", (ident,))
        gone[one["session"]] = gone.get(one["session"], 0) + 1
    for session in gone:
        db.execute(
            "UPDATE codex_sources SET real_messages = (SELECT COUNT(*) FROM event_rows WHERE "
            "session = ?) "
            "WHERE path IN (SELECT path FROM sources WHERE session = ?)",
            (session, session),
        )
    db.execute("INSERT INTO events_search (events_search) VALUES ('optimize')")
    return True
