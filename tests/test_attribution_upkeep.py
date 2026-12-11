"""T06 what keeps a note's filing right after it is made: a later ignore, a rewrite, a turn
read in pieces, and a store that has not been upgraded."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import contextlib
import io
import sqlite3
from unittest import mock

from readlib import NOW, new
from tabstop.store import connection, replay, scope
from tabstop.store.errors import Outdated
from test_attribution_privacy import PrivacyCase
from test_attribution_replay import BEFORE, Old


@new
class IgnoredLater(PrivacyCase):
    def test_a_turn_that_only_a_tool_showed_is_removed(self):
        for source, name in (("claude", "T06-04-C01"), ("claude", "T06-04-C02")):
            private = self.dir / "private"
            private.mkdir(exist_ok=True)
            self.setup_case(name, source)
            self.append(("U", "first"))
            self.append(("ASSIST", "tabstop now: Kestrel is done"))
            self.append(("U", "second"))
            # a tool Tabstop reads no paths from, so nothing stored says what it touched
            shown = f"{private}/file" if name.endswith("1") else "nothing"
            self.append(("TOOL", "w", "Odd", {"query": f"look in {shown}"}))
            told = f"{private}/file" if name.endswith("2") else "nothing"
            self.append(("RESULT", "w", told, False))
            self.append(("ASSIST", "tabstop now: Quokka is done"))
            self.append(("U", "third"))
            self.ingest()
            self.assertEqual(len(self.rows("SELECT 1 FROM note_rows")), 2)
            scope.ignore(self.db, str(private), NOW)
            self.assertEqual(self.rows("SELECT text FROM note_rows"), [("Kestrel is done",)], name)
            found = "SELECT COUNT(*) FROM events_search WHERE events_search MATCH 'quokka'"
            self.assertEqual(self.rows(found), [(0,)])
            self.ingest()  # and it does not come back
            self.assertEqual(len(self.rows("SELECT 1 FROM note_rows")), 1)

    def test_a_transcript_that_is_off_is_not_opened(self):
        self.setup_case("T06-04-C03")
        self.write_turn()
        self.ingest()
        self.E.store_scope.remove_scope(self.db, self.paths["cedar"])
        with mock.patch("tabstop.store.privacy.named_in") as opened:
            self.ignore_target()
        opened.assert_not_called()


@new
class Replayed(Old):
    def test_a_replayed_turn_is_removed_when_its_project_is_ignored(self):
        self.old_note()
        self.commit("birch", BEFORE)
        _, token = self.preview()
        replay.apply(self.db, token)
        self.assertEqual(self.filed(), [("birch", "path")])
        self.path.unlink()  # Claude Code deletes old conversations, so only the store can tell
        scope.ignore(self.db, self.paths["birch"], NOW)
        self.assertEqual(self.rows("SELECT * FROM note_rows"), [])


@new
class Rewritten(Old):
    def test_a_rewritten_codex_turn_is_filed_by_what_it_says_now(self):
        self.begin(1, {"source": "codex"})
        self.append(("CX_USER", "go"))
        self.append(("CX_PATCH", "protocol", {"{birch}/billing/export.py": "update"}, True))
        self.append(("CX_AGENT", "tabstop now: Export works"))
        self.append(("CX_DONE",))
        self.ingest()
        self.assertEqual(self.filed(), [("birch", "path")])
        data = self.path.read_bytes()
        self.path.write_bytes(data.replace(b"/work/birch/", b"/work/tabstop/") + b"\n")
        self.ingest()
        self.assertEqual(self.filed(), [("tabstop", "path")])


@new
class Moved(PrivacyCase):
    """A transcript written again with more lines in it, so every line is at another offset."""

    def three(self, name, shown="{private}", said="", source="claude"):
        self.private = self.dir / "private"
        self.private.mkdir(exist_ok=True)
        self.setup_case(name, source)
        if source == "codex":
            for word in ("Kestrel", "Quokka", "Heron"):
                self.append(("CX_USER", f"go {word}"))
                path = f"{self.private}/x" if word == "Quokka" and shown else "{cedar}/x"
                self.append(("CX_PATCH", "protocol", {path: "update"}, True))
                self.append(("CX_AGENT", f"tabstop now: {word} is done"))
                self.append(("CX_DONE",))
            self.ingest()
            self.assertEqual(self.kept(), ["Heron", "Kestrel", "Quokka"])
            return
        self.append(("U", "first"))
        self.append(("ASSIST", "tabstop now: Kestrel is done"))
        self.append(("U", "second"))
        shown = shown.replace("{private}", f"{self.private}/file")
        self.append(("TOOL", "w", "Odd", {"query": shown}))
        self.append(("RESULT", "w", "ok", False))
        said = said.replace("{private}", f"{self.private}/x")
        self.append(("ASSIST", "tabstop now: Quokka is done" + said))
        self.append(("U", "third"))
        self.append(("ASSIST", "tabstop now: Heron is done"))
        self.append(("U", "fourth"))
        self.ingest()
        self.assertEqual(self.kept(), ["Heron", "Kestrel", "Quokka"])

    def pad(self, lines=40):
        pad = b'{"type":"summary","summary":"padding"}\n' * lines
        data = self.path.read_bytes()
        first = data.index(b"\n") + 1 if self.source == "codex" else 0  # its first line says what
        self.path.write_bytes(data[:first] + pad + data[first:])  # it is

    def kept(self):
        rows = self.rows("SELECT text FROM note_rows ORDER BY text")
        return [text.split()[0] for (text,) in rows]

    def ignored(self, gone=("quokka",)):
        scope.ignore(self.db, str(self.private), NOW)
        self.assertEqual(self.kept(), ["Heron", "Kestrel"])
        for word in gone:
            found = f"SELECT COUNT(*) FROM events_search WHERE events_search MATCH '{word}'"
            self.assertEqual(self.rows(found), [(0,)])
        self.ingest()  # and it does not come back
        self.assertEqual(self.kept(), ["Heron", "Kestrel"])

    def test_a_turn_that_moved_is_removed(self):
        for name, lines, source in (
            ("T06-04-C01", 3, "claude"),
            ("T06-04-C02", 400, "claude"),
            ("T06-04-C09", 3, "codex"),
        ):
            self.three(name, source=source)
            self.pad(lines)
            self.ingest()
            self.ignored()

    def test_a_turn_that_moved_and_was_not_read_again_yet_is_removed(self):
        for name, lines in (("T06-04-C03", 3), ("T06-04-C04", 400)):
            self.three(name)
            self.pad(lines)
            self.ignored()
        self.three("T06-04-C11", source="codex")
        self.pad(400)
        scope.ignore(self.db, str(self.private), NOW)
        self.assertNotIn("Quokka", self.kept())
        self.ingest()
        self.assertEqual(self.kept(), ["Heron", "Kestrel"])

    def test_a_moved_turn_is_removed_after_its_transcript_is_deleted(self):
        self.three("T06-04-C05", "nothing", " in {private}")
        self.pad()
        self.ingest()
        self.path.unlink()
        self.ignored()

    def test_lines_a_rewrite_took_out_are_removed_by_what_they_say(self):
        self.three("T06-04-C06", "nothing", " in {private}")
        lines = self.path.read_bytes().splitlines(keepends=True)
        at = [n for n, line in enumerate(lines) if b'"second"' in line or b'"third"' in line]
        self.path.write_bytes(b"".join([*lines[: at[0]], *lines[at[1] :]]))
        self.ingest()
        self.assertEqual(self.kept(), ["Heron", "Kestrel", "Quokka"], "the first text stands")
        when = dict(self.rows("SELECT text, at FROM event_rows"))
        for name, at in (("in it", "Quokka"), ("after it", "Heron")):
            said = next(when[text] for text in when if at in text)
            self.db.execute(
                "INSERT INTO agent_commits VALUES (?, ?, 'r', ?)", (self.path.stem, name, said)
            )
        self.ignored()
        self.assertEqual(self.rows("SELECT sha FROM agent_commits"), [("after it",)])

    def test_a_turn_a_rewrite_made_private_is_removed(self):
        self.three("T06-04-C07", "nothing")
        scope.ignore(self.db, str(self.private), NOW)
        self.assertEqual(len(self.kept()), 3)
        data = self.path.read_bytes()
        told = data.replace(b'"query": "nothing"', f'"query": "{self.private}"'.encode())
        self.assertNotEqual(told, data, "precondition: the turn now names the folder")
        self.path.write_bytes(told)
        self.pad()
        self.ingest()
        self.assertEqual(self.kept(), ["Heron", "Kestrel"])

    def test_a_rewrite_while_a_folder_stops_being_ignored(self):
        self.three("T06-04-C08", "nothing")
        other = self.dir / "other"
        other.mkdir()
        scope.ignore(self.db, str(other), NOW)
        self.append(("ASSIST", f"tabstop now: Wren is in {other}"))
        self.append(("U", "fifth"))
        self.ingest()
        self.pad()
        self.db.execute("DELETE FROM ignored")
        self.ingest()
        self.assertEqual(len(self.kept()), 4)
        offsets = dict(self.rows("SELECT ref, byte FROM event_rows"))
        data = self.path.read_bytes()
        for ref, byte in offsets.items():
            self.assertIn(ref.encode(), data[byte:].split(b"\n", 1)[0])


@new
class FiledElsewhere(Old):
    """A note filed under a project none of whose own sessions has been read."""

    def setUp(self):
        super().setUp()
        self.begin(1, {"source": "claude"})
        self.append(("U", "go"))
        self.append(("TOOL", "c1", "Edit", {"file_path": "{birch}/billing/export.py"}))
        self.append(("RESULT", "c1", "ok", False))
        self.append(("ASSIST", "tabstop now: Export works"))
        self.append(("U", "next"))
        self.ingest()
        self.assertEqual(self.filed(), [("birch", "path")])
        events = {self.aliases[p] for (p,) in self.rows("SELECT DISTINCT project FROM event_rows")}
        self.assertEqual(events, {"cedar"}, "precondition: no session ran in birch")

    def screen(self, *args):
        from tabstop.cli.main import main

        told = io.StringIO()
        with (
            contextlib.redirect_stdout(told),
            contextlib.redirect_stderr(io.StringIO()),
            mock.patch("sys.argv", ["tabstop", *args]),
            contextlib.suppress(SystemExit),
        ):
            main()
        return told.getvalue()

    def test_every_screen_shows_it(self):
        self.assertIn("Export works.", self.screen("status", "birch"))
        self.assertNotIn("Export works", self.screen("status", "cedar"))
        self.assertIn("Export works", self.screen("status", "birch", "--json"))
        self.assertRegex(self.screen("search", "Export"), "birch")
        self.assertIn("birch", self.screen("--all"))
        ref = self.rows("SELECT ref FROM note_rows")[0][0]
        self.assertIn("Export works.", self.screen("show", ref))

    def test_the_start_card_shows_it(self):
        from tabstop.hooks import session

        card = session.session_context(self.db, self.paths["birch"], "new")
        self.assertIn("Export works", card)
        with mock.patch("tabstop.core.projects.is_throwaway", return_value=False):
            other = session.session_context(self.db, self.paths["cedar"], "new")
        self.assertNotIn("Export works", other)
        self.assertIn("Other projects are birch.", other)

    def test_it_is_not_shown_once_the_folder_it_was_written_in_is_off(self):
        self.E.store_scope.remove_scope(self.db, self.paths["cedar"])
        self.assertNotIn("Export works", self.screen("status", "birch"))


@new
class ReadInPieces(Old):
    def test_a_turn_split_over_batches_is_filed_by_all_of_it(self):
        self.begin(1, {"source": "claude"})
        self.append(("U", "go"))
        self.append(("TOOL", "c1", "Edit", {"file_path": "{birch}/billing/export.py"}))
        self.append(("RESULT", "c1", "ok", False))
        for number in range(30):
            self.append(("ASSIST", f"step {number} " + "x" * 200))
        self.append(("ASSIST", "tabstop now: Export works"))
        self.append(("U", "next"))
        commits = []
        from tabstop.store import batch, reader

        real = batch.commit_batch

        def counted(*args, **kwargs):
            commits.append(1)
            return real(*args, **kwargs)

        with (
            mock.patch.object(batch, "BATCH_BYTES", 900),
            mock.patch.object(reader, "commit_batch", counted),
        ):
            self.ingest()
        self.assertGreater(len(commits), 3, "precondition: the turn was read in pieces")
        self.assertEqual(self.filed(), [("birch", "path")])
        self.assertEqual(len(self.rows("SELECT * FROM note_rows")), 1)


@new
class OlderStore(Old):
    def test_a_read_only_call_asks_for_the_upgrade(self):
        self.old_note()
        raw = sqlite3.connect(self.db_path)
        raw.execute("PRAGMA user_version = 17")
        raw.close()
        with self.assertRaises(Outdated):
            connection.read_only(self.db_path)

    def test_a_read_finds_notes_to_file_again_without_reading_the_rest(self):
        plan = " ".join(
            row[3]
            for row in self.db.execute(
                "EXPLAIN QUERY PLAN SELECT 1 FROM note_attribution WHERE state = 'unresolved'"
            )
        )
        self.assertIn("note_attribution_unresolved", plan)
