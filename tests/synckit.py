"""Machines for the sync tests: each one is a scratch store, a scratch transcript folder and
repositories, driven through the real command line in a child process. The child gets the fake
crypto of fakesync.py unless TABSTOP_TEST_SYNC=real asks for the real modules."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import hashlib
import json
import os
import pty
import re
import selectors
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(1, str(ROOT / "src"))

from fake import FakeSession

RECENT = datetime.now(timezone.utc) - timedelta(hours=3)
PASSPHRASE = "correct-horse-battery-staple"
REAL = os.environ.get("TABSTOP_TEST_SYNC") == "real"

# The child inserts the fakes, if the sync package exists yet, then runs the real entry point.
BOOT = (
    "import sys\n"
    "sys.path[:0] = [{src!r}, {tests!r}]\n"
    "try:\n"
    "    from tabstop.sync import cipher, signing\n"
    "except ImportError:\n"
    "    cipher = signing = None\n"
    "if {nocrypto!r}:\n"
    "    sys.modules['cryptography'] = None\n"
    "if cipher is not None:\n"
    "    import fakesync\n"
    "    if not {real_age!r}:\n"
    "        cipher.use(fakesync.Age())\n"
    "    if not ({real_sign!r} or {nocrypto!r}):\n"
    "        signing.use(fakesync.Signer)\n"
    "from tabstop.hooks.entry import main\n"
    "sys.argv = ['tabstop', *sys.argv[1:]]\n"
    "main()\n"
)


def age():
    """The module that writes and reads bundles in the tests: the real one when
    TABSTOP_TEST_SYNC=real, otherwise the fake."""
    if REAL:
        from tabstop.sync import cipher

        return cipher.get()
    from fakesync import Age

    return Age()


def have_cryptography() -> bool:
    try:
        import cryptography  # noqa: F401
    except ImportError:
        return False
    return True


PROMPT = re.compile(r"[?:\]] $")


def pty_run(command, stdin, env, cwd, timeout=120):
    """Run a command with a terminal as its input and answer it as a person does: start it, read
    until it shows a prompt, send one line of `stdin`, and repeat, as pexpect's expect and send do.
    Input written before the child reads is lost where a terminal mode change drops waiting input,
    as on macOS. The run is bounded by `timeout`, and the child is reaped when it passes. The
    result has `.terminal`, the text the terminal itself showed, where typing is echoed."""
    answers = stdin.splitlines(keepends=True)
    leader, follower = pty.openpty()
    child = subprocess.Popen(
        command, stdin=follower, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, cwd=cwd
    )
    os.close(follower)
    chunks = {"out": b"", "err": b"", "tty": b""}
    seen = ""  # what the child showed since the last answer
    ends = time.monotonic() + timeout
    watched = selectors.DefaultSelector()
    for name, fd in (("out", child.stdout), ("err", child.stderr), ("tty", leader)):
        watched.register(fd, selectors.EVENT_READ, name)
    try:
        while watched.get_map():
            left = ends - time.monotonic()
            if left <= 0:
                child.kill()
                raise subprocess.TimeoutExpired(command, timeout)
            for key, _ in watched.select(min(left, 0.5)):
                try:
                    data = os.read(key.fd, 65536)
                except OSError:
                    data = b""
                if not data:
                    watched.unregister(key.fileobj)
                    continue
                chunks[key.data] += data
                if key.data != "tty":
                    seen += data.decode(errors="replace")
                if answers and PROMPT.search(seen):
                    os.write(leader, answers.pop(0).encode())
                    seen = ""
        child.wait(max(ends - time.monotonic(), 0.1))
    except subprocess.TimeoutExpired:
        child.kill()
        raise
    finally:
        watched.close()
        if child.poll() is None:
            child.kill()
        child.wait()
        for pipe in (child.stdout, child.stderr):
            pipe.close()
        os.close(leader)
    done = subprocess.CompletedProcess(
        command, child.returncode, chunks["out"].decode(), chunks["err"].decode()
    )
    done.terminal = chunks["tty"].decode(errors="replace")
    return done


class Machine:
    """One computer: a store, transcripts, repositories and a place to write files."""

    def __init__(self, case: unittest.TestCase, name: str):
        self.name = name
        self.dir = Path(os.path.realpath(tempfile.mkdtemp(prefix=f"ts-{name}-")))
        case.addCleanup(shutil.rmtree, self.dir, True)
        self.case = case
        self.root = self.dir / "projects"
        self.root.mkdir()
        self.db_path = self.dir / "store" / "tabstop.db"
        self.db_path.parent.mkdir()
        self.env = {
            **os.environ,
            "TABSTOP_DB": str(self.db_path),
            "TABSTOP_TRANSCRIPTS": str(self.root),
            "TABSTOP_READER": "off",
            "TABSTOP_SNAPSHOT_TRACE": str(self.dir / "no-trace.jsonl"),
            "HOME": str(self.dir / "home"),
        }
        (self.dir / "home").mkdir()
        for variable in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CODEX_CI", "CODEX_THREAD_ID"):
            self.env.pop(variable, None)
        from fake import seed

        seed(self.db_path)
        self.sessions: dict[str, FakeSession] = {}

    @property
    def sync_dir(self) -> Path:
        return self.db_path.parent / "sync"

    def repo(self, name: str, remote: str | None = None) -> Path:
        folder = self.dir / name
        folder.mkdir()
        git = ["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "first"], check=True)
        if remote:
            subprocess.run([*git, "remote", "add", "origin", remote], check=True)
        return folder

    def say(self, folder: Path, *replies: str, session: str | None = None, uuids=None) -> list:
        """One session in a repository: each reply follows a typed prompt. Returns the reply ids."""
        name = session or f"{self.name}-{folder.name}"
        fake = self.sessions.setdefault(
            name, FakeSession(self.root, name, cwd=str(folder), at=RECENT, folder=folder.name)
        )
        out = []
        for index, reply in enumerate(replies):
            fake.typed(f"{name} step {fake.count}")
            out.append(fake.ai(reply, uuid=uuids[index] if uuids else None))
        return out

    def run(
        self,
        *arguments,
        stdin="",
        cwd=None,
        tty=True,
        extra=None,
        real_sign=False,
        nocrypto=False,
        plain=False,
    ):
        """Run tabstop in a child. With `tty` the input is a terminal holding `stdin`, as a person's
        is."""
        env = {**self.env, **(extra or {})}
        boot = BOOT.format(
            src=str(ROOT / "src"),
            tests=str(HERE),
            real_age=REAL or plain,
            real_sign=REAL or real_sign,
            nocrypto=nocrypto,
        )
        command = [sys.executable, "-c", boot, *arguments]
        if not tty:
            return subprocess.run(
                command,
                input=stdin,
                text=True,
                capture_output=True,
                env=env,
                cwd=cwd or self.dir,
                timeout=120,
            )
        return pty_run(command, stdin, env, cwd or self.dir)

    def read(self):
        """Let a command read the transcripts, so the notes are in the store."""
        done = self.run("status", tty=False, cwd=self.dir)
        return done

    def sql(self, statement: str, *args):
        db = sqlite3.connect(self.db_path)
        try:
            return db.execute(statement, args).fetchall()
        finally:
            db.close()

    def digest(self) -> str:
        """A hash over every table of the store, to show a refused command wrote nothing."""
        db = sqlite3.connect(self.db_path)
        try:
            names = [
                row[0]
                for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE "
                    "'events_search%' ORDER BY name"
                )
            ]
            h = hashlib.sha256()
            for name in names:
                h.update(name.encode())
                for row in sorted(map(repr, db.execute(f"SELECT * FROM {name}"))):
                    h.update(row.encode())
            return h.hexdigest()
        finally:
            db.close()


def refs_of(machine: Machine) -> dict:
    """ref -> (type, text, project name column) of every stored note."""
    return {
        row[0]: row[1:]
        for row in machine.sql("SELECT ref, type, text, target FROM note_rows ORDER BY ref")
    }


class SyncCase(unittest.TestCase):
    """Two machines with the same repository under different paths and remote spellings."""

    def setUp(self):
        for name in ("CLAUDECODE", "CODEX_CI"):
            os.environ.pop(name, None)
        self.a = Machine(self, "a")
        self.b = Machine(self, "b")
        self.shop_a = self.a.repo("shop", "https://github.com/o/shop")
        self.shop_b = self.b.repo("elsewhere-shop", "https://GitHub.com/o/shop.git")

    def assertRan(self, done, code=0):
        if done.returncode != code:
            self.fail(
                f"exit {done.returncode}, not {code}\nout: {done.stdout!r}\nerr: {done.stderr!r}"
            )
        return done

    def seed_notes(self):
        """Notes of every type, a replacement pair, a forgotten note, a rule and a to-do on A.
        Returns the refs by name."""
        from tabstop.core.notes import note_ref

        first, second = self.a.say(
            self.shop_a,
            "Done.\ntabstop state: The parser is half done\n"
            "tabstop decided: Use sqlite for the store\n"
            "tabstop rule: Never push on a Friday",
            "Done.\ntabstop decided: Use postgres for the store, was: "
            + note_ref("decided", "e1", 1),
            uuids=["e1", "e2"],
        )
        assert (first, second) == ("e1", "e2")
        refs = {
            "state": note_ref("state", "e1", 0),
            "old": note_ref("decided", "e1", 1),
            "rule": note_ref("rule", "e1", 2),
            "new": note_ref("decided", "e2", 0),
        }
        self.a.read()
        self.a.run("todo", "add", "Ask the bank about the invoice", cwd=self.shop_a)
        return refs


def forge(items, *, device_seed=b"\x05" * 32, name="shop") -> bytes:
    """A bundle body made and signed by a device that is not a real one, for tests that need an
    item shape a real store would not export. Returns the plaintext body."""
    import base64

    if REAL:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ed25519

        from tabstop.sync import signing

        Signer = signing.Real
        seed = device_seed if device_seed is not None else Signer.generate()[0]
        public = (
            ed25519.Ed25519PrivateKey.from_private_bytes(seed)
            .public_key()
            .public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        )
    else:
        from fakesync import Signer

        seed, public = (
            Signer.generate()
            if device_seed is None
            else (device_seed, hashlib.sha256(b"pub" + device_seed).digest())
        )
    device = base64.b32encode(hashlib.sha256(public).digest()[:16]).decode().lower().rstrip("=")
    body = {
        "format": "tabstop-bundle",
        "v": 1,
        "created": "2026-12-05T00:00:00Z",
        "device": {
            "id": device,
            "name": "forged",
            "signing_public": base64.b64encode(public).decode(),
            "agreement_public": base64.b64encode(b"\x09" * 32).decode(),
        },
        "project": {"id": "p1a2b3c4d", "name": name},
        "items": [item(device) if callable(item) else item for item in items],
    }
    canon = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    body["sig"] = base64.b64encode(Signer.sign(seed, canon.encode())).decode()
    return (
        json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n"
    ).encode()


def note_item(device, event_ref, typ, text, *, position=0, target="", target_key=""):
    from tabstop.core.notes import note_ref

    key = hashlib.sha256(
        b"tabstop-sync/v1/note" + event_ref.encode() + b"\0" + str(position).encode()
    ).hexdigest()
    return {
        "kind": "note",
        "key": key,
        "hlc": [1790000000000, 0, device],
        "origin": {"device": device, "tool": "claude-code", "session": "forged-session"},
        "ref": note_ref(typ, event_ref, position),
        "event_ref": event_ref,
        "position": position,
        "type": typ,
        "named": "",
        "text": text,
        "target": target,
        "target_key": target_key,
        "at": "2026-12-01T10:00:00+00:00",
    }
