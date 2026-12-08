"""Test runs and file changes in a Codex rollout, from the records Codex writes when a command or a
patch ends.

codex-cli 0.159.1, checked live, writes `event_msg` records of type `item_completed` whose item is
a `CommandExecution` (id, command as an argument list, cwd as a `file:` URI, aggregated_output,
exit_code, status, source) or a `FileChange` (id, changes by absolute path, status). The protocol
file of the Codex repository defines `exec_command_end` (call_id, command, cwd, aggregated_output,
exit_code, status, source) and `patch_apply_end` (call_id, success, status, changes by absolute
path), which an older or other Codex may write, and both shapes are read through the same checks.
Codex's docs call the rollout format not a stable interface, so every field is checked and a
record that does not look right is skipped, never guessed at: a run with no exit code is not
stored, and a patch that did not succeed changed nothing. The same Work, TestCall and TestResult a
Claude transcript gives are made, so the proof, `check` and the card read both alike.
"""

import os
import re
import shlex

from tabstop.ingest import runscan, transcript

SHELLS = ("sh", "bash", "zsh", "dash")
# Commands the agent itself ran. A person's own `!` command and input typed to a process already
# running are not the agent's tests.
AGENT_SOURCES = ("agent", "unified_exec_startup")
CHANGES = ("add", "delete", "update")


def folder_of(value) -> str:
    """A folder as an absolute path, from a path or a `file:` URI. '' for anything else, so the
    turn's own folder is used instead."""
    if not isinstance(value, str):
        return ""
    if value.startswith("file:"):
        found = FILE_URI.fullmatch(value)
        value = percent_decoded(found[1]) if found else ""
    return value if os.path.isabs(value) and "\0" not in value else ""


FILE_URI = re.compile(r"file://(?:localhost)?(/.*)")


def percent_decoded(path: str) -> str:
    """The path of a `file:` URI with its %XX escapes read as UTF-8, '' when they are not."""
    try:
        return re.sub(
            r"(?:%[0-9A-Fa-f]{2})+",
            lambda run: bytes.fromhex(run[0].replace("%", "")).decode("utf-8"),
            path,
        )
    except ValueError:
        return ""


def command_of(argv) -> str:
    """The command line an argument list runs: the script of `bash -lc <script>`, else the list
    joined as a shell would read it. '' when it is not a list of strings."""
    if not isinstance(argv, list) or not argv or not all(isinstance(part, str) for part in argv):
        return ""
    if len(argv) == 3 and os.path.basename(argv[0]) in SHELLS and argv[1] in ("-c", "-lc", "-ic"):
        return argv[2]
    return shlex.join(argv)


def exit_code(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def keep_command(scan, payload: dict, at: str, line_start: int, where) -> None:
    """Keep one finished command as a test call and its result, when it is a test run."""
    call = payload.get("call_id")
    code = exit_code(payload.get("exit_code"))
    command = command_of(payload.get("command"))
    if "\0" in command:  # a NUL byte cannot be a path or a command Tabstop could run
        scan.skipped += 1
        return
    if not (
        isinstance(call, str)
        and call
        and command
        and code is not None
        and payload.get("source", "agent") in AGENT_SOURCES
        and payload.get("status") in (None, "completed", "failed")
    ):
        return
    folder = folder_of(payload.get("cwd")) or scan.here
    if not (folder and scan.here_valid):  # a doubtful folder keeps nothing, as for messages
        return
    output = payload.get("aggregated_output")
    ref = f"cx:{scan.session8}:{call}"
    if code == 0 and runscan.is_commit(command):
        keep_commit(scan, call, ref, output, at)
    blocks = [
        {"type": "tool_use", "name": "Bash", "id": ref, "input": {"command": command}},
        {
            "type": "tool_result",
            "tool_use_id": ref,
            "is_error": code != 0,
            "content": output if isinstance(output, str) else "",
        },
    ]
    transcript.test_blocks(scan, blocks, f"cx:{call}", at, folder, set(), line_start, None, where)


def keep_commit(scan, call: str, ref: str, output, at: str) -> None:
    """Keep the sha a successful `git commit` printed, as Claude's reader does for a Bash call: the
    `[branch sha]` line of its output. A commit that printed none is not recorded."""
    found = runscan.COMMITTED.search(output) if isinstance(output, str) else None
    if found:
        scan.runs.commit_calls[call] = (ref, at)
        scan.runs.commits[call] = found[1]
        scan.runs.outcomes[call] = False


def keep_patch(scan, payload: dict, at: str, line_start: int) -> None:
    """Keep each file a patch changed, as one change of the project the patch ran in. A patch that
    did not succeed changed nothing, and is kept as a failed edit of the run, as Claude's is."""
    call, changes = payload.get("call_id"), payload.get("changes")
    if not (
        isinstance(call, str)
        and call
        and isinstance(changes, dict)
        and scan.here_valid
        and scan.root
    ):
        return
    done = payload.get("success") is True and payload.get("status") in (None, "completed")
    for number, name in enumerate(sorted(changes)):
        change = changes[name]
        if not (
            isinstance(name, str)
            and isinstance(change, dict)
            and change.get("type") in CHANGES
            and os.path.isabs(name)
        ):
            continue
        if "\0" in name:
            scan.skipped += 1
            continue
        inside = os.path.relpath(os.path.normpath(name), scan.root)
        outside = inside == ".." or inside.startswith(".." + os.sep) or os.path.isabs(inside)
        path = "" if outside else inside.replace(os.sep, "/")
        ref = f"cx:{scan.session8}:{call}:{number}"
        scan.runs.outcomes[ref] = not done
        scan.runs.edits.append(
            runscan.EditCall(ref, ref, at, line_start, scan.here, path, int(outside))
        )
        if done:
            scan.work.append(
                transcript.Work(
                    ref, scan.turn, scan.here, scan.root, at, line_start, path, int(outside)
                )
            )


def keep(scan, entry: dict, payload, at: str, line_start: int, where) -> None:
    """Keep what one record says about a command or a patch."""
    if entry.get("type") != "event_msg" or not isinstance(payload, dict):
        return
    kind = payload.get("type")
    if kind == "exec_command_end":
        keep_command(scan, payload, at, line_start, where)
    elif kind == "patch_apply_end":
        keep_patch(scan, payload, at, line_start)
    elif kind == "item_completed" and isinstance(payload.get("item"), dict):
        item = payload["item"]
        if item.get("type") == "CommandExecution":
            keep_command(scan, {**item, "call_id": item.get("id")}, at, line_start, where)
        elif item.get("type") == "FileChange":
            done = item.get("status") == "completed"
            keep_patch(scan, {**item, "call_id": item.get("id"), "success": done}, at, line_start)
