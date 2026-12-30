"""The text inventory: every source of text, the modules that read it and the
profile it must get at every sink. tests/test_text_sinks.py fails on a source the ast scan finds
that is not listed here. Built by hand from the code in step 0 and reviewed like code."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Source:
    profile: str
    what: str
    readers: frozenset[str]


# (kind, key) -> Source. Kinds are sql, subprocess, argument, config and model.
SOURCES = {
    ("argument", "token"): Source(
        "LABEL",
        "a project name or token the user gave, echoed only through printable or never",
        frozenset({"cli/main.py"}),
    ),
    ("argument", "survivor"): Source(
        "LABEL",
        "a project name or token the user gave, echoed only through printable or never",
        frozenset({"cli/main.py"}),
    ),
    ("argument", "sources"): Source(
        "LABEL",
        "a project name or token the user gave, echoed only through printable or never",
        frozenset({"cli/main.py"}),
    ),
    ("argument", "--id"): Source(
        "LABEL",
        "the user's own option value, echoed only through printable",
        frozenset({"cli/main.py"}),
    ),
    ("argument", "--sha"): Source(
        "LABEL",
        "a commit id the user gave, echoed only through printable",
        frozenset({"cli/main.py"}),
    ),
    ("argument", "--link"): Source(
        "LABEL",
        "a web address the user gave, cleaned before it is stored",
        frozenset({"cli/main.py"}),
    ),
    ("argument", "--note"): Source(
        "LABEL",
        "the user's own words, cleaned before they are stored",
        frozenset({"cli/main.py"}),
    ),
    ("argument", "--port"): Source(
        "LABEL",
        "a port number the user gave, never echoed as text",
        frozenset({"cli/main.py"}),
    ),
    ("sql", "gate_events.link"): Source(
        "NOTE",
        "a web address the owner gave, cleaned before it is stored",
        frozenset({"store/gates.py"}),
    ),
    ("sql", "gate_events.note"): Source(
        "NOTE",
        "the owner's own words, cleaned before they are stored",
        frozenset({"store/gates.py"}),
    ),
    ("argument", "--project"): Source(
        "LABEL",
        "the user's own option value, echoed only through printable",
        frozenset({"cli/main.py"}),
    ),
    ("sql", "peer_notes.text"): Source(
        "NOTE",
        "a suggested rule's words, cleaned when the file was made and again when it was read",
        frozenset({"cli/commands/transfer.py", "store/peer.py"}),
    ),
    ("sql", "peer_notes.named"): Source(
        "NOTE",
        "the project name a suggested rule's line gave, cleaned like its text",
        frozenset({"cli/commands/transfer.py", "store/peer.py"}),
    ),
    ("sql", "peer_notes.target"): Source(
        "NOTE",
        "the ID a suggested rule says it replaces",
        frozenset({"cli/commands/transfer.py", "store/peer.py"}),
    ),
    ("argument", "--passphrase-file"): Source(
        "LABEL",
        "a file name the user gave, opened and never echoed",
        frozenset({"cli/main.py"}),
    ),
    ("argument", "-o"): Source(
        "LABEL",
        "a file name the user gave, echoed only through home_path",
        frozenset({"cli/main.py"}),
    ),
    ("argument", "file"): Source(
        "LABEL",
        "a file name the user gave, opened and never echoed",
        frozenset({"cli/main.py"}),
    ),
    ("sql", "todos.text"): Source(
        "NOTE",
        "a to-do item's words, cleaned once when it is stored",
        frozenset({"store/todos.py"}),
    ),
    ("argument", "--changes-since"): Source(
        "LABEL",
        "a version number the upgraded copy compares with, refused unless it is digits and dots",
        frozenset({"cli/main.py"}),
    ),
    ("argument", "--since"): Source(
        "LABEL",
        "the user's own option value, echoed only through printable",
        frozenset({"cli/main.py"}),
    ),
    ("argument", "folder"): Source(
        "LABEL",
        "the user's own argument, echoed only through printable",
        frozenset(
            {
                "cli/main.py",
            }
        ),
    ),
    ("argument", "id"): Source(
        "LABEL",
        "the user's own argument, echoed only through printable",
        frozenset(
            {
                "cli/main.py",
            }
        ),
    ),
    ("argument", "project"): Source(
        "LABEL",
        "the user's own argument, echoed only through printable",
        frozenset(
            {
                "cli/main.py",
            }
        ),
    ),
    ("argument", "branch"): Source(
        "LABEL",
        "the user's own argument, echoed only through textclean",
        frozenset(
            {
                "cli/main.py",
            }
        ),
    ),
    ("argument", "gate"): Source(
        "LABEL",
        "the user's own argument, echoed only through textclean",
        frozenset(
            {
                "cli/main.py",
            }
        ),
    ),
    ("argument", "state"): Source(
        "LABEL",
        "the user's own argument, echoed only through textclean",
        frozenset(
            {
                "cli/main.py",
            }
        ),
    ),
    ("argument", "question"): Source(
        "LABEL",
        "the user's own argument, echoed only through printable",
        frozenset(
            {
                "cli/main.py",
            }
        ),
    ),
    ("argument", "range"): Source(
        "LABEL",
        "the user's own argument, echoed only through printable",
        frozenset(
            {
                "cli/main.py",
            }
        ),
    ),
    ("argument", "word"): Source(
        "LABEL",
        "the user's own argument, echoed only through printable",
        frozenset(
            {
                "cli/main.py",
            }
        ),
    ),
    ("argument", "words"): Source(
        "LABEL",
        "the user's own argument, echoed only through printable",
        frozenset(
            {
                "cli/main.py",
            }
        ),
    ),
    ("config", "AGENT_SNAPSHOT_STORE"): Source(
        "LABEL",
        "a configuration value, never printed as prose",
        frozenset(
            {
                "core/snapshots.py",
            }
        ),
    ),
    ("config", "CLAUDE_CONFIG_DIR"): Source(
        "LABEL",
        "a configuration value, never printed as prose",
        frozenset(
            {
                "core/projects.py",
            }
        ),
    ),
    ("config", "CODEX_HOME"): Source(
        "LABEL",
        "a configuration value, never printed as prose",
        frozenset(
            {
                "ingest/codex.py",
            }
        ),
    ),
    ("config", "HOME"): Source(
        "LABEL",
        "a configuration value, never printed as prose",
        frozenset(
            {
                "core/testparse.py",
            }
        ),
    ),
    ("config", "NO_COLOR"): Source(
        "LABEL",
        "a configuration value, never printed as prose",
        frozenset(
            {
                "cli/output.py",
            }
        ),
    ),
    ("config", "COLORTERM"): Source(
        "LABEL",
        "a configuration value, never printed as prose",
        frozenset(
            {
                "cli/output.py",
            }
        ),
    ),
    ("config", "TABSTOP_CODEX_HOME"): Source(
        "LABEL",
        "a configuration value, never printed as prose",
        frozenset(
            {
                "ingest/codex.py",
            }
        ),
    ),
    ("config", "TABSTOP_LINT"): Source(
        "LABEL",
        "lint mode, which marks cleaned user text and needs a scratch store",
        frozenset({"core/textclean.py"}),
    ),
    ("config", "TABSTOP_DB"): Source(
        "LABEL",
        "a configuration value, never printed as prose",
        frozenset(
            {
                "core/textclean.py",
                "cli/commands/install.py",
                "store/paths.py",
            }
        ),
    ),
    ("config", "TABSTOP_DEBUG"): Source(
        "LABEL",
        "a configuration value, never printed as prose",
        frozenset({"hooks/guard.py"}),
    ),
    ("config", "TABSTOP_NO_HINTS"): Source(
        "LABEL",
        "a configuration value, never printed as prose",
        frozenset(
            {
                "cli/commands/install.py",
            }
        ),
    ),
    ("config", "TABSTOP_OFF"): Source(
        "LABEL",
        "a configuration value, never printed as prose",
        frozenset(
            {
                "cli/main.py",
                "hooks/entry.py",
            }
        ),
    ),
    ("config", "TABSTOP_SNAPSHOT_TRACE"): Source(
        "LABEL",
        "a configuration value, never printed as prose",
        frozenset(
            {
                "core/snapshots.py",
            }
        ),
    ),
    ("config", "TABSTOP_TEST_GUARD"): Source(
        "LABEL",
        "a configuration value, never printed as prose",
        frozenset(
            {
                "store/paths.py",
                "core/gitrun.py",
            }
        ),
    ),
    ("config", "GIT_CEILING_DIRECTORIES"): Source(
        "LABEL",
        "a configuration value, never printed as prose",
        frozenset({"core/gitrun.py"}),
    ),
    ("config", "TABSTOP_TEST_REAL_HOME"): Source(
        "LABEL",
        "a configuration value, never printed as prose",
        frozenset(
            {
                "store/paths.py",
            }
        ),
    ),
    ("config", "TABSTOP_TRANSCRIPTS"): Source(
        "LABEL",
        "a configuration value, never printed as prose",
        frozenset(
            {
                "hooks/catchup.py",
            }
        ),
    ),
    ("config", "TERM"): Source(
        "LABEL",
        "a configuration value, never printed as prose",
        frozenset(
            {
                "cli/output.py",
            }
        ),
    ),
    ("config", "TMPDIR"): Source(
        "LABEL",
        "a configuration value, never printed as prose",
        frozenset(
            {
                "cli/target.py",
            }
        ),
    ),
    ("model", "reply"): Source(
        "POINT",
        "a model reply, checked field by field",
        frozenset(
            {
                "ask/ask.py",
                "cli/commands/init.py",
                "core/report.py",
            }
        ),
    ),
    ("sql", "agent_edits.path"): Source(
        "LABEL",
        "a changed file path",
        frozenset(
            {
                "core/agents.py",
            }
        ),
    ),
    ("sql", "agent_runs.result_status"): Source(
        "LABEL",
        "an agent result word",
        frozenset(
            {
                "core/agents.py",
                "store/runmeta.py",
                "store/runs.py",
            }
        ),
    ),
    ("sql", "agent_runs.task"): Source(
        "NOTE",
        "an agent task",
        frozenset(
            {
                "core/agents.py",
                "store/runmeta.py",
                "store/runs.py",
            }
        ),
    ),
    ("sql", "agent_runs.type"): Source(
        "LABEL",
        "an agent type",
        frozenset(
            {
                "core/agents.py",
                "store/runmeta.py",
                "store/runs.py",
            }
        ),
    ),
    ("sql", "agent_runs.worktree"): Source(
        "LABEL",
        "an agent worktree path",
        frozenset(
            {
                "core/agents.py",
                "store/runmeta.py",
                "store/runs.py",
            }
        ),
    ),
    ("sql", "event_rows.text"): Source(
        "EXCERPT",
        "message text; FULL in show, EXCERPT on every other screen",
        frozenset(
            {
                "store/privacy.py",
                "store/replay.py",
                "sync/items.py",
                "cli/commands/contract.py",
                "core/evidence.py",
                "core/reportstore.py",
                "core/viewfindings.py",
                "core/viewnotes.py",
                "core/watchrows.py",
                "ingest/repair.py",
                "render/delta.py",
                "store/actions.py",
                "store/codex_store.py",
                "store/ingest.py",
                "store/peer.py",
                "store/refs.py",
            }
        ),
    ),
    ("sql", "events_search.text"): Source(
        "EXCERPT",
        "the search index of message text",
        frozenset(
            {
                "store/search.py",
            }
        ),
    ),
    ("sql", "note_rows.named"): Source(
        "LABEL",
        "the project a note names in brackets",
        frozenset(
            {
                "store/attribution.py",
                "store/ingest.py",
                "store/migrations.py",
                "store/replay.py",
                "sync/items.py",
                "core/evidence.py",
                "core/projects.py",
                "core/reportstore.py",
                "store/refs.py",
                "render/delta.py",
            }
        ),
    ),
    ("sql", "note_rows.target"): Source(
        "LABEL",
        "the ID a note closes or replaces",
        frozenset(
            {
                "store/attribution.py",
                "store/ingest.py",
                "store/migrations.py",
                "store/replay.py",
                "sync/items.py",
                "core/evidence.py",
                "core/reportstore.py",
                "store/refs.py",
                "render/delta.py",
            }
        ),
    ),
    ("sql", "note_rows.text"): Source(
        "NOTE",
        "note, agent task and init fact text",
        frozenset(
            {
                "store/attribution.py",
                "store/ingest.py",
                "store/migrations.py",
                "store/replay.py",
                "sync/items.py",
                "core/evidence.py",
                "store/actions.py",
                "core/reportstore.py",
                "store/codex_store.py",
                "store/refs.py",
                "render/delta.py",
            }
        ),
    ),
    ("sql", "pending_tests.command"): Source(
        "COMMAND",
        "a parked test command",
        frozenset(
            {
                "core/testruns.py",
            }
        ),
    ),
    ("sql", "problems.detail"): Source(
        "DETAIL",
        "a refused line or problem detail, hidden whole on a secret",
        frozenset(
            {
                "core/viewfindings.py",
                "render/delta.py",
                "store/ingest.py",
            }
        ),
    ),
    ("sql", "project_paths.project"): Source(
        "LABEL",
        "a project name",
        frozenset(
            {
                "store/privacy.py",
                "store/replay.py",
                "store/resolution.py",
                "core/projects.py",
                "core/view.py",
                "core/viewprojects.py",
            }
        ),
    ),
    ("sql", "reports.facts"): Source(
        "NOTE",
        "report facts built from notes",
        frozenset(
            {
                "core/report.py",
                "core/standup.py",
            }
        ),
    ),
    ("sql", "reports.name"): Source(
        "LABEL",
        "a report project name",
        frozenset(
            {
                "core/report.py",
                "core/standup.py",
            }
        ),
    ),
    ("sql", "reports.points"): Source(
        "POINT",
        "model-written done points",
        frozenset(
            {
                "core/report.py",
                "core/standup.py",
            }
        ),
    ),
    ("sql", "sources.error"): Source(
        "DETAIL",
        "a transcript read error",
        frozenset(
            {
                "cli/commands/status.py",
                "core/viewfindings.py",
                "hooks/catchup.py",
                "ingest/repair.py",
                "store/batch.py",
                "store/codex_store.py",
                "store/reader.py",
            }
        ),
    ),
    ("sql", "sources.folder"): Source(
        "LABEL",
        "a folder path, shown with the home folder as ~",
        frozenset(
            {
                "store/replay.py",
                "cli/commands/status.py",
                "hooks/catchup.py",
                "store/batch.py",
                "store/codex_store.py",
                "store/reader.py",
            }
        ),
    ),
    ("sql", "sources.project"): Source(
        "LABEL",
        "a project name",
        frozenset(
            {
                "store/privacy.py",
                "cli/commands/status.py",
                "core/viewfindings.py",
                "hooks/catchup.py",
                "store/batch.py",
                "store/codex_store.py",
                "store/reader.py",
            }
        ),
    ),
    ("sql", "test_runs.command"): Source(
        "COMMAND",
        "a test command, secret values removed at write",
        frozenset(
            {
                "cli/commands/contract.py",
                "core/testruns.py",
                "core/watchrows.py",
            }
        ),
    ),
    ("sql", "test_runs.failed_tests"): Source(
        "COMMAND",
        "failed test names",
        frozenset(
            {
                "core/factbook.py",
                "cli/commands/contract.py",
                "core/proof.py",
                "core/testruns.py",
                "core/watchrows.py",
            }
        ),
    ),
    ("sql", "test_runs.tail"): Source(
        "COMMAND",
        "the end of a test run output",
        frozenset(
            {
                "cli/commands/contract.py",
                "core/testruns.py",
            }
        ),
    ),
    ("subprocess", "output"): Source(
        "COMMIT",
        "git subjects, branches and authors, and clipboard tools. install.py only compares git's "
        "stderr and exit code to decide tracking and never prints them. update.py shows what the "
        "package manager said, through printable. codex_trust.py reads the JSON answers of `codex "
        "app-server` and only compares hook keys, hashes and trust statuses, printing none of it. "
        "plugins.py reads the JSON of the two plugin list commands and compares only names and "
        "enabled flags",
        frozenset(
            {
                "ask/ask.py",
                "cli/commands/init.py",
                "cli/commands/install.py",
                "cli/codex_trust.py",
                "cli/plugins.py",
                "cli/commands/update.py",
                "core/agentgit.py",
                "core/gitrun.py",
                "ingest/reader.py",
                "render/git.py",
            }
        ),
    ),
}

# Sinks each profile reaches, so a route in lint_routes.py shows each one.
SINKS = {
    "NOTE": (
        "overview",
        "status",
        "todo",
        "standup",
        "report",
        "card",
        "delta",
        "watch",
        "search",
        "review",
        "show",
        "json",
    ),
    "EXCERPT": ("search", "watch", "status", "agents", "delta", "json"),
    "FULL": ("show",),
    "COMMAND": ("status --tests", "watch", "report", "card", "json"),
    "DETAIL": ("review", "card", "delta", "status", "json"),
    "POINT": ("report", "standup", "json"),
    "LABEL": ("every header", "errors", "json"),
    "COMMIT": ("status --commits", "watch", "standup", "json"),
}

# Sources the scan cannot see, listed by hand and checked in review.
BY_HAND = (
    "init imports, read as transcripts from the imports folder beside the store",
    "Codex sessions, read by ingest/codex.py and stored as event and note rows",
    "hook input on stdin, read by hooks/entry.py and never printed",
    "git output read by render/git.py and core/agentgit.py",
)
