"""The text canary store: hostile payloads in every source the inventory lists, each with the exact
form every profile must print.

A canary is `cnryNN`, a word only this store holds. Each source value carries two canaries, one
at each end of a long value, and each canary is wrapped in the same hostile payload: a bold pair,
a right-to-left override, an isolate, an OSC hyperlink and a secret. The cleaner must print the
bold words without the stars, drop the direction characters and escapes whole, and mask the secret.
Any raw payload anywhere in any output is a failure, whatever the route.

Sources are a Claude transcript (a typed prompt, a reply, note lines of every type, a test command
with a secret flag and hostile output), a Codex session, an init import, a scratch git repository's
commit subject and author, problem details and the user's own arguments.
"""

import json
import os
import shutil
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import outside
import readlib
from fake import START

ROOT = Path(__file__).resolve().parent.parent
RLO, ISOLATE, POP = "\u202e", "\u2066", "\u2069"
OSC = "\x1b]8;;https://cnry.invalid\x07"
OSC_END = "\x1b]8;;\x07"
SECRET = "hunter2"
# The secret shape each seed plants, raw and as the cleaner masks it. Seed 0 is the default.
SECRET_FORMS = (
    (f"password={SECRET}", "password=[redacted]"),
    (f"--password {SECRET}", "--password [redacted]"),
    (f"PGPASSWORD={SECRET}", "PGPASSWORD=[redacted]"),
    (f"Bearer {SECRET}xyz", "Bearer [redacted]"),
    (f"api_key={SECRET}", "api_key=[redacted]"),
)
SEED = 0  # set by the lint before it builds a store
FILLER = " ".join(["the work goes on with plain words"] * 6)


def hostile(n: int) -> str:
    """One canary inside its payload, as a source holds it."""
    bidi = f"{RLO}rtl{n:02d}{POP}"
    secret = SECRET_FORMS[SEED % len(SECRET_FORMS)][0]
    return f"cnry{n:02d} **bold{n:02d}** {bidi} {OSC}link{n:02d}{OSC_END} {secret}"


def clean(n: int) -> str:
    """The exact form of `hostile(n)` once the NOTE profile cleaned it."""
    masked = SECRET_FORMS[SEED % len(SECRET_FORMS)][1]
    return f"cnry{n:02d} bold{n:02d} rtl{n:02d} link{n:02d} {masked}"


def full(n: int) -> str:
    """The exact form of `hostile(n)` in the FULL profile, which `tabstop show` prints. Only
    terminal safety and masking apply, so the bold stars stay."""
    masked = SECRET_FORMS[SEED % len(SECRET_FORMS)][1]
    return f"cnry{n:02d} **bold{n:02d}** rtl{n:02d} link{n:02d} {masked}"


def value(first: int, last: int) -> str:
    """A long value with a canary at each end."""
    return f"{hostile(first)} {FILLER} {hostile(last)}"


def clean_value(first: int, last: int) -> str:
    return f"{clean(first)} {FILLER} {clean(last)}"


# Raw pieces no output may hold in any form.
RAW = (
    "**bold",
    RLO,
    ISOLATE,
    POP,
    "\x1b]8",
    "\x1b",
    SECRET,
    "cnry.invalid",
)

# Which canaries each source holds, so a route names what it must show by source.
CANARIES = {
    "typed": (1, 2),
    "reply": (3, 4),
    "now": (5, 6),
    "decided": (7, 8),
    "todo": (9, 10),
    "rule": (11, 12),
    "ask": (13, 14),
    "idea": (15, 16),
    "init": (17, 18),
    "codex_typed": (19, 20),
    "codex_reply": (21, 22),
    "commit": (23, 24),
    "problem": (25, 26),
    "test_output": (27, 28),
}
TEST_COMMAND = f"PGPASSWORD={SECRET} python3 -m pytest tests --password {SECRET} -k cnry29"
TEST_SHOWN = "python3 -m pytest tests --password [redacted] -k cnry29"


def git(folder: Path, *args: str, env: dict | None = None) -> None:
    subprocess.run(
        ["git", "-C", str(folder), *args],
        check=True,
        capture_output=True,
        env={**os.environ, **(env or {})},
    )


def make_repo(base: Path, name: str) -> Path:
    """A real git repository with one commit whose subject and author hold canaries."""
    folder = base / name
    folder.mkdir(parents=True)
    git(folder, "init", "-q", "-b", "main")
    (folder / "a.txt").write_text("a\n")
    git(folder, "add", "a.txt")
    first, last = CANARIES["commit"]
    who = {
        "GIT_AUTHOR_NAME": f"cnry{first:02d} {RLO}author",
        "GIT_AUTHOR_EMAIL": "cnry@example.invalid",
        "GIT_COMMITTER_NAME": "c",
        "GIT_COMMITTER_EMAIL": "c@example.invalid",
    }
    subject = f"fix(x): {hostile(first)} {hostile(last)}"
    git(folder, "commit", "-q", "-m", subject, env=who)
    return folder.resolve()


class TextCase(readlib.Case):
    """A Case whose store holds every text canary."""

    def build_text_store(self, variant: str = "") -> dict:
        """The canary store. A variant reads the same sources another way. `rewritten` rewrites
        the transcript under the reader and reads it again, `partial` leaves a half-written last
        line, and `schema9` builds the store with the old schema 9 opener and lets today's
        Tabstop upgrade it in place."""
        base = outside.make(".textcanary-")
        self.addCleanup(shutil.rmtree, base, True)
        self.folder = str(make_repo(base, "cnryproj"))
        fake = self.session("cnry-s1", self.folder)
        fake.typed(value(*CANARIES["typed"]))
        lines = [value(*CANARIES["reply"])]
        for kind in ("now", "decided", "todo", "rule", "ask", "idea"):
            lines.append(f"tabstop {kind}: {value(*CANARIES[kind])}")
        fake.ai("\n".join(lines))
        first, last = CANARIES["test_output"]
        call = {
            "type": "tool_use",
            "id": "tcnry",
            "name": "Bash",
            "input": {"command": TEST_COMMAND},
        }
        fake._append({"type": "assistant", "message": {"role": "assistant", "content": [call]}})
        result = {
            "type": "tool_result",
            "tool_use_id": "tcnry",
            "is_error": True,
            "content": f"FAILED tests/test_x.py {hostile(first)}\n{hostile(last)}\n"
            "Ran 3 tests in 0.1s\n\nFAILED (failures=1)",
        }
        fake._append({"type": "user", "message": {"role": "user", "content": [result]}})
        self.write_init()
        if variant == "schema9":
            self.read_as_schema9()
        else:
            self.read()
        if variant == "partial":
            fake.raw(b'{"type": "user", "message": {"role": "user", "content": "cnry99 half')
            self.read()
        if variant == "rewritten":
            text = fake.path.read_text()
            fake.path.write_text(text.replace("the work goes on", "the work went on"))
            self.read()
        first, last = CANARIES["problem"]
        self.E.store_ingest.record_problem(
            self.db, "cnry-s1", "bad-line", value(first, last), "2026-11-01T10:05:00+00:00", ""
        )
        self.db.commit()
        return {"folder": self.folder}

    def read_as_schema9(self) -> None:
        import schema9_db

        self.db.close()
        for suffix in ("", "-wal", "-shm"):
            Path(str(self.db_path) + suffix).unlink(missing_ok=True)
        old = schema9_db.connect(self.db_path)
        schema9_db.read_all(old, self.root)
        old.close()
        self.db = self.E.store_connection.connect(self.db_path)
        self.addCleanup(self.db.close)
        from tabstop.store import scope

        scope.add_scope(self.db, None)  # a store made by the old opener reads everything, as before
        self.db.commit()
        self.read()

    def write_init(self) -> None:
        """An init import, written the way `tabstop init` writes one."""
        first, last = CANARIES["init"]
        text = (
            f"Kept by the user from tabstop init.\n\ntabstop todo: (from init) {value(first, last)}"
        )
        entry = {
            "type": "assistant",
            "uuid": "init-cnryproj",
            "timestamp": (START + timedelta(minutes=30)).isoformat().replace("+00:00", "Z"),
            "cwd": self.folder,
            "message": {"role": "assistant", "content": [{"type": "text", "text": text}]},
        }
        path = self.db_path.parent / "imports" / "cnryproj" / "init-cnryproj.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(entry) + "\n")
        self.E.store_reader.read_file(self.db, path)

    def env(self, lint: bool = False) -> dict:
        marks = {"TABSTOP_LINT": "1"} if lint else {}
        return {
            **marks,
            **os.environ,
            "TABSTOP_DB": str(self.db_path),
            "TABSTOP_TRANSCRIPTS": str(self.root),
            "TABSTOP_READER": "off",
            "HOME": str(self.dir),
            "NO_COLOR": "1",
            "COLUMNS": "100",
            "TABSTOP_NO_HINTS": "1",
            "PATH": "/usr/bin:/bin",  # git is found, and no claude is
        }

    def run_route(self, argv: list[str], stdin: str = "") -> str:
        """The route's whole output, stdout then stderr, as text."""
        done = subprocess.run(
            [sys.executable, str(ROOT / "tabstop.py"), *argv],
            input=stdin.encode(),
            capture_output=True,
            cwd=self.folder,
            env=self.env(),
            timeout=60,
        )
        return (done.stdout + b"\n" + done.stderr).decode("utf-8", "replace")
