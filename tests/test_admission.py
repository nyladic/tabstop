"""request-local admission and the first-timestamp marker."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import os
import time
import unittest
from unittest import mock

import readlib
from fake import FakeSession
from readlib import NOW, Case, OpenSpy, new, preserves


class Hook(Case):
    """A store scoped to one real repository, a transcript for it, and a way to call the prompt
    hook's reading step."""

    def setUp(self):
        super().setUp()
        self.repo = self.dir / "shop"
        (self.repo / ".git").mkdir(parents=True)
        self.cwd = str(self.repo.resolve())
        self.scope_only(self.cwd)
        self.fake = self.session("h1", self.cwd, at=readlib.START)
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

    def data(self):
        return {"cwd": self.cwd, "session_id": "h1", "transcript_path": str(self.fake.path)}

    def own(self):
        return self.E.hooks_catchup.read_own(self.db, self.data(), time.monotonic() + 5)

    def counting_owners(self):
        calls = []
        real = self.E.projects.real_owners
        patch = mock.patch.object(
            self.E.projects, "real_owners", lambda name: (calls.append(name), real(name))[1]
        )
        patch.start()
        self.addCleanup(patch.stop)
        return calls

    def source(self):
        return self.db.execute("SELECT * FROM sources").fetchone()


class Ownership(Hook):
    @new
    def test_hook_ownership_walks(self):
        self.fake.typed("one")
        self.fake.ai("tabstop open: a")
        calls = self.counting_owners()
        self.own()
        self.assertEqual(
            len(calls), 2, "first read of a new transcript: entry plus the pre-open check"
        )
        del calls[:]
        self.own()
        self.assertEqual(len(calls), 1, "unchanged transcript: one walk")
        self.fake.typed("two")
        del calls[:]
        self.own()
        self.assertEqual(
            len(calls),
            2,
            "appended: entry plus pre-open, a third only if the scope moved mid-batch",
        )
        self.fake.typed("three")
        del calls[:]
        moved = []
        real = self.E.projects.real_owners

        def walking(name):
            if not moved:
                moved.append(1)
                self.E.store_scope.remove_scope(self.other(), self.cwd)
                self.E.store_scope.add_scope(self.other(), self.cwd)  # the scope moves mid-batch
            return real(name)

        with mock.patch.object(self.E.projects, "real_owners", walking):
            self.own()
        self.assertEqual(len(calls) + 1, 3, "the scope moved mid-batch: a third walk")

    @preserves
    def test_pre_open_check_still_reruns(self):
        self.fake.typed("one")
        answers = iter([True])  # admitted at the first look, revoked by the next
        with mock.patch("tabstop.store.batch.readable", lambda *_a, **_k: next(answers, False)):
            prepared = self.E.store_batch.prepare_batch(
                self.db, self.fake.path, None, "full", None, {}
            )
        self.assertIsNone(
            prepared, "the pre-open check reruns the full readable and sees the revocation"
        )

    @preserves
    def test_prepared_before_revocation_batch_fails(self):
        self.fake.typed("one")
        prepared = self.E.store_batch.prepare_batch(self.db, self.fake.path, None, "full", None, {})
        self.assertIsNotNone(prepared)
        self.E.store_scope.remove_scope(self.db, self.cwd)
        self.assertFalse(
            self.E.store_batch.commit_batch(self.db, self.fake.path, prepared, NOW, None)
        )
        self.assertEqual(self.sql("SELECT count(*) FROM event_rows")[0][0], 0)

    @new
    def test_admission_not_reused_after_scope_change(self):
        self.fake.typed("one")
        admission = self.E.store_scope.admit(self.db, self.fake.path)
        self.E.store_scope.remove_scope(self.db, self.cwd)
        self.E.store_reader.read_batch(self.db, self.fake.path, NOW, None, admission=admission)
        self.assertEqual(
            self.sql("SELECT count(*) FROM event_rows")[0][0], 0, "a stale admission never admits"
        )

    @preserves
    def test_scope_change_mid_batch_is_seen_by_a_fresh_readable(
        self,
        # on today's code the scope moves, then readable is asked again before storing
    ):
        self.fake.typed("one")
        answers, moved = [], []
        real = self.E.store_scope.readable

        def watching(db, path, *a, **k):
            if not moved:
                moved.append(1)
                self.E.store_scope.remove_scope(self.other(), self.cwd)
            result = real(db, path, *a, **k)
            answers.append(result)
            return result

        with mock.patch("tabstop.store.batch.readable", watching):
            self.E.store_reader.read_batch(self.db, self.fake.path, NOW, None)
        self.assertEqual(
            self.sql("SELECT count(*) FROM event_rows")[0][0],
            0,
            "nothing from the revoked project is stored",
        )
        self.assertIn(False, answers, "a readable evaluated after the change said no")

    @preserves
    def test_slug_collision_still_refused(self):
        outside = self.dir / "shop-private"
        outside.mkdir()
        inside = self.repo / "private"
        inside.mkdir()
        self.assertEqual(self.E.projects.slug(str(inside)), self.E.projects.slug(str(outside)))
        theirs = FakeSession(
            self.root,
            "c1",
            cwd=str(outside),
            folder=self.E.projects.slug(str(outside)),
            at=readlib.START,
        )
        theirs.typed("secret please")
        self.E.store_reader.read_all(self.db, self.root, NOW)
        self.assertEqual(
            self.sql("SELECT count(*) FROM event_rows WHERE text LIKE 'secret%'")[0][0], 0
        )

    @new
    def test_slug_collision_still_refused_through_an_admission(self):
        outside = self.dir / "shop-private"
        outside.mkdir()
        (self.repo / "private").mkdir()
        theirs = FakeSession(
            self.root,
            "c1",
            cwd=str(outside),
            folder=self.E.projects.slug(str(outside)),
            at=readlib.START,
        )
        theirs.typed("secret please")
        admission = self.E.store_scope.admit(self.db, theirs.path)
        self.E.store_reader.read_batch(self.db, theirs.path, NOW, None, admission=admission)
        self.assertEqual(self.sql("SELECT count(*) FROM event_rows")[0][0], 0)

    @preserves
    def test_first_timestamp_unadmitted_transcript_empty(self):
        other = self.dir / "elsewhere"
        (other / ".git").mkdir(parents=True)
        theirs = FakeSession(
            self.root,
            "o1",
            cwd=str(other),
            folder=self.E.projects.slug(str(other.resolve())),
            at=readlib.START,
        )
        theirs.typed("not for us")
        self.assertEqual(self.E.hooks_prompt.first_timestamp(self.db, str(theirs.path)), "")
        self.fake.typed("ours")
        self.assertNotEqual(self.E.hooks_prompt.first_timestamp(self.db, str(self.fake.path)), "")


class AdmissionSignatures(Hook):
    @new
    def test_first_timestamp_accepts_the_frozen_admission_keyword(
        self,
    ):  # / frozen signatures: first_timestamp(db, transcript, *, admission=None)
        self.fake.typed("one")
        admission = self.E.store_scope.admit(self.db, self.fake.path)
        self.assertEqual(
            self.E.hooks_prompt.first_timestamp(self.db, str(self.fake.path), admission=admission),
            self.E.hooks_prompt.first_timestamp(self.db, str(self.fake.path)),
            "an admission changes the cost, never the answer",
        )
        self.E.store_scope.remove_scope(self.db, self.cwd)
        self.assertEqual(
            self.E.hooks_prompt.first_timestamp(self.db, str(self.fake.path), admission=admission),
            "",
            "a stale admission never admits",
        )


class FirstTimestamp(Hook):
    def prompt(self):
        return self.E.hooks_prompt.prompt_context(
            self.db, self.data(), time.monotonic() + 5, time.monotonic() + 9
        )

    @new
    def test_first_timestamp_skipped_with_cursor(self):
        self.fake.typed("one")
        self.own()
        self.deliver_all("h1")
        with OpenSpy() as spy:
            self.prompt()
        self.assertEqual(
            [p for p in spy.paths if str(p).endswith("h1.jsonl")],
            [],
            "with a cursor the transcript is not opened for its first timestamp (unchanged file)",
        )

    def line(self, at=None):
        entry = {
            "type": "user",
            "uuid": f"u{time.monotonic_ns()}",
            "cwd": self.cwd,
            "message": {"role": "user", "content": "x"},
            "turnOrigin": "human",
        }
        if at:
            entry["timestamp"] = at
        return (json.dumps(entry) + "\n").encode()

    @new
    def test_first_timestamp_state_model(self):
        self.fake.raw(self.line())
        self.own()
        self.assertEqual(
            (self.source()["first_state"], self.source()["first_at"]),
            (2, ""),
            "new source, no timestamp so far",
        )
        self.fake.raw(self.line("garbage"))
        self.own()
        self.assertEqual(self.source()["first_state"], 2, "garbage is ignored")
        self.fake.raw(self.line("2026-11-01T10:00:00Z"))
        self.own()
        self.assertEqual(
            (self.source()["first_state"], self.source()["first_at"]), (1, "2026-11-01T10:00:00Z")
        )
        for _ in range(5):
            self.fake.raw(self.line("2026-11-02T10:00:00Z"))
            self.own()
        self.assertEqual(
            (self.source()["first_state"], self.source()["first_at"]),
            (1, "2026-11-01T10:00:00Z"),
            "the marker survives INSERT OR REPLACE",
        )
        self.fake.path.write_bytes(self.line())  # a rewrite
        self.own()
        self.assertEqual(self.source()["first_state"], 2, "a rewrite resets to 2")

    @new
    def test_legacy_state_zero_is_never_promoted_by_an_append(self):
        self.fake.raw(
            b"".join(self.line() for _ in range(600)) + self.line("2026-11-01T10:00:00Z")
        )  # first timestamp lies after 64 KB
        self.own()
        self.sql("UPDATE sources SET first_state = 0, first_at = ''")
        self.fake.raw(self.line("2026-11-05T10:00:00Z"))
        self.own()
        self.assertEqual(self.source()["first_state"], 0, "an append never promotes state 0")
        self.assertEqual(
            self.E.hooks_prompt.first_timestamp(self.db, str(self.fake.path)),
            "",
            "state 0 with the stamp beyond 64 KB is unknown",
        )
        self.fake.path.write_bytes(self.line("2026-11-01T10:00:00Z"))
        self.sql("UPDATE sources SET first_state = 0, first_at = '', inode = inode")
        self.assertEqual(
            self.E.hooks_prompt.first_timestamp(self.db, str(self.fake.path)),
            "2026-11-01T10:00:00Z",
            "a stamp within 64 KB resolves state 0",
        )

    @new
    def test_hook_reads_from_byte_0_only_for_state_0(self):
        self.fake.raw(b"".join(self.line("2026-11-01T10:00:00Z") for _ in range(2000)))
        self.own()
        self.assertEqual(self.source()["first_state"], 1)
        self.fake.raw(self.line("2026-11-02T10:00:00Z"))
        size = self.fake.path.stat().st_size
        with OpenSpy() as spy:
            self.own()
            self.prompt()
        self.assertLess(
            spy.read_bytes,
            2 * 64 * 1024 + 4096,
            f"only the head/tail samples and the new bytes of {size} are read",
        )
        import io
        from contextlib import redirect_stdout

        self.fake.raw(self.line("2026-11-03T10:00:00Z"))
        with OpenSpy() as spy, redirect_stdout(io.StringIO()):
            self.E.hooks_session.hook(json.dumps(self.data()))
        self.assertLess(
            spy.read_bytes,
            2 * 64 * 1024 + 4096,
            "the session hook reads only the new bytes and the head/tail samples",
        )
        self.fake.raw(self.line("2026-11-04T10:00:00Z"))
        with OpenSpy() as spy, redirect_stdout(io.StringIO()):
            self.E.hooks_catchup.stop(json.dumps(self.data()))
        self.assertLess(
            spy.read_bytes,
            2 * 64 * 1024 + 4096,
            "stop reads only the new bytes and the head/tail samples",
        )
        self.sql("UPDATE sources SET first_state = 0, first_at = ''")
        self.sql("DELETE FROM delivered")
        with OpenSpy() as spy:
            self.prompt()
        self.assertTrue(spy.opens, "the state-0 fallback is the one sanctioned read from byte 0")
        self.assertLessEqual(
            spy.read_bytes,
            64 * 1024 + 2 * 64 * 1024 + 4096,
            "and it is bounded: at most 64 KB from byte 0, plus the head/tail samples",
        )

    @new
    def test_legacy_unknown_first_timestamp_initial_cursor(self):
        self.fake.raw(b"".join(self.line() for _ in range(400)) + self.line("2026-11-01T10:00:00Z"))
        self.own()
        self.sql("UPDATE sources SET first_state = 0, first_at = ''")
        self.raw_event("h1", "late-1", self.cwd, "tabstop decided: before", root=self.cwd)
        self.raw_note(
            "h1",
            "late-1",
            "d0000aaaa",
            "decided",
            "before",
            self.project(self.cwd),
            at="2026-10-01T00:00:00+00:00",
        )
        top = self.E.store_meta.max_seq(self.db)
        self.assertEqual(
            self.prompt().strip(),
            "",
            "the unknown start takes the initial cursor top, so earlier notes are not delivered",
        )
        self.assertEqual(self.delivered("h1"), top)


if __name__ == "__main__":
    unittest.main()
