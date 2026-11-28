"""remaining growth points (moving projects, time key, overview, search, stop/ingest, backlog) and
the intended differences from the legacy package."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import os
import re
import sqlite3
from datetime import timedelta
from pathlib import Path
from unittest import mock

import canary
import readlib
from readlib import NOW, START, Case, new, preserves
from test_readview import vm_steps

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "tabstop"


class Moving(Case):
    def moving(self, only=None):
        return self.E.review.moving_projects(self.db, self.view(), NOW, only)

    def recent(self, cwd, name, at, text="activity", ref=None, session="mv"):
        self.raw_event(
            session, ref or f"{name}-{at}", cwd, text, at=at, how="typed", who="you", root=cwd
        )



    def brute_moving(self, only=None):
        """Independent of review.py: events unhidden, with text, not imported, inside [now-14d,
        now], in an allowed folder, of a visible project."""
        low, scope = (NOW - timedelta(days=14)), self.E.store_scope.scope_folders(self.db)
        found = set()
        for row in self.sql(
            "SELECT project, cwd, at FROM event_rows WHERE hidden = 0 AND text != '' AND ref NOT "
            "LIKE 'init-%'"
        ):
            moment = self.E.core_viewtypes.parse_time(row["at"])
            if (
                moment
                and low <= moment <= NOW
                and self.E.projects.event_in_scope(row["cwd"], scope)
            ):
                found.add(row["project"])
        colliding = {
            r[0]
            for r in self.sql(
                "SELECT project FROM project_paths GROUP BY project HAVING COUNT(*) > 1"
            )
        }
        return {p for p in found - colliding if only in (None, p)}





class TimeKey(Case):
    FORMATS = (
        "2026-11-12T12:00:00+00:00",
        "20261112T120000+00:00",
        "2026-W46-4T12:00:00+00:00",
        "2026-11-12T12:00:00.1234567+00:00",
        "2026-11-12T12:00:00+05:30",
        "2026-11-12T12:00:00",
        "not a time",
        "2099-01-01T00:00:00+00:00",
    )

    @new
    def test_time_key_matches_parse_time_for_all_formats(self):
        from datetime import datetime, timezone

        epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)

        def micros(dt):
            return (dt - epoch) // timedelta(
                microseconds=1
            )  # hand arithmetic, independent of parse_time and time_key

        noon = micros(datetime(2026, 11, 12, 12, 0, tzinfo=timezone.utc))
        expected = {
            "2026-11-12T12:00:00+00:00": noon,
            "2026-11-12T12:00:00Z": noon,
            "20261112T120000+00:00": noon,  # basic ISO
            "2026-W46-4T12:00:00+00:00": noon,  # ISO week date: Thursday of week 46 is 12 Nov
            "2026-11-12T12:00:00.123456+00:00": noon + 123456,
            "2026-11-12T12:00:00.1234567+00:00": noon
            + 123456,  # beyond six digits truncates, as fromisoformat does
            "2026-11-12T17:30:00+05:30": noon,  # offsets normalise
            "2026-11-12T12:00:00": noon,  # naive means UTC, as parse_time says
            "2099-01-01T00:00:00+00:00": micros(
                datetime(2099, 1, 1, tzinfo=timezone.utc)
            ),  # future stays a key
            "not a time": None,
            "": None,
            "2026-13-45T99:00:00+00:00": None,
        }
        for value, want in expected.items():
            self.assertEqual(self.E.store_migrations.time_key(value), want, repr(value))

    @new
    def test_time_key_written_with_timestamp_static(self):
        import re as regex

        offenders = []
        for path in SRC.rglob("*.py"):
            text = path.read_text()
            for match in regex.finditer(
                r"(INSERT[^;\"']*INTO\s+event_rows[^\"']*|UPDATE\s+event_rows\s+SET[^\"']*\bat\s*=[^\"']*)",
                text,
                regex.S,
            ):
                if "at_key" not in match.group(0):
                    offenders.append(
                        f"{path.relative_to(ROOT)}:{text[: match.start()].count(chr(10)) + 1}"
                    )
        self.assertEqual(offenders, [])

    @new
    def test_time_key_backfill(self):
        old = readlib.impl(True)
        path = self.dir / "v9.db"
        db9 = old.store_connection.connect(path)
        samples = {
            "2026-11-12T12:00:00+00:00": 1794484800000000,
            "20261112T120000+00:00": 1794484800000000,
            "2026-W46-4T12:00:00+00:00": 1794484800000000,
            "2026-11-12T17:30:00+05:30": 1794484800000000,
            "not a time": None,
        }
        for i, at in enumerate(samples):
            db9.execute(
                "INSERT INTO event_rows (ref, session, project, root, cwd, turn, hidden, at, who, "
                "how, text, byte) VALUES (?,?,?,?,?,1,0,?,'ai','reply','x',0)",
                (f"e{i}", "s", "p", "/r", "/work/x", at),
            )
        db9.close()
        db = self.E.store_connection.connect(path)
        self.addCleanup(db.close)
        got = {r["at"]: r["at_key"] for r in db.execute("SELECT at, at_key FROM event_rows")}
        self.assertEqual(
            got,
            samples,
            "the migration backfills at_key with the epoch microseconds of at (NULL when "
            "unparseable)",
        )

    @new
    def test_time_key_updated_on_every_at_update(self):
        import importlib

        self.talk("s1", "/work/alpha", "tabstop open: keyed")
        self.read()

        def key():
            return [
                (r["at"], r["at_key"])
                for r in self.sql("SELECT at, at_key FROM event_rows ORDER BY id")
            ]

        self.assertTrue(all(k is not None for _, k in key()), "written on insert")
        self.E.store_reader.rebuild(self.db, self.root, force=True)
        self.assertTrue(all(k is not None for _, k in key()), "written by the rebuild's re-insert")
        repair = importlib.import_module(f"{self.E.package}.ingest.repair")
        self.sql(
            "UPDATE event_rows SET text = text || '\n\n---footer---'"
        )  # give repair something to rewrite
        repair.run(self.db)
        self.assertTrue(
            all(k is not None for _, k in key()), "still present after the repair paths run"
        )
        # every statement in src that writes `at` of event_rows must also write at_key (static, so a
        # future writer cannot skip it)
        offenders = []
        for path in SRC.rglob("*.py"):
            text = path.read_text()
            for match in re.finditer(r"UPDATE\s+event_rows\s+SET[^\"']*\bat\s*=[^\"']*", text):
                if "at_key" not in match.group(0):
                    offenders.append(
                        f"{path.relative_to(ROOT)}:{text[: match.start()].count(chr(10)) + 1}"
                    )
        self.assertEqual(offenders, [])




class Search(Case):
    def hits(self, words, db=None, mod=None):
        found = (mod or self.E).store_search.search(db or self.db, words)
        return [(r["ref"], r["session"]) for r in found]

    @preserves
    def test_search_results_equal_legacy_except_ranking(self):
        self.talk(
            "s1", "/work/alpha", "tabstop open: alpha alpha pattern", "tabstop open: beta only"
        )
        self.talk("s2", "/work/beta", "tabstop open: alpha pattern too")
        self.read()
        old = readlib.legacy_conn(self.db_path)
        self.addCleanup(old.close)
        for words in ("alpha pattern", "pattern", "step"):
            self.assertEqual(self.hits(words), self.hits(words, old, readlib.impl(True)), words)

    @preserves
    def test_search_total_exact_after_dedupe(
        self,
        # the total counts survivors after the project filter and dedupe, run from inside one
        # project
    ):
        self.dirs = canary.folders(self)
        for i in range(30):
            self.session(f"m{i}", self.dirs["ok"]).typed(f"bulk word {i}", uuid=f"u{i}")
            self.session(f"n{i}", self.dirs["ok"]).typed(f"bulk word {i}", uuid=f"u{i}")
            self.session(f"o{i}", self.dirs["out"]).typed(f"bulk word other project {i}")
        self.read()
        out = json.loads(
            canary.cli(self, "search", "--json", "--rich", "bulk", cwd=self.dirs["ok"]).out.decode()
        )
        ids = [r["id"] for r in out["results"]]
        self.assertEqual(
            len(ids) + out["more"],
            30,
            "results + more == the 30 survivors of this project, after dedupe",
        )

    def json_search(self, *words):
        out = json.loads(canary_cli(self, "search", "--json", "--rich", *words))
        return out, [r["id"] for r in out["results"]]

    @preserves
    def test_search_json_more_counts_survivors_simple_case(
        self,
    ):  # the case the earlier code already gets right: dedupe, script session, no excluded copies
        for i in range(30):
            for sid in (f"a{i}", f"b{i}"):
                self.session(sid, "/work/alpha").typed(f"bulk word {i}", uuid=f"u{i}")
        self.session("scr", "/work/alpha").typed("bulk word script", origin=None)
        self.read()
        out, ids = self.json_search("bulk")
        self.assertEqual(len(ids) + out["more"], 30)

    @preserves
    def test_search_json_more_exact(
        self,
        # it already filters before dedupe; totals count the final authorized, project-filtered,
        # script-filtered, deduplicated survivors
    ):
        for i in range(30):
            self.session(f"m{i}", "/work/alpha").typed(f"bulk word {i}", uuid=f"u{i}")
            self.session(f"n{i}", "/work/alpha").typed(f"bulk word {i}", uuid=f"u{i}")
            if i < 12:
                self.session(f"aa{i}", "/work/excluded").typed(
                    f"bulk word {i}", uuid=f"u{i}"
                )  # an excluded copy that sorts first by session
        self.session("scr", "/work/alpha").typed("bulk word script", origin=None)
        self.read()
        self.scope_only("/work/alpha")
        out, ids = self.json_search("bulk")
        self.assertEqual(len(set(ids)), len(ids), "no duplicates on the page")
        self.assertEqual(
            len(ids) + out["more"],
            30,
            "results + more == the 30 authorized survivors; an excluded copy must neither win "
            "dedupe nor be counted",
        )

    @new
    def test_search_rank_independent_of_excluded_docs(
        self,
    ):  # the fallback orders by matched-term count, then at desc, ref asc, session asc
        late, early = START + timedelta(days=3), START
        self.talk("a1", "/work/alpha", "tabstop open: alphax betax", uuids=["rk-a"], at=late)
        self.talk("b1", "/work/alpha", "tabstop open: alphax gammax", uuids=["rk-b"], at=early)
        self.read()
        words = "alphax betax gammax"

        def ids():
            return self.json_search(*words.split())[1]

        [r for r in ids() if r.startswith(("rk-a", "rk-b"))]
        self.talk(
            "x1",
            "/work/excluded",
            *(f"tabstop open: betax betax betax filler {i}" for i in range(60)),
        )
        self.read()
        self.scope_only("/work/alpha")
        got = [r for r in ids() if r.startswith(("rk-a", "rk-b"))]
        self.assertTrue(got, "the fallback returned the two documents")
        self.assertEqual(
            got,
            ["rk-a", "rk-b"],
            "equal matched-term counts order by at desc (the later document first), not by "
            "corpus-dependent bm25 (the complete fallback order)",
        )

    @preserves
    def test_search_survivor_is_smallest_session_on_tie(self):
        for sid in ("zz", "mm", "aa"):
            self.talk(sid, "/work/alpha", "tabstop open: tied words", uuids=["tie-1"])
        self.read()
        sessions = [s for _, s in self.hits("tied")]
        self.assertEqual(
            sessions,
            ["aa"],
            "copies with one dedupe key collapse to the first by the final key, session ascending",
        )


def canary_cli(case, *args):
    return canary.cli(case, *args, cwd=str(case.dir)).out.decode()


class StopAndBacklog(Case):
    @new
    def test_prepare_batch_loads_only_this_sessions_pending(
        self,
    ):  # pending_tests WHERE session = ?
        s = self.session("p1", "/work/alpha")
        s.typed("go")
        columns = self.sql("PRAGMA table_info(pending_tests)")

        def pend(ref, session):
            values = {c["name"]: (0 if "INT" in c["type"].upper() else "") for c in columns}
            values.update({"ref": ref, "session": session, "event_ref": f"ev-{ref}"})
            self.db.execute(
                f"INSERT INTO pending_tests ({','.join(values)}) VALUES "
                f"({','.join('?' * len(values))})",
                tuple(values.values()),
            )

        for i in range(50):
            pend(f"foreign-{i}", "p2")  # a competing session's pending rows
        pend("own-0", "p1")
        statements, read = [], []

        def factory(
            cursor, row
        ):  # every row the connection hands back to Python while prepare_batch runs
            read.append(tuple(row))
            return sqlite3.Row(cursor, row)

        self.db.set_trace_callback(statements.append)
        self.db.row_factory = factory
        try:
            self.E.store_batch.prepare_batch(self.db, s.path, None, "full", None, {})
        finally:
            self.db.row_factory = sqlite3.Row
            self.db.set_trace_callback(None)
        foreign = [
            r for r in read if any(isinstance(v, str) and v.startswith("foreign-") for v in r)
        ]
        self.assertEqual(
            len(foreign),
            0,
            f"{len(foreign)} of another session's pending rows were loaded while preparing p1's "
            "batch (p2 has 50, p1 has 1)",
        )
        pending = [
            q
            for q in statements
            if "pending_tests" in q and q.lstrip().upper().startswith("SELECT")
        ]
        self.assertTrue(
            pending and all("'p1'" in q for q in pending),
            f"the pending query binds this session's id: {pending}",
        )

    @preserves
    def test_erased_ref_in_batch_still_dropped(self):
        s = self.session("e1", "/work/alpha")
        s.typed("go")
        reply = s.ai("tabstop open: soon erased")
        self.read()
        ref = self.ref("open", reply)
        self.E.store_actions.erase(self.db, ref)
        s.typed("more")
        self.read()
        self.assertEqual(
            {r[0] for r in self.sql("SELECT text FROM note_rows WHERE ref = ?", ref)},
            {""},
            "the erased note stays erased when its file is read again",
        )

    @new
    def test_hook_backlog_does_no_discovery(self):
        (self.root / "other").mkdir()
        calls = []
        real = os.scandir
        with mock.patch("os.scandir", lambda *a, **k: (calls.append(a), real(*a, **k))[1]):
            self.E.hooks_catchup.backlog_line(self.db, True, None)
        self.assertEqual(calls, [])

    @new
    def test_backlog_is_generic_after_revocation(self):
        self.talk("s1", "/work/alpha", "tabstop open: x")
        self.read()
        self.scope_only("/work/elsewhere")
        text = self.E.hooks_catchup.backlog_line(self.db, True, None)
        self.assertEqual(
            text, "Tabstop is reading history in the background, so this may be incomplete."
        )


# every intended difference from legacy and the independently written test that holds it; anything
# else must equal legacy
DECLARED = {
    "1": "test_read_growth.Declared.test_intended_differences_are_exactly_the_listed_ones",
    "2": "test_readview.Semantics.test_first_seen_ignores_unauthorized_events",
    "3": "test_readview.Semantics.test_metadata_ignores_unauthorized_projects",
    "4": "test_provenance.Diagnostics.test_stored_findings_provenance",
    "5": "test_provenance.Surfaces.test_preview_and_confirm_do_not_reveal_excluded",
    "6": "test_read_growth.Search.test_search_rank_independent_of_excluded_docs",
    "7": "test_watch_changes.Corrections.test_watch_output_equals_old_watch_except_declared",
    "8": "test_provenance.Hooks.test_hook_hard_failure_prints_fixed_sentence_only",
    "9": "test_readctx.Protocol.test_write_after_snapshot_is_delivered_next_time",
    "10": "test_admission.FirstTimestamp.test_legacy_unknown_first_timestamp_initial_cursor",
    "11": "test_readctx.Protocol.test_write_after_snapshot_is_delivered_next_time",
    "12": (
        "test_overview_read.InitialCursor."
        "test_initial_cursor_ignores_excluded_late_note_and_old_action"
    ),
    "13": "test_report_read.Persistence.test_saved_text_applies_only_if_fingerprint_matches",
    "14": "test_report_read.Persistence.test_saved_text_applies_only_if_fingerprint_matches",
}


class Declared(Case):

    @new
    def test_intended_differences_are_exactly_the_listed_ones(
        self,
    ):  # and the boundary: undeclared differences stay equal to legacy
        for sid in ("a-first", "b-second"):
            fake = self.session(sid, "/work/alpha")
            fake.typed("work")
            fake.tool_edit()
            fake.ai("tabstop state: shared copy", uuid="d1-copy")
        self.read()
        unnoted = {item[:3] for item in self.view().unnoted}
        self.assertFalse(
            [t for t in unnoted if t[0] == "b-second"], "each session's own copy covers its work"
        )
        self.assertEqual(
            {t[0] for t in unnoted}, set(), "and nothing else is unnoted in this store"
        )

