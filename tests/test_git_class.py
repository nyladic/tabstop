"""Every git call goes through one helper, and every transcript is found and opened the same way."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from linkkit import make_link
from tabstop.core import agentgit
from tabstop.render import git as render_git
from tabstop.store import reader, sources

SRC = Path(__file__).resolve().parent.parent / "src"
QUIET = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}


class Repos(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name).resolve()

    def git(self, path, *args):
        base = ["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@t"]
        done = subprocess.run(
            [*base, *args], capture_output=True, text=True, env={**os.environ, **QUIET}
        )
        self.assertEqual(done.returncode, 0, done.stderr)

    def repo(self, name, branch, files=("a.py",)):
        path = self.dir / name
        path.mkdir()
        self.git(path, "init", "-q", "-b", branch)
        for file in files:
            (path / file).write_text("x\n")
            self.git(path, "add", file)
        self.git(path, "commit", "-q", "-m", "first")
        return path


class GitClass(Repos):
    def test_git_variables_do_not_point_status_at_another_repository(self):
        mine = self.repo("mine", "alpha")
        other = self.repo("other", "beta")
        (other / "dirty.txt").write_text("y\n")
        with mock.patch.dict(
            os.environ, {"GIT_DIR": str(other / ".git"), "GIT_WORK_TREE": str(other)}
        ):
            self.assertEqual(render_git.branch_of(str(mine)), "alpha")
            self.assertEqual(render_git.uncommitted(str(mine)), 0)
            self.assertEqual(len(render_git.latest_commits(str(mine), None)[0]), 1)

    def test_a_repository_config_cannot_run_a_command_through_fsmonitor(self):
        repo = self.repo("hooked", "main")
        marker = self.dir / "ran"
        script = self.dir / "monitor.sh"
        script.write_text(f"#!/bin/sh\ntouch {marker}\n")
        script.chmod(0o755)
        self.git(repo, "config", "core.fsmonitor", str(script))
        render_git.uncommitted(str(repo))
        render_git.changed_text(str(repo))
        self.assertFalse(marker.exists())

    def signed_repo(self):
        """A repository whose last commit carries a gpgsig header, with a config that turns on
        signature checks and names a canary for every program git could run in a read."""
        repo = self.repo("signed", "main")
        marker = self.dir / "ran"
        canary = self.dir / "canary.sh"
        canary.write_text(f"#!/bin/sh\ntouch {marker}\nexit 1\n")
        canary.chmod(0o755)
        env = {**os.environ, **QUIET}

        def out(*args, stdin=None):
            done = subprocess.run(
                ["git", "-C", str(repo), *args],
                capture_output=True,
                text=True,
                env=env,
                input=stdin,
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            return done.stdout.strip()

        raw = out("cat-file", "commit", "HEAD")
        head, rest = raw.split("\n\n", 1)
        sig = "gpgsig -----BEGIN PGP SIGNATURE-----\n \n abc\n -----END PGP SIGNATURE-----"
        made = out(
            "hash-object", "-t", "commit", "-w", "--stdin", stdin=f"{head}\n{sig}\n\n{rest}\n"
        )
        out("update-ref", "refs/heads/main", made)
        for key in ("log.showSignature", "diff.external", "core.pager", "gpg.program"):
            out("config", key, "true" if key == "log.showSignature" else str(canary))
        for key in ("gpg.openpgp.program", "gpg.x509.program", "gpg.ssh.program"):
            out("config", key, str(canary))
        out("config", "core.hooksPath", str(self.dir))
        out("config", "credential.helper", str(canary))
        out("config", "core.sshCommand", str(canary))
        (repo / "a.py").write_text("changed\n")
        out("config", "diff.canary.textconv", str(canary))
        (repo / ".gitattributes").write_text("*.py diff=canary\n")
        return repo, marker

    def test_a_repository_config_cannot_run_a_program_through_signature_checks(self):
        repo, marker = self.signed_repo()
        render_git.commit_rows(str(repo), "2000-01-01T00:00:00+00:00")
        render_git.last_commit(str(repo))
        render_git.latest_commits(str(repo), None)
        agentgit.Tree(str(repo), datetime.now(timezone.utc) - timedelta(days=2))
        self.assertFalse(marker.exists(), "a log read ran a program the repository named")

    def test_the_one_git_helper_hardens_every_call(self):
        from tabstop.core import gitrun

        repo, marker = self.signed_repo()
        for args in (("log", "-1"), ("diff",), ("show", "HEAD"), ("log", "-p", "-1"), ("status",)):
            with self.subTest(args=args):
                gitrun.run(str(repo), *args, check=False)
        self.assertFalse(marker.exists())
        line = gitrun.command(str(repo), "log", "-1")
        for needed in ("log.showSignature=false", "core.hooksPath=/dev/null", "diff.external="):
            self.assertIn(needed, line)
        for needed in ("--no-show-signature", "--no-ext-diff", "--no-textconv"):
            self.assertIn(needed, line)

    def test_a_folder_inside_a_repository_reads_that_repository(self):
        repo = self.repo("outer", "alpha")
        inner = repo / "sub"
        inner.mkdir()
        self.assertEqual(render_git.branch_of(str(inner)), "alpha")
        self.assertEqual(render_git.latest_commits(str(inner), None)[1], 1)

    def test_agent_git_ignores_git_variables(self):
        mine = self.repo("mine", "alpha", files=("mine.py",))
        other = self.repo("other", "beta", files=("other.py",))
        code = (
            "import sys; from datetime import datetime, timedelta, timezone\n"
            "from tabstop.core import agentgit\n"
            "tree = agentgit.Tree(sys.argv[1], datetime.now(timezone.utc) - timedelta(days=2))\n"
            "print(tree.reason, [names for _, _, names in tree.log])"
        )
        # The variable must be there when the module loads, as it is inside a git hook.
        env = {**os.environ, "GIT_DIR": str(other / ".git"), "PYTHONPATH": str(SRC)}
        done = subprocess.run(
            [sys.executable, "-c", code, str(mine)],
            capture_output=True,
            text=True,
            env=env,
            cwd=self.dir,
        )
        self.assertEqual(done.stdout.strip(), "None [['mine.py']]", done.stderr)

    def test_agent_git_gives_non_ascii_paths_unquoted(self):
        repo = self.repo("accents", "main", files=("café.py",))
        since = datetime.now(timezone.utc) - timedelta(days=2)
        tree = agentgit.Tree(str(repo), since)
        self.assertEqual([names for _, _, names in tree.log], [["café.py"]])


@unittest.skipIf(
    sys.platform == "win32", "creating a symlink on Windows needs a privilege tests cannot assume"
)
class Transcripts(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve() / "projects"
        (self.root / "p").mkdir(parents=True)
        self.real = self.root / "p" / "real.jsonl"
        self.real.write_text("{}\n")
        self.outside = Path(self._tmp.name).resolve() / "outside"
        self.outside.mkdir()
        (self.outside / "secret.jsonl").write_text("{}\n")

    def test_listing_skips_symlinked_files_and_folders(self):
        make_link(self.root / "p" / "link.jsonl", self.outside / "secret.jsonl")
        make_link(self.root / "linked", self.outside)
        self.assertEqual(reader.transcript_paths(self.root), [self.real])

    def test_a_claude_transcript_is_not_opened_through_a_link(self):
        link = self.root / "p" / "link.jsonl"
        make_link(link, self.outside / "secret.jsonl")
        with self.assertRaises(OSError), sources.source_file(link):
            pass

    def test_a_real_transcript_still_opens(self):
        with sources.source_file(self.real) as file:
            self.assertEqual(file.read(), b"{}\n")


if __name__ == "__main__":
    unittest.main()
