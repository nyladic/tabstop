"""cost: one authorization build per snapshot on the hook paths, and a build whose filesystem probes
grow with the number of
distinct directories, not with folders x depth. Nothing is kept between builds."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import io
import json
import os
import unittest
from contextlib import redirect_stdout
from unittest import mock

from readlib import mark_delivered, new
from test_readctx import Snap


class OneBuild(Snap):
    def builds(self, run):
        count = []
        real = self.E.projects.Facts.__init__

        def counted(facts):
            count.append(1)
            real(facts)

        with mock.patch.object(self.E.projects.Facts, "__init__", counted):
            run()
        return len(count)

    def data(self, session="sb"):
        return {
            "cwd": self.b,
            "session_id": session,
            "transcript_path": str(self.transcript(session)),
        }

    @new
    def test_prompt_hook_authorizes_once(self):
        self.assertEqual(
            self.builds(lambda: self.E.hooks_prompt.prompt_context(self.db, self.data())),
            1,
            "one authorization build per prompt snapshot",
        )

    @new
    def test_prompt_hook_authorizes_twice_only_on_a_generation_retry(self):
        bumped = []

        def once(stage):
            if stage == "rendered" and not bumped:
                bumped.append(1)
                self.E.store_scope.add_scope(
                    self.other(), self.a
                )  # a user command lands between render and emit

        from tabstop.core import readctx

        readctx.on_render = once
        try:
            n = self.builds(lambda: self.E.hooks_prompt.prompt_context(self.db, self.data()))
        finally:
            readctx.on_render = None
        self.assertEqual(n, 2, "a revocation re-renders once, from a fresh snapshot")

    @new
    def test_session_hook_authorizes_once(self):
        out = io.StringIO()

        def run():
            with redirect_stdout(out):
                self.E.hooks_session.hook(json.dumps(self.data()))

        self.assertEqual(self.builds(run), 1)


class EmitRules(Snap):
    def data(self, session="sb"):
        return {
            "cwd": self.b,
            "session_id": session,
            "transcript_path": str(self.transcript(session)),
        }

    def fresh(self, session="sb"):
        self.db.execute("DELETE FROM delivered")
        mark_delivered(self.db, session, 0)

    @new
    def test_a_write_that_fails_acknowledges_nothing(self):  # no emission, no acknowledgement
        self.fresh()

        def broken(_text):
            raise OSError("pipe closed")

        with self.assertRaises(OSError):
            self.E.hooks_prompt.prompt_context(self.db, self.data(), None, None, broken)
        self.assertEqual(self.delivered("sb"), 0)
        self.assertIn(
            "b home",
            self.E.hooks_prompt.prompt_context(
                self.db, self.data(), None, None, lambda _text: None
            ),
            "the unseen note is still owed",
        )

    @new
    def test_routing_is_resolved_inside_each_snapshot_including_a_retry(self):
        from tabstop.core import readctx

        self.fresh()
        seen = []
        real = self.E.projects.attribute

        def attribute(cwd, current="", *args, **kwargs):
            seen.append(self.E.store_scope.scope_folders(self.db))
            return real(cwd, current, *args, **kwargs)

        changed = []

        def once(stage):
            if stage == "rendered" and not changed:
                changed.append(1)
                self.E.store_scope.add_scope(self.other(), self.a)

        readctx.on_render = once
        try:
            with mock.patch.object(self.E.projects, "attribute", attribute):
                self.E.hooks_prompt.prompt_context(self.db, self.data(), None, None)
        finally:
            readctx.on_render = None
        self.assertEqual(len(seen), 2, "attribution ran once per snapshot, the retry included")

    @new
    def test_a_folder_closed_in_the_delivered_snapshot_shows_and_acknowledges_nothing(self):
        from tabstop.core import readctx

        self.fresh()

        def close_it(stage):
            if stage == "rendered":
                self.E.store_scope.remove_scope(self.other(), self.b)

        readctx.on_render = close_it
        try:
            text = self.E.hooks_prompt.prompt_context(self.db, self.data(), None, None)
        finally:
            readctx.on_render = None
        self.assertEqual(text, "")
        self.assertEqual(self.delivered("sb"), 0)


class ProbeCount(Snap):
    def probes(self, folders):
        base = os.path.realpath(self.dir / "deep")
        paths = []
        for index in range(folders):
            path = os.path.join(base, "a", "b", "c", "d", f"p{index % 5}", f"s{index}")
            os.makedirs(os.path.join(path, "inner"), exist_ok=True)
            paths.append(os.path.join(path, "inner"))
        self.db.execute("DELETE FROM folders")
        self.db.executemany("INSERT INTO folders (cwd) VALUES (?)", [(p,) for p in paths])
        counts = []
        real_stat, real_lstat = os.stat, os.lstat

        def stat(*a, **k):
            counts.append(1)
            return real_stat(*a, **k)

        def lstat(*a, **k):
            counts.append(1)
            return real_lstat(*a, **k)

        scope = self.E.store_scope.scope_folders(self.db)
        with mock.patch("os.stat", stat), mock.patch("os.lstat", lstat):
            self.E.projects.authorize_folders(self.db, scope)
        return len(counts), len({os.path.dirname(p) for p in paths} | set(paths))

    @new
    def test_probes_grow_with_distinct_directories_not_folders_times_depth(self):
        few, few_dirs = self.probes(10)
        many, many_dirs = self.probes(80)
        depth = len(os.path.realpath(self.dir).split(os.sep)) + 7
        self.assertLessEqual(
            many,
            4 * many_dirs + 4 * depth,
            f"{many} probes for {many_dirs} directories: not folders x depth",
        )
        self.assertLess(many, 80 * depth, "far fewer probes than one walk per folder")
        self.assertLess(
            (many - few) / (many_dirs - few_dirs),
            4.5,
            "each extra directory costs a bounded number of probes",
        )

    @new
    def test_nothing_survives_to_the_next_build(self):
        folder = os.path.realpath(self.dir / "late")
        os.makedirs(folder)
        self.db.execute("INSERT OR IGNORE INTO folders (cwd) VALUES (?)", (folder,))
        scope = self.E.store_scope.scope_folders(self.db)
        self.assertNotIn(folder, self.E.projects.authorize_folders(self.db, scope))
        os.makedirs(os.path.join(folder, ".git"))
        self.E.store_scope.add_scope(self.db, folder)
        scope = self.E.store_scope.scope_folders(self.db)
        self.assertIn(
            folder,
            self.E.projects.authorize_folders(self.db, scope),
            "a repository that appeared is seen by the next build",
        )

    @new
    def test_a_repository_appearing_between_snapshots_is_seen_by_the_project_table(self):
        from tabstop.core import readctx

        plain = os.path.realpath(self.dir / "plain")
        project = os.path.join(plain, "x")
        os.makedirs(project)
        self.db.execute("INSERT INTO project_paths (path, project) VALUES (?, 'px')", (project,))
        self.E.store_scope.add_scope(self.db, plain)
        first = readctx.ReadContext(self.db)
        try:
            self.assertIn(
                "px", first.meta.roots, "a folder inside a chosen non-repository folder shows"
            )
        finally:
            first.close()
        os.makedirs(
            os.path.join(project, ".git")
        )  # it becomes a repository of its own, which the scope does not choose
        second = readctx.ReadContext(self.db)
        try:
            self.assertNotIn(
                "px", second.meta.roots, "the next snapshot resolves the filesystem again"
            )
        finally:
            second.close()


class CleaningBound(unittest.TestCase):
    """Cleaning is done at print time, so it must cost microseconds a note against the hook's
    budget. These bounds are far above the measured cost and fail only on a real slowdown."""

    NOTE = (
        "cnry09 **bold09** \u202ertl\u2069 \x1b]8;;https://x\x07link\x1b]8;;\x07 "
        "password=hunter2 the work goes on with plain words in ~/work"
    )

    def test_cleaning_a_thousand_notes_and_excerpts_is_fast(self):
        import time

        from tabstop.core import textclean

        message = "Fix the login bug please. Then ship it. " * 5
        started = time.perf_counter()
        for _ in range(1000):
            textclean.clean(self.NOTE, "NOTE")
        notes = time.perf_counter() - started
        started = time.perf_counter()
        for _ in range(1000):
            textclean.clean(message, "EXCERPT")
        excerpts = time.perf_counter() - started
        self.assertLess(notes, 1.5, f"1000 notes took {notes:.2f}s")
        self.assertLess(excerpts, 2.5, f"1000 excerpts took {excerpts:.2f}s")


if __name__ == "__main__":
    unittest.main()
