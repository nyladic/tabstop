"""A stand-in for `codex app-server`, in the protocol's shape, for the hook-trust tests.

It answers `initialize`, `hooks/list` and `config/batchWrite` the way the generated protocol
schema of codex-cli 0.159.1 says (keys, `currentHash`, `trustStatus`), and stores trust in
`$CODEX_HOME/config.toml` as `[hooks.state."<key>"]` tables, as Codex does. The hash here is the
SHA-256 of the command, which is not Codex's own, so the live check in docs/codex-spec.md is the
proof against the real one.

Used as a script. `make(directory)` writes an executable `codex` that runs this file.
"""

import hashlib
import json
import os
import re
import stat
import sys
from pathlib import Path

SNAKE = {"SessionStart": "session_start", "UserPromptSubmit": "user_prompt_submit", "Stop": "stop"}


def make(directory: Path, mode: str = "") -> str:
    """Write the executable `codex` in `directory`. `mode` is "refuse" to refuse every request or
    "silent" to never answer."""
    program = directory / "codex"
    program.write_text(
        f"#!{sys.executable}\nimport sys\nsys.argv[1:1] = [{mode!r}]\n"
        f"exec(open({__file__!r}).read())\n"
    )
    program.chmod(program.stat().st_mode | stat.S_IXUSR)
    return str(program)


def state_file() -> Path:
    return Path(os.environ["CODEX_HOME"]) / "config.toml"


def read_state() -> dict[str, str]:
    path = state_file()
    if not path.exists():
        return {}
    found = re.findall(
        r'\[hooks\.state\."((?:[^"\\]|\\.)*)"\]\ntrusted_hash = "([^"]*)"', path.read_text()
    )
    return {key.replace('\\"', '"').replace("\\\\", "\\"): value for key, value in found}


TABLE = re.compile(r'\[hooks\.state\."(?:[^"\\]|\\.)*"\]\ntrusted_hash = "[^"]*"\n\n?')


def write_state(state: dict[str, str]) -> None:
    path = state_file()
    text = TABLE.sub("", path.read_text()) if path.exists() else ""
    for key, value in state.items():
        escaped = key.replace("\\", "\\\\").replace('"', '\\"')
        text += f'[hooks.state."{escaped}"]\ntrusted_hash = "{value}"\n\n'
    path.write_text(text)


def hooks() -> list[dict]:
    file = Path(os.path.realpath(Path(os.environ["CODEX_HOME"]) / "hooks.json"))
    if not file.exists():
        return []
    given = json.loads(file.read_text()).get("hooks", {})
    state = read_state()
    found = []
    order = 0
    for event, groups in given.items():
        for g, group in enumerate(groups):
            for h, hook in enumerate(group.get("hooks", [])):
                key = f"{file}:{SNAKE.get(event, event)}:{g}:{h}"
                now = "sha256:" + hashlib.sha256(hook["command"].encode()).hexdigest()
                kept = state.get(key)
                found.append(
                    {
                        "key": key,
                        "eventName": SNAKE.get(event, event),
                        "handlerType": "command",
                        "command": hook["command"],
                        "sourcePath": str(file),
                        "source": "user",
                        "displayOrder": order,
                        "enabled": True,
                        "isManaged": False,
                        "currentHash": now,
                        "trustStatus": "untrusted"
                        if kept is None
                        else "trusted"
                        if kept == now
                        else "modified",
                    }
                )
                order += 1
    return found


def batch(edits: list[dict]) -> None:
    state = read_state()
    for edit in edits:
        match = re.fullmatch(r'hooks\.state\."((?:[^"\\]|\\.)*)"(\.trusted_hash)?', edit["keyPath"])
        key = match.group(1).replace('\\"', '"').replace("\\\\", "\\")
        if match.group(2):
            state[key] = edit["value"]
        elif edit["value"] is None:
            state.pop(key, None)
    write_state(state)


def serve(mode: str) -> None:
    for text in sys.stdin:
        call = json.loads(text)
        if "id" not in call:
            continue
        if mode == "silent":
            continue
        if mode == "refuse":
            reply = {"jsonrpc": "2.0", "id": call["id"], "error": {"code": -32600, "message": "no"}}
        else:
            method, params = call["method"], call.get("params", {})
            if method == "initialize":
                result = {"codexHome": os.environ["CODEX_HOME"]}
            elif method == "hooks/list":
                result = {
                    "data": [
                        {"cwd": params["cwds"][0], "hooks": hooks(), "warnings": [], "errors": []}
                    ]
                }
            elif method == "config/batchWrite":
                batch(params["edits"])
                result = {"status": "ok", "version": "x", "filePath": str(state_file())}
            else:
                result = {}
            reply = {"jsonrpc": "2.0", "id": call["id"], "result": result}
        sys.stdout.write(json.dumps(reply) + "\n")
        sys.stdout.flush()


if len(sys.argv) > 2 and sys.argv[2] == "app-server":
    serve(sys.argv[1])
