"""The one-time repair for stores read by an older Tabstop. It runs in the background reader, never in a hook.

It adds what older reads dropped (messages typed while Claude worked, prompts sent by scripts) and strips the tool footer
older reads left on replies. It only adds or shortens: no row is deleted, a transcript that has gone is skipped, erased
text stays erased and ignored folders stay shut. Every step is safe to run twice, and a kill loses at most one file."""

import hashlib
from pathlib import Path

from tabstop_legacy.store import db as database
from tabstop_legacy.core import testruns
from tabstop_legacy.core.projects import Scope, locate
from tabstop_legacy.ingest.transcript import Counts, scan_claude, without_footer
from tabstop_legacy.core.notes import parse_reply

DONE = "repair_6"
BATCH = 200


def finished(db) -> bool:
    return database.meta_value(db, DONE) == 1


def strip_footers(db) -> int:
    """Shorten replies that still end in a tool footer, and parse the notes the footer was hiding. Returns how many changed."""
    changed = 0
    scope = Scope(database.scope_folders(db))
    rows = [(r["id"], r["session"], r["ref"], r["project"], r["at"], r["text"], r["cwd"]) for r in
            db.execute("SELECT id, session, ref, project, at, text, cwd FROM event_rows WHERE how = 'reply' AND text != ''")
            if scope.allows(r["cwd"], "")]  # a reply from a project turned off is left as it is, and no note is made from it
    todo = [(row, without_footer(row[5])) for row in rows]
    todo = [(row, text) for row, text in todo if text != row[5] and text]
    for start in range(0, len(todo), BATCH):
        database.begin(db)
        try:
            erased = database.erased_refs(db)
            now = Scope(database.scope_folders(db))  # read again inside the write, so a project turned off meanwhile stays off
            for (ident, session, ref, project, at, old, cwd), text in todo[start:start + BATCH]:
                if not now.allows(cwd, ""):
                    continue
                if db.execute("SELECT text FROM event_rows WHERE id = ?", (ident,)).fetchone()["text"] != old:
                    continue
                db.execute("INSERT INTO events_search (events_search, rowid, text) VALUES ('delete', ?, ?)", (ident, old))
                db.execute("UPDATE event_rows SET text = ? WHERE id = ?", (text, ident))
                db.execute("INSERT INTO events_search (rowid, text) VALUES (?, ?)", (ident, text))
                notes, _ = parse_reply(text, ref)
                database.add_notes(db, session, ref, project, at, notes, erased)
                changed += 1
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
    return changed


def rescan(db) -> int:
    """Read each source again from its start up to what was read, whatever its error says (a bad line appended later leaves the
    prefix before it valid), and store only the lines that are not stored yet. Returns (rows added, sources that failed)."""
    added, failed = 0, 0
    for source in db.execute("SELECT path, session, read_to, error FROM sources WHERE read_to > 0 AND tool != 'codex' ORDER BY path").fetchall():
        key = "r6:" + hashlib.sha1(source["path"].encode()).hexdigest()[:16]
        path = Path(source["path"])
        if database.meta_value(db, key) == 1 or not path.exists():
            continue
        if not database.readable(db, path):
            failed += 1  # turned off for now: it is repaired when its folder is turned on again
            continue
        scan = scan_claude(path, 0, "", 0, locate, "", 0, None, Counts(), source["read_to"])
        if scan.error or scan.settled != source["read_to"]:
            failed += 1  # the prefix the store read before is unreadable or shorter now: do not call the repair complete
            continue
        database.begin(db)
        try:
            before = db.execute("SELECT COUNT(*) FROM event_rows").fetchone()[0]
            erased, ignored, scope = database.erased_refs(db), database.ignored_paths(db), Scope(database.scope_folders(db))
            for event in scan.events:
                database.store_event(db, source["session"], event, erased, ignored, scope)
            database.note_skips(db, path, scope)
            added += db.execute("SELECT COUNT(*) FROM event_rows").fetchone()[0] - before
            database.set_meta(db, key, 1)
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
    return added, failed


def tests(db) -> bool:
    """Find the test runs in what was read before Tabstop kept them: read each source again up to what was read and settle its calls
    and results. It only adds (a run already stored is left as it is) and each finished source is marked, so a kill loses one file."""
    complete = True
    for source in db.execute("SELECT path, read_to FROM sources WHERE read_to > 0 AND tool != 'codex' ORDER BY path").fetchall():
        key = "r7:" + hashlib.sha1(source["path"].encode()).hexdigest()[:16]
        path = Path(source["path"])
        if database.meta_value(db, key) == 1 or not path.exists():
            continue
        if not database.readable(db, path):
            complete = False
            continue
        scan = scan_claude(path, 0, "", 0, locate, "", 0, None, Counts(), source["read_to"])
        if scan.error or scan.settled != source["read_to"]:
            complete = False
            continue
        database.begin(db)
        try:
            owner, shown = database.owning_session(path)
            scope = Scope(database.scope_folders(db))
            testruns.keep(db, owner, shown, scan, database.erased_event_refs(db), database.ignored_paths(db), scope)
            database.note_skips(db, path, scope)
            database.set_meta(db, key, 1)
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
    return complete


def subagent_files(main: Path) -> list[Path]:
    """List the subagent transcripts of one session, which hold test runs credited to the session's main transcript."""
    try:
        return sorted(entry for entry in (main.with_suffix("") / "subagents").iterdir() if entry.suffix == ".jsonl" and entry.is_file())
    except OSError:
        return []


def judge_again(db, shown: str, scan, scope) -> None:
    """Judge a stored unclear run again from its own call and result in this scan. The new verdict is worked out first and the run
    is updated in place only when the transcript still holds a recognized result for that call; a call whose result is gone or is
    not recognized leaves the old run exactly as it was, and nothing is ever deleted or parked."""
    unclear = {row["ref"] for row in db.execute("SELECT ref FROM test_runs WHERE source = ? AND result = 'unclear' AND hidden = 0", (shown,))}
    calls = {call.ref: call for call in scan.calls if call.ref in unclear and scope.allows(call.cwd, call.root)}
    for found in scan.results:
        call = calls.get(found.ref)
        if call is None:
            continue
        verdict = testruns.judge({"runner": call.runner, "alone": call.alone, "marker": call.marker}, found.is_error, found.text)
        if verdict != "unclear":
            db.execute("UPDATE test_runs SET result = ? WHERE source = ? AND ref = ? AND result = 'unclear' AND hidden = 0", (verdict, shown, found.ref))


def rejudge(db) -> bool:
    """Judge again the test runs an older reader left unclear, now that more result shapes are read. Only an unclear run can
    change, and only from the transcript that holds it: the session's main file or one of its subagents' files, each read again
    for its own calls. A run is replaced only when its own call is found again; a pass or a fail is never touched. Each finished
    source is marked."""
    complete = True
    for source in db.execute("SELECT path, read_to FROM sources WHERE read_to > 0 AND tool != 'codex' ORDER BY path").fetchall():
        key = "r8:" + hashlib.sha1(source["path"].encode()).hexdigest()[:16]
        path = Path(source["path"])
        if database.meta_value(db, key) == 1 or not path.exists():
            continue
        owner, shown = database.owning_session(path)
        if not db.execute("SELECT 1 FROM test_runs WHERE source = ? AND result = 'unclear' AND hidden = 0 LIMIT 1", (shown,)).fetchone():
            continue
        if not database.readable(db, path):
            complete = False
            continue
        scans = []
        for file in [path, *subagent_files(path)]:
            end = source["read_to"] if file == path else (db.execute("SELECT read_to FROM test_cursors WHERE path = ?", (str(file),)).fetchone() or [0])[0]
            if end <= 0:
                continue
            if not database.readable(db, file):  # admission is asked again for each file, right before it is opened
                complete = False
                break
            scan = scan_claude(file, 0, "", 0, locate, "", 0, None, Counts(), end, frozenset(), file != path)
            if scan.error or scan.settled != end:
                complete = False
                break
            scans.append(scan)
        else:
            database.begin(db)
            try:
                scope = Scope(database.scope_folders(db))
                for scan in scans:
                    judge_again(db, shown, scan, scope)
                database.note_skips(db, path, scope)
                database.set_meta(db, key, 1)
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
    return complete


def run(db) -> None:
    """Do the repairs once each. The mark is set last, so a kill makes the next reader finish what is left."""
    if finished(db):
        for mark, step in (("repair_7", tests), ("repair_8", rejudge)):
            if database.meta_value(db, mark) != 1:
                if not step(db):
                    return
                database.begin(db)
                database.set_meta(db, mark, 1)
                db.execute("COMMIT")
        return
    strip_footers(db)
    _, failed = rescan(db)
    if failed:
        return  # the next reader tries again; finished sources are already marked
    database.begin(db)
    database.set_meta(db, DONE, 1)
    db.execute("COMMIT")
    run(db)
