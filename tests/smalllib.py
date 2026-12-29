"""Fixtures for the two new lines of the session start card: real git checkouts, test runs
written to the store, the real SessionStart hook, and a stand-in git that records each call."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from contextlib import redirect_stdout
from datetime import timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from histlib import ROOT, Base
from tabstop.core import gitrun, projects
from tabstop.core.clock import at_stamp
from tabstop.hooks import session as hooks_session
from tabstop.store import connection

GIT = shutil.which("git")
NOTE_START = hooks_session.NOTE_INSTRUCTION.split("\n")[0]
RUN_START = "Latest recorded test run"
GIT_START = "! Git"

FAKE = """#!{python} -I
import json, os, subprocess, sys, time
here = os.path.dirname(os.path.abspath(__file__))
args = sys.argv[1:]
with open(os.path.join(here, "control.json")) as handle:
    control = json.load(handle)


def name_of():
    at = args.index("-C") + 2 if "-C" in args else 0
    while at < len(args) and args[at] == "-c":
        at += 2
    name = args[at] if at < len(args) else ""
    return "toplevel" if "--show-toplevel" in args else name


def log(record):
    with open(os.path.join(here, "calls.log"), "a") as handle:
        handle.write(json.dumps(record) + "\\n")


env = {{k: v for k, v in os.environ.items() if k.startswith("GIT_")}}
log({{"name": name_of(), "argv": args, "env": env, "t": time.monotonic(),
     "pid": os.getpid(), "sid": os.getsid(0)}})
if control.get("grandchild"):
    child = subprocess.Popen(["sleep", "30"])
    log({{"child": child.pid}})
    time.sleep(30)
if name_of() in control.get("escape_on", []):
    child = subprocess.Popen(["sleep", "6"], start_new_session=True)
    log({{"child": child.pid}})
    time.sleep(30)
time.sleep(control.get("sleep_on", {{}}).get(name_of(), control.get("sleep", 0)))
big = control.get("big", {{}}).get(name_of())
if big:
    sys.stdout.write((big[0] + "\\n") * big[1])
    sys.exit(0)
how = control.get("fail", {{}}).get(name_of())
if how == "exit128":
    sys.exit(128)
if how == "garbage":
    sys.stdout.write("garbage output\\n")
    sys.exit(0)
os.execv({git!r}, [{git!r}, *args])
"""


def git(folder, *args):
    done = subprocess.run(
        [GIT, "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", str(folder), *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return done.stdout.strip()


def alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except OSError:
        return False
    return state != "Z"


class Small(Base):
    def setUp(self):
        super().setUp()
        data = self.dir / "data"
        data.mkdir()
        self.db.close()
        self.path = data / "store.db"
        self.db = connection.connect(self.path)
        self.addCleanup(self.db.close)
        clock.stamp_raw_fixtures(self.db)
        # not under TMPDIR: Tabstop stores no test run from a temporary folder
        self.work = Path(os.path.realpath(tempfile.mkdtemp(prefix="work-", dir=Path.home())))
        self.addCleanup(shutil.rmtree, self.work, True)
        self.runs = 0
        gitrun.forget()
        self.addCleanup(gitrun.forget)

    # checkouts
    def repo(self, name="alpha", pushed=True) -> Path:
        folder = self.work / name
        folder.mkdir(parents=True)
        git(folder, "init", "-q", "-b", "main")
        (folder / "tracked.txt").write_text("one\n")
        git(folder, "add", ".")
        git(folder, "commit", "-q", "-m", "first")
        if pushed:
            remote = self.dir / f"remote-{name}.git"
            git(self.dir, "init", "-q", "--bare", str(remote))
            git(folder, "remote", "add", "origin", str(remote))
            git(folder, "push", "-q", "origin", "main")
        return folder

    def commit(self, folder, name="more.txt"):
        (Path(folder) / name).write_text("more\n")
        git(folder, "add", name)
        git(folder, "commit", "-q", "-m", "more")

    def messy(self, name="alpha") -> Path:
        """One uncommitted file, one commit on no remote branch and a detached HEAD."""
        folder = self.repo(name)
        self.commit(folder)
        git(folder, "checkout", "-q", "--detach")
        (folder / "dirty.txt").write_text("x\n")
        return folder

    def note(self, folder, kind="rule", text="keep it small", days_ago=1):
        return self.write(kind, text, cwd=str(folder), days_ago=days_ago)

    # test runs
    def at(self, minutes_ago=30) -> str:
        return (self.now - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def run_row(self, folder, command="pytest -q", result="failed", at=None, **given) -> str:
        """Write one stored test run and return its time."""
        self.runs += 1
        at = at or self.at()
        row = {
            "project": projects.project_id(str(folder)),
            "session": "r",
            "ref": f"run-{self.runs}",
            "event_ref": f"run-event-{self.runs}",
            "at": at,
            "command": command,
            "result": result,
            "source": "t",
            "cwd": str(folder),
            "root": str(folder),
            **given,
        }
        marks = ", ".join("?" * len(row))
        self.db.execute(
            f"INSERT INTO test_runs ({', '.join(row)}) VALUES ({marks})", tuple(row.values())
        )
        return at

    def expected_run(self, shown, result="failed", at=None) -> str:
        return f"{RUN_START} {result} {at_stamp(at or self.at())}, from `{shown}`."

    # the hook
    def env(self, **more) -> dict:
        return {
            "TABSTOP_DB": str(self.path),
            "TABSTOP_TRANSCRIPTS": str(self.root),
            "TABSTOP_READER": "off",
            **more,
        }

    def hook(self, folder, session="s-card", as_typed=True, **data) -> str:
        """Run the real SessionStart hook in this process and return the context it prints.
        With `as_typed` off, the hook rewrites the command names as it does for Claude."""
        gitrun.forget()
        out = io.StringIO()
        payload = {"cwd": str(folder), "session_id": session, **data}
        with (
            mock.patch.dict(os.environ, self.env()),
            mock.patch.object(hooks_session, "for_claude", lambda text: text)
            if as_typed
            else contextlib.nullcontext(),
            redirect_stdout(out),
        ):
            hooks_session.hook(json.dumps(payload))
        return self.context(out.getvalue())

    def hook_process(self, folder, session="s-card", timeout=30, env=None, **data):
        """Run the hook command as Claude Code does. Returns (exit code, context)."""
        payload = {"cwd": str(folder), "session_id": session, **data}
        try:
            done = subprocess.run(
                [sys.executable, str(ROOT / "tabstop.py"), "hook"],
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                timeout=timeout,
                env={**os.environ, **self.env(**(env or {}))},
                cwd=self.dir,
            )
        except subprocess.TimeoutExpired:
            self.fail(f"the hook did not answer within {timeout} s")
        return done.returncode, self.context(done.stdout)

    def context(self, out: str) -> str:
        if not out.strip():
            return ""
        return json.loads(out)["hookSpecificOutput"]["additionalContext"]

    def card_part(self, context: str) -> str:
        """The card itself, without the other projects and the note instruction."""
        kept = []
        for line in context.split("\n"):
            if line.startswith(("Other projects are ", NOTE_START)):
                break
            kept.append(line)
        return "\n".join(kept)

    def lines(self, context: str, start: str) -> list[str]:
        return [line for line in context.split("\n") if line.startswith(start)]

    def only_line(self, context: str, start: str) -> str:
        found = self.lines(context, start)
        self.assertEqual(len(found), 1, f"one line starting {start!r} expected in:\n{context}")
        return found[0]

    # the stand-in git
    def fake_git(self, **control) -> Path:
        """Put a git first on PATH, for this test, that records each call."""
        folder = self.dir / "fake-bin"
        folder.mkdir(exist_ok=True)
        script = folder / "git"
        script.write_text(FAKE.format(python=sys.executable, git=GIT))
        script.chmod(0o755)
        (folder / "control.json").write_text(json.dumps(control))
        (folder / "calls.log").write_text("")
        patch = mock.patch.dict(os.environ, {"PATH": f"{folder}{os.pathsep}{os.environ['PATH']}"})
        patch.start()
        self.addCleanup(patch.stop)
        return folder

    def records(self) -> list[dict]:
        text = (self.dir / "fake-bin" / "calls.log").read_text()
        return [json.loads(line) for line in text.splitlines()]

    def calls(self) -> list[dict]:
        return [one for one in self.records() if "name" in one]

    def pids(self) -> list[int]:
        return [one.get("pid", one.get("child")) for one in self.records()]
