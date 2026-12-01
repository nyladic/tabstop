"""the prompt hook normalizes its ORIGINAL folder inside each snapshot attempt, with that attempt's
facts."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import unittest
from unittest import mock

import readlib
from linkkit import make_link
from readlib import Case, hook_home, new
from tabstop.core import readdelta

R = readlib.readctx()


class Prompt(Case):
    @new
    def test_the_prompt_normalizes_its_folder_inside_each_snapshot_attempt(self):
        import os

        repo_a, repo_b = self.dir / "alpha", self.dir / "beta"
        for repo in (repo_a, repo_b):
            (repo / ".git").mkdir(parents=True)
        alias = self.dir / "alias"
        make_link(alias, repo_a)
        a, _b = str(repo_a.resolve()), str(repo_b.resolve())
        self.talk("a1", a, "tabstop open: ALPHA TEXT", uuids=["r7-al"])
        self.read()
        self.scope_only(a)
        env = mock.patch.dict(
            os.environ,
            {
                "TABSTOP_DB": str(self.db_path),
                "TABSTOP_TRANSCRIPTS": str(self.root),
                "TABSTOP_READER": "off",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        c = hook_home(self.E, "prompt")

        def flip(
            *_args, **_kwargs
        ):  # the alias moves after the pre-check, before the snapshot is built
            alias.unlink()
            make_link(alias, repo_b)
            return ""

        asked = []
        real = R.prompt_delta
        with (
            mock.patch.object(hook_home(self.E, "prompt"), "first_timestamp", flip),
            mock.patch.object(
                readdelta, "prompt_delta", lambda *x, **k: asked.append(1) or real(*x, **k)
            ),
        ):
            out = c.prompt_context(self.db, {"cwd": str(alias), "session_id": "a1"})
        self.assertEqual(asked, [], "the prompt rendered for the folder the alias USED to name")
        self.assertNotIn("ALPHA TEXT", out)


if __name__ == "__main__":
    unittest.main()


class Boundary(Case):
    """the session's start marker is read inside each snapshot attempt, reconciled with the evidence
    read outside."""

    @new
    def test_a_marker_that_moves_before_the_snapshot_is_the_one_the_delivery_uses(self):
        import os

        self.talk("a1", "/work/alpha", "tabstop open: seed", uuids=["b9-a"])
        fake = self.sessions[-1]
        self.read()
        self.scope_only("/work/alpha")
        alpha = self.project("/work/alpha")
        self.raw_event(
            "n1",
            "b9-note-ev",
            "/work/alpha",
            "later",
            turn=1,
            who="you",
            how="typed",
            root="/work/alpha",
            at="2026-11-01T11:00:00+00:00",
        )
        self.raw_note(
            "n1",
            "b9-note-ev",
            "dnote0001",
            "decided",
            "ELEVEN NOTE",
            alpha,
            at="2026-11-01T11:00:00+00:00",
        )
        self.sql("UPDATE sources SET first_at = '2026-11-01T12:00:00Z', first_state = 1")
        self.db.execute("DELETE FROM deliveries WHERE session = 'a1'") if self.sql(
            "SELECT 1 FROM sqlite_master WHERE name = 'deliveries'"
        ) else None
        env = mock.patch.dict(
            os.environ,
            {
                "TABSTOP_DB": str(self.db_path),
                "TABSTOP_TRANSCRIPTS": str(self.root),
                "TABSTOP_READER": "off",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        c = hook_home(self.E, "prompt")
        real = c.first_timestamp
        moved = []

        def first(
            *args, **kwargs
        ):  # the marker moves right after the outside read, before the snapshot is built
            value = real(*args, **kwargs)
            if not moved:
                moved.append(1)
                self.db.execute(
                    "UPDATE sources SET first_at = '2026-11-01T10:00:00Z', first_state = 1"
                )
            return value

        with mock.patch.object(hook_home(self.E, "prompt"), "first_timestamp", first):
            out = c.prompt_context(
                self.db,
                {"cwd": "/work/alpha", "session_id": "a1", "transcript_path": str(fake.path)},
            )
        self.assertIn(
            "ELEVEN NOTE", out, "the note was suppressed by a start marker that no longer exists"
        )


class Fallback(Case):
    """the bounded scan's answer (state 0 or no stored row) is evidence about ONE source; each
    snapshot attempt uses it only while that
    source is unchanged and admitted. Otherwise the start is unknown and the rule applies (initial
    cursor `top`)."""

    NOTE_AT = "2026-11-01T11:00:00+00:00"

    def build(self):
        import os

        self.talk("a1", "/work/alpha", "tabstop open: seed", uuids=["f10-a"])
        self.fake = self.sessions[-1]
        self.read()
        self.scope_only("/work/alpha")
        alpha = self.project("/work/alpha")
        self.raw_event(
            "n1",
            "f10-note-ev",
            "/work/alpha",
            "later",
            turn=1,
            who="you",
            how="typed",
            root="/work/alpha",
            at=self.NOTE_AT,
        )
        self.raw_note(
            "n1", "f10-note-ev", "dnote0010", "decided", "ELEVEN NOTE", alpha, at=self.NOTE_AT
        )
        # a source whose marker the store cannot vouch for (legacy prefix whose identity no longer
        # matches the stored one): only the bounded scan knows
        # its start, and the scan cannot resolve the row
        self.sql("UPDATE sources SET first_at = '', first_state = 0, seen_size = -1")
        mock.patch.object(hook_home(self.E, "prompt"), "read_own", lambda *_a, **_k: "").start()
        self.addCleanup(mock.patch.stopall)
        env = mock.patch.dict(
            os.environ,
            {
                "TABSTOP_DB": str(self.db_path),
                "TABSTOP_TRANSCRIPTS": str(self.root),
                "TABSTOP_READER": "off",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        self.data = {
            "cwd": "/work/alpha",
            "session_id": "a1",
            "transcript_path": str(self.fake.path),
        }

    def prompt(self, between=None, on_retry=None):
        c = hook_home(self.E, "prompt")
        real = c.first_timestamp
        done = []

        def first(*args, **kwargs):
            value = real(*args, **kwargs)
            if between and not done:
                done.append(1)
                between()
            return value

        if on_retry:
            once = []

            def render(stage):
                if stage == "rendered" and not once:
                    once.append(1)
                    on_retry()
                    self.E.store_scope.add_scope(
                        self.other(), "/work/unrelated"
                    )  # a scope change forces the retry

            R.on_render = render
            self.addCleanup(setattr, R, "on_render", None)
        with mock.patch.object(hook_home(self.E, "prompt"), "first_timestamp", first):
            return c.prompt_context(self.db, self.data)

    def top(self):
        return self.sql("SELECT COALESCE(MAX(seq), 0) FROM note_rows")[0][0]

    def check_unknown(self, out):
        """the start is unknown, so the initial cursor is the top and nothing before the first
        prompt is delivered; the stale scan's
        timestamp (which would deliver the 11:00 note) controls nothing."""
        self.assertNotIn("ELEVEN NOTE", out, "a stale scan decided the start")
        cursor = self.E.store_meta.delivered_to(self.db, "a1")
        self.assertEqual(
            cursor,
            self.E.store_meta.max_seq(self.db),
            "the unknown start acknowledged something other than the snapshot's top",
        )

    @new
    def test_a_coherent_scan_still_delivers_the_authorized_note(self):
        self.build()
        self.assertIn("ELEVEN NOTE", self.prompt())
        note_seq = self.sql("SELECT seq FROM note_rows WHERE ref = 'dnote0010'")[0][0]
        cursor = self.E.store_meta.delivered_to(self.db, "a1")
        self.assertGreaterEqual(cursor, note_seq, "the delivered note is acknowledged")
        self.assertLessEqual(
            cursor, self.top(), "the cursor passed past every note it could have delivered"
        )

    @new
    def test_state_zero_with_the_transcript_revoked_before_the_snapshot(self):
        self.build()
        revoked = []
        real = self.E.store_scope.readable
        with mock.patch.object(
            self.E.store_scope,
            "readable",
            lambda db, path, *a, **k: False if revoked else real(db, path, *a, **k),
        ):
            out = self.prompt(between=lambda: revoked.append(1))
        self.check_unknown(out)

    @new
    def test_state_zero_with_the_source_replaced_between_scan_and_snapshot(self):
        self.build()

        def replace():
            self.fake.path.write_bytes(
                b'{"type":"user","timestamp":"2026-11-01T09:00:00Z","cwd":"/work/alpha","message":{"role":"user","content":"new"},"uuid":"zz"}\n'
            )

        self.check_unknown(self.prompt(between=replace))

    @new
    def test_state_zero_with_the_source_deleted_between_scan_and_snapshot(self):
        self.build()
        self.check_unknown(self.prompt(between=self.fake.path.unlink))

    @new
    def test_a_retry_whose_second_attempt_sees_the_change(self):
        self.build()
        self.check_unknown(
            self.prompt(
                on_retry=lambda: self.fake.path.write_bytes(
                    b'{"type":"user","timestamp":"2026-11-01T09:00:00Z","uuid":"yy"}\n'
                )
            )
        )
