"""The canary store: `CANARY_<column>` in every free-text column of excluded, ignored or hidden
provenance, `OK_` twins in scope.

Folders are real git repositories under the repository root (the temp dir counts as throwaway to
Tabstop). `build(case)` ingests
everything under EVERYTHING, adds the problem / test / error rows, then ignores one folder and
narrows the scope to the OK folder."""

import os
import shutil
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import outside
from fake import START

ROOT = Path(__file__).resolve().parent.parent


def repo(_case, base, name) -> str:
    path = base / name
    (path / ".git").mkdir(parents=True)
    return str(path.resolve())


def folders(case) -> dict:
    base = outside.make(".canary-")
    case.addCleanup(shutil.rmtree, base, True)
    return {
        "ok": repo(case, base, "okproj"),
        "out": repo(case, base, "outproj"),
        "ign": repo(case, base, "ignproj"),
    }


def add_rows(case, tag, cwd, name):
    """One session of `tag` rows in `cwd`: typed words, a reply with notes (text, named), a file
    change, a problem, a test run, a source error."""
    fake = case.session(f"{tag.lower()}-{name}", cwd)
    fake.typed(f"{tag}_typed words about shipping")
    fake.ai(
        f"{tag}_reply text\ntabstop state: {tag}_open item\ntabstop[{tag}_named] decided: "
        f"{tag}_decided routed"
    )
    fake.tool_edit()
    return fake


def extra_rows(case, kinds):
    """The problem, source-error and test-run rows of each chosen kind (the sessions must already be
    ingested)."""
    tags = {"ok": "OK", "out": "CANARY", "ign": "CANARY"}
    project = {kind: case.project(case.dirs[kind]) for kind in kinds}
    for kind in kinds:
        tag = tags[kind]
        case.db.execute(
            "INSERT OR IGNORE INTO problems (session, event_ref, kind, detail, at) VALUES "
            "(?,?,?,?,?)",
            (
                f"{tag.lower()}-{kind}",
                "",
                "bad-line",
                f"{tag}_detail {kind}",
                "2026-11-01T10:05:00+00:00",
            ),
        )
        case.db.execute(
            "UPDATE sources SET error = ? WHERE session = ?",
            (f"{tag}_error {kind}", f"{tag.lower()}-{kind}"),
        )
        case.db.execute(
            "INSERT OR IGNORE INTO test_runs (project, session, ref, event_ref, at, command, "
            "result, source, cwd, root) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                project[kind],
                f"{tag.lower()}-{kind}",
                f"t-{kind}",
                f"{tag.lower()}-{kind}-3",
                "2026-11-01T10:06:00+00:00",
                f"{tag}_command {kind}",
                "passed",
                "x",
                case.dirs[kind],
                case.dirs[kind],
            ),
        )


def build(case, kinds=("ok", "out", "ign")) -> dict:
    """Ingest the chosen folders, then restrict. Returns {'dirs', 'refs': {tag: [note refs]}}."""
    case.dirs = getattr(case, "dirs", None) or folders(case)
    tags = {"ok": "OK", "out": "CANARY", "ign": "CANARY"}
    for kind in kinds:
        add_rows(case, tags[kind], case.dirs[kind], kind)
    extras_before(case, ok=True, out="out" in kinds)
    case.read()
    if "out" in kinds:
        extras_after(case)
    extra_rows(case, kinds)
    if "ign" in kinds:
        case.ignore(case.dirs["ign"])
        case.raw_event(
            "ign-only",
            "ign-only-1",
            case.dirs["ign"],
            "CANARY_ignored_only: hidden flag not yet flipped",
            hidden=0,
        )  # excluded by the ignore clause alone
    case.scope_only(case.dirs["ok"])
    refs = {
        tag: [r[0] for r in case.sql("SELECT ref FROM note_rows WHERE text LIKE ?", f"{tag}_%")]
        for tag in {tags[k] for k in kinds}
    }
    refs["ER"] = [case.ref("decided", "er-1", 0)]
    return {"dirs": case.dirs, "refs": refs}


class Out:
    """One command's result: exit status and the literal bytes of each stream (a tty run has them
    merged in `out`)."""

    def __init__(self, code, out, err=b""):
        self.code, self.out, self.err = code, out, err

    @property
    def all(self) -> bytes:
        return self.out + b"\n--stderr--\n" + self.err

    def __eq__(self, other):
        return (self.code, self.out, self.err) == (other.code, other.out, other.err)

    __hash__ = None  # equal by value, so not hashable

    def __contains__(self, text):
        return (text.encode() if isinstance(text, str) else text) in self.all

    def __repr__(self):
        return f"Out({self.code}, {self.out[:200]!r}, {self.err[:200]!r})"


def launcher(case):
    """The entry point of the implementation under test: tabstop.py, or the frozen legacy package's
    __main__ (READPATH_IMPL=legacy)."""
    return (
        str(ROOT / "tests" / "legacy" / "tabstop_legacy" / "__main__.py")
        if case.E.package == "tabstop_legacy"
        else str(ROOT / "tabstop.py")
    )


def env(case):
    return {
        **os.environ,
        "TABSTOP_DB": str(case.db_path),
        "TABSTOP_TRANSCRIPTS": str(case.root),
        "TABSTOP_READER": "off",
        "HOME": str(case.dir),
        "NO_COLOR": "1",
        "TABSTOP_NO_HINTS": "1",
        "PATH": "/nonexistent",
    }  # no `claude` on PATH: a model call cannot start


def extras_before(case, ok=True, out=True):
    """Shapes the known leaks need: a changed-text copy, a session spanning folders, an authorized
    message whose copy elsewhere has more notes."""
    d = case.dirs
    if ok:
        case.session("ct-ok", d["ok"]).ai("OK_ct text", uuid="ct-shared")
        mix = case.session("mix-1", d["ok"])
        mix.typed("OK_mix typed in the allowed folder")
        case.session("er-ok", d["ok"]).ai("OK_er message\ntabstop decided: OK_er note", uuid="er-1")
    if out:
        case.session("ct-out", d["out"]).ai("CANARY_ct different text", uuid="ct-shared")
        mix = case.session(
            "mix-1", d["out"], at=START + timedelta(hours=1)
        )  # same session id, a line that ran in the excluded folder
        mix.typed("CANARY_mix typed in the excluded folder")
        case.session("er-out", d["out"]).ai(
            "CANARY_er message\ntabstop decided: CANARY_er a\n"
            "tabstop decided: CANARY_er b\ntabstop "
            "open: CANARY_er c",
            uuid="er-1",
        )


def extras_after(case):
    d = case.dirs
    case.E.store_ingest.record_problem(
        case.db,
        "mix-1",
        "bad-line",
        "CANARY_mixed detail from a session spanning folders",
        "2026-11-01T10:05:00+00:00",
        "",
    )
    case.db.execute(
        "INSERT INTO problems (session, event_ref, kind, detail, at) VALUES "
        "('ok-ok','','bad-line','CANARY_noprov legacy row without "
        "provenance','2026-11-01T10:05:00+00:00')"
    )
    case.raw_event(
        "hid-1", "hid-1-1", d["ok"], "CANARY_hidden_only: unhidden folder, hidden row", hidden=1
    )


# one canary row per authorization clause, excluded by that clause alone: (clause, SQL that must
# find it)
CLAUSES = {
    "scope": (
        "SELECT 1 FROM event_rows WHERE text LIKE 'CANARY_typed%' AND hidden = 0 AND cwd = :out"
    ),
    "ignored": (
        "SELECT 1 FROM event_rows WHERE text LIKE 'CANARY_ignored_only%' AND hidden = 0 AND "
        "cwd = :ign"
    ),
    "hidden": (
        "SELECT 1 FROM event_rows WHERE text LIKE 'CANARY_hidden_only%' AND hidden = 1 AND "
        "cwd = :ok"
    ),
    "no-provenance": "SELECT 1 FROM problems WHERE detail LIKE 'CANARY_noprov%'",
}


def cli(case, *args, cwd=None, stdin="") -> Out:
    """Run the real command line against the case's store. Exit status and the literal bytes of
    stdout and stderr."""
    done = subprocess.run(
        [sys.executable, launcher(case), *args],
        input=stdin.encode(),
        capture_output=True,
        cwd=cwd or case.dirs["ok"],
        env=env(case),
        timeout=60,
    )
    return Out(done.returncode, done.stdout, done.stderr)


def cli_tty(case, *args, answer="n\n", cwd=None) -> Out:
    """Run a command on a pseudo-terminal (forget, erase and the other confirmations only run from a
    person's terminal)."""
    import pty
    import select

    master, slave = pty.openpty()
    proc = subprocess.Popen(
        [sys.executable, launcher(case), *args],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        cwd=cwd or case.dirs["ok"],
        env=env(case),
        close_fds=True,
    )
    os.close(slave)
    os.write(master, answer.encode())
    data = b""
    while True:
        ready, _, _ = select.select([master], [], [], 30)
        if not ready:
            proc.kill()
            break
        try:
            chunk = os.read(master, 65536)
        except OSError:
            break
        if not chunk:
            break
        data += chunk
    proc.wait(timeout=30)
    os.close(master)
    return Out(proc.returncode, data)


def hook_stdin(case, kind, session=None) -> str:
    import json

    session = session or f"{'ok' if kind == 'ok' else 'canary'}-{kind}"
    return json.dumps(
        {
            "cwd": case.dirs[kind],
            "session_id": session,
            "transcript_path": str(
                case.root / case.E.projects.slug(case.dirs[kind]) / f"{session}.jsonl"
            ),
        }
    )


def surfaces(case, refs) -> list:
    """Every read surface the canary gate runs: (name, argv, stdin). Ref arguments are canary notes,
    so previews are asked about excluded refs."""
    bad, unknown = refs["CANARY"][0], "o00000000"
    found = case.sql(
        "SELECT ref FROM note_rows WHERE text = 'OK_open item' LIMIT 1"
    )  # the note of the ok-ok session, chosen by its text and not by read order
    ok = found[0][0] if found else refs["OK"][0]
    hooks = [
        (f"{event}-{kind}", [event], hook_stdin(case, kind))
        for event in ("prompt", "hook")
        for kind in ("ok", "out", "ign")
    ]
    hooks += [
        ("prompt-mix", ["prompt"], hook_stdin(case, "ok", session="mix-1")),
        ("hook-mix", ["hook"], hook_stdin(case, "ok", session="mix-1")),
    ]
    plain = [
        ("overview", []),
        ("status", ["status"]),
        ("status-all", ["status", "--all"]),
        ("status-json", ["status", "--json", "--rich"]),
        ("search-typed", ["search", "typed"]),
        ("search-canary", ["search", "CANARY_typed"]),
        ("search-json", ["search", "--json", "--rich", "typed"]),
        ("show-ok", ["show", ok]),
        ("show-excluded", ["show", bad]),
        ("show-unknown", ["show", unknown]),
        ("history", ["history"]),
        ("forget-excluded", ["forget", bad]),
        ("unforget-excluded", ["unforget", bad]),
        ("erase-excluded", ["erase", bad]),
        ("erase-unknown", ["erase", unknown]),
    ]
    return hooks + [(n, a, "") for n, a in plain]


# surfaces that must still show their OK twin (a surface that prints nothing proves nothing)
MUST_SHOW = {
    "status-all": "OK_open",
    "overview": "OK_open",
    "search-typed": "OK_typed",
    "show-ok": "OK_reply",
    "prompt-ok": "OK_open",
}
