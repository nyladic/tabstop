"""`tabstop agents`: what every agent run did, from the transcripts, with its proof."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import builtins
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import unicodedata
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import ClassVar
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import codexfake as cf
from fake import FakeSession, FakeSubagent, spawn, spawn_result
from linkkit import make_link
from readlib import OpenSpy
from tabstop.cli import help
from tabstop.cli import main as cli_main
from tabstop.ingest import codex
from tabstop.store import actions, connection, reader, scope, sources
from tabstop.store.schema import SCHEMA_VERSION
from test_cli import RECENT, ROOT, tool_path
from test_output import Screen
from test_runs import PYTEST_BAD, PYTEST_OK, call, result

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "schema11.db"
STYLE = re.compile(r"\x1b\[([0-9;]*)m")
OUTSIDE = "1 agent ran outside your installed folders"
KEYS = {"version", "since", "until", "scope", "project", "outside", "counts", "rereading", "agents"}
COUNTS = {"agents", "done", "running", "failed", "stopped", "no_result"}
AGENT_KEYS = {
    "id",
    "run_id",
    "tool",
    "kind",
    "type",
    "task",
    "project",
    "worktree",
    "parent",
    "children",
    "outside_children",
    "depth",
    "state",
    "reason",
    "estimate",
    "marked",
    "reasons",
    "started_at",
    "ended_at",
    "last_active_at",
    "duration_ms",
    "active_ms",
    "span_ms",
    "edits",
    "changes",
    "recorded_commits",
    "tests",
    "tokens",
    "snapshots",
}
AGENT_TABLES = ("agent_runs", "agent_edits", "agent_commits")
WIDE = ("--since", "2020-01-01")  # the Codex fixtures are dated 2026-11-01


def utc() -> datetime:
    return datetime.now(timezone.utc)


def width(text: str) -> int:
    """Display columns: a wide East Asian character takes two."""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


class Opened:
    """Record every path opened through open, io.open and os.open while it is active."""

    def __enter__(self):
        self.paths, self.patches = [], []
        for owner in (builtins, io, os):
            real = owner.open

            def spy(file, *args, _real=real, **kwargs):
                self.paths.append(str(file))
                return _real(file, *args, **kwargs)

            patch = mock.patch.object(owner, "open", spy)
            patch.start()
            self.patches.append(patch)
        return self

    def __exit__(self, *rest):
        for patch in reversed(self.patches):
            patch.stop()

    def of(self, suffix):
        return [p for p in self.paths if p.endswith(suffix)]


class Run:
    """What a test needs to know about one agent it made."""

    def __init__(self, agent: str, tid: str, sub: FakeSubagent):
        self.agent, self.tid, self.sub = agent, tid, sub
        self.id = agent[-7:]


class Agents(Screen):
    """A main session at /work/alpha that launches subagents, written as real transcripts."""

    count = 0

    def main(self, name="m1", cwd="/work/alpha", at=RECENT, prompt="build the thing"):
        folder = re.sub(r"[^A-Za-z0-9]", "-", cwd)  # the folder Claude Code names after the cwd
        session = FakeSession(self.root, name, cwd=cwd, folder=folder, at=at)
        session.typed(prompt)
        return session

    @staticmethod
    def folder_of(session):
        """The project folder a main session or a subagent file sits in."""
        return session.path.parents[2 if isinstance(session, FakeSubagent) else 0].name

    def agent(
        self,
        parent,
        task="split the module",
        steps=(),
        *,
        kind="worker",
        cwd=None,
        at=None,
        step=timedelta(minutes=1),
        result_kind="completed",
        error=False,
        meta=True,
        launch=True,
        tokens=31294,
        uuid=None,
        agent_id=None,
        **fields,
    ) -> Run:
        """Launch one subagent from a main session or from another subagent: the parent's call, the
        subagent's own steps, its meta file and, when the parent saw it end, the parent's result. A
        step is ("edit", name), ("test", ok), ("commit", sha) or ("say", text)."""
        Agents.count += 1
        agent = agent_id or f"a{Agents.count:09d}{Agents.count:07d}"
        tid = f"toolu_{Agents.count:04d}"
        cwd = cwd or parent.cwd
        session = getattr(parent, "parent_session", parent.session)
        if launch:
            spawn(parent, tid, task, kind, uuid, run_in_background=result_kind == "async_launched")
        folder = self.folder_of(parent)
        sub = FakeSubagent(
            self.root, session, agent, cwd=cwd, folder=folder, at=at or parent.at, step=step
        )
        sub.typed("the brief")
        for number, (what, value) in enumerate(steps):
            if what == "edit":
                sub.tool_edit("Edit", f"{cwd}/{value}")
            elif what == "test":
                call(sub, "pytest -q", f"p{number}")
                result(sub, f"p{number}", PYTEST_OK if value else PYTEST_BAD, error=not value)
            elif what == "commit":
                call(sub, "git commit -am work", f"g{number}")
                result(sub, f"g{number}", f"[main {value}] work\n 1 file changed", error=False)
            else:
                sub.ai(value)
        if meta:
            sub.meta_file(toolUseId=tid, description=task, agentType=kind, **fields)
        if result_kind:
            spawn_result(
                parent, tid, agent, result_kind, error, totalTokens=tokens, totalDurationMs=25735
            )
        return Run(agent, tid, sub)

    def agents(self, *arguments, code=0, **options):
        out = self.run_tabstop("agents", *arguments, **options)
        self.assertEqual(out.returncode, code, out.stderr)
        return out

    def lines(self, *arguments):
        return self.agents(*arguments).stdout.splitlines()

    def line(self, run, *arguments) -> str:
        """The one row of the list that names this agent, its facts lines joined on."""
        lines = self.lines(*arguments)
        found = [number for number, line in enumerate(lines) if run.id in line]
        self.assertEqual(len(found), 1, found)
        at = found[0]
        start = lines[at].index(run.id) + len(run.id)
        row = [lines[at]]
        for more in lines[at + 1 :]:
            if not more.strip() or len(more) - len(more.lstrip(" ")) < start:
                break
            row.append(more.strip())
        return "  ".join(row)

    def data(self, *arguments):
        return json.loads(self.agents(*arguments, "--json").stdout)

    def entry(self, run, *arguments):
        found = [a for a in self.data(*arguments)["agents"] if a["id"] == run.id]
        self.assertEqual(len(found), 1, found)
        return found[0]

    def order(self, runs, *arguments):
        """The index of each run's row in the full list."""
        lines = self.lines("--all", *arguments)
        rows = [line for line in lines if len(line) - len(line.lstrip(" !")) < 10]  # no facts lines
        return {r.id: next(i for i, line in enumerate(rows) if r.id in line) for r in runs}

    def repo(self, name):
        """A real git repository with one commit, so worktrees can be added."""
        path = self.dir / name
        path.mkdir()
        self.git(path, "init", "-q", "-b", "main")
        self.commit_file(path, "base.txt", utc() - timedelta(hours=3))
        return path

    def git(self, path, *arguments, when=None):
        env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null"}
        if when:
            env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = when.isoformat()
        base = ["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@t"]
        done = subprocess.run([*base, *arguments], capture_output=True, text=True, env=env)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def commit_file(self, path, name, when=None):
        (path / name).write_text(f"{name} {when}\n")
        self.git(path, "add", name)
        self.git(path, "commit", "-q", "-m", f"add {name}", when=when)
        return self.git(path, "rev-parse", "--short", "HEAD")

    def db(self):
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        return db

    def only(self, *folders):
        """Narrow the scope before anything is read."""
        db = self.db()
        scope.remove_scope(db, None)
        for folder in folders:
            scope.add_scope(db, folder)
        db.commit()

    def rows(self, table):
        return [tuple(r) for r in self.db().execute(f"SELECT * FROM {table}")]

    def all_counts(self):
        """The row count of every table in the store."""
        db = self.db()
        names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        return {n: db.execute(f'SELECT COUNT(*) FROM "{n}"').fetchone()[0] for n in sorted(names)}

    def all_sums(self):
        """A checksum of the full content of every table."""
        db = self.db()
        names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        found = {}
        for name in sorted(names):
            rows = sorted(repr(tuple(r)) for r in db.execute(f'SELECT * FROM "{name}"'))
            found[name] = hashlib.sha256("\n".join(rows).encode()).hexdigest()
        return found

    def edit_call(self, session, tid, name):
        use = {"file_path": f"/work/alpha/{name}"}
        block = {"type": "tool_use", "id": tid, "name": "Edit", "input": use}
        session._append({"type": "assistant", "message": {"role": "assistant", "content": [block]}})

    def fill(self, run, lines=20_000):
        """Make the agent's file larger than one read batch, with one more edit at its very end."""
        text = {"role": "assistant", "content": [{"type": "text", "text": "x" * 400}]}
        base = {"type": "assistant", "isSidechain": True, "agentId": run.agent, "message": text}
        stamp = {"cwd": "/work/alpha", "timestamp": "2026-11-19T10:00:00Z"}
        filler = [json.dumps({**base, **stamp, "uuid": f"u{n}"}) for n in range(lines)]
        run.sub.raw(("\n".join(filler) + "\n").encode())
        run.sub.tool_edit("Edit", "/work/alpha/last.py")


class Status(Agents):
    def test_a_finished_subagent_is_done(self):
        run = self.agent(self.main(), steps=[("edit", "a.py")])
        row = self.line(run)
        self.assertRegex(row, r"^\s*done\s")
        for word in ("worker", "split the module", "1 edit"):
            self.assertIn(word, row)
        found = self.entry(run)
        self.assertEqual((found["state"], found["reason"]), ("done", "result"))
        self.assertEqual(found["tokens"], {"known": True, "total": 31294, "source": "claude-code"})
        self.assertFalse(found["estimate"])

    def test_the_heading_counts_every_run_including_the_main_session(self):
        main = self.main()
        self.agent(main)
        self.agent(main, at=utc() - timedelta(minutes=4), result_kind=None, finished=False)
        self.agent(main, error=True)
        first = self.lines()[0]
        self.assertEqual(
            first, "Tabstop · agents · today · 4 runs · 1 done · 1 running · 1 failed · 1 no result"
        )

    def test_an_error_result_is_failed_and_marked(self):
        run = self.agent(self.main(), error=True)
        self.assertRegex(self.line(run), r"^!\s+failed\s")
        found = self.entry(run)
        self.assertEqual((found["state"], found["reason"]), ("failed", "error-result"))
        self.assertTrue(found["marked"])
        self.assertIn("error result", self.agents(run.id).stdout)

    def test_a_failed_run_in_the_window_marked_even_if_retried(self):
        main = self.main()
        first = self.agent(main, "build the index", error=True)
        self.agent(main, "build the index", at=main.at + timedelta(minutes=30))
        self.assertTrue(self.entry(first)["marked"])
        self.assertTrue(self.line(first).startswith("!"))

    def test_an_old_failure_leaves_today_and_since_shows_it_as_failed_without_a_bang(self):
        old = utc() - timedelta(days=2)
        run = self.agent(self.main("old", at=old), error=True)
        self.assertNotIn(run.id, self.agents().stdout)
        since = old.strftime("%Y-%m-%d")
        row = self.line(run, "--since", since)
        self.assertFalse(row.startswith("!"))
        self.assertRegex(row, r"\bfailed\b")
        found = self.entry(run, "--since", since)
        self.assertEqual((found["state"], found["marked"]), ("failed", False))

    def test_marked_and_reasons_say_why(self):
        main = self.main()
        failed = self.agent(main, "bad", error=True)
        plain = self.agent(main, "fine", [("say", "ok")])
        self.assertEqual(
            (self.entry(failed)["marked"], self.entry(failed)["reasons"]),
            (True, ["failed_recently"]),
        )
        self.assertEqual((self.entry(plain)["marked"], self.entry(plain)["reasons"]), (False, []))
        reference = (Path(__file__).resolve().parent.parent / "docs" / "reference.md").read_text()
        self.assertIn("`!` marks a failure in the last 24 hours", reference)  # help links there

    def test_a_failure_within_a_day_has_a_bang_and_an_older_one_does_not(self):
        recent = self.agent(self.main("r", at=utc() - timedelta(hours=20)), "recent", error=True)
        older = self.agent(self.main("o", at=utc() - timedelta(hours=30)), "older", error=True)
        since = (utc() - timedelta(days=3)).strftime("%Y-%m-%d")
        self.assertTrue(self.line(recent, "--since", since).startswith("!"))
        self.assertFalse(self.line(older, "--since", since).startswith("!"))
        self.assertTrue(self.entry(recent, "--since", since)["marked"])
        self.assertFalse(self.entry(older, "--since", since)["marked"])

    def test_a_recent_unfinished_subagent_is_running_and_says_estimate(self):
        run = self.agent(
            self.main(), at=utc() - timedelta(minutes=4), result_kind=None, finished=False
        )
        self.assertRegex(self.line(run), r"^\s*running\s")
        found = self.entry(run)
        got = (found["state"], found["reason"], found["estimate"])
        self.assertEqual(got, ("running", "active", True))
        self.assertIn("estimate", self.agents(run.id).stdout)

    def test_silence_is_no_result_never_stopped_or_done(self):
        run = self.agent(self.main(), result_kind=None, finished=False)
        row = self.line(run)
        self.assertIn("no result", row)
        self.assertIn("last active", row)
        self.assertNotIn("!", row)
        self.assertNotRegex(row, r"\b(stopped|done|failed)\b")
        found = self.entry(run)
        got = (found["state"], found["reason"], found["estimate"])
        self.assertEqual(got, ("no-result", "none", False))

    def test_an_async_launch_is_not_completion(self):
        run = self.agent(self.main(), result_kind="async_launched", finished=False)
        self.assertEqual(self.entry(run)["state"], "no-result")

    def test_an_async_agent_is_done_by_its_finished_flag(self):
        run = self.agent(self.main(), result_kind="async_launched", finished=True)
        self.assertEqual(self.entry(run)["state"], "done")

    def test_a_meta_only_change_is_seen(self):
        run = self.agent(self.main(), result_kind=None, finished=False)
        self.assertEqual(self.entry(run)["state"], "no-result")
        run.sub.meta_file(toolUseId=run.tid, finished=True)
        self.assertEqual(self.entry(run)["state"], "done")

    def test_report_prose_is_never_read_for_failure(self):
        run = self.agent(self.main(), steps=[("say", "error: failed to run, could not finish")])
        self.assertEqual(self.entry(run)["state"], "done")

    def test_a_failed_status_is_failed_an_unknown_one_is_not(self):
        main = self.main()
        bad = self.agent(main, result_kind="failed", finished=False)
        odd = self.agent(main, result_kind="weird", finished=False)
        self.assertEqual(self.entry(bad)["reason"], "error-status")
        self.assertNotEqual(self.entry(odd)["state"], "failed")

    def test_a_user_stop_is_stopped_by_you(self):
        run = self.agent(self.main(), result_kind=None, finished=False, stoppedByUser=True)
        found = self.entry(run)
        self.assertEqual((found["state"], found["reason"]), ("stopped", "by-you"))

    def test_a_main_session_is_running_while_recent(self):
        self.main("live", at=utc() - timedelta(minutes=3)).ai("working")
        found = [a for a in self.data()["agents"] if a["kind"] == "main"]
        self.assertEqual([(a["state"], a["estimate"]) for a in found], [("running", True)])

    def test_a_quiet_main_session_is_last_active_never_done(self):
        self.main("old")
        found = [a for a in self.data()["agents"] if a["kind"] == "main"]
        self.assertEqual([a["state"] for a in found], ["no-result"])
        lines = self.lines()
        at = next(i for i, line in enumerate(lines) if " main " in line)
        row = " ".join(lines[at : at + 2])  # the facts sit on the line under the task
        self.assertIn("last active", row)
        self.assertNotIn(" done ", row)


class Links(Agents):
    def test_nested_agents_follow_their_parent_whatever_their_state(self):
        main = self.main()
        outer = self.agent(main, "move the schema code", [("edit", "a.py")])
        inner = self.agent(outer.sub, "list the callers", kind="Explore", error=True, spawnDepth=2)
        other = self.agent(main, "an unrelated task", at=main.at + timedelta(minutes=9))
        at = self.order((outer, inner, other))
        self.assertEqual(at[inner.id], at[outer.id] + 1)
        found = self.entry(inner)
        self.assertEqual((found["parent"], found["depth"]), (outer.id, 2))
        self.assertEqual(self.entry(outer)["children"], [inner.id])
        self.assertIn(outer.id, self.agents(inner.id).stdout)

    def test_a_child_row_is_indented_under_its_parent(self):
        main = self.main()
        outer = self.agent(main, "move the schema code")
        inner = self.agent(outer.sub, "list the callers", kind="Explore", spawnDepth=2)
        rows = self.lines("--all")
        indents = {
            r.id: len(line) - len(line.lstrip(" !"))
            for r in (outer, inner)
            for line in rows
            if r.id in line
        }
        self.assertGreater(indents[inner.id], indents[outer.id])

    def test_parallel_agents_in_real_worktrees_keep_their_own_edits(self):
        repo = self.repo("shop")
        wt = self.dir / "wt"
        self.git(repo, "worktree", "add", "-q", "-b", "side", str(wt))
        main = self.main("m2", cwd=str(repo))
        one = self.agent(main, "left side", [("edit", "left.py")], cwd=str(wt))
        two = self.agent(main, "right side", [("edit", "right.py")])
        self.assertEqual(self.entry(one)["edits"]["files"], ["left.py"])
        self.assertEqual(self.entry(two)["edits"]["files"], ["right.py"])
        self.assertEqual(self.entry(one)["project"], self.entry(two)["project"])
        self.assertNotEqual(self.entry(one)["worktree"], self.entry(two)["worktree"])

    def test_an_orphan_subagent_file_is_a_root_run(self):
        run = self.agent(self.main(), launch=False, result_kind=None, steps=[("edit", "a.py")])
        found = self.entry(run)
        self.assertIsNone(found["parent"])
        self.assertEqual(found["task"], "split the module")

    def test_a_child_read_before_its_parent_is_linked_later(self):
        main = self.main()
        run = self.agent(main, "late parent", [("edit", "a.py")], launch=False, result_kind=None)
        self.assertIsNone(self.entry(run)["parent"])
        spawn(main, run.tid, "late parent", "worker", "ev-late")
        spawn_result(main, run.tid, run.agent)
        self.assertEqual(self.entry(run)["parent"], main.session[-7:])
        actions.erase(self.db(), "ev-late")
        self.assertNotIn(run.id, self.agents().stdout)

    def test_a_malformed_meta_file_is_survived(self):
        run = self.agent(self.main(), "from the call", [("edit", "a.py")])
        run.sub.meta_file(raw="{not json")
        self.assertIn("from the call", self.line(run))
        self.assertNotIn("meta", self.agents().stdout)
        kinds = [r[0] for r in self.db().execute("SELECT kind FROM problems")]
        self.assertIn("agent-meta", kinds)

    def test_a_missing_meta_file_is_survived(self):
        run = self.agent(self.main(), "no meta here", [("edit", "a.py")], meta=False)
        found = self.entry(run)
        got = (found["type"], found["task"], found["state"])
        self.assertEqual(got, ("worker", "no meta here", "done"))


class Codex(Agents):
    def codex_world(self, records):
        home = self.home = cf.make_home(self.dir)
        self.env["TABSTOP_CODEX_HOME"] = str(home)
        cf.standard(home, 1, "/work/alpha")
        self.rollout = cf.subagent(home, 2, 1, "/work/alpha", "/root/internal_contract", records)
        with mock.patch.dict(os.environ, self.env):
            codex.register_home(self.db(), str(home))

    def sub(self):
        found = [
            a for a in self.data()["agents"] if a["tool"] == "codex" and a["kind"] == "subagent"
        ]
        self.assertEqual(len(found), 1)
        return found[0]

    def test_a_codex_subagent_is_listed_with_its_unknowns_visible(self):
        self.codex_world([cf.task_started(), cf.token_count(4200), cf.task_complete(90_000)])
        run = self.sub()
        self.assertEqual((run["state"], run["type"]), ("done", "codex/internal_contract"))
        self.assertEqual(run["task"], "internal contract")
        self.assertEqual(run["parent"], cf.uid(1)[-7:])
        self.assertEqual(run["duration_ms"], 90_000)
        self.assertEqual(run["tokens"], {"known": True, "total": 4200, "source": "codex"})
        for part in ("edits", "changes", "tests"):
            self.assertFalse(run[part]["known"], part)
        self.assertIn("not read for Codex", "\n".join(self.lines()))
        self.assertIn("not read for Codex", self.agents(run["id"]).stdout)

    def test_an_aborted_codex_subagent_is_stopped_not_failed(self):
        self.codex_world([cf.task_started(), cf.turn_aborted(5_000)])
        run = self.sub()
        self.assertEqual((run["state"], run["reason"]), ("stopped", "interrupted"))

    def test_a_later_task_start_supersedes_an_abort(self):
        self.codex_world([cf.task_started(), cf.turn_aborted(5_000), cf.task_started()])
        self.assertIn(self.sub()["state"], ("no-result", "running"))

    def test_a_later_task_complete_supersedes_an_abort(self):
        self.codex_world([cf.task_started(), cf.turn_aborted(5_000), cf.task_complete(9_000)])
        self.assertEqual(self.sub()["state"], "done")

    def test_a_codex_subagent_outside_scope_is_never_admitted(self):
        self.codex_world([cf.task_started(), cf.task_complete(9_000)])
        self.only("/work/beta")
        self.assertEqual(self.data("--everywhere")["agents"], [])
        self.assertEqual(self.rows("agent_runs"), [])

    def test_a_messy_codex_rollout_is_read_once_and_first_meta_wins(self):
        replayed = cf.meta(cf.uid(99), "/work/beta")
        records = [b"{not json\n", cf.task_started(), replayed]
        self.codex_world([*records, cf.task_complete(90_000), cf.task_complete(90_000)])
        run = self.sub()
        self.assertEqual((run["state"], run["duration_ms"]), ("done", 90_000))
        self.assertEqual((run["parent"], run["project"]), (cf.uid(1)[-7:], "alpha"))
        before = self.all_counts()
        self.agents()
        self.assertEqual(self.all_counts(), before)

    def test_a_codex_rollout_that_grows_is_read_again_by_a_new_process(self):
        self.codex_world([cf.task_started(), cf.task_complete(90_000)])
        self.assertEqual(self.sub()["duration_ms"], 90_000)
        later = "2026-11-01T10:05:00.000Z"
        cf.append(self.rollout, cf.task_started(later), cf.task_complete(5_000, later))
        self.agents()
        again = self.sub()
        self.assertEqual((again["state"], again["duration_ms"]), ("done", 95_000))
        before = self.all_sums()
        self.agents()
        self.assertEqual(self.all_sums(), before)

    def test_codex_admission_reads_a_scoped_subagent_once(self):
        self.codex_world([cf.task_started(), cf.task_complete(9_000)])
        cf.subagent(self.home, 3, 1, "/work/beta", "/root/elsewhere", [cf.task_started()])
        self.only("/work/alpha")
        found = [
            a for a in self.data()["agents"] if a["tool"] == "codex" and a["kind"] == "subagent"
        ]
        self.assertEqual([a["id"] for a in found], [cf.uid(2)[-7:]])
        before = self.all_counts()
        self.agents()
        self.assertEqual(self.all_counts(), before)


class Changes(Agents):
    """Facts about the edited files, each computed in the run's own worktree. Never a verdict."""

    def later(self, found):
        return found["changes"]["later_commits"]

    def test_a_recorded_commit_is_stated_as_recorded_only(self):
        repo = self.repo("shop")
        sha = self.commit_file(repo, "other.py", utc() - timedelta(minutes=2))
        main = self.main("m2", cwd=str(repo))
        run = self.agent(main, steps=[("edit", "a.py"), ("commit", sha)])
        row = self.line(run)
        self.assertIn(f"recorded commit {sha}", row)
        self.assertNotRegex(row, r"(?<!un)committed")
        found = self.entry(run)
        self.assertEqual(found["recorded_commits"], [{"sha": sha, "in_git": True}])
        self.assertEqual(self.later(found), [])

    def test_a_later_commit_that_touched_the_file_is_listed(self):
        repo = self.repo("shop")
        main = self.main("m2", cwd=str(repo))
        run = self.agent(main, steps=[("edit", "a.py"), ("edit", "b.py")])
        sha = self.commit_file(repo, "a.py", utc() - timedelta(minutes=30))
        found = self.entry(run)
        self.assertEqual(self.later(found), [{"sha": sha, "files": ["a.py"]}])
        self.assertEqual(found["changes"]["files_touched"], 1)
        self.assertIn("later commit touched 1 of 2 files", self.line(run))
        self.assertIn(sha, self.line(run))

    def test_a_commit_before_the_edit_is_not_listed(self):
        repo = self.repo("shop")
        self.commit_file(repo, "a.py", utc() - timedelta(hours=3, minutes=5))
        run = self.agent(self.main("m2", cwd=str(repo)), steps=[("edit", "a.py")])
        self.assertEqual(self.later(self.entry(run)), [])
        self.assertNotIn("later commit touched", self.line(run))

    def test_two_runs_can_list_the_same_later_commit(self):
        repo = self.repo("shop")
        main = self.main("m2", cwd=str(repo))
        runs = [self.agent(main, task, [("edit", "a.py")]) for task in ("one", "two")]
        sha = self.commit_file(repo, "a.py", utc() - timedelta(minutes=30))
        for run in runs:
            self.assertEqual([c["sha"] for c in self.later(self.entry(run))], [sha])

    def test_uncommitted_edits_are_named_and_marked(self):
        repo = self.repo("shop")
        self.commit_file(repo, "a.py", utc() - timedelta(hours=2))
        (repo / "a.py").write_text("changed\n")
        main = self.main("m2", cwd=str(repo))
        clean = self.agent(main, "done and clean", [("say", "ok")])
        run = self.agent(main, steps=[("edit", "a.py")])
        found = self.entry(run)
        self.assertEqual(found["changes"]["uncommitted"], ["a.py"])
        self.assertTrue(found["marked"])
        self.assertEqual(found["reasons"], ["uncommitted"])
        self.assertIn("1 uncommitted", self.line(run, "--all"))
        self.assertTrue(self.line(run, "--all").startswith("!"))
        at = self.order((run, clean))
        self.assertLess(at[run.id], at[clean.id])

    def test_an_unrelated_commit_to_the_same_file_is_only_a_later_commit_touched(self):
        repo = self.repo("shop")
        run = self.agent(self.main("m2", cwd=str(repo)), steps=[("edit", "a.py")])
        sha = self.commit_file(repo, "a.py", utc() - timedelta(minutes=30))
        found = self.entry(run)
        self.assertEqual(found["recorded_commits"], [])
        self.assertEqual([c["sha"] for c in self.later(found)], [sha])
        self.assertNotRegex(self.line(run), r"(?<!un)committed")

    def test_a_revert_is_a_later_commit_and_leaves_nothing_uncommitted(self):
        repo = self.repo("shop")
        run = self.agent(self.main("m2", cwd=str(repo)), steps=[("edit", "a.py")])
        self.commit_file(repo, "a.py", utc() - timedelta(minutes=30))
        self.git(repo, "revert", "--no-edit", "HEAD", when=utc() - timedelta(minutes=20))
        found = self.entry(run)
        self.assertEqual(len(self.later(found)), 2)
        self.assertEqual(found["changes"]["uncommitted"], [])
        self.assertNotIn("uncommitted", self.line(run))

    def test_each_worktree_is_asked_about_on_its_own(self):
        repo = self.repo("shop")
        wt = self.dir / "wt"
        self.git(repo, "worktree", "add", "-q", "-b", "side", str(wt))
        (wt / "left.py").write_text("dirty\n")
        main = self.main("m2", cwd=str(repo))
        left = self.agent(main, "left", [("edit", "left.py")], cwd=str(wt))
        right = self.agent(main, "right", [("edit", "right.py")])
        sha = self.commit_file(repo, "right.py", utc() - timedelta(minutes=30))
        found = self.entry(left)["changes"]
        self.assertEqual((found["uncommitted"], found["later_commits"]), (["left.py"], []))
        found = self.entry(right)["changes"]
        self.assertEqual(
            (found["uncommitted"], [c["sha"] for c in found["later_commits"]]), ([], [sha])
        )

    def test_a_removed_worktree_is_unknown_without_a_fallback(self):
        repo = self.repo("shop")
        wt = self.dir / "wt"
        self.git(repo, "worktree", "add", "-q", "-b", "side", str(wt))
        (repo / "left.py").write_text("dirty in the project root\n")
        main = self.main("m2", cwd=str(repo))
        run = self.agent(main, "left", [("edit", "left.py")], cwd=str(wt))
        self.agents()
        self.git(repo, "worktree", "remove", "--force", str(wt))
        found = self.entry(run)["changes"]
        self.assertEqual(
            (found["known"], found["reason"], found["uncommitted"]),
            (False, "worktree-removed", None),
        )
        self.assertIn("worktree removed", self.line(run))

    def test_a_folder_without_git_is_unknown_not_uncommitted(self):
        run = self.agent(self.main(), steps=[("edit", "a.py")])
        self.assertEqual(self.entry(run)["changes"]["reason"], "not-git")
        self.assertIn("not a git folder", self.line(run))

    def test_a_run_without_edits_says_so(self):
        run = self.agent(self.main(), steps=[("say", "just reading")])
        self.assertIn("no edits", self.line(run))
        found = self.entry(run)["changes"]
        self.assertEqual(
            (found["known"], found["uncommitted"], found["files_touched"]), (True, [], 0)
        )


class EditCalls(Agents):
    def test_a_failed_edit_call_is_not_a_change(self):
        run = self.agent(self.main(), steps=[("edit", "good.py")])
        self.edit_call(run.sub, "bad", "bad.py")
        result(run.sub, "bad", "no match", error=True)
        found = self.entry(run)
        self.assertEqual(found["edits"]["files"], ["good.py"])
        self.assertEqual((found["edits"]["count"], found["edits"]["failed"]), (1, 1))

    def test_a_call_with_no_result_is_pending_until_a_late_result(self):
        run = self.agent(self.main(), steps=[("edit", "good.py")])
        self.edit_call(run.sub, "late", "late.py")
        found = self.entry(run)
        self.assertEqual((found["edits"]["count"], found["edits"]["pending"]), (1, 1))
        result(run.sub, "late", "edited", error=False)
        found = self.entry(run)
        self.assertEqual((found["edits"]["count"], found["edits"]["pending"]), (2, 0))

    def test_a_late_failure_never_counts(self):
        run = self.agent(self.main(), steps=[("edit", "good.py")])
        self.edit_call(run.sub, "late", "late.py")
        self.entry(run)
        result(run.sub, "late", "no match", error=True)
        self.assertEqual(self.entry(run)["edits"]["files"], ["good.py"])

    def test_the_main_session_counts_only_successful_calls_too(self):
        main = self.main()
        main.tool_edit("Edit", "/work/alpha/ok.py")
        self.edit_call(main, "m-bad", "nope.py")
        result(main, "m-bad", "no match", error=True)
        found = next(a for a in self.data()["agents"] if a["kind"] == "main")
        self.assertEqual(found["edits"]["files"], ["ok.py"])


class Proof(Agents):
    def proved(self, steps):
        run = self.agent(self.main(), steps=steps)
        return run, self.entry(run)["tests"]["state"]

    def test_tests_after_the_last_edit_pass(self):
        run, state = self.proved([("edit", "a.py"), ("test", True)])
        self.assertEqual(state, "ok")
        self.assertIn("tests passed", self.line(run))

    def test_tests_before_the_last_edit_are_stale(self):
        run, state = self.proved([("test", True), ("edit", "a.py")])
        self.assertEqual(state, "stale")
        self.assertIn("tests older than the last edit", self.line(run))

    def test_a_failing_test_run_shows_failed_not_a_failed_run(self):
        run, state = self.proved([("edit", "a.py"), ("test", False)])
        self.assertEqual(state, "failed")
        row = self.line(run)
        self.assertIn("tests failed", row)
        self.assertFalse(row.startswith("!"))
        self.assertEqual(self.entry(run)["state"], "done")

    def test_edits_without_a_test_run_are_unrun(self):
        run, state = self.proved([("edit", "a.py")])
        self.assertEqual(state, "unrun")
        self.assertIn("tests not run", self.line(run))

    def test_a_docs_only_run_needs_no_test_run(self):
        """The rule `check` uses: a file is documentation by its ending alone, any case."""
        run, state = self.proved([("edit", "notes.md"), ("edit", "GUIDE.RST")])
        self.assertEqual(state, "none")
        self.assertNotIn("tests not run", self.line(run))
        detail = self.agents(run.id).stdout
        self.assertRegex(detail, r"(?m)^tests +only docs edited, so no run needed$")
        self.assertEqual(self.entry(run)["edits"]["count"], 2)

    def test_a_docs_only_run_counts_only_docs_after_its_newest_run(self):
        """`docs_edits` counts docs edits after the newest run, also when the run edited only docs.
        The list, the detail and --json agree."""
        run, state = self.proved([("edit", "README.md"), ("test", True)])
        self.assertEqual((state, self.entry(run)["tests"]["docs_edits"]), ("none", 0))
        detail = self.agents(run.id).stdout
        self.assertRegex(detail, r"(?m)^tests +only docs edited, so no run needed$")
        self.assertNotIn("tests", self.line(run).split(run.id, 1)[1])
        later, state = self.proved([("test", True), ("edit", "README.md"), ("edit", "b.md")])
        self.assertEqual((state, self.entry(later)["tests"]["docs_edits"]), ("none", 2))
        self.assertRegex(self.agents(later.id).stdout, r"(?m)^tests +only docs edited, so no")

    def test_docs_edited_after_the_pass_keep_it_passed(self):
        run, state = self.proved([("edit", "a.py"), ("test", True), ("edit", "README.md")])
        self.assertEqual(state, "ok")
        self.assertIn("tests passed", self.line(run))
        detail = self.agents(run.id).stdout
        self.assertRegex(detail, r"(?m)^tests +passed after its last code edit at .*, only docs")

    def test_a_code_edit_beside_docs_still_needs_a_run(self):
        run, state = self.proved([("edit", "notes.md"), ("edit", "a.py")])
        self.assertEqual(state, "unrun")
        self.assertIn("tests not run", self.line(run))

    def test_a_parents_tests_are_not_the_agents(self):
        main = self.main()
        run = self.agent(main, steps=[("edit", "a.py")])
        call(main, "pytest -q", "mp")
        result(main, "mp", PYTEST_OK)
        self.assertEqual(self.entry(run)["tests"]["state"], "unrun")
        self.assertIn("Project tests after this run passed at", self.agents(run.id).stdout)

    def test_a_run_with_no_edits_names_no_later_project_pass(self):
        # Found in the 0.3.0 hand test. A run with no edits said project tests passed after it,
        # naming a pass from weeks before the run.
        main = self.main()
        call(main, "pytest -q", "mp")
        result(main, "mp", PYTEST_OK)
        run = self.agent(main, steps=[])
        self.assertNotIn("Project tests after this run", self.agents(run.id).stdout)

    def test_the_subagents_test_run_is_stored_with_its_agent(self):
        run = self.agent(self.main(), steps=[("edit", "a.py"), ("test", True)])
        self.agents()
        agents = [r[0] for r in self.db().execute("SELECT agent FROM test_runs")]
        self.assertEqual(agents, [run.agent])


class Disclosure(Agents):
    NOTE = ", not counting subagent edits"

    def project(self, subagent):
        """A project with a counted edit and pass; `subagent` says when its subagent edited."""
        main = self.main()
        if subagent == "before":
            self.agent(main, "early edit", [("edit", "b.py")])
        main.tool_edit("Edit", "/work/alpha/a.py")
        if subagent != "nopass":
            call(main, "pytest -q", "mp")
            result(main, "mp", PYTEST_OK)
        if subagent in ("after", "nopass"):
            self.agent(main, "late edit", [("edit", "b.py")], at=main.at + timedelta(minutes=20))

    def shown(self):
        return {
            "check": self.run_tabstop("check", "alpha").stdout,
            "status": self.run_tabstop("status", "alpha", "--all").stdout,
            "overview": self.run_tabstop().stdout,
        }

    def test_check_status_and_overview_disclose_later_subagent_edits(self):
        self.project("after")
        for name, text in self.shown().items():
            self.assertIn(self.NOTE, text, name)

    def test_no_disclosure_without_a_later_subagent_edit(self):
        for case in ("after", None, "before"):
            self.project(case)
            for name, text in self.shown().items():
                if case == "after":
                    self.assertIn(self.NOTE, text, name)
                else:
                    self.assertNotIn(self.NOTE, text, (case, name))
            self.setUp()

    def test_the_no_pass_case_is_disclosed(self):
        self.project("nopass")
        for name, text in self.shown().items():
            self.assertIn(self.NOTE, text, name)
        self.assertIn(
            "tests not run since 1 file changed", self.run_tabstop("check", "alpha").stdout
        )

    def test_a_project_with_only_subagent_edits_is_disclosed(self):
        main = self.main()
        self.agent(main, "only edit", [("edit", "b.py")])
        self.assertIn(self.NOTE, self.run_tabstop("check", "alpha").stdout)

    def test_the_detail_view_discloses_that_check_does_not_see_subagent_edits(self):
        run = self.agent(self.main(), steps=[("edit", "a.py")])
        self.assertIn("Tabstop check does not see subagent edits.", self.agents(run.id).stdout)


class Privacy(Agents):
    def left_of(self, run):
        """Every stored row that still belongs to this agent."""
        db = self.db()
        like = (f"%{run.agent}",)
        found = db.execute("SELECT run_id FROM agent_runs WHERE run_id LIKE ?", like).fetchall()
        edits = db.execute("SELECT run_id FROM agent_edits WHERE run_id LIKE ?", like).fetchall()
        tests = db.execute("SELECT id FROM test_runs WHERE agent = ?", (run.agent,)).fetchall()
        return [tuple(r) for r in (*found, *edits, *tests)]

    def test_erasing_the_spawning_entry_removes_the_run_for_good(self):
        run = self.agent(
            self.main(), "secret task", [("edit", "a.py"), ("test", True)], uuid="ev-spawn"
        )
        self.assertIn(run.id, self.agents().stdout)
        actions.erase(self.db(), "ev-spawn")
        for arguments in ((), ("--json",), ("--since", "2020-01-01")):
            self.assertNotIn(run.id, self.agents(*arguments).stdout)
        self.assertEqual(self.agents(run.id, code=2).stdout, "")
        self.assertEqual(self.left_of(run), [])
        reader.rebuild(self.db(), self.root, force=True)
        self.assertNotIn(run.id, self.agents().stdout)
        self.assertNotIn("secret task", self.agents("--since", "2020-01-01").stdout)
        self.assertEqual(self.left_of(run), [])

    def test_erasing_a_nested_spawn_removes_the_inner_run(self):
        outer = self.agent(self.main(), "outer", [("edit", "a.py")])
        inner = self.agent(outer.sub, "inner", [("edit", "b.py")], uuid="ev-inner", spawnDepth=2)
        self.assertIn(inner.id, self.agents("--all").stdout)
        actions.erase(self.db(), "ev-inner")
        out = self.agents("--all").stdout
        self.assertNotIn(inner.id, out)
        self.assertIn(outer.id, out)
        reader.rebuild(self.db(), self.root, force=True)
        self.assertNotIn(inner.id, self.agents("--all").stdout)

    def test_erasing_the_first_entry_of_an_orphan_removes_it(self):
        run = self.agent(self.main(), "orphan", [("edit", "a.py")], launch=False, result_kind=None)
        self.assertIn(run.id, self.agents().stdout)
        actions.erase(self.db(), run.agent + "-1")
        self.assertNotIn(run.id, self.agents().stdout)
        reader.rebuild(self.db(), self.root, force=True)
        self.assertNotIn(run.id, self.agents().stdout)

    def test_erasing_one_evidence_entry_removes_only_its_rows(self):
        steps = [("edit", "a.py"), ("edit", "b.py"), ("commit", "abc1234")]
        run = self.agent(self.main(), "evidence", steps)
        found = self.entry(run)
        self.assertEqual(sorted(found["edits"]["files"]), ["a.py", "b.py"])
        self.assertEqual(len(found["recorded_commits"]), 1)
        actions.erase(self.db(), f"{run.agent}-4")
        actions.erase(self.db(), f"{run.agent}-6")
        for _ in range(2):
            found = self.entry(run)
            self.assertEqual((found["edits"]["files"], found["recorded_commits"]), (["a.py"], []))
            reader.rebuild(self.db(), self.root, force=True)

    def test_erasing_an_ancestor_removes_its_descendants(self):
        main = self.main()
        outer = self.agent(main, "outer", [("edit", "a.py")], uuid="ev-outer")
        inner = self.agent(outer.sub, "inner", [("edit", "b.py")], spawnDepth=2)
        self.assertIn(inner.id, self.agents("--all").stdout)
        actions.erase(self.db(), "ev-outer")
        reader.rebuild(self.db(), self.root, force=True)
        out = self.agents("--all").stdout
        for run in (outer, inner):
            self.assertNotIn(run.id, out)
        self.assertEqual(self.rows("agent_edits"), [])

    def test_a_spawn_erased_before_its_child_exists_stays_gone(self):
        main = self.main()
        spawn(main, "toolu_pre", "pre task", "worker", "ev-pre")
        agent = "apre0000000000000"
        spawn_result(main, "toolu_pre", agent)
        self.run_tabstop("status", "alpha", "--all")
        actions.erase(self.db(), "ev-pre")
        late = FakeSubagent(self.root, main.session, agent, folder=self.folder_of(main), at=main.at)
        late.typed("the brief")
        late.tool_edit("Edit", "/work/alpha/late.py")
        late.meta_file(toolUseId="toolu_pre", description="pre task")
        out = self.agents("--all").stdout
        self.assertNotIn(agent[-7:], out)
        self.assertNotIn("pre task", out)
        self.assertEqual(self.rows("agent_edits"), [])

    def test_erasing_one_test_run_entry_removes_only_it(self):
        run = self.agent(self.main(), "tested", [("edit", "a.py"), ("test", True)])
        self.assertEqual(self.entry(run)["tests"]["state"], "ok")
        actions.erase(self.db(), f"{run.agent}-4")
        for _ in range(2):
            found = self.entry(run)
            self.assertEqual(
                (found["tests"]["state"], found["edits"]["files"]), ("unrun", ["a.py"])
            )
            reader.rebuild(self.db(), self.root, force=True)
        self.assertEqual(
            self.db()
            .execute("SELECT COUNT(*) FROM test_runs WHERE agent = ?", (run.agent,))
            .fetchone()[0],
            0,
        )

    def test_an_existing_orphan_linked_to_an_erased_spawn_is_deleted_and_stays_gone(self):
        main = self.main()
        run = self.agent(main, "orphan first", [("edit", "a.py")], launch=False, result_kind=None)
        self.assertIsNone(self.entry(run)["parent"])  # ingested with no parent
        main_file = str(main.path)
        spawn(main, run.tid, "orphan first", "worker", "ev-linked")
        spawn_result(main, run.tid, run.agent)
        db = self.db()
        cursor = "SELECT read_to FROM sources WHERE path = ?"
        read_before = db.execute(cursor, (main_file,)).fetchone()[0]
        actions.erase(db, "ev-linked")  # erased before any read has seen the spawn
        self.assertEqual(db.execute(cursor, (main_file,)).fetchone()[0], read_before)
        self.assertLess(read_before, main.path.stat().st_size)
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM agent_runs WHERE parent_run != ''").fetchone()[0], 0
        )
        self.assertNotIn(run.id, self.agents("--all").stdout)  # this read tries to link
        self.assertEqual(self.rows("agent_edits"), [])
        reader.rebuild(self.db(), self.root, force=True)
        self.assertNotIn(run.id, self.agents("--all").stdout)
        self.assertEqual(self.rows("agent_edits"), [])

    def test_an_ignored_folder_has_no_runs(self):
        kept = self.agent(self.main("a"), steps=[("edit", "a.py")])
        secret = self.dir / "secret"
        secret.mkdir()
        other = self.agent(self.main("b", cwd=str(secret)), "hidden task", [("edit", "k.py")])
        self.run_tabstop("ignore", str(secret))
        out = self.agents("--everywhere").stdout
        self.assertIn(kept.id, out)
        for word in (other.id, "hidden task", OUTSIDE):
            self.assertNotIn(word, out)

    def test_ignoring_later_hides_stored_runs(self):
        secret = self.dir / "later"
        secret.mkdir()
        run = self.agent(self.main("b", cwd=str(secret)), "hidden task", [("edit", "k.py")])
        self.assertIn(run.id, self.agents("--everywhere").stdout)
        self.run_tabstop("ignore", str(secret))
        self.assertNotIn(run.id, self.agents("--everywhere").stdout)
        self.assertEqual(self.agents(run.id, code=2).stdout, "")

    def test_a_project_outside_scope_is_never_read(self):
        self.only("/work/alpha")
        self.agent(self.main("far", cwd="/work/beta"), "far task", [("edit", "k.py")])
        self.assertNotIn("far task", self.agents("--everywhere").stdout)
        for table in AGENT_TABLES:
            self.assertEqual(self.rows(table), [], table)

    def test_a_child_outside_scope_is_counted_and_never_read(self):
        self.only("/work/alpha")
        child = self.agent(self.main(), "SECRETTASK", [("edit", "SECRETPATH.py")], cwd="/work/beta")
        out = self.agents().stdout
        self.assertIn(OUTSIDE, out)
        dump = "\n".join(self.db().iterdump())
        for word in ("SECRETTASK", "SECRETPATH", child.agent, "/work/beta"):
            self.assertNotIn(word, dump)
            self.assertNotIn(word, out)
        self.assertEqual(self.data()["outside"], 1)

    def test_a_worktree_path_outside_scope_is_not_followed(self):
        self.only("/work/alpha")
        run = self.agent(
            self.main(), "SECRETTASK", [("edit", "a.py")], worktreePath="/elsewhere/wt"
        )
        run.sub.path.chmod(0)  # a read of the transcript would fail: the meta decides first
        self.addCleanup(run.sub.path.chmod, 0o644)
        out = self.agents().stdout
        self.assertIn(OUTSIDE, out)
        self.assertNotIn("SECRETTASK", out + "\n".join(self.db().iterdump()))
        self.assertEqual(self.db().execute("SELECT COUNT(*) FROM problems").fetchone()[0], 0)

    def test_an_outside_child_transcript_is_never_opened(self):
        self.only("/work/alpha")
        run = self.agent(
            self.main(), "SECRETTASK", [("edit", "a.py")], worktreePath="/elsewhere/wt"
        )
        with Opened() as seen:
            reader.read_all(self.db(), self.root, subagents=True)
        self.assertEqual(seen.of(run.sub.path.name), [])
        self.assertTrue(seen.of(f"agent-{run.agent}.meta.json"))

    def test_a_worktree_of_the_scope_is_shown(self):
        repo = self.repo("shop")
        wt = self.dir / "wt"
        self.git(repo, "worktree", "add", "-q", "-b", "side", str(wt))
        self.only(str(repo))
        main = self.main("m2", cwd=str(repo))
        run = self.agent(
            main, "in a worktree", [("edit", "w.py")], cwd=str(wt), worktreePath=str(wt)
        )
        found = self.entry(run)
        self.assertEqual((found["state"], found["edits"]["files"]), ("done", ["w.py"]))
        self.assertEqual(self.data()["outside"], 0)

    def test_a_symlinked_transcript_is_never_followed(self):
        run = self.agent(self.main(), "linked", [("edit", "SECRETPATH.py")], result_kind=None)
        elsewhere = self.dir / "elsewhere" / run.sub.path.name
        elsewhere.parent.mkdir()
        shutil.move(run.sub.path, elsewhere)
        make_link(run.sub.path, elsewhere)
        with Opened() as seen:
            reader.read_all(self.db(), self.root, subagents=True)
        self.assertEqual(seen.of(run.sub.path.name), [])
        self.assertNotIn("SECRETPATH", "\n".join(self.db().iterdump()))
        self.assertEqual(self.rows("agent_edits"), [])
        self.assertTrue(self.rows("agent_runs"))  # the run is known from its parent, not its file

    def test_a_symlinked_subagents_folder_is_never_followed(self):
        run = self.agent(self.main(), "linked", [("edit", "SECRETPATH.py")], result_kind=None)
        folder = run.sub.path.parent
        elsewhere = self.dir / "elsewhere" / "subagents"
        elsewhere.parent.mkdir()
        shutil.move(folder, elsewhere)
        make_link(folder, elsewhere, target_is_directory=True)
        with Opened() as seen:
            reader.read_all(self.db(), self.root, subagents=True)
        self.assertEqual(seen.of(run.sub.path.name), [])
        self.assertNotIn("SECRETPATH", "\n".join(self.db().iterdump()))
        self.assertEqual(self.rows("agent_edits"), [])

    def test_repair_and_the_other_walks_skip_a_linked_subagents_folder_with_a_cursor(self):
        from tabstop.ingest import repair
        from tabstop.store import migrations

        run = self.agent(self.main(), "linked", [("edit", "SECRETPATH.py")], result_kind=None)
        db = self.db()
        reader.read_all(db, self.root, subagents=True)
        main = next(self.root.glob("*/*.jsonl"))
        self.assertTrue(
            db.execute(
                "SELECT 1 FROM test_cursors WHERE path = ? AND read_to > 0", (str(run.sub.path),)
            ).fetchone(),
            "the subagent has a read position, so a repair would read it",
        )
        self.assertTrue(repair.subagent_files(main), "a real folder is listed")
        folder = run.sub.path.parent
        elsewhere = self.dir / "elsewhere" / "subagents"
        elsewhere.parent.mkdir()
        shutil.move(folder, elsewhere)
        make_link(folder, elsewhere, target_is_directory=True)
        with Opened() as seen:
            self.assertEqual(repair.subagent_files(main), [])
            self.assertEqual(repair.scanned_agents(db, main), set())
            repair.scan_again(db, {"read_to": 0}, main)
            self.assertEqual(migrations.subagent_sizes(main), [])
            migrations.away_signature(db, str(main))
        self.assertEqual(seen.of(run.sub.path.name), [])
        # a linked file inside a real folder, and a linked session folder, are skipped too
        folder.unlink()
        shutil.move(elsewhere, folder)
        make_link(folder / "agent-evil.jsonl", self.dir / "elsewhere" / "x.jsonl")
        self.assertNotIn("agent-evil.jsonl", [p.name for p in repair.subagent_files(main)])
        session = main.with_suffix("")
        moved = self.dir / "elsewhere" / "session"
        shutil.move(session, moved)
        make_link(session, moved, target_is_directory=True)
        self.assertEqual(repair.subagent_files(main), [])

    def test_a_scope_change_between_batches_stops_the_read(self):
        run = self.agent(self.main(), steps=[("edit", "first.py")])
        self.fill(run)
        db = self.db()
        real = sources.keep_subagent_batch

        def narrowing(*args, **kwargs):
            kept = real(*args, **kwargs)
            scope.remove_scope(db, None)
            scope.add_scope(db, "/work/beta")
            db.commit()
            return kept

        with mock.patch.object(sources, "keep_subagent_batch", narrowing):
            reader.read_all(db, self.root, subagents=True)
        self.assertNotIn("last.py", [r[0] for r in db.execute("SELECT path FROM agent_edits")])
        self.assertNotIn(run.id, self.agents("--everywhere").stdout)

    def test_a_valid_meta_with_neither_path_uses_the_first_record(self):
        self.only("/work/alpha")
        run = self.agent(
            self.main(), "SECRETTASK", [("edit", "SECRETPATH.py")], cwd="/work/beta", meta=False
        )
        run.sub.path.with_name(f"agent-{run.agent}.meta.json").write_text(
            json.dumps(
                {"agentType": "worker", "description": "x", "spawnDepth": 1, "toolUseId": run.tid}
            )
        )
        out = self.agents().stdout
        self.assertIn(OUTSIDE, out)
        self.assertNotIn("SECRETPATH", out + "\n".join(self.db().iterdump()))

    def test_the_first_record_fallback_reads_nothing_more(self):
        self.only("/work/alpha")
        run = self.agent(
            self.main(), "far", [("edit", "SECRETPATH.py")], cwd="/work/beta", meta=False
        )
        self.fill(run)
        self.assertGreater(run.sub.path.stat().st_size, 5_000_000)
        with OpenSpy() as spy:
            reader.read_all(self.db(), self.root, subagents=True)
        self.assertLess(spy.read_bytes, 200_000)
        self.assertIn(OUTSIDE, self.agents().stdout)

    def test_a_missing_meta_reads_only_the_first_record(self):
        self.only("/work/alpha")
        run = self.agent(
            self.main(), "SECRETTASK", [("edit", "SECRETPATH.py")], cwd="/work/beta", meta=False
        )
        out = self.agents().stdout
        self.assertIn(OUTSIDE, out)
        dump = "\n".join(self.db().iterdump())
        for word in ("SECRETPATH", "SECRETTASK", run.agent):
            self.assertNotIn(word, dump + out)

    def test_no_brief_or_report_text_is_stored(self):
        self.agent(self.main(), steps=[("say", "SECRETREPORTTEXT")])
        self.agents()
        dump = "\n".join(self.db().iterdump())
        self.assertNotIn("SECRETREPORTTEXT", dump)
        self.assertNotIn("the brief", dump)


class Shape(Agents):
    def test_json_has_every_key(self):
        run = self.agent(self.main(), steps=[("edit", "a.py"), ("test", True)])
        data = self.data()
        self.assertEqual(set(data), KEYS)
        self.assertEqual(set(data["counts"]), COUNTS)
        self.assertEqual(set(self.entry(run)), AGENT_KEYS)
        self.assertEqual(data["counts"]["agents"], len(data["agents"]))

    def test_json_is_never_truncated(self):
        names = [f"f{n}.py" for n in range(7)]
        run = self.agent(self.main(), steps=[("edit", n) for n in names])
        self.assertEqual(sorted(self.entry(run)["edits"]["files"]), sorted(names))

    def test_an_unknown_id_is_an_error(self):
        known = self.agent(self.main(), steps=[("edit", "a.py")])
        self.assertIn("split the module", self.agents(known.id).stdout)
        out = self.agents("zzzzzzz", code=2)
        self.assertEqual(out.stdout, "")
        self.assertTrue(out.stderr.strip())
        self.assertEqual(self.agents("zzzzzzz", "--json", code=2).stdout, "")

    def test_every_error_has_the_same_empty_shape(self):
        main = self.main()
        self.agent(main, "one", [("edit", "a.py")], agent_id="id11abcdefg")
        self.agent(main, "two", [("edit", "b.py")], agent_id="id12abcdefg")
        self.assertIn("one", self.agents("1abcdefg").stdout)  # the same words work when valid
        cases = (("zzzzzzz",), ("abcdefg",), ("--since", "not-a-date"))
        for case in cases:
            for extra in ((), ("--json",)):
                out = self.agents(*case, *extra, code=2)
                self.assertEqual(out.stdout, "", (case, extra))
                lines = out.stderr.strip().splitlines()
                self.assertEqual(len(lines), 1, (case, extra, lines))
                self.assertTrue(lines[0][:1].isupper(), (case, extra, lines))
                self.assertFalse(out.stderr.lstrip().startswith("{"), (case, extra))
        for extra in ((), ("--json",)):  # a wrong flag is refused like in every other command
            out = self.agents("--bogus-flag", *extra, code=2)
            self.assertEqual(out.stdout, "", extra)
            self.assertTrue(out.stderr.startswith("Tabstop does not know"), extra)

    def test_a_refused_snapshot_is_the_same_empty_shape(self):
        self.agent(self.main(), steps=[("edit", "a.py")])
        self.assertIn("split the module", self.agents().stdout)
        for extra in ([], ["--json"]):
            out, err = io.StringIO(), io.StringIO()
            with (
                mock.patch.dict(os.environ, self.env),
                mock.patch.object(sys, "argv", ["tabstop", "agents", *extra]),
                mock.patch("tabstop.core.readctx.read_surface", return_value=None),
                redirect_stdout(out),
                mock.patch.object(sys, "stderr", err),
                self.assertRaises(SystemExit) as stop,
            ):
                cli_main.main()
            self.assertEqual((stop.exception.code, out.getvalue()), (2, ""))
            lines = err.getvalue().strip().splitlines()
            self.assertEqual(len(lines), 1, lines)
            self.assertTrue(lines[0][:1].isupper())
            self.assertIn("Something changed", lines[0])

    def test_tabstop_being_off_is_the_same_empty_shape(self):
        self.agent(self.main(), steps=[("edit", "a.py")])
        self.assertIn("split the module", self.agents().stdout)
        self.no_store()
        for extra in ((), ("--json",)):
            out = self.agents(*extra, code=2)
            self.assertEqual(out.stdout, "")
            lines = out.stderr.strip().splitlines()
            self.assertEqual(len(lines), 1, lines)
            self.assertTrue(lines[0][:1].isupper())
            self.assertIn("Tabstop is off", lines[0])

    def test_a_bad_since_is_an_error(self):
        self.agents("--since", "2026-11-17")
        out = self.agents("--since", "not-a-date", code=2)
        self.assertEqual(out.stdout, "")
        self.assertIn("--since", out.stderr)

    def test_the_empty_state(self):
        out = self.agents()
        self.assertTrue(out.stdout.startswith("No agents recorded"))
        self.assertEqual(self.data()["agents"], [])

    def test_nothing_today_names_the_last_day_and_the_command(self):
        old = datetime(2026, 11, 17, 10, 0, tzinfo=timezone.utc)
        run = self.agent(self.main(at=old), steps=[("edit", "a.py")])
        (only,) = self.lines()
        self.assertTrue(only.startswith("No agents ran today"))
        self.assertIn("17 Nov", only)
        self.assertIn("tabstop agents --since 2026-11-17", only)
        self.assertIn(run.id, self.agents("--since", "2026-11-17").stdout)

    def test_the_continuation_reproduces_the_full_list(self):
        main = self.main()
        for number in range(5):
            self.agent(main, f"task {number}", [("edit", f"f{number}.py")])
        rows = self.lines("alpha", "--since", "2020-01-01")
        self.assertEqual(sum("worker" in line for line in rows), 3)
        more = [line for line in rows if line.lstrip().startswith("and ")]
        self.assertEqual(len(more), 1)
        command = more[0].split("more in ", 1)[1]
        self.assertIn("--all", command)
        self.assertIn("--since 2020-01-01", command)
        shown = self.lines(*command.split()[2:])
        self.assertGreater(sum("worker" in line for line in shown), 3)
        self.assertFalse(any("more:" in line for line in shown))

    def test_a_project_name_wins_over_an_id_and_id_forces_the_agent(self):
        run = self.agent(self.main(), steps=[("edit", "a.py")])
        first = self.agents("alpha").stdout.splitlines()[0]
        self.assertTrue(first.startswith("Tabstop · agents · alpha · today"))
        self.assertIn("split the module", self.agents("--id", run.id).stdout)

    def test_a_shared_suffix_is_refused_and_longer_ids_work(self):
        main = self.main()
        self.agent(main, "one", [("edit", "a.py")], agent_id="id11abcdefg")
        self.agent(main, "two", [("edit", "b.py")], agent_id="id12abcdefg")
        out = self.agents("abcdefg", code=2)
        self.assertEqual(out.stdout, "")
        for shown in ("1abcdefg", "2abcdefg"):
            self.assertIn(shown, out.stderr)
        self.assertIn("one", self.agents("1abcdefg").stdout)
        self.assertIn("two", self.agents("2abcdefg").stdout)
        ids = {a["id"] for a in self.data()["agents"] if a["kind"] == "subagent"}
        self.assertEqual(ids, {"1abcdefg", "2abcdefg"})

    def test_the_detail_view_lists_what_the_row_summarises(self):
        run = self.agent(self.main(), steps=[("edit", "a.py"), ("edit", "b.py"), ("test", True)])
        detail = self.agents(run.id).stdout
        for word in (
            "status",
            "ran",
            "parent",
            "worktree",
            "edited",
            "changes",
            "commits",
            "tests",
        ):
            self.assertIn(word, detail)
        self.assertIn("a.py, b.py", detail)
        self.assertIn("31,294, recorded by Claude Code", detail)

    def test_no_colour_and_no_line_over_96_columns(self):
        main = self.main()
        self.agent(main, "a very long task " * 8, [("edit", "a.py")], error=True)
        self.agent(main, "漢字のタスク" * 12, [("edit", "b.py")])
        self.assertNotIn("\x1b", self.agents().stdout)
        screen = self.run_tty("agents", columns=200)
        self.assertTrue(set(STYLE.findall(screen)) <= {"0", "1", "2", "22"})
        plain = STYLE.sub("", screen).splitlines()
        for line in plain:
            self.assertLessEqual(width(line), 96, line)
        self.assertTrue(any(line.startswith("!") for line in plain))

    def test_a_narrow_terminal_is_respected(self):
        run = self.agent(self.main(), "a very long task " * 6, [("edit", "a.py")], error=True)
        plain = STYLE.sub("", self.run_tty("agents", columns=60))
        self.assertIn(run.id, plain)
        for line in plain.splitlines():
            self.assertLessEqual(width(line), 60, line)


class Layout(Agents):
    """The design's columns: project, "!" label, status, id, type, task, with a 96-column cap."""

    def two_projects(self, kind="worker", task="a very long task " * 8):
        self.agent(self.main(), task, [("edit", "a.py")], kind=kind, error=True)
        other = self.main("m2", cwd="/work/beta")
        self.agent(other, "second project task", [("edit", "b.py")])

    def plain(self, columns):
        return STYLE.sub("", self.run_tty("agents", columns=columns)).splitlines()

    def test_columns_hold_the_project_the_mark_and_two_spaces_between(self):
        self.two_projects()
        rows = [line for line in self.lines() if "worker" in line]
        self.assertEqual(len(rows), 2)
        marked = next(line for line in rows if "failed" in line)
        self.assertRegex(marked, r"^alpha {4}! {11}failed {2,}\S{7}  +worker")
        self.assertRegex(next(r for r in rows if "done" in r), r"^beta {5} {12}done {2,}")

    def test_a_single_project_has_no_project_column(self):
        self.agent(self.main(), steps=[("edit", "a.py")], error=True)
        first = next(line for line in self.lines()[2:] if "failed" in line)
        self.assertRegex(first, r"^! failed ")  # no empty label gutter for one project

    def test_the_header_is_followed_by_one_blank_line_and_nothing_is_indented(self):
        self.agent(self.main(), steps=[("edit", "a.py")], error=True)
        lines = self.lines()
        self.assertTrue(lines[0].startswith("Tabstop · agents · today · 2 runs"))
        self.assertEqual(lines[1], "")
        self.assertNotEqual(lines[2], "")
        rows = [line for line in lines[2:] if line and not line.startswith(" ")]
        self.assertTrue(rows)
        for line in lines[2:]:
            self.assertTrue(line.startswith((" ", "!", "done", "failed")) or not line, line)

    def test_the_width_cap_holds_at_100_columns(self):
        self.two_projects()
        lines = self.plain(100)
        self.assertEqual(" ".join(lines).split().count("very"), 8)  # the task wraps whole
        self.assertFalse(any("…" in line for line in lines))
        for line in lines:
            self.assertLessEqual(width(line), 96, line)

    def test_the_width_cap_holds_at_60_columns(self):
        self.two_projects()
        lines = self.plain(60)
        self.assertFalse(any("…" in line for line in lines))
        for line in lines:
            self.assertLessEqual(width(line), 60, line)

    def test_the_type_column_fits_general_purpose(self):
        self.two_projects(kind="general-purpose")
        row = next(line for line in self.lines()[2:] if "failed" in line)
        self.assertRegex(row, r"general-purpose  \S")

    def test_claude_codes_own_agent_types_stay_on_their_row(self):
        # Found in the 0.3.0 hand test. claude-code-guide was stacked on a line above its row, so
        # it read as part of the row before it.
        self.two_projects(kind="claude-code-guide")
        lines = self.plain(100)
        row = next(line for line in lines if "claude-code-guide" in line)
        self.assertRegex(
            row, r"\b(done|running|failed|stopped|no result)\s+\w{7}\s+claude-code-guide\s+\S"
        )

    def test_a_long_type_is_stacked_above_its_row_whole(self):
        self.two_projects(kind="a-very-long-agent-type-name")
        lines = self.plain(100)
        at = next(i for i, line in enumerate(lines) if line.startswith("alpha") and "!" in line)
        self.assertEqual(lines[at - 1].strip(), "a-very-long-agent-type-name")
        self.assertNotIn("…", "\n".join(lines))

    def test_the_helper_says_tabstop_even_when_it_is_not_on_the_path(self):
        main = self.main()
        for number in range(4):
            self.agent(main, f"task {number}", [("edit", f"f{number}.py")])
        self.env["PATH"] = tool_path(self.dir / "bare-bin", False)
        more = [line for line in self.lines("alpha") if line.startswith("and ")]
        self.assertEqual(more, ["and 2 more in tabstop agents alpha --all"])


class Width(Agents):
    """The list keeps to the screen: facts on an indented second line, commits capped at 3 with
    "+N", a header split only between facts, and a footer that says what to do."""

    def test_a_task_is_cleaned_as_a_note_on_every_agent_surface(self):
        """The agents list and an agent's detail show its task as the note profile has it, the
        same words its JSON carries."""
        import os

        home = os.path.expanduser("~")
        run = self.agent(self.main(), f"Fix **important** work in {home}/proj", [("edit", "a.py")])
        listed = "\n".join(self.lines())
        self.assertIn("Fix important work in ~/proj", listed)
        self.assertNotIn("**important**", listed)
        from tabstop.core import textclean

        self.assertEqual(
            textclean.clean(f"Fix **important** work in {home}/proj", "NOTE"),
            "Fix important work in ~/proj",
        )
        self.assertTrue(run.id)

    def test_facts_go_on_an_indented_line_under_the_task(self):
        run = self.agent(self.main(), "a short task", [("edit", "a.py")])
        lines = self.lines()
        at = next(i for i, line in enumerate(lines) if run.id in line)
        self.assertTrue(lines[at].rstrip().endswith("a short task"), lines[at])
        task_column = lines[at].index("a short task")
        self.assertEqual(lines[at + 1].index("1 edit"), task_column, lines[at + 1])

    def test_recorded_commits_are_capped_at_three_with_a_count(self):
        repo = self.repo("shop")
        shas = [
            self.commit_file(repo, f"f{n}.py", utc() - timedelta(minutes=9 - n)) for n in range(5)
        ]
        main = self.main("m2", cwd=str(repo))
        steps = [("edit", "a.py"), *(("commit", sha) for sha in shas)]
        run = self.agent(main, steps=steps)
        row = self.line(run)
        self.assertRegex(row, r"recorded commits \w+, \w+, \w+ \+2")
        self.assertEqual(len(self.entry(run)["recorded_commits"]), 5)

    def test_piped_rows_keep_to_96_columns(self):
        self.agent(self.main(), "a very long task " * 9, [("edit", "a.py")])
        for line in self.lines():
            self.assertLessEqual(width(line), 96, line)

    def test_the_header_splits_only_between_facts(self):
        for number in range(3):
            self.agent(self.main(f"m{number}"), f"task {number}", [("edit", "a.py")], error=True)
        lines = STYLE.sub("", self.run_tty("agents", columns=40)).splitlines()
        header = []
        for line in lines:
            if not line:
                break
            header.append(line)
        self.assertGreater(len(header), 1, header)
        for line in header:
            self.assertLessEqual(width(line), 40, header)
        for line in header[1:]:
            self.assertFalse(line.startswith("·"), header)
        self.assertNotRegex(" ".join(header), r"· \d+$")

    def test_the_outside_note_under_a_project_keeps_to_the_screen(self):
        # Found in the 0.3.0 hand test. With several projects the note sat under the project
        # column but wrapped as if it had none, so it ran past the screen's edge.
        self.only("/work/alpha", "/work/gamma")
        self.agent(self.main(), "near task", [("edit", "a.py")])
        self.agent(self.main("m2"), "far child", [("edit", "k.py")], cwd="/work/beta")
        self.agent(self.main("m3", cwd="/work/gamma"), "other task", [("edit", "g.py")])
        from tabstop.render.agents import WIDTH

        lines = STYLE.sub("", self.run_tty("agents", "--everywhere", columns=120)).splitlines()
        self.assertTrue(any("outside your installed folders" in line for line in lines), lines)
        for line in lines:  # a wide terminal lays the list out at its cap, the note included
            self.assertLessEqual(width(line), WIDTH, line)

    def test_the_footer_names_the_next_step(self):
        from tabstop.render import agents as render

        said = render.outside_line(3)
        self.assertIn("3 agents ran outside your installed folders", said)
        self.assertIn("tabstop install", said)


class Review(Agents):
    """Styling review: detail --all, piped detail, narrow nesting, names, worktree, empty lists."""

    def edited(self, run, *arguments):
        return next(
            line
            for line in self.agents(run.id, *arguments).stdout.splitlines()
            if line.startswith("edited")
        )

    def test_the_detail_view_lists_every_edited_file_with_all(self):
        run = self.agent(self.main(), steps=[("edit", f"f{n}.py") for n in range(5)])
        short = self.edited(run)
        self.assertIn(f"and 2 more in tabstop agents {run.id} --all", short)
        full = self.edited(run, "--all")
        self.assertNotIn("more:", full)
        self.assertIn("f0.py, f1.py, f2.py, f3.py, f4.py", full)

    def test_the_detail_view_is_not_wrapped_when_piped(self):
        task = "a long task " * 9
        run = self.agent(self.main(), task, [("edit", "a.py")])
        lines = self.agents(run.id).stdout.splitlines()
        self.assertIn(task.strip(), lines)

    def nested(self):
        main = self.main()
        run = self.agent(main, "level one task", [("edit", "a.py")], kind="general-purpose")
        for depth in (2, 3):
            run = self.agent(
                run.sub,
                f"level {depth} task " * 4,
                [("edit", "a.py")],
                kind="general-purpose",
                spawnDepth=depth,
            )
        return run

    def test_narrow_widths_and_deep_nesting_keep_every_row_inside(self):
        self.nested()
        for columns in (40, 60):
            lines = STYLE.sub("", self.run_tty("agents", columns=columns)).splitlines()
            self.assertGreater(len(lines), 4)
            for line in lines:
                self.assertLessEqual(width(line), columns, line)
                if line:
                    indent = len(line) - len(line.lstrip(" "))
                    self.assertTrue(indent == 0 or indent >= 2, line)
            self.assertTrue(any("level" in line for line in lines))

    def test_a_long_project_name_keeps_two_spaces_before_the_mark(self):
        self.agent(self.main(cwd="/work/averylongprojectname"), "x", [("edit", "a.py")], error=True)
        self.agent(self.main("m2", cwd="/work/beta"), "y", [("edit", "b.py")])
        lines = self.lines()[2:]
        self.assertIn("averylongprojectname", lines)  # whole, on a line of its own
        row = next(line for line in lines if "failed" in line)
        self.assertRegex(row, r"^ {9}! ")

    def test_the_worktree_line_names_a_folder_not_a_path(self):
        run = self.agent(self.main(), steps=[("edit", "a.py")])
        line = next(r for r in self.agents(run.id).stdout.splitlines() if r.startswith("worktree"))
        self.assertEqual(line.split(None, 1)[1], "project root")

    def test_an_empty_list_with_no_earlier_run_ends_with_a_command(self):
        from tabstop.render import agents as render

        said = render.empty_view("beta", "", True, None, lambda text: text)
        self.assertEqual(said.count("\n"), 0)
        self.assertTrue(said.endswith("tabstop agents --everywhere."), said)

    def test_an_older_last_run_in_another_year_names_the_year(self):
        old = datetime(2025, 11, 17, 10, 0, tzinfo=timezone.utc)
        self.agent(self.main(at=old), steps=[("edit", "a.py")])
        self.assertIn("17 Nov 2025", self.agents().stdout)


class NarrowProjects(Agents):
    def two(self):
        self.agent(self.main(), "alpha task " * 4, [("edit", "a.py")], error=True)
        self.agent(self.main("m2", cwd="/work/beta"), "beta task " * 4, [("edit", "b.py")])

    def plain(self, columns):
        return STYLE.sub("", self.run_tty("agents", columns=columns)).splitlines()

    def test_below_60_each_project_name_heads_its_rows(self):
        self.two()
        for columns in (40, 59):
            lines = self.plain(columns)
            for line in lines:
                self.assertLessEqual(width(line), columns, line)
            for name in ("alpha", "beta"):
                at = [i for i, line in enumerate(lines) if line == name]
                self.assertEqual(len(at), 1, lines)
                self.assertTrue(lines[at[0] + 1].lstrip("!").startswith(" "), lines)
            self.assertFalse(any(line.startswith(("alpha ", "beta ")) for line in lines))

    def test_at_60_the_project_column_layout_is_unchanged(self):
        self.two()
        lines = self.plain(60)
        self.assertTrue(any(line.startswith("alpha    !") for line in lines), lines)
        self.assertNotIn("alpha", lines)


class SharedDates(Agents):
    def said(self, days_ago, years_ago=0):
        from tabstop.render import agents as render

        last = datetime.now().astimezone().replace(hour=12, minute=0) - timedelta(days=days_ago)
        if years_ago:
            last = last.replace(year=last.year - years_ago, day=min(last.day, 28))
        return render.empty_view("alpha", "", True, last, lambda text: text)

    def test_the_empty_state_names_today_yesterday_and_dates(self):
        self.assertIn("The last was today. To see it, run", self.said(0))
        self.assertIn("The last was yesterday. To see it, run", self.said(1))
        older = datetime.now().astimezone() - timedelta(days=40)
        want = f"{older.day} {older.strftime('%b')}"
        got = self.said(40)
        if older.year == datetime.now().year:
            self.assertRegex(got, rf"The last was on {want}\. To see it, run")
        self.assertRegex(self.said(0, years_ago=1), r"The last was on \d+ \w{3} \d{4}\. To see it")
        self.assertNotRegex(self.said(40) if older.year == datetime.now().year else "x", r"\d{4}:")


class DetailWrapping(Agents):
    def run_with_files(self):
        names = [f"module_{n}_with_a_long_name.py" for n in range(12)]
        return self.agent(self.main(), "task " * 30, [("edit", n) for n in names]), names

    def test_a_long_value_stays_on_one_line_when_piped(self):
        run, names = self.run_with_files()
        lines = self.agents(run.id, "--all").stdout.splitlines()
        edited = [line for line in lines if line.startswith("edited")]
        self.assertEqual(len(edited), 1)
        self.assertIn(", ".join(sorted(names)), edited[0])
        self.assertTrue(any(len(line) > 96 for line in lines))

    def test_on_a_terminal_every_line_fits_and_continuations_sit_under_the_value(self):
        run, _ = self.run_with_files()
        out = STYLE.sub("", self.run_tty("agents", run.id, "--all", columns=60))
        lines = out.splitlines()
        for line in lines:
            self.assertLessEqual(width(line), 60, line)
        at = next(i for i, line in enumerate(lines) if line.startswith("edited"))
        after = lines[at + 1]
        self.assertTrue(after.startswith(" " * 12) and after.strip(), lines)
        self.assertEqual(len(lines[at + 1]) - len(after.lstrip()), 12)


class Json(Codex):
    """One schema for every record, in the list and in the detail view."""

    TYPES: ClassVar[dict] = {
        "id": str,
        "run_id": str,
        "tool": str,
        "kind": str,
        "type": str,
        "task": str,
        "project": str,
        "worktree": (str, None),
        "parent": (str, None),
        "children": list,
        "outside_children": int,
        "depth": int,
        "state": str,
        "reason": str,
        "estimate": bool,
        "marked": bool,
        "reasons": list,
        "started_at": str,
        "ended_at": (str, None),
        "last_active_at": (str, None),
        "duration_ms": (int, None),
        "active_ms": (int, None),
        "span_ms": (int, None),
        "recorded_commits": (list, None),
    }
    PARTS: ClassVar[dict] = {
        "edits": {
            "count": (int, None),
            "pending": (int, None),
            "failed": (int, None),
            "files": (list, None),
            "outside": (int, None),
        },
        "changes": {
            "reason": (str, None),
            "uncommitted": (list, None),
            "later_commits": (list, None),
            "files_touched": (int, None),
        },
        "tests": {
            "state": (str, None),
            "passed_at": (str, None),
            "run_at": (str, None),
            "docs_edits": (int, None),
        },
        "tokens": {"total": (int, None), "source": (str, None)},
    }

    def valid(self, found, where):
        self.assertEqual(set(found), AGENT_KEYS, where)
        for key, kinds in self.TYPES.items():
            allowed = kinds if isinstance(kinds, tuple) else (kinds,)
            allowed = tuple(type(None) if k is None else k for k in allowed)
            self.assertIn(type(found[key]), allowed, (where, key, found[key]))
        for name, members in self.PARTS.items():
            part = found[name]
            self.assertIs(type(part["known"]), bool, (where, name))
            self.assertEqual(set(part) - {"known"}, set(members), (where, name))
            for key, kinds in members.items():
                allowed = tuple(type(None) if k is None else k for k in kinds)
                self.assertIn(type(part[key]), allowed, (where, name, key))
            explained = {"reason"} if name == "changes" else set()  # the why of an unknown
            if not part["known"]:
                self.assertTrue(
                    all(part[k] is None for k in members if k not in explained), (where, name)
                )
                if found["tool"] != "codex":  # a Codex run is unread, not unreachable
                    self.assertTrue(all(part[k] is not None for k in explained), (where, name))
            else:
                self.assertTrue(all(part[k] is None for k in explained), (where, name))
        if found["tool"] == "codex":
            self.assertFalse(found["edits"]["known"])
            self.assertIsNone(found["recorded_commits"])
        for commit in found["changes"]["later_commits"] or []:
            self.assertEqual(set(commit), {"sha", "files"})
            self.assertIs(type(commit["sha"]), str)
            self.assertTrue(all(type(f) is str for f in commit["files"]))
        for commit in found["recorded_commits"] or []:
            self.assertEqual(set(commit), {"sha", "in_git"})
            self.assertIs(type(commit["sha"]), str)
            self.assertIs(type(commit["in_git"]), bool)
        lists = (
            found["children"],
            found["edits"]["files"] or [],
            found["changes"]["uncommitted"] or [],
        )
        for items in lists:
            self.assertTrue(all(type(i) is str for i in items), where)

    TOP: ClassVar[dict] = {
        "version": int,
        "since": str,
        "until": str,
        "scope": str,
        "project": (str, None),
        "outside": int,
        "counts": dict,
        "agents": list,
    }

    def valid_top(self, data, where):
        self.assertEqual(set(data), KEYS, where)
        for key, kinds in self.TOP.items():
            allowed = kinds if isinstance(kinds, tuple) else (kinds,)
            allowed = tuple(type(None) if k is None else k for k in allowed)
            self.assertIn(type(data[key]), allowed, (where, key))
        self.assertTrue(all(type(v) is int for v in data["counts"].values()), where)

    def test_the_empty_json_is_typed(self):
        data = self.data()
        self.valid_top(data, "empty")
        self.assertEqual((data["agents"], data["outside"], data["counts"]["agents"]), ([], 0, 0))

    def test_the_json_members_are_typed_when_populated(self):
        repo = self.repo("shop")
        sha = self.commit_file(repo, "other.py", utc() - timedelta(minutes=2))
        run = self.agent(self.main("m2", cwd=str(repo)), steps=[("edit", "a.py"), ("commit", sha)])
        self.commit_file(repo, "a.py", utc() - timedelta(minutes=30))
        (repo / "a.py").write_text("dirty\n")
        found = self.entry(run)
        self.assertTrue(found["recorded_commits"])
        self.assertTrue(found["changes"]["later_commits"])
        self.assertTrue(found["changes"]["uncommitted"])
        self.valid(found, "populated")
        self.valid_top(self.data(), "populated")
        detail = json.loads(self.agents(found["id"], "--json").stdout)
        self.valid_top(detail, "populated detail")
        self.assertEqual(detail["agents"], [found])
        self.valid(detail["agents"][0], "populated detail")

    def test_the_json_schema_holds_for_every_kind_of_record(self):
        self.codex_world([cf.task_started(), cf.token_count(4200), cf.task_complete(90_000)])
        self.only("/work/alpha")
        main = self.main("session-0001-aaaa")  # real session ids are long uuids
        self.agent(main, "done one", [("edit", "a.py"), ("test", True)])
        self.agent(main, "failed one", error=True)
        self.agent(main, "SECRETTASK", [("edit", "SECRETPATH.py")], cwd="/work/beta")
        data = self.data(*WIDE)
        self.valid_top(data, "mixed")
        self.assertIs(type(data["outside"]), int)
        self.assertEqual(data["outside"], 1)
        kinds = {(a["tool"], a["state"]) for a in data["agents"]}
        self.assertTrue({("claude", "done"), ("claude", "failed"), ("codex", "done")} <= kinds)
        self.assertNotIn("SECRETTASK", json.dumps(data))
        mains = [a for a in data["agents"] if a["kind"] == "main" and a["tool"] == "claude"]
        self.assertEqual([a["outside_children"] for a in mains], [1])
        self.assertEqual(sum(a["outside_children"] for a in data["agents"]), 1)
        for found in data["agents"]:
            self.valid(found, found["id"])
            detail = json.loads(self.agents(found["id"], "--json", *WIDE).stdout)
            self.assertEqual(set(detail), KEYS)
            self.assertEqual(detail["agents"], [found])


class Reading(Agents):
    def test_a_huge_transcript_is_read_in_batches_and_in_time(self):
        run = self.agent(self.main(), steps=[("edit", "first.py")])
        self.fill(run)
        db = self.db()
        batches, real = [], sources.keep_subagent_batch

        def counted(*args, **kwargs):
            batches.append(1)
            return real(*args, **kwargs)

        with mock.patch.object(sources, "keep_subagent_batch", counted):
            started = time.monotonic()
            reader.read_all(db, self.root, subagents=True)
            elapsed = time.monotonic() - started
        self.assertGreater(len(batches), 1)
        self.assertLess(elapsed, 20)
        paths = [r[0] for r in db.execute("SELECT path FROM agent_edits ORDER BY path")]
        self.assertEqual(paths, ["first.py", "last.py"])

    def test_a_second_read_opens_no_write_transaction(self):
        self.agent(self.main(), steps=[("edit", "a.py"), ("test", True)])
        db = self.db()
        reader.read_all(db, self.root, subagents=True)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM agent_runs").fetchone()[0], 2)
        statements, changes = [], db.total_changes
        db.set_trace_callback(statements.append)
        with Opened() as seen:
            reader.read_all(db, self.root, subagents=True)
        db.set_trace_callback(None)
        self.assertEqual(seen.of(".jsonl"), [])
        self.assertEqual(db.total_changes, changes)
        writes = ("BEGIN", "INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE", "DROP")
        self.assertEqual([s for s in statements if s.lstrip().upper().startswith(writes)], [])

    def test_a_hook_changes_no_table_survives_a_damaged_table_and_stays_fast(self):
        main = self.main()
        for number in range(40):
            self.agent(main, f"task {number}", [("edit", f"f{number}.py")])
        self.agents()
        self.assertTrue(self.rows("agent_runs"))
        self.reading = True  # the hook alone reads, as it does between two commands
        stdin = json.dumps(
            {"cwd": "/work/alpha", "session_id": main.session, "transcript_path": str(main.path)}
        )
        watched = ("agent_runs", "agent_edits", "agent_commits", "agent_replay", "agent_cursors")
        before = {name: self.all_sums()[name] for name in watched}
        main.typed("unread by anyone before the hook")
        self.agent(main, "unread task", [("edit", "unread.py")])
        started = time.monotonic()
        self.context(stdin)
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertEqual({name: self.all_sums()[name] for name in watched}, before)
        texts = [r[0] for r in self.db().execute("SELECT text FROM events")]
        self.assertIn("unread by anyone before the hook", texts)
        raw = sqlite3.connect(self.db_path)
        raw.execute("DROP TABLE agent_runs")
        raw.commit()
        raw.close()
        main.typed("typed after the table was lost")
        self.context(stdin)
        texts = [r[0] for r in self.db().execute("SELECT text FROM events")]
        self.assertIn("typed after the table was lost", texts)

    def test_the_hooks_import_nothing_of_agents(self):
        self.assertIn("agents", list(help.COMMANDS))
        self.assertIn("agents", list(help.JSON_COMMANDS))
        self.agent(self.main(), steps=[("edit", "a.py")])
        child = (
            "import io, json, runpy, sys\n"
            "sys.argv = ['tabstop.py', 'hook']\n"
            "sys.stdin = io.StringIO(json.dumps({'cwd': '/work/alpha', 'session_id': 'q'}))\n"
            "try:\n    runpy.run_path(SCRIPT, run_name='__main__')\nexcept SystemExit:\n    pass\n"
            "sys.stderr.write('@@' + json.dumps(sorted(m for m in sys.modules if 'agent' in m)))\n"
        )
        done = subprocess.run(
            [sys.executable, "-c", f"SCRIPT = {str(ROOT / 'tabstop.py')!r}\n{child}"],
            capture_output=True,
            text=True,
            env=self.env,
            cwd=self.dir,
        )
        self.assertEqual(json.loads(done.stderr.rsplit("@@", 1)[1]), [])


class Schema(Agents):
    OLD = (
        "sources",
        "event_rows",
        "work",
        "test_runs",
        "test_cursors",
        "project_paths",
        "read_scope",
        "actions",
    )

    def old_store(self):
        """Today's tables, filled by reading the transcripts, moved into a genuine schema-11 store,
        so the main files' cursors stand at their ends and no agent table exists."""
        current = self.db()
        reader.read_all(current, self.root)  # the main files' cursors now stand at their ends
        for suffix in ("", "-wal", "-shm"):
            Path(f"{self.db_path}{suffix}").unlink(missing_ok=True)
        self.db_path.write_bytes(FIXTURE.read_bytes())
        old = sqlite3.connect(self.db_path)
        self.addCleanup(old.close)
        for table in self.OLD:
            old.execute(f"DELETE FROM {table}")
            have = [r[1] for r in old.execute(f"PRAGMA table_info({table})")]
            marks = ",".join("?" * len(have))
            rows = current.execute(f"SELECT {','.join(have)} FROM {table}").fetchall()
            old.executemany(f"INSERT INTO {table} ({','.join(have)}) VALUES ({marks})", rows)
        old.commit()

    def test_the_fixture_is_a_genuine_schema_eleven_store(self):
        raw = sqlite3.connect(FIXTURE)
        self.addCleanup(raw.close)
        self.assertEqual(raw.execute("PRAGMA user_version").fetchone()[0], 11)

    def test_schema_twelve_has_the_agent_tables(self):
        self.assertEqual(SCHEMA_VERSION, 14)
        db = self.db()
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertTrue(set(AGENT_TABLES) | {"agent_replay"} <= tables)
        for table in ("test_runs", "pending_tests"):
            self.assertIn("agent", [r[1] for r in db.execute(f"PRAGMA table_info({table})")])

    def test_a_populated_schema_eleven_store_replays_its_historical_spawns(self):
        run = self.agent(self.main(), "historic", [("edit", "a.py"), ("test", True)])
        self.old_store()
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 14)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM agent_runs").fetchone()[0], 0)
        self.assertIn("historic", self.agents("--since", "2020-01-01").stdout)
        self.assertEqual(self.entry(run, "--since", "2020-01-01")["edits"]["files"], ["a.py"])
        self.assertEqual([r[0] for r in db.execute("SELECT agent FROM test_runs")], [run.agent])
        self.assertEqual(db.execute("SELECT COUNT(*) FROM agent_replay").fetchone()[0], 0)

    def test_a_replay_keeps_erasures_and_repeats_nothing(self):
        main = self.main()
        gone = self.agent(main, "erased one", [("edit", "a.py")], uuid="ev-old")
        kept = self.agent(main, "kept one", [("edit", "b.py")])
        self.agents()
        actions.erase(self.db(), "ev-old")
        self.old_store()
        for _ in range(2):
            out = self.agents("--since", "2020-01-01").stdout
            self.assertIn(kept.id, out)
            self.assertNotIn(gone.id, out)
        query = "SELECT COUNT(*) FROM agent_runs WHERE run_id LIKE ?"
        self.assertEqual(self.db().execute(query, (f"%{kept.agent}",)).fetchone()[0], 1)

    def test_a_crash_between_replay_batches_loses_and_repeats_nothing(self):
        run = self.agent(self.main(), "historic", [("edit", "first.py")])
        other = self.agent(self.main("m9"), "other", [("edit", "other.py")])
        self.edit_call(run.sub, "split", "split.py")  # its result comes in a later batch
        self.fill(run)
        result(run.sub, "split", "edited", error=False)
        self.old_store()
        db = connection.connect(self.db_path)
        real, calls = sources.keep_subagent_batch, []

        def crashing(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError("crash between batches")
            return real(*args, **kwargs)

        with (
            mock.patch.object(sources, "keep_subagent_batch", crashing),
            self.assertRaises(RuntimeError),
        ):
            reader.read_all(db, self.root, subagents=True)
        self.assertGreater(db.execute("SELECT COUNT(*) FROM agent_replay").fetchone()[0], 0)
        db.close()
        self.agents("--since", "2020-01-01")  # a new process, a new connection
        db = self.db()
        paths = [r[0] for r in db.execute("SELECT path FROM agent_edits ORDER BY path")]
        self.assertEqual(paths, ["first.py", "last.py", "other.py", "split.py"])
        query = "SELECT COUNT(*) FROM agent_runs WHERE agent_id = ?"
        self.assertEqual(db.execute(query, (run.agent,)).fetchone()[0], 1)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM agent_replay").fetchone()[0], 0)
        before = self.all_sums()
        self.agents("--since", "2020-01-01")
        self.assertEqual(self.all_sums(), before)
        run.sub.tool_edit("Edit", "/work/alpha/after.py")
        self.agents("--since", "2020-01-01")
        found = self.entry(run, "--since", "2020-01-01")
        self.assertEqual(found["edits"]["files"], ["after.py", "first.py", "last.py", "split.py"])
        self.assertEqual(self.entry(other, "--since", "2020-01-01")["edits"]["files"], ["other.py"])

    def test_an_edit_after_a_restart_goes_to_its_own_run(self):
        main = self.main()
        one = self.agent(main, "one", [("edit", "one.py")])
        two = self.agent(main, "two", [("edit", "two.py")])
        self.agents()
        two.sub.tool_edit("Edit", "/work/alpha/two-later.py")
        self.agents()
        one.sub.tool_edit("Edit", "/work/alpha/one-later.py")
        self.assertEqual(self.entry(one)["edits"]["files"], ["one-later.py", "one.py"])
        self.assertEqual(self.entry(two)["edits"]["files"], ["two-later.py", "two.py"])

    def test_a_replay_file_that_is_gone_is_dropped_with_a_problem(self):
        run = self.agent(self.main(), "historic", [("edit", "a.py")])
        self.old_store()
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        run.sub.path.unlink()
        self.agents("--since", "2020-01-01")
        self.assertEqual(db.execute("SELECT COUNT(*) FROM agent_replay").fetchone()[0], 0)
        kinds = [r[0] for r in db.execute("SELECT kind FROM problems")]
        self.assertIn("agent-replay", kinds)

    def test_a_file_discovered_after_the_upgrade_is_read_normally(self):
        self.agent(self.main(), "historic", [("edit", "a.py")])
        self.old_store()
        connection.connect(self.db_path).close()
        later = self.agent(self.main("m3"), "found later", [("edit", "z.py")])
        self.assertEqual(self.entry(later, "--since", "2020-01-01")["edits"]["files"], ["z.py"])

    def test_an_interrupted_upgrade_rolls_back_after_the_tables_exist(self):
        for suffix in ("", "-wal", "-shm"):
            Path(f"{self.db_path}{suffix}").unlink(missing_ok=True)
        self.db_path.write_bytes(FIXTURE.read_bytes())
        with (
            mock.patch("tabstop.store.migrations.create_agent_indexes", side_effect=RuntimeError),
            self.assertRaises(RuntimeError),
        ):
            connection.connect(self.db_path)
        raw = sqlite3.connect(self.db_path)
        self.addCleanup(raw.close)
        self.assertEqual(raw.execute("PRAGMA user_version").fetchone()[0], 11)
        names = {r[0] for r in raw.execute("SELECT name FROM sqlite_master")}
        self.assertFalse({"agent_runs", "agent_edits", "agent_commits", "agent_replay"} & names)


class OutsideEdits(Agents):
    """Edits outside the project are counted apart, so the list and the detail say the same."""

    def test_a_run_that_edited_only_outside_says_so_in_both_views(self):
        run = self.agent(self.main(), "scratch", [("edit", "../scratch/a.py"), ("edit", "../b.py")])
        self.assertIn("  2 edits outside the project", self.line(run))
        shown = self.agents(run.id).stdout
        self.assertRegex(shown, r"(?m)^edited +none in the project · 2 edits outside it$")
        self.assertEqual(self.entry(run)["edits"]["outside"], 2)

    def test_a_mixed_run_counts_the_outside_edits_apart(self):
        run = self.agent(self.main(), "mixed", [("edit", "a.py"), ("edit", "../scratch/b.py")])
        self.assertIn("  1 edit, plus 1 outside the project", self.line(run))
        shown = self.agents(run.id).stdout
        self.assertRegex(shown, r"(?m)^edited +a\.py · 1 edit outside the project$")
        self.assertEqual(self.entry(run)["edits"]["outside"], 1)

    def test_a_run_that_edited_only_inside_reads_as_before(self):
        run = self.agent(self.main(), "inside", [("edit", "a.py"), ("edit", "b.py")])
        row = self.line(run)
        self.assertIn("  2 edits", row)
        self.assertNotIn("outside", row)
        self.assertRegex(self.agents(run.id).stdout, r"(?m)^edited +a\.py, b\.py$")


if __name__ == "__main__":
    unittest.main()
