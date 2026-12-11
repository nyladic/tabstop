"""T06-06 older notes are filed by what their turns worked on, only when asked and all at once."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import os
import subprocess
from unittest import mock

from attributionlib import AttributionCase
from readlib import new
from tabstop.cli.commands import attribution as command
from tabstop.store import connection, replay, scope

BEFORE, AFTER = "2020-01-01T00:00:00+0000", "2040-01-01T00:00:00+0000"


class Old(AttributionCase):
    """A note written in a cedar session that edited a birch file, filed under cedar by 0.5."""

    def old_note(
        self, line="tabstop decided: Birch exports as CSV", path="{birch}/billing/export.py"
    ):
        self.begin(1, {"source": "claude"})
        self.append(("U", "go"))
        if path:
            self.append(("TOOL", "c1", "Edit", {"file_path": path}))
            self.append(("RESULT", "c1", "ok", False))
        self.append(("ASSIST", line))
        self.append(("U", "next"))
        self.ingest()
        cedar = self.pid("cedar")
        for project, alias in self.aliases.items():  # each has been worked in before
            self.db.execute(
                "INSERT OR IGNORE INTO project_paths VALUES (?, ?)", (self.paths[alias], project)
            )
        # as schema 17 left it: no turn, no evidence, and the project the session ran in
        for table in ("note_turns", "turn_evidence", "attribution_turns", "note_projects"):
            self.db.execute(f"DELETE FROM {table}")
        self.db.execute("DELETE FROM problems")
        self.db.execute("UPDATE note_attribution SET state = 'legacy', cross_project = 0")
        self.db.execute(
            "INSERT INTO note_projects SELECT session, event_ref, position, ?, 'legacy' "
            "FROM note_attribution",
            (cedar,),
        )
        return self.rows("SELECT ref FROM note_rows")[0][0]

    def pid(self, alias):
        return next(project for project, name in self.aliases.items() if name == alias)

    def commit(self, alias, when):
        env = {**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
        git = ["git", "-C", self.paths[alias], "-c", "user.name=t", "-c", "user.email=t@t.t"]
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "files"], check=True, env=env)

    def preview(self):
        db = connection.read_only(self.db_path)
        self.addCleanup(db.close)
        found, token = replay.preview(db)
        self.shown = command.lines(db, found)
        db.close()
        return found, token

    def filed(self):
        return [
            (self.aliases[project], why)
            for project, why in self.rows(
                "SELECT project, provenance FROM note_projects ORDER BY project"
            )
        ]

    def everything(self):
        return list(self.db.iterdump())

    def refused(self, token):
        before = self.everything()
        with self.assertRaisesRegex(ValueError, "out of date"):
            replay.apply(self.db, token)
        self.assertEqual(self.everything(), before)


@new
class Preview(Old):
    def test_a_preview_changes_nothing_and_says_what_it_would_do(self):
        ref = self.old_note()
        self.commit("birch", BEFORE)
        before = self.everything(), self.db_path.read_bytes()
        found, token = self.preview()
        self.assertEqual((self.everything(), self.db_path.read_bytes()), before)
        self.assertEqual(
            [(o.ref, o.status, o.provenance) for o in found], [(ref, "proposed", "path")]
        )
        self.assertEqual(
            self.shown,
            [
                f"{ref}  cedar -> birch, by the files its turn worked on",
                "0 unchanged, 1 proposed, 0 missing, 0 excluded, 0 unresolved",
            ],
        )
        staged = replay.staged_path(self.db, token)
        self.assertEqual(staged.stat().st_mode & 0o777, 0o600)
        for private in (self.paths["birch"], "CSV"):
            self.assertNotIn(private, staged.read_text())

    def test_an_ignored_project_is_never_named(self):
        self.old_note()
        self.commit("birch", BEFORE)
        self.db.execute(  # ignored by a store that could not yet remove the turn
            "INSERT INTO ignored (path, at) VALUES (?, '')", (self.paths["birch"],)
        )
        found, _ = self.preview()
        self.assertEqual([o.status for o in found], ["excluded"])
        self.assertNotIn("birch", "\n".join(self.shown))

    def test_a_folder_that_is_off_is_not_opened(self):
        self.old_note()
        self.E.store_scope.remove_scope(self.db, self.paths["cedar"])
        with mock.patch.object(replay, "source_file", side_effect=AssertionError("opened")):
            found, _ = self.preview()
        self.assertEqual([o.status for o in found], ["excluded"])


@new
class History(Old):
    def outcome(self):
        found, token = self.preview()
        replay.apply(self.db, token)
        return found[0], self.filed(), self.rows("SELECT state FROM note_attribution")[0][0]

    def test_a_path_tracked_before_the_turn_counts(self):
        self.old_note()
        self.commit("birch", BEFORE)
        self.assertEqual(self.outcome()[1:], ([("birch", "path")], "resolved"))
        self.counts({"note_turns": 1, "turn_evidence": 1})

    def test_a_path_not_shown_to_be_older_leaves_the_note_alone(self):
        for case in ("later", "same moment", "no commit", "no repository", "no time"):
            with self.subTest(case):
                for table in ("note_rows", "event_rows", "sources"):
                    self.db.execute(f"DELETE FROM {table}")
                self.tearDownRepo()
                if case == "no time":
                    self.commit("birch", BEFORE)
                self.old_note()
                turn = self.rows("SELECT at FROM event_rows ORDER BY byte")[0][0]
                if case in ("later", "same moment"):
                    self.commit("birch", AFTER if case == "later" else turn)
                if case == "no repository":
                    subprocess.run(["rm", "-rf", self.paths["birch"] + "/.git"], check=True)
                scan = replay.Replay.turns

                def timeless(look, path, tool, scan=scan, case=case):
                    turns = scan(look, path, tool)
                    for one in turns:
                        one.at = "" if case == "no time" else one.at
                    return turns

                with mock.patch.object(replay.Replay, "turns", timeless):
                    found, filed, state = self.outcome()
                self.assertEqual((filed, state), ([("cedar", "legacy")], "legacy"))
                self.assertEqual(found.reason, replay.NO_HISTORY)

    def tearDownRepo(self):
        root = self.paths["birch"]
        subprocess.run(["rm", "-rf", root + "/.git"], check=True)
        subprocess.run(["git", "init", "-q", root], check=True)
        self.path = None
        for file in self.root.rglob("*.jsonl"):
            file.unlink()

    def test_a_tag_needs_no_history(self):
        self.old_note("tabstop decided [tabstop]: Birch exports as CSV")
        self.assertEqual(self.outcome()[1:], ([("tabstop", "tag")], "resolved"))

    def test_a_bad_tag_never_falls_back(self):
        self.old_note("tabstop decided [nosuch]: Birch exports as CSV")
        self.commit("birch", BEFORE)
        found, filed, state = self.outcome()
        self.assertEqual((found.status, filed, state), ("unresolved", [], "unresolved"))

    def test_the_start_folder_counts_when_the_turn_touched_nothing(self):
        self.old_note(path="")
        self.assertEqual(self.outcome()[1:], ([("cedar", "start_folder")], "resolved"))

    def test_a_missing_transcript_leaves_the_note_alone(self):
        self.old_note()
        self.path.unlink()
        found, filed, _ = self.outcome()
        self.assertEqual((found.status, filed), ("missing", [("cedar", "legacy")]))


@new
class Apply(Old):
    def test_the_note_keeps_its_id_text_and_state(self):
        ref = self.old_note()
        self.act(ref, "forget")
        self.commit("birch", BEFORE)
        notes, actions = self.rows("SELECT * FROM note_rows"), self.rows("SELECT * FROM actions")
        _, token = self.preview()
        self.assertEqual(replay.apply(self.db, token), 1)
        self.assertEqual(self.filed(), [("birch", "path")])
        self.assertEqual(self.rows("SELECT * FROM note_rows"), notes)
        self.assertEqual(self.rows("SELECT * FROM actions"), actions)
        self.refused(token)  # a token works once

    def test_an_erased_note_stays_erased(self):
        ref = self.old_note()
        self.commit("birch", BEFORE)
        self.E.store_actions.erase(self.db, ref)
        found, token = self.preview()
        self.assertEqual(found, [])
        self.assertEqual(replay.apply(self.db, token), 0)
        self.assertEqual(self.rows("SELECT text FROM note_rows"), [("",)])
        self.assertEqual(self.filed(), [])

    def test_a_failure_changes_nothing(self):
        self.old_note()
        self.commit("birch", BEFORE)
        _, token = self.preview()
        before = self.everything()
        real = replay.change

        def broken(db, one):
            real(db, one)
            raise RuntimeError("cut off")

        with mock.patch.object(replay, "change", broken), self.assertRaises(RuntimeError):
            replay.apply(self.db, token)
        self.assertEqual(self.everything(), before)
        self.assertEqual(replay.apply(self.db, token), 1)

    def test_anything_that_moved_refuses_the_whole_change(self):
        def transcript():
            self.append(("ASSIST", "more"))

        def association():
            self.db.execute("DELETE FROM note_projects")

        def off():
            scope.remove_scope(self.db, self.paths["birch"])

        def ignored():
            self.db.execute("INSERT INTO ignored (path, at) VALUES (?, '')", (self.paths["birch"],))

        def history():
            subprocess.run(["rm", "-rf", self.paths["birch"] + "/.git"], check=True)
            subprocess.run(["git", "init", "-q", self.paths["birch"]], check=True)
            self.commit("birch", AFTER)

        self.old_note()
        self.commit("birch", BEFORE)
        for change in (transcript, history, association, ignored, off):
            with self.subTest(change.__name__):
                _, token = self.preview()
                change()
                self.refused(token)
        self.assertEqual(self.rows("SELECT * FROM turn_evidence"), [])

    def test_a_made_up_token_is_refused(self):
        self.refused("../../etc/passwd")
        self.refused("0" * 64)
