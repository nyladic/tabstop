"""the default project (the current folder's) is resolved inside every snapshot attempt, a retry
included, never before it."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import io
import unittest
from contextlib import redirect_stdout
from unittest import mock

import readlib
from linkkit import make_link
from readlib import NOW, Case, new
from tabstop.cli.commands import status

R = readlib.readctx()


class Default(Case):
    def setUp(self):
        super().setUp()
        self.repos = {}
        for name in ("alpha", "beta"):
            repo = self.dir / name
            (repo / ".git").mkdir(parents=True)
            self.repos[name] = str(repo.resolve())
            self.talk(
                name[0] + "1",
                self.repos[name],
                f"tabstop decided: {name.upper()}ITEM here",
                uuids=[f"d8-{name}"],
            )
        self.read()
        self.scope_only(*self.repos.values())
        self.here = self.dir / "here"
        make_link(self.here, self.repos["alpha"])
        patch = mock.patch("os.getcwd", lambda: str(self.here))
        patch.start()
        self.addCleanup(patch.stop)

    def retarget_during_first_render(self):
        done = []

        def once(stage):
            if stage == "rendered" and not done:
                done.append(1)
                self.here.unlink()
                make_link(self.here, self.repos["beta"])
                self.E.store_scope.add_scope(
                    self.other(), str(self.dir / "unrelated")
                )  # a scope change forces the retry

        R.on_render = once
        self.addCleanup(setattr, R, "on_render", None)

    @new
    def test_status_resolves_the_default_project_inside_the_retry(self):

        self.retarget_during_first_render()
        out = io.StringIO()
        with redirect_stdout(out):
            status.status(self.db, "", NOW, everything=True)
        self.assertIn("BETAITEM", out.getvalue())
        self.assertNotIn(
            "ALPHAITEM", out.getvalue(), "the default project was chosen before the snapshot"
        )

    @new
    def test_status_keeps_an_explicit_project_as_given(self):

        self.retarget_during_first_render()
        out = io.StringIO()
        with redirect_stdout(out):
            status.status(self.db, "alpha", NOW, everything=True)
        self.assertIn("ALPHAITEM", out.getvalue())
        self.assertNotIn("BETAITEM", out.getvalue())


if __name__ == "__main__":
    unittest.main()
