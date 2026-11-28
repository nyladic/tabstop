"""The one-time repair for stores read by an older Tabstop.

It runs in the background reader, never in a hook.

It adds what older reads dropped (messages typed while Claude worked, prompts sent by scripts) and
strips the tool footer older reads left on replies. It only adds or shortens: no row is deleted, a
transcript that has gone is skipped, erased text stays erased and ignored folders stay shut. Every
step is safe to run twice, and a kill loses at most one file.
"""

import hashlib
from pathlib import Path

from tabstop.core import testparse, testruns
from tabstop.core.notes import parse_reply
from tabstop.core.projects import Scope, locate
from tabstop.ingest.transcript import Counts, scan_claude, without_footer
from tabstop.store import ingest, meta, migrations, paths, sources, states, transactions
from tabstop.store import scope as store_scope

DONE = meta.REPAIRS[0]
BATCH = 200


def finished(db) -> bool:
    return meta.meta_value(db, DONE) == 1


def strip_footers(db) -> int:
    """Shorten replies that still end in a tool footer, and parse the notes the footer was hiding.
    Returns how many changed.
    """
    changed = 0
    scope = Scope(store_scope.scope_folders(db))
    rows = [
        (r["id"], r["session"], r["ref"], r["project"], r["at"], r["text"], r["cwd"])
        for r in db.execute(
            "SELECT id, session, ref, project, at, text, cwd FROM event_rows "
            "WHERE how = 'reply' AND text != ''"
        )
        if scope.allows(r["cwd"], "")
    ]  # a reply from a project turned off is left as it is, and no note is made from it
    todo = [(row, without_footer(row[5])) for row in rows]
    todo = [(row, text) for row, text in todo if text != row[5] and text]
    for start in range(0, len(todo), BATCH):
        transactions.begin(db)
        try:
            erased = states.erased_refs(db)
            now = Scope(
                store_scope.scope_folders(db)
            )  # read again inside the write, so a project turned off meanwhile stays off
            for (ident, session, ref, project, at, old, cwd), text in todo[start : start + BATCH]:
                if not now.allows(cwd, ""):
                    continue
                if (
                    db.execute("SELECT text FROM event_rows WHERE id = ?", (ident,)).fetchone()[
                        "text"
                    ]
                    != old
                ):
                    continue
                db.execute(
                    "INSERT INTO events_search (events_search, rowid, text) "
                    "VALUES ('delete', ?, ?)",
                    (ident, old),
                )
                db.execute("UPDATE event_rows SET text = ? WHERE id = ?", (text, ident))
                db.execute("INSERT INTO events_search (rowid, text) VALUES (?, ?)", (ident, text))
                notes, _ = parse_reply(text, ref)
                ingest.add_notes(db, session, ref, project, at, notes, erased)
                changed += 1
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
    return changed


def rescan(db) -> tuple[int, int]:
    """Read each source again from its start up to what was read, whatever its error says (a bad
    line appended later leaves the prefix before it valid), and store only the lines that are not
    stored yet. Returns (rows added, sources that failed).
    """
    added, failed = 0, 0
    for source in db.execute(
        "SELECT path, session, read_to, error FROM sources "
        "WHERE read_to > 0 AND tool != 'codex' ORDER BY path"
    ).fetchall():
        key = "r6:" + hashlib.sha1(source["path"].encode()).hexdigest()[:16]
        path = Path(source["path"])
        if meta.meta_value(db, key) == 1 or not path.exists():
            continue
        if not store_scope.readable(db, path):
            failed += 1  # turned off for now: it is repaired when its folder is turned on again
            continue
        scan = scan_claude(path, 0, "", 0, locate, "", 0, None, Counts(), source["read_to"])
        if scan.error or scan.settled != source["read_to"]:
            failed += 1  # the prefix read before is unreadable or shorter now
            continue
        transactions.begin(db)
        try:
            before = db.execute("SELECT COUNT(*) FROM event_rows").fetchone()[0]
            erased, ignored, scope = (
                states.erased_refs(db),
                store_scope.ignored_paths(db),
                Scope(store_scope.scope_folders(db)),
            )
            stamp = sources.Stamp(db, len(scan.events))
            for event in scan.events:
                ingest.store_event(db, source["session"], event, erased, ignored, scope, stamp)
            stamp.flush()
            store_scope.note_skips(db, path, scope)
            added += db.execute("SELECT COUNT(*) FROM event_rows").fetchone()[0] - before
            meta.set_meta(db, key, 1)
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
    return added, failed


def tests(db) -> bool:
    """Find the test runs in what was read before Tabstop kept them: read each source again up to
    what was read and settle its calls and results. It only adds (a run already stored is left as
    it is) and each finished source is marked, so a kill loses one file.
    """
    complete = True
    for source in db.execute(
        "SELECT path, read_to FROM sources WHERE read_to > 0 AND tool != 'codex' ORDER BY path"
    ).fetchall():
        key = "r7:" + hashlib.sha1(source["path"].encode()).hexdigest()[:16]
        path = Path(source["path"])
        if meta.meta_value(db, key) == 1 or not path.exists():
            continue
        if not store_scope.readable(db, path):
            complete = False
            continue
        scan = scan_claude(path, 0, "", 0, locate, "", 0, None, Counts(), source["read_to"])
        if scan.error or scan.settled != source["read_to"]:
            complete = False
            continue
        transactions.begin(db)
        try:
            owner, shown = paths.owning_session(path)
            scope = Scope(store_scope.scope_folders(db))
            testruns.keep(
                db,
                owner,
                shown,
                scan,
                states.erased_event_refs(db),
                store_scope.ignored_paths(db),
                scope,
            )
            store_scope.note_skips(db, path, scope)
            meta.set_meta(db, key, 1)
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
    return complete


def subagent_files(main: Path) -> list[Path]:
    """List the subagent transcripts of one session, which hold test runs credited to the session's
    main transcript.
    """
    try:
        return sorted(
            entry
            for entry in (main.with_suffix("") / "subagents").iterdir()
            if entry.suffix == ".jsonl" and entry.is_file()
        )
    except OSError:
        return []


def judge_again(db, shown: str, scan, _scope=None) -> None:
    """Judge a stored unclear run again from its own call and result in this scan.

    A run filed under a folder that is off right now is judged too, because its call and result
    come from this readable transcript and only its own row changes. The screens read only folders
    that are on, so the new verdict shows once that folder is turned on again.

    The new verdict is worked out first and the run is updated in place only when the transcript
    still holds a recognized result for that call; a call whose result is gone or is not recognized
    leaves the old run exactly as it was, and nothing is ever deleted or parked.
    """
    unclear = {
        row["ref"]
        for row in db.execute(
            "SELECT ref FROM test_runs "
            "WHERE source = ? AND result = 'unclear' AND hidden IN (0, ?, ?)",
            (shown, meta.PARKED, meta.AWAY),
        )
    }
    calls = {call.ref: call for call in scan.calls if call.ref in unclear}
    for found in scan.results:
        call = calls.get(found.ref)
        if call is None:
            continue
        verdict = testparse.judge(
            {"runner": call.runner, "alone": call.alone, "marker": call.marker},
            found.is_error,
            found.text,
        )
        if verdict != "unclear":
            db.execute(
                "UPDATE test_runs SET result = ? WHERE source = ? AND ref = ? "
                "AND result = 'unclear' AND hidden IN (0, ?, ?)",
                (verdict, shown, found.ref, meta.PARKED, meta.AWAY),
            )


def rejudge(db) -> bool:
    """Judge again the test runs an older reader left unclear, now that more result shapes are read.

    Only an unclear run can change, and only from the transcript that holds it: the session's main
    file or one of its subagents' files, each read again for its own calls. A run is replaced only
    when its own call is found again; a pass or a fail is never touched. Each finished source is
    marked. Returns False when some source could not be finished yet.
    """
    complete = True
    for source in db.execute(
        "SELECT path, read_to FROM sources WHERE read_to > 0 AND tool != 'codex' ORDER BY path"
    ).fetchall():
        key = "r8:" + hashlib.sha1(source["path"].encode()).hexdigest()[:16]
        path = Path(source["path"])
        if meta.meta_value(db, key) == 1:
            continue
        _, shown = paths.owning_session(path)
        unclear = {
            row[0]
            for row in db.execute(
                "SELECT agent FROM test_runs "
                "WHERE source = ? AND result = 'unclear' AND hidden IN (0, ?, ?)",
                (shown, meta.PARKED, meta.AWAY),
            )
        }
        if not unclear:
            continue
        if not path.exists():  # away for now, so its runs wait until it is back
            complete = False
            continue
        if not store_scope.readable(db, path):
            complete = False
            continue
        scans = scan_again(db, source, path)
        if scans is None:
            complete = False
            continue
        transactions.begin(db)
        try:
            scope = Scope(store_scope.scope_folders(db))
            for scan in scans:
                judge_again(db, shown, scan, scope)
            store_scope.note_skips(db, path, scope)
            if unclear - {""} <= scanned_agents(db, path):  # a subagent file away keeps it open
                meta.set_meta(db, key, 1)
            else:
                complete = False
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
    return complete


def scanned_agents(db, path: Path) -> set[str]:
    """The subagents whose files the re-read scanned, which are those with a stored read position.
    A file that is there but has none was not read again, so its runs were not checked."""
    found = set()
    for file in subagent_files(path):
        cursor = db.execute(
            "SELECT read_to FROM test_cursors WHERE path = ?", (str(file),)
        ).fetchone()
        if cursor and cursor[0] > 0:
            found.add(file.stem.removeprefix("agent-"))
    return found


def scan_again(db, source, path: Path) -> list | None:
    """Read the main file and its subagents' files up to what was read, or None if one cannot be."""
    scans = []
    for file in [path, *subagent_files(path)]:
        if file == path:
            end = source["read_to"]
        else:
            cursor = db.execute(
                "SELECT read_to FROM test_cursors WHERE path = ?", (str(file),)
            ).fetchone()
            end = cursor[0] if cursor else 0
        if end <= 0:
            continue
        if not store_scope.readable(
            db, file
        ):  # asked again for each file, right before it is opened
            return None
        with testparse.trusting_named_folders():
            scan = scan_claude(
                file, 0, "", 0, locate, "", 0, None, Counts(), end, frozenset(), file != path
            )
        if scan.error or scan.settled != end:
            return None
        scans.append(scan)
    return scans


def place_again(db, shown: str, scan, scope, ignored: list, erased: set) -> None:
    """File the runs this scan holds under the folder each one's test step ran in.

    A run whose folder moved gets its new folder, root and project. One that now falls in an
    ignored or throwaway folder is hidden, as a read today would never have kept it. Its result and
    its row stay. One whose folder the command cannot tell is hidden as folder unknown. One that
    falls in a folder that is off right now still moves there and is not hidden, because the
    screens read only folders that are on, so it shows once that folder is turned on again.
    """
    for call in scan.calls:
        row = db.execute(
            "SELECT cwd, root, hidden FROM test_runs WHERE source = ? AND ref = ?",
            (shown, call.ref),
        ).fetchone()
        db.execute(
            "UPDATE pending_tests SET cwd = ?, root = ? WHERE ref = ?",
            (call.cwd, call.root, call.ref),
        )
        if row is None or row["hidden"] not in (0, meta.PARKED, meta.AWAY):
            continue
        if row["hidden"] and testruns.skipped(
            call.event_ref, call.cwd, call.root, erased, ignored, None
        ):  # erased or ignored while it waited, so it stays out
            db.execute(
                "UPDATE test_runs SET hidden = 1 WHERE source = ? AND ref = ?", (shown, call.ref)
            )
            continue
        if (row["cwd"], row["root"]) == (call.cwd, call.root):
            if row["hidden"]:  # checked and where it was filed, so it shows again
                db.execute(
                    "UPDATE test_runs SET hidden = 0 WHERE source = ? AND ref = ?",
                    (shown, call.ref),
                )
            continue
        if testruns.skipped(call.event_ref, call.cwd, call.root, erased, ignored, None):
            db.execute(
                "UPDATE test_runs SET hidden = 1 WHERE source = ? AND ref = ?", (shown, call.ref)
            )
            continue
        project = testruns.project_id(call.root)
        if not testruns.skipped(call.event_ref, call.cwd, call.root, erased, ignored, scope):
            db.execute(
                "INSERT OR IGNORE INTO project_paths (path, project) VALUES (?, ?)",
                (call.root, project),
            )
            db.execute("INSERT OR IGNORE INTO folders VALUES (?)", (call.cwd,))
        db.execute(
            "UPDATE test_runs SET project = ?, cwd = ?, root = ?, hidden = 0 "
            "WHERE source = ? AND ref = ?",
            (project, call.cwd, call.root, shown, call.ref),
        )
    # A run whose folder the command cannot tell (cd "$DIR") is final. Its row stays, never
    # deleted, but hidden as folder unknown, so no screen, count or Blocked line credits the
    # session's folder with it, the same as a new run that a read leaves out. A call still waiting
    # for its result loses its folder too, so the result is left out when it comes.
    for ref in scan.unplaced:
        db.execute(
            "UPDATE test_runs SET hidden = 1 WHERE source = ? AND ref = ? AND hidden IN (0, ?, ?)",
            (shown, ref, meta.PARKED, meta.AWAY),
        )
        db.execute("UPDATE pending_tests SET cwd = '', root = '' WHERE ref = ?", (ref,))


def refile(db) -> bool:
    """File again the test runs an older reader filed under the session's start folder, such as
    `cd other && pytest`, by reading each session's main file and its subagents' files again.

    Only a run's folder, root, project and hidden flag can change, and only from its own call. Each
    finished source is marked. Returns False when some source could not be finished yet.
    """
    complete = True
    for source in db.execute(
        "SELECT path, read_to, session FROM sources WHERE read_to > 0 AND tool != 'codex' "
        "ORDER BY path"
    ).fetchall():
        key = meta.refile_key(source["path"])
        path = Path(source["path"])
        source_session = source["session"]
        if meta.meta_value(db, key) == 1:
            continue
        _, shown = paths.owning_session(path)
        if not path.exists():
            complete = False  # a transcript that comes back is refiled then
            release(db, shown, source_session)  # it cannot be checked now, so its rows wait
            continue
        if (
            not db.execute("SELECT 1 FROM test_runs WHERE source = ? LIMIT 1", (shown,)).fetchone()
            and not db.execute(
                "SELECT 1 FROM pending_tests WHERE source = ? LIMIT 1", (shown,)
            ).fetchone()
            and not db.execute(
                "SELECT 1 FROM work WHERE session = ? AND hidden IN (?, ?) LIMIT 1",
                (source_session, meta.PARKED, meta.AWAY),
            ).fetchone()
        ):
            continue
        if not store_scope.readable(db, path):
            complete = False
            # Its folder is off, so its runs wait as away, and the read after the folder is turned
            # on again files them, as for a transcript that is gone for now.
            release(db, shown, source_session)
            continue
        scans = scan_again(db, source, path)
        if scans is None:
            complete = False
            release(db, shown, source_session)  # it could not be read to its end, so its rows wait
            continue
        transactions.begin(db)
        try:
            scope = Scope(store_scope.scope_folders(db))
            ignored = store_scope.ignored_paths(db)
            erased = states.erased_event_refs(db) | testruns.parent_events(db)
            for scan in scans:
                place_again(db, shown, scan, scope, ignored, erased)
            # the main file's edits, hidden only where erased, as a read today would
            place_edits(db, source_session, scans[0], scope, ignored, states.erased_event_refs(db))
            store_scope.note_skips(db, path, scope)
            read = scanned_agents(db, path)
            agents = {
                row[0]
                for row in db.execute(
                    "SELECT agent FROM test_runs WHERE source = ? AND agent != '' UNION "
                    "SELECT agent FROM pending_tests WHERE source = ? AND agent != ''",
                    (shown, shown),
                )
            }
            if agents <= read:  # a subagent file that is gone for now keeps the source open
                meta.set_meta(db, key, 1)
                # a run whose call this read did not find again has no folder anyone can tell, so
                # it stays kept but hidden, as a run whose folder is not known
                db.execute(
                    "UPDATE test_runs SET hidden = 1 WHERE source = ? AND hidden IN (?, ?)",
                    (shown, meta.PARKED, meta.AWAY),
                )
                db.execute(
                    "UPDATE work SET hidden = 1 WHERE session = ? AND hidden IN (?, ?)",
                    (source_session, meta.PARKED, meta.AWAY),
                )
            else:
                complete = False
                # a subagent file that is gone for now holds the rest, which wait as away, so no
                # screen keeps saying they are being checked while nothing can check them
                db.execute(
                    "UPDATE test_runs SET hidden = ? WHERE source = ? AND hidden = ?",
                    (meta.AWAY, shown, meta.PARKED),
                )
                db.execute(
                    "UPDATE work SET hidden = ? WHERE session = ? AND hidden = ?",
                    (meta.AWAY, source_session, meta.PARKED),
                )
                migrations.note_away(db, shown)
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
    return complete


def place_edits(db, session: str, scan, scope, ignored: list, erased: set) -> None:
    """File again the set-aside edits of a main transcript, with the folder, file name and outside
    mark a read today gives them. One in an ignored or erased place is hidden."""
    for work in scan.work:
        row = db.execute(
            "SELECT hidden FROM work WHERE session = ? AND ref = ?", (session, work.ref)
        ).fetchone()
        if row is None or row["hidden"] not in (meta.PARKED, meta.AWAY):
            continue
        if testruns.skipped(work.event_ref, work.cwd, work.root, erased, ignored, None):
            db.execute(
                "UPDATE work SET hidden = 1 WHERE session = ? AND ref = ?", (session, work.ref)
            )
            continue
        project = testruns.project_id(work.root)
        if not testruns.skipped(work.event_ref, work.cwd, work.root, erased, ignored, scope):
            db.execute(
                "INSERT OR IGNORE INTO project_paths (path, project) VALUES (?, ?)",
                (work.root, project),
            )
            db.execute("INSERT OR IGNORE INTO folders VALUES (?)", (work.cwd,))
        db.execute(
            "UPDATE work SET project = ?, cwd = ?, path = ?, outside = ?, hidden = 0 "
            "WHERE session = ? AND ref = ?",
            (project, work.cwd, work.path, work.outside, session, work.ref),
        )


def release(db, shown: str, session: str = "") -> None:  # shown is the main transcript's path
    """Mark the waiting runs of a transcript the repair cannot read now as away: still left out,
    but no longer waiting for this pass, so no screen keeps saying the check is under way."""
    transactions.begin(db)
    try:
        db.execute(
            "UPDATE test_runs SET hidden = ? WHERE source = ? AND hidden = ?",
            (meta.AWAY, shown, meta.PARKED),
        )
        db.execute(
            "UPDATE work SET hidden = ? WHERE session = ? AND hidden = ?",
            (meta.AWAY, session, meta.PARKED),
        )
        migrations.note_away(db, shown)
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise


def run(db) -> None:
    """Do the repairs once each.

    The mark is set last, so a kill makes the next reader finish what is left.
    """
    if finished(db):
        for mark, step in zip(meta.REPAIRS[1:], (tests, rejudge, refile)):
            if meta.meta_value(db, mark) != 1:
                # Each step marks the sources it finished, so one still waiting on a folder that is
                # turned off holds back only itself, not the steps after it.
                if not step(db):
                    continue
                transactions.begin(db)
                meta.set_meta(db, mark, 1)
                db.execute("COMMIT")
        return
    strip_footers(db)
    _, failed = rescan(db)
    if failed:
        return  # the next reader tries again; finished sources are already marked
    transactions.begin(db)
    meta.set_meta(db, DONE, 1)
    db.execute("COMMIT")
    run(db)
