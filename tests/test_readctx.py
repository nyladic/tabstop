"""one read snapshot, revocation recheck at emit and the emit protocol (seam: on_render)."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import readlib
from readlib import NOW, Case, mark_delivered, new, preserves, render_home
from tabstop.core import readdelta

R = readlib.readctx()
ROOT = Path(__file__).resolve().parent.parent
API_REAL = readlib.API_MODE != "legacy"
# before everything, so a never-delivered session's first window holds every note
BEGAN = "2026-10-01T00:00:00Z"


class Snap(Case):
    legacy = False

    def setUp(self):
        super().setUp()
        self.a, self.b = self.repo("a"), self.repo("b")
        self.talk(
            "sa", self.a + "/x", "tabstop[b] decided: use Y", uuids=["t1-n1"]
        ) if False else None
        (Path(self.a) / "x").mkdir()
        self.talk("sa", self.a + "/x", "tabstop[b] decided: use Y", uuids=["t1-n1"])
        self.talk("sb", self.b, "tabstop state: b home")
        self.read()
        self.n1 = self.ref("decided", "t1-n1")
        self.pb = self.project(self.b)
        self.E.store_scope.remove_scope(self.db, None)
        self.E.store_scope.add_scope(self.db, self.a)
        self.E.store_scope.add_scope(self.db, self.b)
        self.renders = []
        env = mock.patch.dict(
            __import__("os").environ,
            {
                "TABSTOP_DB": str(self.db_path),
                "TABSTOP_TRANSCRIPTS": str(self.root),
                "TABSTOP_READER": "off",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(setattr, R, "on_render", getattr(R, "on_render", None))

    def other(self):
        """A writer's connection that stamps its raw fixture rows as a product write would
        (clock.stamp_raw_fixtures): no
        insert trigger stamps an action, so a raw action row would be undeliverable (seq 0)."""
        return clock.stamp_raw_fixtures(super().other())

    def repo(self, name):
        path = self.dir / name
        (path / ".git").mkdir(parents=True)
        return str(path.resolve())

    def render(self, session="sb", project=None):
        def build(ctx):
            self.renders.append(ctx.snapshot.scope_generation)
            return R.prompt_delta(ctx, project or self.pb, session, BEGAN)

        return build

    def surface(self, session="sb", project=None):
        return R.read_surface(self.db, self.render(session, project), session=session)

    def emit(self, session="sb", project=None):
        """The hook emit protocol : write text, on_emit, deliver, commit only if acknowledged."""
        d = self.surface(session, project)
        if d is None:
            return None
        out = [d.text]
        if d.on_emit:
            d.on_emit()
        if R.deliver(self.db, session, d.top, d.rebuild_generation) and d.commit:
            d.commit()
        return out[0]

    def hook_text(self, between=None, session="sb", when="snapshot", reset=True):
        """Run the prompt hook's own text step on today's surfaces. `between` runs once, after the
        delivery boundary was read and before
        the text is emitted (legacy: around `_changes`; new code: at the read_surface seam or the
        prompt_delta call)."""
        if reset:
            self.db.execute("DELETE FROM delivered")
            mark_delivered(self.db, session, 0)
        steps = (
            list(between) if isinstance(between, (list, tuple)) else ([between] if between else [])
        )
        if when == "snapshot":
            steps = steps[:1]
        seen = {"seam": False}

        def once(*_args):
            if steps:
                steps.pop(0)()

        delta = render_home(self.E, "delta")
        real_changes, real_lines = delta._changes_fast, self.E.render_text.printable_lines

        def changes(*a, **k):
            if when == "snapshot":
                once()
            return real_changes(*a, **k)

        def lines(
            text,
        ):  # today's emit point; on the new path the seam fires per render and this one is skipped
            if when == "emit" and not seen["seam"]:
                once()
            return real_lines(text)

        R.on_render = lambda stage: (
            (seen.update(seam=True), once() if when == "emit" else None)[1]
            if stage == "rendered"
            else None
        )
        patches = [
            mock.patch.object(delta, "_changes_fast", changes),
            mock.patch.object(self.E.render_text, "printable_lines", lines),
        ]
        if hasattr(R, "prompt_delta") and API_REAL:
            real_delta = R.prompt_delta
            patches.append(
                mock.patch.object(
                    readdelta,
                    "prompt_delta",
                    lambda *a, **k: ((once() if when == "snapshot" else None), real_delta(*a, **k))[
                        1
                    ],
                )
            )
        for patch in patches:
            patch.start()
        try:
            return self.E.hooks_prompt.prompt_context(
                self.db,
                {
                    "cwd": self.b,
                    "session_id": session,
                    "transcript_path": str(self.transcript(session)),
                },
                None,
                None,
            )
        finally:
            for patch in patches:
                patch.stop()
            R.on_render = None

    def transcript(self, session):
        return next(f for f in self.sessions if f.session == session).path

    def hook_events(
        self,
        between=None,
        when="emit",
        session="sb",
        claimed=False,
        empty=False,
        blank=False,
        renders=None,
    ):
        """Run the real `prompt` hook and record the order of: the text write, on_emit, the
        acknowledgement and commit. Returns (events, deliver results)."""
        import json as _json

        self.db.execute("DELETE FROM delivered")
        mark_delivered(self.db, session, 0)
        events, results, ran = [], [], []

        def once(*_a):
            if between and not ran:
                ran.append(1)
                between()

        delta = render_home(self.E, "delta")
        real_changes, real_lines = delta._changes_fast, self.E.render_text.printable_lines
        patches = [
            mock.patch.object(
                self.E.hooks_guard.Watchdog,
                "say",
                lambda dog, _line: (events.append("write"), dog.timer.cancel(), not claimed)[2],
            ),
            mock.patch.object(
                self.E.hooks_guard.Watchdog,
                "hold",
                lambda _dog: (events.append("hold"), not claimed)[1],
            ),
            mock.patch.object(
                self.E.render_delta,
                "_changes_fast",
                lambda *a, **k: (once() if when == "snapshot" else None, real_changes(*a, **k))[1],
            ),
            mock.patch.object(
                self.E.render_text,
                "printable_lines",
                lambda text: (
                    once() if when == "emit" else None,
                    renders.pop(0) if renders else ("" if empty else real_lines(text)),
                )[1],
            ),
        ]
        if hasattr(self.E.store_meta, "mark_delivered"):  # the legacy hook acknowledges through it
            real_mark = self.E.store_meta.mark_delivered
            patches.append(
                mock.patch.object(
                    self.E.store_meta,
                    "mark_delivered",
                    lambda *a, **k: (events.append("deliver"), real_mark(*a, **k))[1],
                )
            )
        if hasattr(self.E.store_meta, "deliver") and API_REAL:
            real_deliver = self.E.store_meta.deliver

            def deliver(*a, **k):
                events.append("deliver")
                ok = real_deliver(*a, **k)
                results.append(ok)
                return ok

            patches.append(mock.patch.object(self.E.store_meta, "deliver", deliver))
        if API_REAL:
            real_delta = R.prompt_delta

            def delta(*a, **k):
                rendered = real_delta(*a, **k)
                return R.Rendered(
                    "" if blank else rendered.text,
                    lambda: (events.append("emit"), rendered.on_emit and rendered.on_emit())[1],
                    lambda: (events.append("commit"), rendered.commit and rendered.commit())[1],
                )

            patches.append(mock.patch.object(readdelta, "prompt_delta", delta))
        R.on_render = lambda stage: once() if stage == "rendered" else None
        for patch in patches:
            patch.start()
        try:
            self.E.hooks_prompt.prompt(
                _json.dumps(
                    {
                        "cwd": self.b,
                        "session_id": session,
                        "transcript_path": str(self.transcript(session)),
                    }
                )
            )
        finally:
            for patch in patches:
                patch.stop()
            R.on_render = None
        return events, results

    def seam(self, *steps):
        queue = list(steps)

        def hook(stage):
            if stage == "rendered" and queue:
                queue.pop(0)()

        R.on_render = hook

    def remove_a(self):
        self.E.store_scope.remove_scope(self.other(), self.a)

    def add_a(self):
        self.E.store_scope.add_scope(self.other(), self.a)

    def note_in(self, text, cwd, session="late", ref=None, **kw):
        ref = ref or f"d{abs(hash(text)) % 10**8:08x}"
        other = self.other()
        project = self.E.projects.project_id(cwd)
        event = f"ev-{ref}"
        other.execute(
            "INSERT OR IGNORE INTO project_paths (path, project) VALUES (?, ?)", (cwd, project)
        )
        other.execute(
            "INSERT INTO event_rows (ref, session, project, root, cwd, turn, hidden, at, who, "
            "how, text, byte) VALUES (?,?,?,?,?,?,0,?,'ai','reply',?,0)",
            (event, session, project, cwd, cwd, 1, "2026-11-01T11:00:00+00:00", text),
        )
        other.execute(
            "INSERT INTO note_rows (session, event_ref, position, ref, project, named, type, "
            "text, target, at, seq) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                session,
                event,
                0,
                ref,
                project,
                kw.get("named", ""),
                "decided",
                text,
                kw.get("target", ""),
                "2026-11-01T11:00:00+00:00",
                self.E.store_meta.next_seq(other),
            ),
        )
        return ref


class Revocation(Snap):
    @new
    def test_scope_turned_off_mid_render_prints_nothing_excluded(self):  # the hook as it runs today
        self.assertIn(
            "use Y", self.hook_text(), "precondition: with no revocation the note from A prints"
        )
        self.assertNotIn(
            "use Y",
            self.hook_text(self.remove_a, when="emit"),
            "scope removed after the snapshot, before emit: nothing excluded may print (recheck)",
        )

    @new
    def test_scope_turned_off_mid_render_surface(self):  # the read_surface contract
        self.seam(self.remove_a)
        d = self.surface()
        self.assertEqual(
            len(self.renders), 2, "the first render, then exactly one render from a fresh snapshot"
        )
        self.assertTrue(d is None or "use Y" not in d.text)

    @new
    def test_ignore_mid_render_prints_nothing_excluded(self):  # the hook as it runs today
        self.assertNotIn(
            "use Y",
            self.hook_text(
                lambda: self.E.store_scope.ignore(self.other(), self.a + "/x", NOW), when="emit"
            ),
            "ignore after the snapshot, before emit: nothing excluded may print",
        )

    @new
    def test_ignore_mid_render_surface(self):  # the read_surface contract
        self.seam(lambda: self.E.store_scope.ignore(self.other(), self.a + "/x", NOW))
        d = self.surface()
        self.assertEqual(len(self.renders), 2)
        self.assertTrue(d is None or "use Y" not in d.text)

    @new
    def test_second_revocation_prints_nothing(
        self,
    ):  # the hook as it runs today: an existing cursor stays where it was
        # the first change lands after the first render, the second during the re-render: the
        # re-render's recheck sees a second change
        self.assertEqual(
            self.hook_text([self.remove_a, self.add_a], when="emit"),
            "",
            "a change during the re-render prints nothing",
        )
        self.assertEqual(
            self.delivered("sb"), 0, "and acknowledges nothing, leaving the cursor where it was"
        )

    @preserves
    def test_revocation_undone_before_the_recheck_prints_after_one_retry(
        self,
    ):  # companion: both changes land before the FIRST recheck
        text = self.hook_text(lambda: (self.remove_a(), self.add_a()), when="emit")
        self.assertIn(
            "use Y",
            text,
            "the retry finds authorization stable (A restored) and prints; only a change DURING "
            "the retry prints nothing",
        )
        self.assertGreater(self.delivered("sb"), 0, "and the delivery is acknowledged")

    @new
    def test_second_revocation_surface(self):  # the read_surface contract
        self.seam(self.remove_a, self.add_a)
        self.assertIsNone(self.surface())
        self.assertEqual(len(self.renders), 2, "one re-render, then nothing")
        self.assertIsNone(self.delivered("sb"), "a session never delivered stays never delivered")

    @new
    def test_generations_change_only_by_user_command(self):
        def meta(key):
            return self.E.store_meta.meta_value(self.db, key)

        def gens():
            return (
                meta("scope_generation"),
                meta("ignore_generation"),
                meta("rebuild_generation"),
            )

        base = gens()
        self.assertIsNotNone(base[1], "ignore_generation exists")
        self.talk("sn", self.b, "tabstop open: ingest")
        self.read()
        self.act(self.n1, "forget")
        self.sql("UPDATE event_rows SET hidden = hidden")
        self.note_in("excluded", "/elsewhere/z")
        self.assertEqual(gens(), base, "ingest, actions, notes and hidden flips bump nothing")
        self.E.store_scope.ignore(self.db, self.b, NOW)
        self.assertEqual(meta("ignore_generation"), base[1] + 1)
        self.sql("DELETE FROM ignored")
        self.assertEqual(meta("ignore_generation"), base[1] + 2, "unignore bumps too")
        self.E.store_scope.add_scope(self.db, self.b)
        self.assertEqual(meta("scope_generation"), base[0] + 1)

    @new
    def test_retry_snapshot_authorization_is_fresh(self):
        (Path(self.a) / "x" / ".git").mkdir()  # not yet: created during rendering
        import shutil

        shutil.rmtree(Path(self.a) / "x" / ".git")

        def nested_repo_appears_and_user_changes_scope():
            (Path(self.a) / "x" / ".git").mkdir()
            self.E.store_scope.remove_scope(self.other(), self.b)
            self.E.store_scope.add_scope(self.other(), self.b)

        self.seam(nested_repo_appears_and_user_changes_scope)
        d = self.surface()
        self.assertTrue(
            d is None or "use Y" not in d.text,
            "the retry's snapshot builds the allowed set fresh: A/x is a separate repository now",
        )
        # the same for guarded_preview
        shutil_target = Path(self.a) / "x" / ".git"
        shutil.rmtree(shutil_target)
        self.seam(nested_repo_appears_and_user_changes_scope)
        text = R.guarded_preview(self.db, lambda ctx: R.prompt_delta(ctx, self.pb, "sb", BEGAN))
        self.assertTrue(text is None or "use Y" not in text)


class RetryAndPreview(Snap):
    @new
    def test_retry_snapshot_authorization_is_fresh_hook(
        self,
        # the hook as it runs today: a nested repository appears and a user command lands before
        # emit
    ):
        def nested_appears_and_scope_changes():
            (Path(self.a) / "x" / ".git").mkdir()
            self.E.store_scope.remove_scope(self.other(), self.b)
            self.E.store_scope.add_scope(self.other(), self.b)

        import shutil

        self.addCleanup(shutil.rmtree, Path(self.a) / "x" / ".git", True)
        text = self.hook_text(nested_appears_and_scope_changes, when="emit")
        self.assertNotIn(
            "use Y",
            text,
            "the retry builds its allowed set fresh, and A/x is a separate repository now",
        )

    @preserves
    def test_preview_holds_the_write_lock_until_it_ends(
        self,
    ):  # the half that holds : a second writer blocks during a preview
        blocked = []
        real_view = self.E.view.view

        def view(db, now):
            if self.db.in_transaction and not blocked:
                other = __import__("sqlite3").connect(
                    str(self.db_path), timeout=0.2, isolation_level=None
                )
                try:
                    other.execute("BEGIN IMMEDIATE")
                    blocked.append(False)
                except Exception:
                    blocked.append(True)
                finally:
                    other.close()
            return real_view(db, now)

        with mock.patch.object(self.E.view, "view", view):
            self.E.view.preview(self.db, self.n1, "forget", NOW)
        self.assertIn(
            True, blocked, "the preview's uncommitted action holds the write lock while it renders"
        )

    @new
    def test_caller_owned_context_rereads_after_a_write_without_invalidate(
        self,
    ):  # decision: total_changes is recorded with the cached action states
        self.db.execute("SAVEPOINT p")
        ctx = R.ReadContext(self.db, own_transaction=False, now=NOW)
        want = R.Want(projects=frozenset({self.pb}))
        first = ctx.reduce(ctx.gather(R.Seeds(project=self.pb)), want)
        self.assertEqual(
            {s.ref: s.status for s in first.statuses}[self.n1], "standing", "precondition"
        )
        self.E.store_actions.record_action(
            self.db, self.n1, "forget", NOW
        )  # a write on the caller's connection; invalidate_actions() is NOT called
        second = ctx.reduce(ctx.gather(R.Seeds(project=self.pb)), want)
        self.assertEqual(
            {s.ref: s.status for s in second.statuses}.get(self.n1),
            "forgotten",
            "the second reduction still returns the subject, now forgotten, without an invalidate "
            "call",
        )
        ctx.close()
        self.db.execute("ROLLBACK TO p")
        self.db.execute("RELEASE p")


class PreviewSemantics(Snap):
    @preserves
    def test_preview_issues_no_transaction_control_beyond_its_savepoint(
        self,
    ):  # runnable : a preview rolls back inside a savepoint
        statements = []
        self.db.set_trace_callback(statements.append)
        shown = self.E.view.preview(self.db, self.n1, "forget", NOW)
        self.db.set_trace_callback(None)
        self.assertFalse(
            [q for q in statements if q.strip().upper().startswith(("BEGIN", "COMMIT", "END"))],
            "no BEGIN/COMMIT around the preview",
        )
        self.assertEqual(
            [(s.ref, status) for s, status in shown],
            [(self.n1, "forgotten")],
            "the preview sees its own action",
        )

    @preserves
    def test_a_recomputation_after_a_write_in_a_savepoint_differs(
        self,
    ):  # "a second reduction after the write differs", on the full view
        self.db.execute("SAVEPOINT p")
        before = {s.ref: s.status for s in self.view().statuses}
        self.E.store_actions.record_action(self.db, self.n1, "forget", NOW)
        after = {s.ref: s.status for s in self.view().statuses}
        self.db.execute("ROLLBACK TO p")
        self.db.execute("RELEASE p")
        self.assertEqual((before[self.n1], after[self.n1]), ("standing", "forgotten"))


class Protocol(Snap):
    @preserves
    def test_rebuild_during_prompt_generation_comparison(self):
        real = render_home(self.E, "delta")._changes_fast

        def rebuilt(*args, **kwargs):
            self.E.store_meta.set_meta(
                self.other(),
                "rebuild_generation",
                (self.E.store_meta.meta_value(self.db, "rebuild_generation") or 0) + 1,
            )
            return real(*args, **kwargs)

        with mock.patch.object(render_home(self.E, "delta"), "_changes_fast", rebuilt):
            self.changes(self.b, "sb", BEGAN)
        self.assertIsNone(self.delivered("sb"), "the acknowledgement was refused")

    @new
    def test_rebuild_during_prompt_is_not_acknowledged_via_deliver(
        self,
    ):  # the REAL caller, with a rebuild between render and acknowledgement
        def bump():
            return self.E.store_meta.set_meta(
                self.other(),
                "rebuild_generation",
                (self.E.store_meta.meta_value(self.db, "rebuild_generation") or 0) + 1,
            )

        events, results = self.hook_events(bump, when="emit")
        self.assertEqual(
            events,
            ["write", "emit", "deliver"],
            "text written, on_emit run, the acknowledgement attempted and refused, commit never "
            "called",
        )
        self.assertEqual(results, [False])
        self.assertEqual(self.delivered("sb"), 0, "nothing recorded as delivered")

    @new
    def test_deliver_is_one_conditional_write(self):  # the interface
        d = R.read_surface(self.db, lambda _ctx: R.Rendered("x"), session="sb")
        self.E.store_meta.set_meta(self.other(), "rebuild_generation", d.rebuild_generation + 1)
        self.assertFalse(R.deliver(self.db, "sb", d.top, d.rebuild_generation))
        self.assertIsNone(self.delivered("sb"))

    @new
    def test_delivery_after_close_and_atomic(self):
        inside = []

        def render(_ctx):
            inside.append(self.db.in_transaction)
            return R.Rendered("x")

        d = R.read_surface(self.db, render, session="sb")
        self.assertFalse(self.db.in_transaction, "deliver never runs inside the read transaction")
        code = (
            "import sys; sys.path.insert(0, {!r}); "
            "from tabstop.store import connection, meta; c = connection.connect({!r}); "
            "meta.set_meta(c, 'rebuild_generation', {})"
        ).format(str(ROOT / "src"), str(self.db_path), d.rebuild_generation + 1)
        subprocess.run([sys.executable, "-c", code], check=True, timeout=60)
        self.assertFalse(
            R.deliver(self.db, "sb", d.top, d.rebuild_generation),
            "a rebuild between the check and the write cannot be acknowledged",
        )

    @new
    def test_write_after_snapshot_is_delivered_next_time(self):  # the hook as it runs today
        def late():
            self.note_in("committed after snapshot", self.b, ref="d0000cafe")
            self.other().execute(
                "INSERT INTO actions (ref, at, action) VALUES (?, '2026-11-01T11:00:00+00:00', "
                "'forget')",
                (self.n1,),
            )

        first = self.hook_text(late)
        self.assertNotIn(
            "forgot", first, "an action committed after the snapshot is not in this output"
        )
        self.assertNotIn(
            "committed after snapshot",
            first,
            "a note committed after the snapshot is not in this output",
        )
        nxt = self.hook_text(reset=False)
        self.assertEqual(
            nxt.count("committed after snapshot"), 1, "delivered at the next prompt exactly once"
        )
        self.assertEqual(nxt.count("forgot"), 1, "the action line too")
        self.assertNotIn("committed after snapshot", self.hook_text(reset=False), "and never again")

    @new
    def test_write_after_snapshot_surface(self):  # the read_surface + deliver contract
        self.emit()

        def late():
            self.note_in("committed after snapshot", self.b, ref="d0000cafe")
            self.other().execute(
                "INSERT INTO actions (ref, at, action) VALUES (?, '2026-11-01T11:00:00+00:00', "
                "'forget')",
                (self.n1,),
            )

        self.seam(late)
        text = self.emit()
        self.assertNotIn("committed after snapshot", text or "")
        R.on_render = None
        again = self.emit() or ""
        self.assertEqual(again.count("committed after snapshot"), 1)
        self.assertEqual(again.count("forgot"), 1, "the action line appears once too")
        self.assertEqual(self.emit() or "", "", "and never again")

    @new
    def test_post_snapshot_supersession_hook(self):  # the hook as it runs today
        self.note_in("old take", self.b, ref="d00000a01")
        first = self.hook_text(
            lambda: self.note_in("new take", self.b, ref="d00000a02", target="d00000a01")
        )
        self.assertIn(
            "old take", first, "a note replaced after the snapshot appears once, as of the snapshot"
        )
        self.assertNotIn("new take", first)
        nxt = self.hook_text(reset=False)
        self.assertIn("new take", nxt, "the replacement is the next delivery")
        self.assertNotIn("old take", nxt, "and the old note is superseded there")

    @new
    def test_post_snapshot_supersession_surface(self):  # the read_surface contract
        self.note_in("old take", self.b, ref="d00000a01")
        self.seam(lambda: self.note_in("new take", self.b, ref="d00000a02", target="d00000a01"))
        first = self.emit() or ""
        R.on_render = None
        self.assertIn("old take", first)
        self.assertNotIn("old take", self.emit() or "", "superseded at the next delivery")

    @preserves
    def test_pre_snapshot_supersession_never_shown(self):
        self.note_in("old take", self.b, ref="d00000a01")
        self.note_in("new take", self.b, ref="d00000a02", target="d00000a01")
        text = self.changes(self.b, "viewer", BEGAN)
        self.assertIn("new take", text)
        self.assertNotIn("old take", text)

    @preserves
    def test_excluded_write_byte_identical_prompt(self):
        self.note_in("visible one", self.b, ref="d00000b01")
        plain = self.changes(self.b, "viewer", BEGAN)
        self.db.execute("DELETE FROM delivered")
        real = self.E.render_delta._changes

        def excluded_writes(*args, **kwargs):
            other = self.other()
            self.note_in("excluded note", "/elsewhere/out", session="exc", ref="d00000b02")
            other.execute(
                "INSERT INTO actions (ref, at, action) VALUES ('d00000b02', "
                "'2026-11-01T11:00:00+00:00', 'forget')"
            )
            other.execute("UPDATE event_rows SET hidden = 1 WHERE session = 'exc'")
            return real(*args, **kwargs)

        with mock.patch.object(render_home(self.E, "delta"), "_changes", excluded_writes):
            pending = self.changes(self.b, "viewer", BEGAN)
        self.assertEqual(pending, plain)

    @new
    def test_caller_owned_savepoint_context(self):
        ref = self.n1
        statements = []
        self.db.set_trace_callback(statements.append)
        self.db.execute("SAVEPOINT p")
        ctx = R.ReadContext(self.db, own_transaction=False, now=NOW)
        first = ctx.reduce(
            ctx.gather(R.Seeds(project=self.pb)), R.Want(projects=frozenset({self.pb}))
        )
        self.E.store_actions.record_action(self.db, ref, "forget", NOW)
        ctx.invalidate_actions()
        second = ctx.reduce(
            ctx.gather(R.Seeds(project=self.pb)), R.Want(projects=frozenset({self.pb}))
        )
        self.assertNotEqual(
            [s.status for s in first.statuses],
            [s.status for s in second.statuses],
            "sees the preview action after invalidate",
        )
        ctx.close()
        self.db.execute("ROLLBACK TO p")
        self.db.execute("RELEASE p")
        self.db.set_trace_callback(None)
        self.assertFalse(
            [
                s
                for s in statements
                if s.strip().upper().startswith(("BEGIN", "COMMIT", "ROLLBACK;", "ROLLBACK"))
                and "SAVEPOINT" not in s.upper()
                and " TO " not in s.upper()
            ],
            "the caller-owned context issues no BEGIN/COMMIT/ROLLBACK",
        )
        blocker = []

        def build(_ctx):
            other = __import__("sqlite3").connect(
                str(self.db_path), timeout=0.2, isolation_level=None
            )
            try:
                other.execute("BEGIN IMMEDIATE")
                blocker.append("not blocked")
            except Exception:
                blocker.append("blocked")
            finally:
                other.close()
            return R.Rendered("p")

        R.guarded_preview(self.db, build)
        self.assertEqual(blocker, ["blocked"], "a second writer blocks until the preview ends")

    @new
    def test_preview_rechecks_generations_after_release(self):
        calls = []

        def build(ctx):
            calls.append(1)
            return R.prompt_delta(ctx, self.pb, "sb", BEGAN)

        self.seam(self.remove_a)
        text = R.guarded_preview(self.db, build)
        self.assertEqual(len(calls), 2)
        self.assertTrue(text is None or "use Y" not in text)
        self.seam(self.add_a, self.remove_a)
        self.assertIsNone(R.guarded_preview(self.db, build), "two changes print nothing")

    @new
    def test_confirmation_renders_after_commit_with_recheck(
        self,
    ):  # the REAL confirmation caller (cli.app.correct)
        import io
        from contextlib import redirect_stdout

        app = readlib.cli_home(self.E, "edit")
        stages, flipped = [], []

        def seam(stage):
            if stage != "rendered":
                return
            committed = self.db.execute(
                "SELECT count(*) FROM actions WHERE ref = ?", (self.n1,)
            ).fetchone()[0]
            stages.append(committed)
            if (
                committed and not flipped
                # a user-command generation changes during the CONFIRMATION render, after the write
                # committed
            ):
                flipped.append(1)
                self.E.store_scope.add_scope(self.other(), self.b)

        R.on_render = seam
        out = io.StringIO()
        with redirect_stdout(out):
            app.correct(self.db, "forget", self.n1, yes=True)
        R.on_render = None
        self.assertEqual(
            self.sql("SELECT count(*) FROM actions WHERE ref = ?", self.n1)[0][0],
            1,
            "the write is not repeated when a render is retried",
        )
        text = out.getvalue()
        self.assertEqual(text.count("Forgot "), 1, "the confirmation is printed once")
        self.assertNotIn("use Y", text, "the confirmation names the note, never its text")
        self.assertEqual(text.count("To undo it, run tabstop unforget "), 1)
        self.assertGreaterEqual(
            stages.count(0), 1, "the preview is rendered through guarded_preview, before the write"
        )
        self.assertGreaterEqual(
            stages.count(1),
            2,
            "the confirmation is rendered by read_surface after the commit, and re-rendered once "
            "when the generation changed",
        )
        self.assertEqual(
            self.sql("SELECT count(*) FROM actions WHERE ref = ?", self.n1)[0][0],
            1,
            "exactly one action write, even after the confirmation retry",
        )

    @new
    def test_render_is_side_effect_free_across_rerender(self):
        effects = []

        def build(ctx):
            rendered = R.prompt_delta(ctx, self.pb, "sb", BEGAN)
            return R.Rendered(
                rendered.text, lambda: effects.append("emit"), lambda: effects.append("commit")
            )

        first = self.surface().text
        self.seam(self.remove_a, self.add_a)
        self.seam(lambda: self.E.store_scope.add_scope(self.other(), self.a))
        again = R.read_surface(self.db, build, session="sb")
        self.assertEqual(effects, [], "render and re-render ran no on_emit / commit")
        self.assertEqual(again.text, first)

    @new
    def test_content_that_renders_to_empty_is_not_recorded(self):
        events, results = self.hook_events(None, empty=True)
        self.assertEqual((events, results), ([], []))

    @new
    def test_a_turn_with_nothing_new_is_recorded_and_prints_nothing(self):
        """Nothing to show: the empty answer is complete, and the cursor moves."""
        events, results = self.hook_events(None, blank=True)
        self.assertEqual((events, results), (["hold", "emit", "deliver", "commit"], [True]))

    @new
    def test_a_turn_with_nothing_new_after_the_watchdog_claimed_is_not_recorded(self):
        events, results = self.hook_events(None, blank=True, claimed=True)
        self.assertEqual((events, results), (["hold"], []))

    @new
    def test_a_notice_cannot_stand_in_for_dropped_delivery_content(self):
        events, results = self.hook_events(None, renders=["", "notice"])
        self.assertEqual((events, results), (["write"], []))

    @new
    def test_delivery_content_printed_with_a_notice_is_recorded(self):
        events, results = self.hook_events(None, renders=["shown", "shown\nnotice"])
        self.assertEqual((events, results), (["write", "emit", "deliver", "commit"], [True]))

    @new
    def test_a_notice_with_nothing_to_deliver_is_recorded_while_the_claim_is_held(self):
        events, results = self.hook_events(None, blank=True, renders=["notice"])
        self.assertEqual((events, results), (["write", "emit", "deliver", "commit"], [True]))

    @new
    def test_a_lost_claim_records_nothing_on_the_prompt_path(self):
        """The watchdog already holds the claim, so say() printed nothing: no on_emit, no
        acknowledgement, no commit, and nothing recorded as delivered."""
        events, results = self.hook_events(None, claimed=True)
        self.assertEqual(events, ["write"])
        self.assertEqual(results, [])

    @new
    def test_callback_boundaries(
        self,
    ):  # write, on_emit, acknowledgement, commit in that order; commit never after a refusal
        events, results = self.hook_events(None)
        self.assertEqual(
            events,
            ["write", "emit", "deliver", "commit"],
            "text written, then on_emit, then the acknowledgement, then commit",
        )
        self.assertEqual(results, [True])

        def bump():
            return self.E.store_meta.set_meta(
                self.other(),
                "rebuild_generation",
                (self.E.store_meta.meta_value(self.db, "rebuild_generation") or 0) + 1,
            )

        events, results = self.hook_events(bump, when="emit")
        self.assertEqual(
            events, ["write", "emit", "deliver"], "commit is not called when deliver refuses"
        )


if __name__ == "__main__":
    unittest.main()
