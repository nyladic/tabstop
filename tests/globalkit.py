"""Sets up the older "every project" install for tests that need that state (the command no longer
offers it). It calls the install function directly in a child process, with the given environment,
as the removed command did."""

import os
import pty
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CODE = (
    "import sys; sys.path.insert(0, {!r}); "
    "import tabstop.cli.commands.install as a; a.install(None)"
).format(str(ROOT / "src"))


def old_global_install(env, cwd, tty=False, **override):
    environment = {**env, **{k: v for k, v in override.items() if v is not None}}
    for name in [k for k, v in override.items() if v is None]:
        environment.pop(name, None)
    if not tty:
        return subprocess.run(
            [sys.executable, "-c", CODE],
            text=True,
            capture_output=True,
            env=environment,
            cwd=cwd,
            timeout=60,
        )
    import select
    import time

    leader, follower = pty.openpty()
    try:
        process = subprocess.Popen(
            [sys.executable, "-c", CODE],
            stdin=follower,
            stdout=follower,
            stderr=subprocess.PIPE,
            text=True,
            env=environment,
            cwd=cwd,
        )
        os.close(follower)
        follower = -1
        # Read the terminal while the child runs: a macOS pty buffer holds about 1 KB, so a child
        # that prints more blocks until
        # someone reads, and waiting for it to exit first never finishes.
        chunks = b""
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if select.select([leader], [], [], 0.2)[0]:
                try:
                    data = os.read(leader, 65536)
                except OSError:  # the child closed its side
                    break
                if not data:
                    break
                chunks += data
            elif process.poll() is not None:
                break
        _, error = process.communicate(timeout=60)
        return subprocess.CompletedProcess(
            process.args, process.returncode, re.sub(r"\r+\n", "\n", chunks.decode()), error
        )
    finally:
        os.close(leader)
        if follower >= 0:
            os.close(follower)
