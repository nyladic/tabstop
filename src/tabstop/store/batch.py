"""Prepare a batch of one transcript outside the write lock and commit it in one transaction."""

import sqlite3
import time
from datetime import datetime
from pathlib import Path

from tabstop.core.projects import (
    Scope,
    locate,
    project_id,
)
from tabstop.core.slim import dataclass
from tabstop.ingest import evidence
from tabstop.ingest.transcript import Counts, OutOfTime, Scan, scan_claude

from . import checkpoint, privacy, transactions
from . import evidence as stored_evidence
from .ingest import record_problem, store_event, store_work, unplace
from .meta import TOOL, meta_value
from .paths import owning_session, testruns_module
from .scope import Admission, admission_holds, ignored_paths, note_skips, readable, scope_folders
from .sources import (
    BATCH_BYTES,
    EMPTY,
    Stamp,
    Windows,
    full_digest,
    prefix_digest,
    sample_rewritten,
    samples_of,
    source_file,
)
from .states import legacy_form
from .transactions import begin, ingest_transaction


@dataclass
class Prepared:
    """One batch read, hashed and parsed outside any transaction, and what the store looked like
    when it was prepared."""

    row: sqlite3.Row | None
    generation: int | None
    scan: Scan
    counts: Counts
    folder: str
    start: int
    inode: int
    seen: tuple[int, int]
    head: str
    verified_to: int
    unverified: int
    samples: tuple[str, str]
    rewritten: bool
    more: bool
    span: tuple | None = None
    scope_generation: int | None = None
    # every ref this batch could consult the erase list for: its events, their notes, its test calls
    refs: frozenset = frozenset()
    evidence: "evidence.Batch | None" = None
    ignored: int = 0  # privacy.stamp when the batch was read


def batch_refs(scan, waiting_events=()) -> frozenset:
    """The refs a batch checks against the user's erases: each event, each note its reply parses to,
    each test call's event, and the events of this session's parked calls a result in the batch may
    settle. The erase lookup is indexed on exactly these.
    """
    from tabstop.core.notes import parse_reply

    refs = {event.ref for event in scan.events}
    for event in scan.events:
        if event.how == "reply":
            refs.update(
                note.ref for note in parse_reply(event.text, event.ref, retain_malformed=True)[0]
            )
    refs.update(call.event_ref for call in scan.calls)
    refs.update(waiting_events)
    refs.update(scan.runs.refs())
    return frozenset(refs)


def erased_parents(db: sqlite3.Connection, refs) -> set[str]:
    """Of these entries, those that carry a note the user erased (notes_event, then notes_ref): the
    batch-scoped parent_events.
    """
    refs = list(refs)
    found: set = set()
    for start in range(0, len(refs), 500):
        chunk = refs[start : start + 500]
        found.update(
            row[0]
            for row in db.execute(
                f"SELECT DISTINCT n.event_ref FROM note_rows n WHERE n.event_ref IN "
                f"({','.join('?' * len(chunk))}) "
                "AND EXISTS (SELECT 1 FROM actions a WHERE a.action = 'erase' AND a.ref = n.ref)",
                chunk,
            )
        )
    return found | erased_messages_among(db, refs)


def erased_messages_among(db: sqlite3.Connection, refs) -> set[str]:
    """Of these messages, those an erase scrubbed, held here or not (erased_messages)."""
    refs = list(refs)
    found: set = set()
    for start in range(0, len(refs), 500):
        chunk = refs[start : start + 500]
        try:
            found.update(
                row[0]
                for row in db.execute(
                    f"SELECT event_ref FROM erased_messages WHERE event_ref IN "
                    f"({','.join('?' * len(chunk))})",
                    chunk,
                )
            )
        except sqlite3.OperationalError as error:  # before schema 17 there is no such table
            if "no such table" not in str(error):
                raise
    return found


def erased_among(db: sqlite3.Connection, refs) -> set[str]:
    """Which of these refs the user has erased: one indexed lookup per chunk through actions(ref),
    never the whole erase list.
    """
    refs = list(refs)
    # the same rule as ErasedRefs: a wide note ID is erased when its old short form was
    legacy = {ref: legacy_form(ref) for ref in refs}
    asked = list({*refs, *(short for short in legacy.values() if short)})
    erased: set = set()
    for start in range(0, len(asked), 500):
        chunk = asked[start : start + 500]
        erased.update(
            row[0]
            for row in db.execute(
                f"SELECT ref FROM actions WHERE action = 'erase' AND ref IN "
                f"({','.join('?' * len(chunk))})",
                chunk,
            )
        )
    found = {ref for ref in refs if ref in erased or legacy[ref] in erased}
    return found | erased_messages_among(db, refs)


def resume_point(row) -> tuple[int, str, str, int, Counts]:
    """Where a source's last batch stopped: offset, project root, folder, turn and counts."""
    if row is None:
        return 0, "", "", 0, Counts()
    counts = Counts(
        row["n_user_texts"],
        row["n_origins"],
        row["n_conversation"],
        row["n_bytes"],
        bool(row["from_start"]),
    )
    return row["read_to"], row["current_root"], row["current_cwd"], row["turn"], counts


def verification(file, scan, mode, row, rewritten, digest, start, stat, state, deadline):
    """Decide what the batch can claim about the file's head: its digest, how far it is verified,
    whether that is still open, and the byte range to hash for later."""
    span = None
    if mode == "full":
        head = prefix_digest(
            file, scan.settled, digest.copy() if digest else None, start if digest else 0, deadline
        )
        state["digest"], state["at"] = head, (stat.st_ino, scan.settled)
        return head.hexdigest(), scan.settled, 0, span
    head_hex, verified_to = (
        (row["head"], row["verified_to"]) if row and not rewritten else (EMPTY, 0)
    )
    verified_to = min(verified_to, scan.settled)
    if scan.settled > start:
        span = (
            start,
            scan.settled,
            prefix_digest(file, scan.settled, None, start, deadline).hexdigest(),
        )
    return head_hex, verified_to, int(verified_to < scan.settled), span


def unchanged(row, stat, seen: tuple[int, int], mode: str) -> bool:
    """Whether the file is exactly as the last read saw it, and nothing is left to verify."""
    return (row["inode"], row["seen_size"], row["seen_mtime"]) == (stat.st_ino, *seen) and not (
        mode == "full" and row["unverified"]
    )


def check_prefix(db, file, windows, path, row, stat, start, mode, state, deadline):
    """Whether the file was rewritten since the last read, and in full mode the digest of the
    verified prefix: the one kept by the last batch, or hashed again."""
    rewritten = sample_rewritten(row, file, stat, windows)
    if mode != "full" or rewritten:
        return None, rewritten
    kept = state.get("digest")
    if kept and state.get("at") == (stat.st_ino, start):
        return kept, False
    digest = full_digest(db, file, str(path), row, deadline)
    return digest, digest is None


def prepare_batch(
    db: sqlite3.Connection,
    path: Path,
    snap: tuple[int, int] | None,
    mode: str,
    deadline: float | None,
    state: dict,
    *,
    admission: Admission | None = None,
) -> Prepared | None:
    """Read one batch with no write transaction open. mode "sample" checks the file by its samples
    and leaves the read unverified; "full" hashes the whole prefix and clears the mark. None when
    there is nothing to read.

    Revocation guarantee: after you turn a project off, nothing new from it is stored. Admission is
    checked here, again immediately before the file is first opened and again before it is scanned,
    and the commit checks the scope generation once more. A read already in progress when the
    project is turned off still finishes, since there is no lock between processes, so it may look
    at the bytes once; every row it found that belongs to the turned-off project is discarded, and
    only rows still in scope are kept.

    A request's admission stands in for the first check only while the scope generation and the
    scope are the ones it was decided under. The pre-open check below always asks `readable` in
    full."""
    held = admission_holds(db, path, admission)
    if not (readable(db, path) if held is None else held):
        return None
    stat = path.stat()
    size, mtime = snap or (stat.st_size, stat.st_mtime_ns)
    row = db.execute("SELECT * FROM sources WHERE path = ?", (str(path),)).fetchone()
    ignored, again = privacy.stamp(db), privacy.lifted(db, path.stem)
    if (
        row
        and not again
        and unchanged(row, stat, (size, mtime), mode)
        and not state.get("complete")
    ):
        return None
    generation = meta_value(db, "rebuild_generation")
    scope_generation = meta_value(db, "scope_generation")
    start, root, here, turn, counts = resume_point(row)
    # the scope may have moved since the first check: look again right before the first open
    if not readable(db, path):
        return None
    with source_file(path) as file:
        windows = Windows(file)
        digest, rewritten = None, False
        if row:
            digest, rewritten = check_prefix(
                db, file, windows, path, row, stat, start, mode, state, deadline
            )
            if rewritten or again:
                digest = None
                start, root, here, turn, counts = resume_point(None)
        before = counts.copy()
        parked = db.execute(
            "SELECT ref, event_ref FROM pending_tests WHERE session = ?", (owning_session(path)[0],)
        ).fetchall()
        waiting = frozenset(r[0] for r in parked)
        if meta_value(db, "scope_generation") != scope_generation and not readable(db, path):
            return None
        previous, ended = (
            (None, False)
            if rewritten or again
            else stored_evidence.previous_turn(db, path.stem, start)
        )
        watch = privacy.exclusions(db) if ignored else None
        limit = state.get("limit", BATCH_BYTES)

        def capture(upto, limit=0, complete=False):
            return evidence.scan(
                file,
                "claude",
                start,
                upto,
                previous=previous,
                ended=ended,
                complete=complete,
                limit=limit,
                deadline=deadline,
                watch=watch,
            )

        def lines(limit, upto, skip=()):
            return scan_claude(
                path,
                start,
                root,
                turn,
                locate,
                here,
                limit,
                deadline,
                counts,
                upto,
                waiting,
                skip=skip,
            )

        complete = bool(state.get("complete"))
        if watch is None:
            scan = lines(limit, size)
            captured = capture(scan.settled, complete=complete and not scan.more)
        else:  # a turn is judged whole, before any of it is kept
            captured = capture(size, limit, complete)
            scan = lines(0, captured.end, captured.private())
            scan.more = captured.more
        if scan.error:
            counts = before
        more = scan.more and not scan.error and scan.settled > start
        folder = (row["folder"] if row and start else "") or scan.folder or captured.start_folder
        head_hex, verified_to, unverified, span = verification(
            file, scan, mode, row, rewritten, digest, start, stat, state, deadline
        )
        return Prepared(
            row,
            generation,
            scan,
            counts,
            folder,
            start,
            stat.st_ino,
            (0, 0) if more else (size, mtime),
            head_hex,
            verified_to,
            unverified,
            samples_of(file, scan.settled, windows),
            rewritten,
            more,
            span,
            scope_generation,
            batch_refs(scan, (r[1] for r in parked)),
            captured,
            ignored,
        )


def first_marker(row, prepared: Prepared, scan) -> tuple[str, int]:
    """The (first_at, first_state) a source carries after this batch. State 0: a legacy prefix never
    proved free of timestamps, which an append never promotes. State 1: first_at holds a validated
    timestamp. State 2: every byte read so far was scanned and held none.
    """
    if row is None or prepared.rewritten or not row["read_to"]:
        at, state = "", 2
    else:
        at, state = row["first_at"], row["first_state"]
    if state == 2 and scan.first_at:
        at, state = scan.first_at, 1
    return at, state


@ingest_transaction
def commit_batch(
    db: sqlite3.Connection, path: Path, prepared: Prepared, now: datetime, deadline: float | None
) -> bool:
    """Write a prepared batch in one short transaction. False, with nothing written, when the store
    moved on since it was prepared: the source's cursor or the rebuild generation changed. Erased
    and ignored refs are read here, not earlier."""
    begin(db, deadline)
    try:
        row = db.execute(
            "SELECT read_to, inode, first_at, first_state FROM sources WHERE path = ?", (str(path),)
        ).fetchone()
        expected = (prepared.row["read_to"], prepared.row["inode"]) if prepared.row else None
        if (tuple(row)[:2] if row else None) != expected or meta_value(
            db, "rebuild_generation"
        ) != prepared.generation:
            db.execute("ROLLBACK")
            return False
        if privacy.stamp(db) != prepared.ignored:
            db.execute("ROLLBACK")  # a folder was ignored meanwhile, so read again under that
            return False
        if meta_value(db, "scope_generation") != prepared.scope_generation and not readable(
            db, path
        ):
            db.execute(
                "ROLLBACK"
            )  # the scope narrowed while this batch was being read: nothing of it is stored
            return False
        store_scan(db, path, prepared, now, deadline)
        save_source(db, path, prepared, row, now)
        db.execute("COMMIT")
        if prepared.ignored:
            checkpoint.settle(db)  # a turn taken back may owe the journal a clean-up
        return True
    except BaseException:
        transactions.rollback(db)
        raise


def store_scan(
    db: sqlite3.Connection, path: Path, prepared: Prepared, now: datetime, deadline: float | None
) -> None:
    """Store the events, work and test runs a batch found."""
    session, scan = path.stem, prepared.scan
    erased, ignored, scope = (
        erased_among(db, prepared.refs),
        ignored_paths(db),
        Scope(scope_folders(db)),
    )
    if prepared.rewritten:
        for table in ("note_turns", "turn_evidence", "attribution_turns"):
            db.execute(f"DELETE FROM {table} WHERE session = ?", (session,))  # their bytes moved
        unplace(db, session, str(path))
        assert prepared.row is not None  # a rewrite is found by comparing with the saved row
        record_problem(
            db,
            session,
            "rewritten",
            f"{path.name} was rewritten before byte {prepared.row['read_to']}, so it is read again "
            f"from the start",
            now.isoformat(),
        )
    fresh = stored_evidence.new_events(db, session, scan.events)
    stamp = Stamp(db, len(scan.events) + len(scan.work))
    for number, event in enumerate(scan.events):
        if deadline is not None and number % 256 == 255 and time.monotonic() > deadline:
            raise OutOfTime
        store_event(db, session, event, erased, ignored, scope, stamp)
    gone = erased | testruns_module().parent_events(db) if scan.work else erased
    for work in scan.work:
        store_work(db, session, work, ignored, scope, stamp, gone)
    if scan.calls or scan.results:  # with neither, keep has nothing to park or settle
        testruns_module().keep(
            db,
            session,
            str(path),
            scan,
            erased,
            ignored,
            scope,
            stamp,
            erased_parents(db, prepared.refs),
        )
    if prepared.evidence is not None:
        stored_evidence.store(
            db, session, "claude", prepared.evidence, scan.events, prepared.folder, fresh
        )
        privacy.remember(db, session, bool(prepared.evidence.private()), prepared.start == 0)
    stamp.flush()
    note_skips(db, path, scope)


def save_source(db: sqlite3.Connection, path: Path, prepared: Prepared, row, now: datetime) -> None:
    """Move the source's cursor past the batch and keep the digest of the range it covers."""
    scan = prepared.scan
    session = path.stem
    counts = prepared.counts
    first_at, first_state = first_marker(row, prepared, scan)
    db.execute(
        "INSERT OR REPLACE INTO sources (path, tool, session, folder, project, current_root, "
        "current_cwd, turn, inode, head, read_to, "
        "seen_size, seen_mtime, read_at, error, verified_to, unverified, sample_head, sample_tail, "
        "n_user_texts, n_origins, "
        "n_conversation, n_bytes, from_start, first_at, first_state) VALUES "
        "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            str(path),
            TOOL,
            session,
            prepared.folder,
            project_id(scan.root),
            scan.root,
            scan.here,
            scan.turn,
            prepared.inode,
            prepared.head,
            scan.settled,
            *prepared.seen,
            now.isoformat(),
            scan.error,
            prepared.verified_to,
            prepared.unverified,
            *prepared.samples,
            counts.user_texts,
            counts.origins,
            counts.conversation,
            counts.bytes,
            int(bool(counts.from_start)),
            first_at,
            first_state,
        ),
    )
    if prepared.rewritten or not prepared.unverified:
        db.execute("DELETE FROM source_ranges WHERE path = ?", (str(path),))
    if prepared.span:
        db.execute(
            "INSERT OR REPLACE INTO source_ranges (path, begin, end, digest) VALUES (?,?,?,?)",
            (str(path), *prepared.span),
        )
