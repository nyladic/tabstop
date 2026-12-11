"""T06-04 whole-turn privacy, commit races and source admission.

The frozen design supplies the zero-row expectations. Ignore configuration and the
pre-existing project registry necessarily retain the owner's configured folder names.
They are not turn data or diagnostics, so name checks compare with that baseline.
"""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import builtins
import os
import sqlite3
import threading
from pathlib import Path
from unittest import mock

from attributionlib import AttributionCase
from readlib import NOW, new

GONE = dict.fromkeys(
    ("note_rows", "note_attribution", "note_projects", "note_turns", "turn_evidence", "event_rows"),
    0,
)
CASES = (
    ("T06-04-C01", "mixed", "destination"),
    ("T06-04-C02", "mixed", "route"),
    ("T06-04-C03", "mixed", "read"),
    ("T06-04-C04", "mixed", "clean_before"),
    ("T06-04-C05", "mixed", "tag"),
    ("T06-04-C06", "literal", "tool_input"),
    ("T06-04-C07", "literal", "tool_output"),
    ("T06-04-C08", "literal", "assistant_text"),
    ("T06-04-C09", "literal", "symlink_parent"),
    ("T06-04-C10", "literal", "codex_agent_message"),
    ("T06-04-C11", "literal", "sibling_prefix"),
    ("T06-04-C12", "literal", "disabled_scope"),
    ("T06-04-C13", "runtime", "variables"),
    ("T06-04-C14", "runtime", "documentation"),
    ("T06-04-C15", "race", "before_commit"),
    ("T06-04-C16", "race", "inside_commit"),
    ("T06-04-C17", "race", "revocation"),
    ("T06-04-C18", "race", "unignore"),
    ("T06-04-C19", "race", "diagnostics"),
    ("T06-04-C20", "admission", "codex_denied"),
    ("T06-04-C21", "admission", "claude_denied"),
    ("T06-04-C22", "admission", "codex_allowed"),
    ("T06-04-C23", "admission", "claude_disabled_destination"),
)


class PrivacyCase(AttributionCase):
    def setup_case(self, ident, source="claude"):
        # A fresh store per row avoids cross-case erasure and search side effects.
        self.db.close()
        self.db_path = self.dir / f"{ident}-{source}" / "tabstop.db"
        os.environ["TABSTOP_DB"] = str(self.db_path)
        self.db = self.E.store_connection.connect(self.db_path)
        self.E.store_scope.remove_scope(self.db, None)  # only the folders below are turned on
        for alias in ("cedar", "birch", "tabstop"):
            path = self.paths[alias]
            self.E.store_scope.add_scope(self.db, path)
            self.db.execute(
                "INSERT INTO project_paths VALUES (?, ?)",
                (path, self.E.projects.project_id(path)),
            )
        self.E.ingest_codex.register_home(self.db, str(self.cxhome))
        self.begin(int(ident[-2:]), {"source": source})
        link = Path(self.paths["cedar"]) / "link"
        if not link.exists():
            link.symlink_to(Path(self.paths["birch"]) / "billing")

    def write_turn(self, target="cedar", text="Billing export works", finish=True):
        if self.source == "codex":
            records = [
                ("CX_USER", "fix"),
                ("CX_PATCH", "protocol", {"{" + target + "}/main.go": "update"}, True),
                ("CX_AGENT", "tabstop now: " + text),
            ]
            if finish:
                records.append(("CX_DONE",))
        else:
            records = [
                ("U", "fix"),
                ("TOOL", "edit", "Edit", {"file_path": "{" + target + "}/main.go"}),
                ("RESULT", "edit", "ok", False),
                ("ASSIST", "tabstop now: " + text),
            ]
            if finish:
                records.append(("U", "next"))
        for record in records:
            self.append(record)

    def ignore_target(self, target="{birch}"):
        self.E.store_scope.ignore(self.db, self.expand(target), NOW)

    def assert_absent(self, *needles):
        tables = self.rows("SELECT name FROM sqlite_master WHERE type = 'table'")
        cells = []
        for (table,) in tables:
            cells.extend(str(cell) for row in self.rows(f'SELECT * FROM "{table}"') for cell in row)
        contents = "\n".join(cells)
        for needle in needles:
            self.assertNotIn(needle, contents)
        # Includes SQLite, WAL, diagnostics, logs and hook output, without scanning transcripts.
        for path in self.db_path.parent.rglob("*"):
            if path.is_file():
                for needle in needles:
                    self.assertNotIn(needle.encode(), path.read_bytes(), str(path))

    def assert_suppressed(self, clean=False):
        self.counts(
            {
                **GONE,
                **(
                    {
                        "note_rows": 1,
                        "note_attribution": 1,
                        "note_projects": 1,
                        "note_turns": 1,
                        "turn_evidence": 1,
                        "event_rows": 2,
                    }
                    if clean
                    else {}
                ),
            }
        )
        states = self.rows(
            "SELECT start_project, state FROM attribution_turns WHERE session = ? ORDER BY turn",
            (self.sid,),
        )
        pid = self.E.projects.project_id(self.paths["cedar"])
        self.assertEqual(states, ([(pid, "settled")] if clean else []) + [(pid, "suppressed")])
        self.assert_absent("Billing export works")
        self.assertEqual(
            self.rows("SELECT rowid FROM events_search WHERE events_search MATCH 'Billing'"), []
        )
        self.assertEqual(
            self.rows("SELECT detail FROM problems WHERE session = ?", (self.sid,)), []
        )
        card = self.E.render_card.card(self.db, pid, NOW)
        self.assertNotIn("Billing export works", card)
        self.assertNotIn("birch", card)

    def association(self):
        return [
            (self.aliases[p], why)
            for p, why in self.rows(
                "SELECT project, provenance FROM note_projects WHERE session = ?", (self.sid,)
            )
        ]


@new
class Privacy(PrivacyCase):
    def test_ignored_mixed_turn(self):
        for ident, group, variant in CASES:
            if group != "mixed":
                continue
            with self.subTest(ident):
                self.setup_case(ident)
                self.ignore_target("{cedar}/link" if variant == "route" else "{birch}")
                if variant == "clean_before":
                    self.write_turn(text="Cedar checks pass", finish=False)
                self.append(("U", "mixed"))
                self.append(("TOOL", "k", "Edit", {"file_path": "{cedar}/main.go"}))
                self.append(("RESULT", "k", "ok", False))
                if variant != "tag":
                    path = (
                        "{cedar}/link/export.py"
                        if variant in ("destination", "route")
                        else "{birch}/billing/export.py"
                    )
                    self.append(("TOOL", "h", "Read", {"file_path": path}))
                self.append(
                    (
                        "ASSIST",
                        "tabstop now"
                        + (" [birch]" if variant == "tag" else "")
                        + ": Billing export works",
                    )
                )
                self.append(("U", "next"))
                self.ingest()
                self.assert_suppressed(variant == "clean_before")

    def literal_turn(self, variant, needle):
        if self.source == "codex":
            self.write_turn(text="Billing export works " + needle)
            return
        self.append(("U", "Inspect " + needle if variant == "sibling_prefix" else "fix"))
        target = "{tabstop}/src/core.py" if variant == "disabled_scope" else "{cedar}/main.go"
        self.append(("TOOL", "k", "Edit", {"file_path": target}))
        if variant == "tool_input":
            self.append(("TOOL", "g", "Grep", {"pattern": "x", "path": needle}))
        if variant in ("tool_output", "symlink_parent"):
            self.append(("RESULT", "k", "output " + needle, False))
        text = "tabstop now: Billing export works"
        if variant in ("assistant_text", "disabled_scope"):
            text += " " + needle
        self.append(("ASSIST", text))
        self.append(("U", "next"))

    def test_excluded_literal(self):
        for ident, group, variant in CASES:
            if group != "literal":
                continue
            for reverse in [False, True] if variant == "symlink_parent" else [False]:
                with self.subTest(ident, reverse=reverse):
                    source = "codex" if variant == "codex_agent_message" else "claude"
                    self.setup_case(ident + ("-29" if reverse else ""), source)
                    needle = self.paths["birch"]
                    ignored = needle
                    if variant == "symlink_parent":
                        link = self.dir / "linked-work"
                        if not link.exists():
                            link.symlink_to(self.dir / "work")
                        ignored = str(link / "birch")
                        if reverse:  # the turn shows the spelling it was ignored by
                            needle = ignored
                    if variant == "sibling_prefix":
                        needle += "-docs"
                    if variant == "disabled_scope":
                        self.E.store_scope.remove_scope(self.db, self.paths["tabstop"])
                        needle = self.paths["tabstop"]
                    else:
                        self.E.store_scope.ignore(self.db, ignored, NOW)
                    self.literal_turn(variant, needle)
                    self.ingest()
                    if variant == "disabled_scope":
                        self.counts({"note_rows": 1, "note_projects": 1})
                        self.assertEqual(self.association(), [("cedar", "start_folder")])
                    else:
                        self.assert_suppressed()
                        if variant == "sibling_prefix":
                            self.assert_absent(needle)

    def test_excluded_runtime_variable(self):
        for ident, group, variant in CASES:
            if group != "runtime":
                continue
            with self.subTest(ident):
                if variant == "documentation":
                    text = (Path(__file__).resolve().parents[1] / "docs/privacy.md").read_text()
                    section = text.split("## Project attribution\n", 1)[-1].split("\n## ", 1)[0]
                    self.assertIn("## Project attribution\n", text)
                    self.assertIn("variables", section)
                    self.assertIn("not recorded", section)
                    continue
                self.setup_case(ident)
                self.ignore_target()
                self.write_turn(text="Cedar checks pass", finish=False)
                self.append(
                    (
                        "TOOL",
                        "v",
                        "Bash",
                        {"command": 'P=/work/bir; cat "${P}ch/billing/export.py"'},
                    )
                )
                self.append(("RESULT", "v", "ok", False))
                self.append(("U", "next"))
                self.ingest()
                self.counts({"note_rows": 1})

    def test_every_record_string_and_late_evidence(self):
        for number, variant in enumerate(
            ("thinking", "tool_name", "late_result", "codex_output"), 30
        ):
            with self.subTest(variant):
                self.setup_case(
                    f"{variant}-{number}", "codex" if variant == "codex_output" else "claude"
                )
                self.ignore_target()
                if variant == "codex_output":
                    self.append(("CX_USER", "fix"))
                    self.append(("CX_CMD", "protocol", ["echo", self.paths["birch"]], "{cedar}", 0))
                    self.append(("CX_AGENT", "tabstop now: Billing export works"))
                    self.append(("CX_DONE",))
                else:
                    self.write_turn(finish=False)
                    if variant == "late_result":
                        self.E.store_reader.read_batch(
                            self.db, self.path, NOW, state={"complete": True}
                        )
                        self.counts({"note_rows": 1})
                        self.append(("RESULT", "edit", self.paths["birch"], False))
                    else:
                        block = {"type": "thinking", "thinking": self.paths["birch"]}
                        if variant == "tool_name":
                            block = {
                                "type": "tool_use",
                                "id": "z",
                                "name": self.paths["birch"],
                                "input": {},
                            }
                        self.fake._append({"type": "assistant", "message": {"content": [block]}})
                    self.append(("U", "next"))
                self.ingest()
                self.assert_suppressed()


@new
class Commit(PrivacyCase):
    def race(self, variant):
        from tabstop.store import batch, codex_store

        target = codex_store if self.source == "codex" else self.E.store_reader
        function = "commit" if self.source == "codex" else "commit_batch"
        if variant == "inside_commit":
            target = codex_store if self.source == "codex" else batch
            function = "store_scan"
        original = getattr(target, function)
        started = threading.Event()
        errors = []
        threads = []

        def ignore_other():
            other = sqlite3.connect(self.db_path, isolation_level=None, timeout=10)
            other.row_factory = sqlite3.Row
            other.execute("PRAGMA secure_delete = ON")
            other.set_trace_callback(
                lambda sql: started.set() if sql == "BEGIN IMMEDIATE" else None
            )
            try:
                self.E.store_scope.ignore(other, self.paths["birch"], NOW)
            except BaseException as error:
                errors.append(error)
            finally:
                other.close()

        def changed(*args, **kwargs):
            if not started.is_set():
                if variant == "inside_commit":
                    thread = threading.Thread(target=ignore_other)
                    threads.append(thread)
                    thread.start()
                    self.assertTrue(started.wait(5))
                else:
                    ignore_other()
            return original(*args, **kwargs)

        with mock.patch.object(target, function, side_effect=changed):
            self.ingest()
        for thread in threads:
            thread.join(10)
            self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])

    def test_ignore_at_commit(self):
        for ident, group, variant in CASES:
            if group != "race":
                continue
            for source in ("claude", "codex"):
                with self.subTest(ident, source=source):
                    self.setup_case(ident, source)
                    if variant == "revocation":
                        self.write_turn(text="Cedar checks pass", finish=source == "codex")
                    # a Claude turn needs no next prompt to be stored, while nothing is ignored
                    self.write_turn("birch", finish=source == "codex" or variant == "unignore")
                    if variant == "revocation":
                        self.ingest()
                        self.counts({"note_rows": 2})
                        self.ignore_target()
                        self.counts({"note_rows": 1, "turn_evidence": 1, "attribution_turns": 1})
                        self.assert_absent("Billing export works")
                    elif variant == "unignore":
                        self.ignore_target()
                        self.ingest()
                        self.assert_suppressed()
                        self.db.execute("DELETE FROM ignored")
                        self.ingest()
                        self.ingest()
                        self.counts({"note_rows": 1, "note_projects": 1})
                        self.assertEqual(self.association(), [("birch", "path")])
                    else:
                        self.race(variant)
                        self.ingest()
                        self.counts(GONE)
                        self.assert_absent("Billing export works")
                        self.assertEqual(self.rows("SELECT detail FROM problems"), [])
                        for table in ("event_rows", "note_rows", "turn_evidence", "problems"):
                            self.assertNotIn("birch", str(self.rows(f"SELECT * FROM {table}")))


@new
class Admission(PrivacyCase):
    def test_source_admission(self):
        for ident, group, variant in CASES:
            if group != "admission":
                continue
            with self.subTest(ident):
                source = "codex" if variant.startswith("codex") else "claude"
                self.setup_case(ident, source)
                denied = variant.endswith("denied")
                if denied:
                    self.E.store_scope.remove_scope(self.db, self.paths["cedar"])
                if variant == "claude_disabled_destination":
                    self.E.store_scope.remove_scope(self.db, self.paths["birch"])
                self.write_turn("birch")
                opened = []
                real_open, real_os_open = builtins.open, os.open

                def record_open(path, *args, opened=opened, real_open=real_open, **kwargs):
                    opened.append(str(path))
                    return real_open(path, *args, **kwargs)

                def record_os_open(path, *args, opened=opened, real=real_os_open, **kwargs):
                    opened.append(str(path))
                    return real(path, *args, **kwargs)

                with (
                    mock.patch("builtins.open", side_effect=record_open),
                    mock.patch("os.open", side_effect=record_os_open),
                ):
                    self.E.store_reader.read_file(self.db, self.path, NOW)
                self.assertEqual(str(self.path) in opened, not denied)
                if denied:
                    self.counts(GONE)
                    self.assertEqual(self.rows("SELECT detail FROM problems"), [])
                else:
                    self.counts({"note_rows": 1, "note_projects": 1})
                    self.assertEqual(
                        self.association(),
                        [("cedar", "start_folder")] if source == "claude" else [("birch", "path")],
                    )
