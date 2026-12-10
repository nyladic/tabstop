"""Codex's trust for Tabstop's three hooks, recorded and read through Codex's own app-server.

Codex runs a hook only after it is trusted, and keeps that trust in `config.toml` as
`[hooks.state."<hook key>"] trusted_hash = "<hash>"`, the hash of the hook as it stands now. Its own
`/hooks` screen writes it through the app-server's `config/batchWrite` after reading each hook's key
and `currentHash` from `hooks/list`. The pages at learn.chatgpt.com/docs/hooks describe the review
but not the storage, so the two requests are those of the generated protocol schema
(`codex app-server generate-json-schema`) and the way `/hooks` itself uses them. Tabstop asks the
installed Codex for the hash instead of computing it, so a change in how Codex hashes cannot make a
wrong entry. Only a hook that is in the home's `hooks.json` and is exactly what Tabstop wrote there
is trusted, and removal touches only the entries of Tabstop's hooks.

Every answer here is "unknown" when Codex is not on the path or does not answer, and then nothing
is changed.
"""

import contextlib
import json
import os
import selectors
import shutil
import subprocess
import time
from pathlib import Path

from tabstop.core.projects import HOOK_MARK

SECONDS = 10  # all the app-server may take, including its start

TRUSTED = "trusted"
NOT_YET = "not trusted yet"
NOT_LISTED = "not listed"  # Codex answered and lists none of ours
UNKNOWN = "not checked"
CHANGED = "changed"
ONE_LINE = "In Codex, run /hooks and trust Tabstop's three hooks."


class Unavailable(Exception):
    """Codex is missing, or did not answer the way its protocol says."""


def binary() -> str | None:
    return shutil.which("codex")


def talk(home: str, calls: list[tuple[str, dict]]) -> list[dict]:
    """Start `codex app-server` for this Codex home, send the calls in order and return each
    result. Raises Unavailable on any failure, and always ends the process."""
    program = binary()
    if not program:
        raise Unavailable("codex is not on the path")
    env = {**os.environ, "CODEX_HOME": home}
    try:
        process = subprocess.Popen(
            [program, "app-server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            cwd=home if os.path.isdir(home) else None,
        )
    except OSError:
        raise Unavailable("codex could not be started") from None
    try:
        return exchange(process, calls)
    finally:
        with contextlib.suppress(OSError):
            process.kill()
        process.wait()
        for stream in (process.stdin, process.stdout):
            with contextlib.suppress(OSError, ValueError):
                if stream is not None:
                    stream.close()


def exchange(process: subprocess.Popen, calls: list[tuple[str, dict]]) -> list[dict]:
    deadline = time.monotonic() + SECONDS
    assert process.stdin is not None and process.stdout is not None  # opened as pipes
    stdin, stdout = process.stdin, process.stdout
    selector = selectors.DefaultSelector()
    selector.register(stdout, selectors.EVENT_READ)
    pending = b""

    def line() -> dict:
        nonlocal pending
        while b"\n" not in pending:
            left = deadline - time.monotonic()
            if left <= 0 or not selector.select(left):
                raise Unavailable("codex did not answer in time")
            chunk = os.read(stdout.fileno(), 65536)
            if not chunk:
                raise Unavailable("codex ended before answering")
            pending += chunk
        first, _, pending = pending.partition(b"\n")
        try:
            data = json.loads(first)
        except ValueError:
            raise Unavailable("codex sent something that is not JSON") from None
        return data if isinstance(data, dict) else {}

    def ask(number: int, method: str, params: dict) -> dict:
        message = {"jsonrpc": "2.0", "id": number, "method": method, "params": params}
        try:
            stdin.write((json.dumps(message) + "\n").encode())
            stdin.flush()
        except OSError:
            raise Unavailable("codex closed its input") from None
        while True:
            answer = line()
            if answer.get("id") == number:
                if "result" not in answer:
                    raise Unavailable(f"{method} was refused")
                return answer["result"]

    ask(0, "initialize", {"clientInfo": {"name": "tabstop", "version": "0"}})
    try:
        stdin.write(b'{"jsonrpc": "2.0", "method": "initialized"}\n')
        stdin.flush()
    except OSError:  # codex left right after it answered initialize
        raise Unavailable("codex closed its input") from None
    return [ask(number, method, params) for number, (method, params) in enumerate(calls, 1)]


def commands() -> set[str]:
    """The three command lines install writes, which is all that may be trusted."""
    from tabstop.cli.commands.codex import HOOKS
    from tabstop.hooks.session import real_command

    return {f"{real_command()} {name} {HOOK_MARK}" for _, name, _ in HOOKS}


def listed(home: str) -> list[dict]:
    """The hooks Codex lists for this home's user `hooks.json`."""
    file = os.path.realpath(Path(home) / "hooks.json")
    (result,) = talk(home, [("hooks/list", {"cwds": [home]})])
    found = []
    if not isinstance(result, dict):
        raise Unavailable("Codex answered in a shape Tabstop does not know")
    data = result.get("data")
    for entry in data if isinstance(data, list) else []:
        if not isinstance(entry, dict):
            continue
        hooks = entry.get("hooks")
        for hook in hooks if isinstance(hooks, list) else []:
            if not isinstance(hook, dict):
                continue
            same = os.path.realpath(str(hook.get("sourcePath") or "")) == file
            if same and hook.get("source") == "user" and hook.get("handlerType") == "command":
                found.append(hook)
    return found


def mine(hooks: list[dict], exact: bool) -> list[dict]:
    """Tabstop's hooks among them: exactly the lines install writes, or any with its mark."""
    lines = commands()
    return [
        hook
        for hook in hooks
        if (hook.get("command") in lines if exact else str(hook.get("command")).endswith(HOOK_MARK))
    ]


def waiting(home: str) -> list[dict] | None:
    """Tabstop's own hooks in this home that Codex does not trust yet, as Codex lists them. [] when
    all are trusted or none is listed, and None when Codex cannot be asked."""
    try:
        return [h for h in mine(listed(home), exact=True) if h.get("trustStatus") != "trusted"]
    except Unavailable:
        return None


def quoted(key: str) -> str:
    return '"' + key.replace("\\", "\\\\").replace('"', '\\"') + '"'


def state(home: str) -> str:
    """TRUSTED, NOT_YET, NOT_LISTED when Codex lists none of ours, or UNKNOWN."""
    try:
        ours = mine(listed(home), exact=False)
    except Unavailable:
        return UNKNOWN
    if not ours:
        return NOT_LISTED
    return TRUSTED if all(hook.get("trustStatus") == "trusted" for hook in ours) else NOT_YET


def identity(hook: dict) -> tuple:
    """What was shown for approval: the hook's key, hash and command line."""
    return (hook.get("key"), hook.get("currentHash"), hook.get("command"))


def trust(home: str, shown: list[dict] | None = None) -> str:
    """Trust Tabstop's own hooks in this home, and say what is true afterwards. With `shown`, the
    hooks a person approved, the listing is fetched again first and nothing is written unless it
    holds exactly those keys, hashes and commands, and then only those hashes are trusted."""
    try:
        ours = mine(listed(home), exact=True)
        if not ours:
            return NOT_YET
        waiting_now = [hook for hook in ours if hook.get("trustStatus") != "trusted"]
        if shown is not None:
            if {identity(h) for h in shown} != {identity(h) for h in waiting_now}:
                return CHANGED
            waiting_now = shown
        edits = [
            {
                "keyPath": f"hooks.state.{quoted(hook['key'])}.trusted_hash",
                "mergeStrategy": "upsert",
                "value": hook["currentHash"],
            }
            for hook in waiting_now
        ]
        if edits:
            talk(home, [("config/batchWrite", {"edits": edits})])
    except (Unavailable, KeyError):
        return UNKNOWN
    return state(home)


def untrust(home: str) -> int | None:
    """Take back the trust of every hook with Tabstop's mark, and nothing else. Returns how many
    entries were removed, or None when Codex could not be asked, so trust may be left behind. A
    `config.toml` left empty is removed, as it holds nothing."""
    try:
        ours = mine(listed(home), exact=False)
        edits = [
            {
                "keyPath": f"hooks.state.{quoted(hook['key'])}",
                "mergeStrategy": "replace",
                "value": None,
            }
            for hook in ours
        ]
        if edits:
            talk(home, [("config/batchWrite", {"edits": edits})])
    except (Unavailable, KeyError):
        return None
    config = Path(home) / "config.toml"
    with contextlib.suppress(OSError):
        if config.is_file() and not config.read_text().strip():
            config.unlink()
    return len(ours)
