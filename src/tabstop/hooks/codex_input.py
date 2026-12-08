"""Codex's hook input, put in the form the hooks already read.

Codex runs the same three hooks as Claude Code and gives them the same fields: `session_id`,
`transcript_path` (the rollout file), `cwd`, `hook_event_name`, and for a prompt `prompt`. It names
the turn `turn_id` where Claude Code says `prompt_id` (learn.chatgpt.com/docs/hooks, "Stdin input
JSON"). A Codex session is stored as `codex:<home id>:<thread id>`, so the hook's thread id is
mapped to that name from strings alone, with no look at the disk. A rollout in a home nobody turned
on is left as it came and read by nothing.
"""

import os
import re

ROLLOUT = re.compile(
    r"^rollout-.*-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl$"
)


def is_codex(data: dict) -> bool:
    """Whether the transcript path is named like a Codex rollout (Claude's are <uuid>.jsonl)."""
    path = data.get("transcript_path")
    return isinstance(path, str) and bool(ROLLOUT.match(os.path.basename(path)))


def adapt(db, data: dict) -> dict:
    """Rename a Codex hook's session to the one the store knows, in place, once.

    The name comes from the consented home the rollout sits under and the thread id in the file
    name. With no consented home the input is left alone, and `data["codex"]` says it is Codex's.
    """
    if "codex" in data or not is_codex(data):
        return data
    from tabstop.ingest import codex

    path = data["transcript_path"]
    home = codex.home_of(db, path)
    data["codex"] = home is not None
    if home is not None:
        data["session_id"] = f"codex:{home['home_id']}:{ROLLOUT.match(os.path.basename(path))[1]}"  # type: ignore[index]
    return data
