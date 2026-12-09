"""`tabstop resume` and the snapshot lines of `tabstop agents`, from agent-snapshot's trace file.

The trace file is a fake one in the test folder, and every test reads it only through
TABSTOP_SNAPSHOT_TRACE, so the real one is never touched. See specs/agent-resume-spec.md.
"""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import contextlib
import io
import json
import os
import shlex
import sys
import unittest
from contextlib import redirect_stdout
from datetime import timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from tabstop.cli import main as cli_main
from tabstop.core import snapshots
from tabstop.store import scope
from test_agents import Agents
from test_cli import RECENT

SNAP_A = "1" * 40  # digits only, so the hygiene check never reads them as real ids
SNAP_B = "2" * 40
HEAD = "3" * 40
COMMIT = "abc1234"  # the fake commit world() records


class Trace(Agents):
    """A fake trace file beside the store, written as agent-snapshot writes it."""

    def setUp(self):
        super().setUp()
        self.trace_file = self.dir / "trace.jsonl"
        self.env["TABSTOP_SNAPSHOT_TRACE"] = str(self.trace_file)
        self.store = self.dir / "store" / "alpha-1234abcd.git"
        self.store.mkdir(parents=True)
        self.env["AGENT_SNAPSHOT_STORE"] = str(self.store.parent)  # where restore looks

    def snap(
        self,
        session,
        agent,
        *,
        repo="/work/alpha",
        at=None,
        snapshot=SNAP_A,
        head=HEAD,
        branch="main",
        store=None,
    ) -> dict:
        moment = (at or RECENT + timedelta(minutes=5)).isoformat()
        return {
            "at": moment,
            "session": session,
            "agent": agent,
            "repo": repo,
            "branch": branch,
            "head": head,
            "snapshot": snapshot,
            "ref": f"refs/snapshots/{session}/{agent}",
            "tool": "Edit",
            "store": str(store or self.store),
        }

    def write(self, *lines, raw=""):
        for line in lines:  # each store holds its ref, as agent-snapshot leaves it
            if Path(line["store"]).is_dir():
                ref = Path(line["store"]) / line["ref"]
                ref.parent.mkdir(parents=True, exist_ok=True)
                ref.write_text(line["snapshot"] + "\n")
        text = "".join(json.dumps(line, separators=(",", ":")) + "\n" for line in lines)
        self.trace_file.write_text(raw + text)

    def world(self):
        main = self.main()
        run = self.agent(main, steps=[("edit", "a.py"), ("test", True), ("commit", "abc1234")])
        return main, run

    def resume(self, *arguments, code=0):
        out = self.run_tabstop("resume", *arguments)
        self.assertEqual(out.returncode, code, out.stderr)
        return out


class Detail(Trace):
    def test_detail_shows_the_last_snapshot(self):
        main, run = self.world()
        older = self.snap(main.session, run.agent, snapshot=SNAP_B, branch="old")
        newer = self.snap(main.session, run.agent, at=RECENT + timedelta(minutes=9))
        self.write(older, newer)
        lines = self.lines(run.id)
        start = lines.index("Saved work") + 1
        saved = lines[start : lines.index("", start)]
        command = f"agent-snapshot restore {main.session}/{run.agent} /work/alpha-{run.id}"
        self.assertEqual(len(saved), 2, lines)  # one repo, so one point and its command
        self.assertRegex(saved[0], r"^1\. alpha on main, today \d\d:\d\d$")
        self.assertEqual(saved[1], f"   {command}")
        self.assertNotIn("on old", "\n".join(lines))  # the older snapshot's branch is not shown
        self.assertNotIn(SNAP_B[:7], "\n".join(lines))
        found = self.entry(run)["snapshots"]
        self.assertTrue(found["known"])
        self.assertEqual(found["outside"], 0)
        [repo] = found["repos"]
        self.assertEqual((repo["snapshot"], repo["short"]), (SNAP_A, SNAP_A[:7]))
        self.assertEqual((repo["branch"], repo["head"]), ("main", HEAD))
        self.assertEqual(repo["restore"], command)
        self.assertTrue(repo["store_present"])

    def test_missing_trace_changes_nothing(self):
        _, run = self.world()
        lines = self.lines(run.id)
        self.assertNotIn("Saved work", lines)
        self.assertEqual(self.entry(run)["snapshots"], {"known": False, "repos": [], "outside": 0})

    def test_no_line_says_so(self):
        main, run = self.world()
        self.write(self.snap(main.session, "someoneelse0000000"))
        lines = self.lines(run.id)
        self.assertEqual(lines[lines.index("Saved work") + 1], "1. None recorded for this run.")
        self.assertEqual(self.entry(run)["snapshots"], {"known": True, "repos": [], "outside": 0})

    def test_a_gone_store_is_said(self):
        main, run = self.world()
        self.write(self.snap(main.session, run.agent, store=self.dir / "gone.git"))
        found = [line for line in self.lines(run.id) if "its store is gone" in line]
        self.assertEqual(len(found), 1)
        self.assertIn("cannot be restored", found[0])


class Join(Trace):
    def test_same_agent_other_session_is_not_joined(self):
        _, run = self.world()
        self.write(self.snap("another-session", run.agent))
        self.assertEqual(self.entry(run)["snapshots"]["repos"], [])

    def test_main_line_joins_the_main_run(self):
        main, _run = self.world()
        self.write(self.snap(main.session, "main"))
        entries = self.data()["agents"]
        mains = [e for e in entries if e["kind"] == "main"]
        subs = [e for e in entries if e["kind"] == "subagent"]
        self.assertEqual(len(mains[0]["snapshots"]["repos"]), 1)
        self.assertEqual(subs[0]["snapshots"]["repos"], [])

    def test_ignored_repo_is_counted_not_named(self):
        main, run = self.world()
        db = self.db()
        scope.ignore(db, "/work/secret")
        db.commit()
        hidden = self.dir / "store" / "s.git"
        hidden.mkdir()
        self.write(
            self.snap(main.session, run.agent),
            self.snap(main.session, run.agent, repo="/work/secret", store=hidden),
        )
        out = self.agents(run.id).stdout + self.agents(run.id, "--json").stdout
        self.assertNotIn("secret", out)
        self.assertIn("2. 1 repo in folders you ignored", out)
        found = self.entry(run)["snapshots"]
        self.assertEqual((len(found["repos"]), found["outside"]), (1, 1))
        # the hidden repo has its own store, so agent-snapshot restore could pick it
        self.assertTrue(found["repos"][0]["restore"].startswith("git clone"))

    def test_a_repo_outside_the_installed_folders_is_shown(self):
        main, run = self.world()
        self.only("/work/alpha")
        self.write(self.snap(main.session, run.agent, repo="/work/other"))
        [repo] = self.entry(run)["snapshots"]["repos"]
        self.assertEqual(repo["repo"], "/work/other")

    def test_a_worktree_line_joins_its_agent(self):
        main, run = self.world()
        agent = run.agent + ".wt-alpha-feature"
        self.write(self.snap(main.session, agent, repo="/work/alpha-feature"))
        [repo] = self.entry(run)["snapshots"]["repos"]
        self.assertEqual(repo["ref"], f"refs/snapshots/{main.session}/{agent}")
        self.assertIn(f"agent-snapshot restore {main.session}/{agent} ", repo["restore"])

    def test_another_store_holding_the_ref_gets_git_commands(self):
        main, run = self.world()
        line = self.snap(main.session, run.agent)
        other = self.dir / "store" / "old-0000ffff.git"  # its trace line was pruned
        other.mkdir()
        (other / "packed-refs").write_text(f"{SNAP_B} {line['ref']}\n")
        self.write(line)
        [repo] = self.entry(run)["snapshots"]["repos"]
        self.assertTrue(repo["restore"].startswith("git clone -q " + str(self.store)), repo)

    def test_a_store_restore_does_not_search_gets_git_commands(self):
        main, run = self.world()
        self.env["AGENT_SNAPSHOT_STORE"] = str(self.dir / "elsewhere")
        self.write(self.snap(main.session, run.agent))
        [repo] = self.entry(run)["snapshots"]["repos"]
        self.assertTrue(repo["restore"].startswith("git clone -q " + str(self.store)), repo)

    def test_a_store_ref_older_than_the_trace_gets_the_exact_snapshot(self):
        main, run = self.world()
        line = self.snap(main.session, run.agent)
        self.write(line)
        (self.store / line["ref"]).write_text(SNAP_B + "\n")  # the copy to the store failed
        [repo] = self.entry(run)["snapshots"]["repos"]
        self.assertTrue(repo["restore"].startswith("git clone -q "), repo)
        self.assertTrue(repo["restore"].endswith(" " + SNAP_A), repo)

    def test_bad_lines_are_skipped(self):
        main, run = self.world()
        good = self.snap(main.session, run.agent)
        bad = {**good, "snapshot": "not-a-sha"}
        self.write(bad, good, raw=f'{{"agent":"{run.agent}", broken\n[1,2]\n')
        [repo] = self.entry(run)["snapshots"]["repos"]
        self.assertEqual(repo["snapshot"], SNAP_A)

    def test_trace_is_never_written(self):
        main, run = self.world()
        self.write(self.snap(main.session, run.agent))
        before = (self.trace_file.read_bytes(), os.stat(self.trace_file).st_mtime_ns)
        self.agents(run.id)
        self.agents("--json")
        self.resume(run.id)
        self.resume(run.id, "--json")
        after = (self.trace_file.read_bytes(), os.stat(self.trace_file).st_mtime_ns)
        self.assertEqual(before, after)

    def test_the_list_view_never_reads_the_trace(self):
        main, run = self.world()
        self.write(self.snap(main.session, run.agent))
        self.agents()  # read the transcripts first, in a child process
        calls = {}
        for extra in ([], ["--json"]):
            spy = mock.Mock(wraps=snapshots.read)
            out = io.StringIO()
            with (
                mock.patch.dict(os.environ, {**self.env, "TABSTOP_READER": "off"}),
                mock.patch.object(sys, "argv", ["tabstop", "agents", *extra]),
                mock.patch.object(snapshots, "read", spy),
                redirect_stdout(out),
                contextlib.suppress(SystemExit),
            ):
                cli_main.main()
            self.assertIn(run.id, out.getvalue())
            calls[bool(extra)] = spy.call_count
        self.assertEqual(calls, {False: 0, True: 1})


class Resume(Trace):
    def test_the_task_reads_the_same_in_the_asked_line_brief_and_json(self):
        """A task is cleaned as a note wherever resume shows it, on the screen and in JSON."""
        import json
        import os

        home = os.path.expanduser("~")
        main = self.main()
        run = self.agent(main, f"Split **the** module in {home}/proj", steps=[("edit", "a.py")])
        out = self.resume(run.id).stdout
        want = "Split the module in ~/proj"
        asked = next(line for line in out.splitlines() if line.startswith("asked"))
        self.assertIn(want, asked)
        self.assertIn(want, out[out.index("Brief for a new agent") :])
        self.assertNotIn("**the**", out)
        data = json.loads(self.run_tabstop("resume", run.id, "--json").stdout)
        self.assertIn(want, json.dumps(data))
        self.assertNotIn("**the**", json.dumps(data))

    def test_resume_screen(self):
        main, run = self.world()
        self.write(self.snap(main.session, run.agent))
        out = self.resume(run.id).stdout
        lines = out.splitlines()
        self.assertEqual(lines[0], "Worker " + run.id)
        labels = [line.split()[0] for line in lines if line[:1].isalpha()]
        for label in ("project", "asked", "status", "stopped"):
            self.assertIn(label, labels, out)
        self.assertIn("Saved work", lines)
        stopped = next(line for line in lines if line.startswith("stopped"))
        self.assertIn("on main", stopped)
        self.assertIn(f"at {HEAD[:7]}", stopped)
        self.assertIn("a.py", out)
        self.assertIn("passed after its last edit", out)
        command = f"agent-snapshot restore {main.session}/{run.agent} /work/alpha-{run.id}"
        self.assertIn(f"   {command}", lines)
        brief = out[out.index("Brief for a new agent") :]
        self.assertIn("split the module", brief)
        self.assertIn(f"Its last snapshot {SNAP_A[:7]}", brief)
        self.assertIn(command, brief)
        self.assertIn("abc1234", brief)
        self.assertIn("when the repo was on branch main at commit 3333333", " ".join(brief.split()))

    def test_a_terminal_keeps_the_restore_command_whole(self):
        # Found in the 0.3.0 hand test. On a real terminal the last wrap split the restore
        # command over two lines and squeezed its label, so it no longer copied whole.
        import pty
        import re as regex
        import subprocess

        from test_output import ROOT, drain_terminal

        main, run = self.world()
        self.write(self.snap(main.session, run.agent))
        command = f"agent-snapshot restore {main.session}/{run.agent} /work/alpha-{run.id}"
        for arguments in (("resume", run.id), ("agents", "--id", run.id)):
            leader, follower = pty.openpty()
            environment = {**self.env, "COLUMNS": "40", "TERM": "xterm", "NO_COLOR": "1"}
            process = subprocess.Popen(
                [sys.executable, str(ROOT / "tabstop.py"), *arguments],
                stdin=follower,
                stdout=follower,
                stderr=subprocess.PIPE,
                env=environment,
                cwd=self.dir,
                text=True,
            )
            raw = drain_terminal(leader, follower, process)
            os.close(leader)
            process.wait(timeout=60)
            process.stderr.close()
            lines = (
                regex.sub(r"\r+\n", "\n", regex.sub(r"\x1b\[[0-9;]*m", "", raw.decode())).splitlines()
            )
            self.assertIn(f"   {command}", lines, arguments)

    def test_resume_json(self):
        main, run = self.world()
        self.write(self.snap(main.session, run.agent))
        data = json.loads(self.resume(run.id, "--json").stdout)
        self.assertEqual(data["version"], 1)
        self.assertEqual((data["id"], data["task"]), (run.id, "split the module"))
        self.assertEqual(data["stopped"]["branch"], "main")
        self.assertEqual(data["stopped"]["last_commit"], HEAD)
        self.assertEqual(data["stopped"]["snapshot"]["snapshot"], SNAP_A)
        self.assertEqual(data["changed"]["files"], ["a.py"])
        self.assertEqual(data["changed"]["commits"], ["abc1234"])
        self.assertEqual(data["tests"]["state"], "ok")
        self.assertEqual(len(data["restore"]), 1)
        self.assertIn(data["restore"][0], data["brief"])
        text = self.resume(run.id).stdout
        self.assertIn(" ".join(data["brief"].split()), " ".join(text.split()))

    def test_resume_with_no_trace_file_says_it_cannot_tell(self):
        _main, run = self.world()
        out = self.resume(run.id).stdout
        self.assertIn("no snapshot trace found", out)
        self.assertIn("cannot say whether its files were saved", out)

    def test_resume_with_no_trace_line_says_so(self):
        _main, run = self.world()
        self.write(self.snap("other-session", "other-agent"))
        out = self.resume(run.id).stdout
        flat = " ".join(out.split())  # the stopped line may wrap
        self.assertIn("no snapshot recorded", flat)
        self.assertIn("at " + COMMIT, flat)
        data = json.loads(self.resume(run.id, "--json").stdout)
        self.assertEqual((data["restore"], data["stopped"]["snapshot"]), ([], None))
        self.assertEqual(data["stopped"]["last_commit"], "abc1234")

    def test_prefix_and_ambiguous(self):
        main = self.main()
        one = self.agent(main, agent_id="zz12cd34ef56aa0001")
        self.agent(main, agent_id="zz12cd34ef56bb0002")
        self.assertIn("Worker " + one.id, self.resume("zz12cd34ef56aa").stdout)
        self.assertIn("Worker " + one.id, self.resume(one.id).stdout)
        out = self.resume("zz12cd34", code=2)
        self.assertEqual(out.stdout, "")
        self.assertIn("matches 2 agents", out.stderr)

    def test_unknown_id(self):
        self.world()
        out = self.resume("zzzzzzz", code=2)
        self.assertEqual(out.stdout, "")
        self.assertIn("No agent matches zzzzzzz", out.stderr)

    def test_two_repos_get_git_commands(self):
        main, run = self.world()
        other = self.dir / "store" / "beta-1234abcd.git"
        other.mkdir()
        self.write(
            self.snap(main.session, run.agent),
            self.snap(main.session, run.agent, repo="/work/alpha/sub", store=other),
        )
        data = json.loads(self.resume(run.id, "--json").stdout)
        self.assertEqual(len(data["restore"]), 2)
        for command, store in zip(data["restore"], (self.store, other)):
            self.assertTrue(command.startswith(f"git clone -q {shlex.quote(str(store))} "), command)
            self.assertNotIn("agent-snapshot restore", command)

    def test_a_snapshot_with_no_head_shows_no_commit(self):
        main, run = self.world()
        self.write(self.snap(main.session, run.agent, head=""))  # an unborn repo has no HEAD
        out = self.resume(run.id).stdout
        stopped = next(line for line in out.splitlines() if line.startswith("stopped"))
        self.assertNotIn(" at ", stopped)
        self.assertIn("on main", stopped)
        brief = out[out.index("Brief for a new agent") :]
        self.assertNotIn("at commit", brief)
        self.assertNotIn("last recorded commit", brief)
        data = json.loads(self.resume(run.id, "--json").stdout)
        self.assertIsNone(data["stopped"]["last_commit"])

    def test_two_repos_brief_names_each_restore(self):
        main, run = self.world()
        other = self.dir / "store" / "beta-1234abcd.git"
        other.mkdir()
        self.write(
            self.snap(main.session, run.agent, at=RECENT + timedelta(minutes=9)),
            self.snap(main.session, run.agent, repo="/work/beta", store=other),
        )
        data = json.loads(self.resume(run.id, "--json").stdout)
        brief = data["brief"]
        self.assertNotIn("this command", brief)
        self.assertNotIn("the folder it makes", brief)
        lines = brief.splitlines()
        for repo, folder in (("/work/alpha", "/work/alpha-"), ("/work/beta", "/work/beta-")):
            command = next(c for c in data["restore"] if f" {folder}{run.id} " in c)
            said = lines[lines.index(command) - 2]
            self.assertIn(repo, said)
            self.assertIn(folder + run.id, said)
        self.assertIn(f"start in /work/alpha-{run.id}", brief)

    def test_the_brief_says_what_a_snapshot_leaves_out(self):
        main, run = self.world()
        self.write(self.snap(main.session, run.agent))
        brief = json.loads(self.resume(run.id, "--json").stdout)["brief"]
        self.assertIn("untracked files named like secrets, such as .env", brief)

    def test_the_brief_names_a_gone_store(self):
        main, run = self.world()
        gone = self.dir / "store" / "gone-0000ffff.git"
        self.write(
            self.snap(main.session, run.agent, at=RECENT + timedelta(minutes=9)),
            self.snap(main.session, run.agent, repo="/work/beta", store=gone),
        )
        brief = json.loads(self.resume(run.id, "--json").stdout)["brief"]
        self.assertIn(f"The store for /work/beta is gone, so its snapshot {SNAP_A[:7]}", brief)
        self.write(self.snap(main.session, run.agent, store=gone))
        brief = json.loads(self.resume(run.id, "--json").stdout)["brief"]
        self.assertIn("The store for /work/alpha is gone", brief)
        self.assertIn("Work in /work/alpha.", brief)

    def test_resume_never_calls_a_model(self):
        _main, run = self.world()
        self.pin_path(False)  # no claude on PATH; a call would fail the command
        self.resume(run.id)


if __name__ == "__main__":
    unittest.main()
