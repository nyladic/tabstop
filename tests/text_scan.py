"""The ast scan behind tests/test_text_sinks.py: where text can enter Tabstop's output.

It finds every SQL string that names a text column, every subprocess call whose output is read,
every argparse argument, every configuration read and every model reply parse. Each finding is a
(kind, key, module) triple that tests/text_inventory.py must list.
"""

import ast
import re
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src" / "tabstop"
# Text columns whose values came from a person, an agent, a tool, git or a model.
TEXT_COLUMNS = {
    "event_rows": ("text",),
    "events_search": ("text",),
    "note_rows": ("text", "named", "target"),
    "problems": ("detail",),
    "sources": ("error", "project", "folder"),
    "test_runs": ("command", "failed_tests", "tail"),
    "pending_tests": ("command",),
    "agent_runs": ("task", "type", "worktree", "result_status"),
    "agent_edits": ("path",),
    "reports": ("points", "facts", "name"),
    "project_paths": ("project",),
    "todos": ("text",),
    "peer_notes": ("text", "named", "target"),
    "gate_events": ("link", "note"),
}
FLAG_ACTIONS = {"store_true", "store_false", "version", "count", "help"}
MODEL_WORDS = ("run_claude", "ask_model", "model reply", "model's reply", "reply_points")
# Text columns that hold machine values: IDs, times, paths, hashes, enums and counters. They
# are printed only as names or IDs, never as prose, and a new column must go in one of the lists.
MACHINE_COLUMNS = {
    "note_attribution": ("session", "event_ref", "state"),
    "note_projects": ("session", "event_ref", "project", "provenance"),
    "note_turns": ("session", "event_ref"),
    "turn_evidence": ("session", "evidence_key", "kind", "project", "worktree_root"),
    "attribution_turns": ("session", "start_project", "state"),
    "erased_messages": ("event_ref",),
    "project_links": ("link", "project"),
    "gate_events": ("project", "branch", "gate", "state", "sha", "at"),
    "erased_notes": (
        "key",
        "ref",
        "event_ref",
        "project",
        "origin_device",
        "origin_tool",
        "origin_session",
    ),
    "peer_notes": (
        "event_ref",
        "key",
        "ref",
        "project",
        "type",
        "target_key",
        "at",
        "origin_device",
        "origin_tool",
        "origin_session",
        "received_at",
        "state",
        "accepted_ref",
        "via_device",
    ),
    "peer_todos": ("id", "origin_device", "received_at"),
    "todos": ("id", "project", "who", "added_at", "touched_at", "done_at"),
    "actions": ("ref", "at", "action"),
    "agent_commits": ("run_id", "sha", "event_ref", "at"),
    "installs": ("folder", "root", "at"),
    "agent_cursors": ("path", "root", "here", "head"),
    "agent_edits": ("run_id", "call_id", "result_state", "event_ref", "at"),
    "agent_pending": ("run_id", "call_id", "event_ref", "at"),
    "agent_replay": ("path",),
    "agent_runs": (
        "run_id",
        "tool",
        "session",
        "agent_id",
        "parent_run",
        "spawn_ref",
        "event_ref",
        "kind",
        "project",
        "cwd",
        "started_at",
        "ended_at",
        "last_at",
        "token_source",
        "meta_stamp",
        "turn_at",
        "turn_last",
    ),
    "codex_erased": ("fingerprint",),
    "codex_homes": ("path", "home_id"),
    "codex_sources": ("path", "fmt"),
    "delivered": ("session",),
    "event_rows": (
        "ref",
        "session",
        "project",
        "root",
        "cwd",
        "at",
        "who",
        "how",
        "owner",
        "workspace",
    ),
    "folders": ("cwd",),
    "ignored": ("path", "at"),
    "meta": ("key",),
    "note_rows": ("session", "event_ref", "ref", "project", "type", "at", "owner", "workspace"),
    "pending_tests": (
        "ref",
        "session",
        "event_ref",
        "at",
        "runner",
        "cwd",
        "root",
        "source",
        "agent",
    ),
    "problem_folders": ("cwd",),
    "problems": ("session", "event_ref", "kind", "at", "owner", "workspace", "src_path", "cwd"),
    "project_paths": ("path",),
    "read_scope": ("path", "at"),
    "report_deps": ("kind", "value", "session", "event", "identity", "cwd"),
    "reports": (
        "project",
        "day",
        "start",
        "end",
        "fingerprint",
        "coverage",
        "model",
        "made_at",
        "owner",
        "workspace",
    ),
    "scope_skips": ("path",),
    "seq_keep": ("key",),
    "source_ranges": ("path", "digest"),
    "sources": (
        "path",
        "tool",
        "session",
        "current_root",
        "current_cwd",
        "head",
        "read_at",
        "sample_head",
        "sample_tail",
        "first_at",
    ),
    "test_cursors": ("path",),
    "test_runs": (
        "project",
        "session",
        "ref",
        "event_ref",
        "at",
        "result",
        "source",
        "cwd",
        "root",
        "agent",
    ),
    "work": ("session", "ref", "project", "cwd", "at", "path", "event_ref"),
}
SQL = re.compile(r"\b(SELECT|UPDATE|INSERT|DELETE)\b", re.I)


def sql_text(node: ast.AST) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(part.value for part in node.values if isinstance(part, ast.Constant))
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return sql_text(node.left) + sql_text(node.right)
    return ""


def selects(statement: str) -> set[str]:
    """table.column pairs a SELECT reads, by name. A column named in a SELECT with its table also
    named anywhere in the statement counts."""
    if not re.match(r"\s*(WITH|SELECT)\b", statement, re.I):
        return set()
    found = set()
    for table, columns in TEXT_COLUMNS.items():
        if not re.search(rf"\b{table}\b", statement):
            continue
        for column in columns:
            if re.search(rf"(?<![\w.]){column}\b|\b\w+\.{column}\b|\*", statement):
                found.add(f"{table}.{column}")
    return found


def findings(files: dict[str, str] | None = None) -> set[tuple[str, str, str]]:  # noqa: C901, PLR0912
    """What the scan finds in the source tree, or in `files`, a map of module name to text."""
    found = set()
    if files is None:
        files = {str(p.relative_to(SRC)): p.read_text() for p in sorted(SRC.rglob("*.py"))}
    for module, source in files.items():
        tree = ast.parse(source)
        # a module that calls the model, or is handed its reply, parses model text
        talks_to_model = any(word in source for word in MODEL_WORDS)
        aliases = {
            alias.asname or alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module == "subprocess"
            for alias in node.names
            if alias.name in ("run", "Popen", "check_output", "call")
        }
        for node in ast.walk(tree):
            if (  # os.environ["NAME"], a configuration read by subscript
                isinstance(node, ast.Subscript)
                and isinstance(node.value, ast.Attribute)
                and node.value.attr == "environ"
                and isinstance(node.slice, ast.Constant)
            ):
                found.add(("config", str(node.slice.value), module))
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in aliases
            ):
                found.add(("subprocess", "output", module))
            if isinstance(node, ast.Call):
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                if name in ("execute", "executemany") and node.args:
                    for pair in selects(sql_text(node.args[0])):
                        found.add(("sql", pair, module))
                if name == "add_argument" and node.args:
                    first = node.args[0]
                    action = next((w.value for w in node.keywords if w.arg == "action"), None)
                    flag_only = isinstance(action, ast.Constant) and action.value in FLAG_ACTIONS
                    if isinstance(first, ast.Constant) and not flag_only:
                        found.add(("argument", str(first.value), module))
                if (
                    isinstance(func, ast.Attribute)
                    and isinstance(func.value, ast.Name)
                    and func.value.id == "subprocess"
                    and func.attr in ("run", "Popen")
                ):
                    found.add(("subprocess", "output", module))
                if (
                    (
                        name in ("getenv",)
                        or (
                            isinstance(func, ast.Attribute)
                            and func.attr == "get"
                            and isinstance(func.value, ast.Attribute)
                            and func.value.attr == "environ"
                        )
                    )
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                ):
                    found.add(("config", str(node.args[0].value), module))
                if name == "loads" and talks_to_model:
                    found.add(("model", "reply", module))
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and SQL.search(node.value)
            ):
                for pair in selects(node.value):
                    found.add(("sql", pair, module))
    return found


if __name__ == "__main__":
    for item in sorted(findings()):
        print(item)
