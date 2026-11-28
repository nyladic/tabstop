"""the per-project reads print the bytes the all-purpose view prints: card and the project view of a
snapshot against `view()`."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import unittest

import readlib
from readlib import NOW, SHAPES, Case, api

R = readlib.readctx()


class ProjectView(Case):
    def check_store(self):
        full = readlib.oracle().view.view(self.db, NOW)
        for project in sorted(set(full.roots) | {s.project for s in full.statuses}):
            if not readlib.oracle().view.resolve(self.db, full, project)[
                0
            ]:  # a shared ID names no project: every surface answers with nothing
                continue
            ctx = R.ReadContext(self.db, now=NOW)
            try:
                got = R.project_view(ctx, project)[0]
                want = [s for s in full.statuses if s.project == project]
                self.assertEqual(
                    [readlib.fields(s) for s in got.statuses],
                    [readlib.fields(s) for s in want],
                    project,
                )
                self.assertEqual(
                    sorted(i[:3] for i in got.unnoted),
                    sorted(i[:3] for i in full.unnoted if i[2] == project),
                    f"unnoted {project}",
                )
                self.assertEqual(
                    self.E.render_card.card(self.db, project, NOW, ctx=ctx),
                    self.E.render_card.card(self.db, project, NOW),
                    f"card {project}",
                )
                self.assertEqual(
                    self.E.render_status.status_view(self.db, project, NOW, ctx=ctx),
                    self.E.render_status.status_view(self.db, project, NOW),
                    f"status {project}",
                )
            finally:
                ctx.close()

    @api
    def test_project_view_and_card_equal_the_full_view_on_fixtures(self):
        for index, shape in enumerate(SHAPES):
            with self.subTest(shape=shape):
                self.fresh_store(f"v-{index}")
                readlib.build_shape(self, shape, index + 1)
                self.read()
                self.check_store()

    @api
    def test_project_view_and_card_equal_the_full_view_randomized(self):
        for seed in range(6):
            with self.subTest(seed=seed):
                self.fresh_store(f"vr-{seed}")
                readlib.randomized(self, seed)
                self.check_store()

    @api
    def test_prompt_delta_equals_the_full_view_changes(self):
        """The oracle for the prompt text is `_changes`, which tests cannot be (they call
        `_changes`)."""
        for seed in range(4):
            self.fresh_store(f"pd-{seed}")
            readlib.randomized(self, seed)
            for session, project in [
                (r["session"], r["project"])
                for r in self.sql(
                    "SELECT DISTINCT session, project FROM event_rows WHERE project != ''"
                )
            ]:
                ctx = R.ReadContext(self.db, session=session, now=NOW)
                try:
                    cursor = R.delta_cursor(ctx, "")
                    got = R.prompt_delta(ctx, project, session, "").text
                    want = self.E.render_delta._changes(
                        self.db, project, session, "", NOW, cursor, ctx.snapshot.top
                    )
                    self.assertEqual(got, want, (seed, session, project))
                finally:
                    ctx.close()


if __name__ == "__main__":
    unittest.main()
