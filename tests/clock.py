"""Pin the local time zone for the test run so local time is now between 10:00 and 22:00, with the
smallest shift from UTC.

Tests date fixtures relative to the real clock ("an hour ago", "three hours ago") and expect that to
be today; run just after local
midnight, those fall on yesterday; the oldest such fixture is about nine hours back, so local time
must be 10:00 or later. Other
fixtures use fixed UTC times such as 00:00Z or 09:00Z and expect that day locally, which a large
shift breaks (a zone nine hours
behind UTC moves 09:00Z to the previous day). So: no shift while UTC is between 10:00 and 22:00, and
otherwise the smallest shift
that brings local time into that window. At every minute that shift is smaller than, and in the same
direction as, the shift to
local noon this file used before. Child processes inherit TZ."""

import os
import sys
import time
from datetime import datetime, timezone

EARLIEST, LATEST = 10 * 60, 22 * 60  # local minutes after midnight the run must sit between


def shift_for(minute_of_day: int) -> int:
    """Minutes east of UTC that put local time inside [EARLIEST, LATEST], as small as possible."""
    if minute_of_day < EARLIEST:
        return EARLIEST - minute_of_day
    if minute_of_day > LATEST:
        return LATEST - minute_of_day
    return 0


def pin_noon() -> None:
    now = datetime.now(timezone.utc)
    offset = shift_for(now.hour * 60 + now.minute)
    hours, minutes = divmod(abs(offset), 60)
    os.environ["TZ"] = (
        f"TST{'-' if offset >= 0 else '+'}{hours}:{minutes:02d}"  # POSIX TZ counts west as positive
    )
    time.tzset()


pin_noon()


def short_folder(base: str) -> str:
    """Make a new folder with a three-character name, because the suite's screens wrap at 80
    columns and its paths sit on that edge. A name taken is not used, and another is tried."""
    import secrets
    import tempfile

    for _ in range(200):
        path = os.path.join(base, "t" + secrets.token_hex(2)[:3])
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            continue
        return os.path.realpath(path)
    return os.path.realpath(tempfile.mkdtemp(prefix="t", dir=base))


def git_ceilings(root, home):
    """Where git must not look: the parent of the test root and of the fake home, so a repository
    made right above either, such as a stray /tmp/.git, is never found from a test folder."""
    return os.pathsep.join(dict.fromkeys([os.path.dirname(root), os.path.dirname(home)]))


def sandbox() -> None:
    """Give the run one known root that the machine cannot spoil. The root is the TMPDIR, and a
    clean HOME sits in another folder, so a path in a test never prints as `~`. Neither is inside
    any git repository, so a stray /tmp/.git or a HOME in a repo changes nothing. Git is told not to
    look above the root's parent as well, for a base that cannot be chosen better. Worker processes
    inherit the choice (TABSTOP_TEST_SANDBOX) and keep it."""
    import atexit
    import shutil
    import tempfile

    inherited = os.environ.get("TABSTOP_TEST_SANDBOX")
    if inherited:
        os.environ["TMPDIR"] = inherited  # the product reads TMPDIR as the throwaway place
        tempfile.tempdir = None
        return
    home = os.path.realpath(os.path.expanduser("~"))

    def clean(base: str, throwaway_ok: bool) -> bool:
        base = os.path.realpath(base)
        if base == home or base.startswith(home + os.sep):
            return False
        tmp = os.path.realpath("/tmp")
        if not throwaway_ok and (base == tmp or base.startswith(tmp + os.sep)):
            return False  # the product reads /tmp as a throwaway place, and HOME is not one
        walk = base
        while True:
            if os.path.lexists(os.path.join(walk, ".git")):
                return False
            if walk == os.path.dirname(walk):
                return True
            walk = os.path.dirname(walk)

    protected = (  # the trees the product refuses as system folders, kept in step with target.py
        "/etc", "/usr", "/bin", "/sbin", "/lib", "/lib64", "/boot", "/proc", "/sys", "/dev",
        "/var", "/run", "/opt", "/root", "/private/etc", "/private/var", "/System", "/Library",
    )  # fmt: skip
    throwaway = [os.path.realpath(b) for b in ("/tmp", "/var/tmp")]

    def system(base: str) -> bool:
        """Inside a protected tree that is not one of the two throwaway places."""
        real = os.path.realpath(base)
        if any(real == t or real.startswith(t + os.sep) for t in throwaway):
            return False
        return any(real == p or real.startswith(p + os.sep) for p in protected)

    given = os.environ.get("TMPDIR")
    if given and os.path.isdir(given) and os.access(given, os.W_OK):
        wanted = [given, "/tmp", "/var/tmp", "/dev/shm"]  # the given one first, if it is clean
    else:
        wanted = ["/tmp", "/var/tmp", "/dev/shm", given, tempfile.gettempdir()]
    bases = [b for b in wanted if b and os.path.isdir(b) and os.access(b, os.W_OK)]
    # Test folders go in the shortest clean base, because screens wrap at 80 columns. HOME goes
    # in one that is not a temporary place, as a person's is not.
    # One base holds both, outside the protected trees: macOS gives a long TMPDIR behind /var, and a
    # HOME there is refused as a system folder.
    shared = next((b for b in bases if clean(b, False) and not system(b)), None)
    if shared is None:
        shared = next((b for b in bases if clean(b, True) and not system(b)), None)
    tmp_base = home_base = shared or next(
        (b for b in bases if clean(b, True)), bases[0] if bases else None
    )
    root = short_folder(tmp_base)
    fake_home = os.path.realpath(tempfile.mkdtemp(prefix="h", dir=home_base))
    atexit.register(shutil.rmtree, root, True)
    atexit.register(shutil.rmtree, fake_home, True)
    os.environ.update(
        TABSTOP_TEST_SANDBOX=root,
        HOME=fake_home,
        TMPDIR=root,
        GIT_CEILING_DIRECTORIES=git_ceilings(root, fake_home),
    )
    tempfile.tempdir = None  # the next gettempdir() reads the new TMPDIR


sandbox()


def guard_real_store() -> None:
    """Make any test that would open the real data folders fail loudly instead. The real home comes
    from the account database, not
    $HOME, which tests change. Child processes inherit all of this."""
    import atexit
    import pwd
    import shutil
    import tempfile

    os.environ["TABSTOP_TEST_REAL_HOME"] = pwd.getpwuid(os.getuid()).pw_dir
    os.environ["TABSTOP_TEST_GUARD"] = "1"
    if not os.environ.get("TABSTOP_DB"):
        folder = tempfile.mkdtemp(prefix="tabstop-test-db-")
        atexit.register(shutil.rmtree, folder, True)
        os.environ["TABSTOP_DB"] = os.path.join(folder, "tabstop.db")


guard_real_store()


def guard_real_claude_and_clipboard() -> None:
    """Keep every test and child process off the person's Claude folder and clipboard.

    The transcript root and Claude's config folder are empty folders unless a test sets its own,
    so no child process finds the person's conversations or settings, and the product refuses (see
    store.paths.refuse_real_claude) to resolve either into the real ~/.claude. The clipboard tools
    are stubs first on PATH that record the call and fail, with no display to reach, and the run
    ends with an error if any was called.
    """
    import atexit
    import shutil
    import tempfile

    for name in ("DISPLAY", "WAYLAND_DISPLAY"):
        os.environ.pop(name, None)
    folder = tempfile.mkdtemp(prefix="tabstop-test-clip-")
    atexit.register(shutil.rmtree, folder, True)
    os.environ["TABSTOP_TRANSCRIPTS"] = os.path.join(folder, "transcripts")
    os.environ["CLAUDE_CONFIG_DIR"] = os.path.join(folder, "claude")
    log = os.path.join(folder, "calls.log")
    # A `codex` of the host would start its app-server in a test, make its own session list and
    # wait on a busy machine. The stand-in refuses at once, as a Codex that is not there does; a
    # test that wants a Codex puts its own first on PATH.
    with open(os.path.join(folder, "codex"), "w") as handle:
        handle.write("#!/bin/sh\nexit 127\n")
    os.chmod(os.path.join(folder, "codex"), 0o755)
    for tool in ("wl-copy", "xclip", "xsel", "pbcopy", "clip.exe"):
        stub = os.path.join(folder, tool)
        with open(stub, "w") as handle:
            handle.write(f"#!/bin/sh\necho {tool} >> '{log}'\ncat > /dev/null\nexit 1\n")
        os.chmod(stub, 0o755)
    os.environ["TABSTOP_TEST_HOST_PATH"] = os.environ.get("PATH", "")  # for the one real-Codex test
    os.environ["PATH"] = folder + os.pathsep + os.environ.get("PATH", "")
    os.environ["TABSTOP_TEST_CLIPBOARD_LOG"] = log

    def check() -> None:
        if os.path.exists(log):
            sys.stderr.write(
                f"GUARD: a test ran a clipboard tool: {_pathlib.Path(log).read_text().split()}\n"
            )
            sys.stderr.flush()
            os._exit(3)

    atexit.register(check)


guard_real_claude_and_clipboard()


def stamp_fixture_rows() -> None:
    """Fixtures write rows with raw SQL; the product's writers stamp theirs (seq, folders inventory)
    themselves, and the store has no
    insert triggers, so that a fixture's raw INSERT into a stamped table looks like a
    product write to the readers, connections made in a test run stamp such a row right after it is
    inserted. Statements that
    already name seq are the product's own and are left alone."""
    import re
    import sqlite3

    target = re.compile(r"INTO\s+(event_rows|work|test_runs|actions)\b", re.I)

    class StampingConnection(sqlite3.Connection):
        stamping = False  # off until a test asks for it with stamp_raw_fixtures(db)

        def execute(self, sql, *args):
            found = (
                target.search(sql)
                if self.stamping
                and isinstance(sql, str)
                and sql.lstrip()[:6].upper() == "INSERT"
                and "seq" not in sql
                else None
            )
            if not found:
                return super().execute(sql, *args)
            table = found.group(1)
            try:
                last = super().execute(f"SELECT COALESCE(MAX(rowid), 0) FROM {table}").fetchone()[0]
            except sqlite3.OperationalError:
                return super().execute(sql, *args)
            cursor = super().execute(sql, *args)
            try:
                for rowid in [
                    r[0]
                    for r in super()
                    .execute(f"SELECT rowid FROM {table} WHERE rowid > ? AND seq = 0", (last,))
                    .fetchall()
                ]:
                    super().execute("UPDATE meta SET value = value + 1 WHERE key = 'seq'")
                    number = (
                        super().execute("SELECT value FROM meta WHERE key = 'seq'").fetchone()[0]
                    )
                    more = ", changed_seq = ?" if table == "test_runs" else ""
                    super().execute(
                        f"UPDATE {table} SET seq = ?{more} WHERE rowid = ?",
                        (number, number, rowid) if more else (number, rowid),
                    )
                    if table != "actions":
                        super().execute(
                            f"INSERT OR IGNORE INTO folders SELECT cwd FROM {table} WHERE rowid "
                            "= ?",
                            (rowid,),
                        )
            except sqlite3.OperationalError:
                pass  # a store of an older schema has no sequence columns to stamp
            return cursor

    real = sqlite3.connect

    def connect(*args, **kwargs):
        kwargs.setdefault("factory", StampingConnection)
        return real(*args, **kwargs)

    sqlite3.connect = connect
    return real, StampingConnection


real_connect, StampingConnection = (
    stamp_fixture_rows()
)  # the unwrapped sqlite3.connect, for timing tests


def stamp_raw_fixtures(*dbs):
    """Opt in, for a fixture builder or setUp that writes rows with raw SQL: from now on a raw
    INSERT into event_rows, work, test_runs or
    actions on these connections is stamped as a product write would be (seq, changed_seq, the
    folders inventory). Never call it in a test
    that proves the writers stamp: those insert through the product writers."""
    for db in dbs:
        if not isinstance(db, StampingConnection):
            raise TypeError("not a connection made in this test run")
        db.stamping = True
    return dbs[0] if len(dbs) == 1 else dbs


import io as _io
import pathlib as _pathlib
import sys as _sys

if (
    _sys.version_info < (3, 11)
    # Python 3.10's Path.open holds io.open from import time, so the open spies never saw it; look
    # io.open up on each call
):
    # look io.open up per call: the open spies replace it
    _pathlib._NormalAccessor.open = staticmethod(
        lambda *args, **kwargs: _io.open(*args, **kwargs)  # noqa: UP020, PLW0108, SIM115
    )


def _strict_phrases() -> None:
    """Every test run makes an unknown internal kind raise, so a new kind breaks the suite and not
    a screen. It is set here by import, never through an environment variable."""
    source = str(_pathlib.Path(__file__).resolve().parent.parent / "src")
    if source not in _sys.path:
        _sys.path.insert(0, source)
    from tabstop.render import phrase

    phrase.STRICT = True


_strict_phrases()
