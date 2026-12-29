"""Table definitions and schema constants."""

SCHEMA_VERSION = 19
# The oldest schema a read-only call can still answer from. 18 added the tables every view reads to
# know which project a note is filed under.
READABLE_FROM = 18


CODEX_TABLES = (
    "CREATE TABLE IF NOT EXISTS codex_homes (path TEXT PRIMARY KEY, home_id TEXT NOT NULL, "
    "consented INTEGER NOT NULL DEFAULT 1)",
    "CREATE TABLE IF NOT EXISTS codex_erased (fingerprint TEXT PRIMARY KEY)",
    "CREATE TABLE IF NOT EXISTS codex_sources (path TEXT PRIMARY KEY, fmt TEXT NOT NULL DEFAULT "
    "'', draining INTEGER NOT NULL DEFAULT 0, "
    "here_valid INTEGER NOT NULL DEFAULT 0, real_messages INTEGER NOT NULL DEFAULT 0, "
    "injected_messages INTEGER NOT NULL DEFAULT 0, "
    "skipped_oversized INTEGER NOT NULL DEFAULT 0, partial INTEGER NOT NULL DEFAULT 0)",
)

# The folders whose settings file install changed, so uninstall and `folders` name that file and
# not the project's root, which may be a folder above it. Made without a schema move.
INSTALL_TABLES = (
    "CREATE TABLE IF NOT EXISTS installs (folder TEXT PRIMARY KEY, root TEXT NOT NULL, "
    "at TEXT NOT NULL, empty_hooks INTEGER NOT NULL DEFAULT 0)",
)


SCHEMA_2 = """
CREATE TABLE sources (
    path TEXT PRIMARY KEY, tool TEXT NOT NULL, session TEXT NOT NULL, folder TEXT NOT NULL,
    project TEXT NOT NULL, current_root TEXT NOT NULL, current_cwd TEXT NOT NULL, turn INTEGER NOT NULL, inode INTEGER NOT NULL, head TEXT NOT NULL,
    read_to INTEGER NOT NULL, seen_size INTEGER NOT NULL, seen_mtime INTEGER NOT NULL, read_at TEXT NOT NULL, error TEXT NOT NULL
);
CREATE TABLE project_paths (path TEXT PRIMARY KEY, project TEXT NOT NULL);
CREATE TABLE event_rows (
    id INTEGER PRIMARY KEY, ref TEXT NOT NULL, session TEXT NOT NULL, project TEXT NOT NULL, root TEXT NOT NULL,
    cwd TEXT NOT NULL, turn INTEGER NOT NULL, hidden INTEGER NOT NULL DEFAULT 0, at TEXT NOT NULL,
    who TEXT NOT NULL CHECK (who IN ('you', 'ai')),
    how TEXT NOT NULL CHECK (how IN ('typed', 'picked', 'asked', 'reply')),
    text TEXT NOT NULL, byte INTEGER NOT NULL, UNIQUE (session, ref)
);
CREATE VIRTUAL TABLE events_search USING fts5(text);
CREATE TABLE note_rows (
    session TEXT NOT NULL, event_ref TEXT NOT NULL, position INTEGER NOT NULL, ref TEXT NOT NULL, project TEXT NOT NULL,
    named TEXT NOT NULL, type TEXT NOT NULL CHECK (type IN ('state', 'decided', 'open', 'done', 'rule')),
    text TEXT NOT NULL, target TEXT NOT NULL, at TEXT NOT NULL,
    PRIMARY KEY (session, event_ref, position)
);
CREATE TABLE work (
    session TEXT NOT NULL, ref TEXT NOT NULL, turn INTEGER NOT NULL, project TEXT NOT NULL, cwd TEXT NOT NULL,
    hidden INTEGER NOT NULL DEFAULT 0, at TEXT NOT NULL, byte INTEGER NOT NULL, PRIMARY KEY (session, ref)
);
CREATE TABLE ignored (path TEXT PRIMARY KEY, at TEXT NOT NULL);
CREATE TABLE actions (
    id INTEGER PRIMARY KEY, ref TEXT NOT NULL, at TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('forget', 'unforget', 'erase', 'done', 'reopen'))
);
CREATE TABLE problems (
    id INTEGER PRIMARY KEY, session TEXT NOT NULL, event_ref TEXT NOT NULL, kind TEXT NOT NULL,
    detail TEXT NOT NULL, at TEXT NOT NULL, UNIQUE (session, event_ref, kind, detail)
);
CREATE VIEW events AS SELECT * FROM event_rows WHERE hidden = 0;
CREATE VIEW notes AS SELECT n.*, e.turn AS turn FROM note_rows n JOIN event_rows e ON e.session = n.session AND e.ref = n.event_ref WHERE e.hidden = 0
"""  # noqa: E501


REPORT_SCHEMA = """
CREATE TABLE reports (
    id INTEGER PRIMARY KEY, project TEXT NOT NULL, name TEXT NOT NULL, day TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL,
    fingerprint TEXT NOT NULL, facts TEXT NOT NULL, points TEXT, coverage TEXT NOT NULL, model TEXT NOT NULL, made_at TEXT NOT NULL,
    final INTEGER NOT NULL DEFAULT 0,
    owner TEXT NOT NULL DEFAULT 'local', workspace TEXT NOT NULL DEFAULT 'personal', private INTEGER NOT NULL DEFAULT 1,
    UNIQUE (project, day)
);
CREATE TABLE report_deps (
    report INTEGER NOT NULL, kind TEXT NOT NULL CHECK (kind IN ('event', 'note', 'folder')), value TEXT NOT NULL,
    session TEXT, turn INTEGER, event TEXT, identity TEXT
);
CREATE INDEX report_deps_value ON report_deps (value);
CREATE INDEX report_deps_turn ON report_deps (session, turn);
CREATE INDEX report_deps_report ON report_deps (report)
"""  # noqa: E501


# Room for teams later, and nothing reads these yet. Everything is local and private unless a later
# feature opts a row in. owner and workspace are placeholders: a server would stamp them from the
# login, never trusting the client.
FIELDS = (
    "owner TEXT NOT NULL DEFAULT 'local'",
    "workspace TEXT NOT NULL DEFAULT 'personal'",
    "private INTEGER NOT NULL DEFAULT 1",
)


FIELD_TABLES = ("event_rows", "note_rows", "problems")


DERIVED_TABLES = (
    "scope_skips",
    "codex_sources",
    "sources",
    "source_ranges",
    "project_paths",
    "event_rows",
    "note_projects",
    "note_attribution",
    "note_turns",
    "turn_evidence",
    "attribution_turns",
    "note_rows",
    "work",
    "problems",
    "problem_folders",
    "test_runs",
    "pending_tests",
    "test_cursors",
    "folders",
    "agent_edits",
    "agent_commits",
    "agent_replay",
    "agent_cursors",
    "agent_pending",
)


ATTRIBUTION_SCHEMA = """
CREATE TABLE note_attribution (
    session TEXT NOT NULL,
    event_ref TEXT NOT NULL,
    position INTEGER NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('pending', 'resolved', 'unresolved', 'legacy')),
    cross_project INTEGER NOT NULL DEFAULT 0 CHECK (cross_project IN (0, 1)),
    PRIMARY KEY (session, event_ref, position),
    FOREIGN KEY (session, event_ref, position)
        REFERENCES note_rows (session, event_ref, position) ON DELETE CASCADE
);
CREATE INDEX note_attribution_unresolved ON note_attribution (session, event_ref, position)
    WHERE state = 'unresolved';
CREATE TABLE note_projects (
    session TEXT NOT NULL,
    event_ref TEXT NOT NULL,
    position INTEGER NOT NULL,
    project TEXT NOT NULL,
    provenance TEXT NOT NULL CHECK (provenance IN ('tag', 'path', 'start_folder', 'legacy')),
    PRIMARY KEY (session, event_ref, position, project),
    FOREIGN KEY (session, event_ref, position)
        REFERENCES note_attribution (session, event_ref, position) ON DELETE CASCADE
);
CREATE INDEX note_projects_project ON note_projects (project, session, event_ref, position);
CREATE TABLE note_turns (
    session TEXT NOT NULL,
    event_ref TEXT NOT NULL,
    position INTEGER NOT NULL,
    turn INTEGER NOT NULL,
    PRIMARY KEY (session, event_ref, position),
    FOREIGN KEY (session, event_ref, position)
        REFERENCES note_rows (session, event_ref, position) ON DELETE CASCADE
);
CREATE INDEX note_turns_turn ON note_turns (session, turn);
CREATE TABLE turn_evidence (
    session TEXT NOT NULL,
    turn INTEGER NOT NULL,
    evidence_key TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('read', 'attempted_change', 'successful_change', 'command_cwd', 'command_path')),
    project TEXT NOT NULL,
    worktree_root TEXT NOT NULL,
    PRIMARY KEY (session, turn, evidence_key)
);
CREATE TABLE attribution_turns (
    session TEXT NOT NULL,
    turn INTEGER NOT NULL,
    start_project TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('pending', 'settled', 'suppressed')),
    PRIMARY KEY (session, turn)
)
"""  # noqa: E501


EVENT_INDEXES = """
CREATE INDEX IF NOT EXISTS events_typed ON event_rows (project, who, at, byte);
CREATE INDEX IF NOT EXISTS events_sessions ON event_rows (project, session, at);
CREATE INDEX IF NOT EXISTS events_ref ON event_rows (ref)
"""


SOURCE_COLUMNS = (
    "verified_to INTEGER NOT NULL DEFAULT 0",
    "unverified INTEGER NOT NULL DEFAULT 0",
    "sample_head TEXT NOT NULL DEFAULT ''",
    "sample_tail TEXT NOT NULL DEFAULT ''",
    "n_user_texts INTEGER NOT NULL DEFAULT 0",
    "n_origins INTEGER NOT NULL DEFAULT 0",
    "n_conversation INTEGER NOT NULL DEFAULT 0",
    "n_bytes INTEGER NOT NULL DEFAULT 0",
    "from_start INTEGER NOT NULL DEFAULT 0",
)


NEW_COLUMNS_10 = (
    ("sources", "first_at", "TEXT NOT NULL DEFAULT ''"),
    ("sources", "first_state", "INTEGER NOT NULL DEFAULT 0"),
    ("event_rows", "at_key", "INTEGER"),
    ("event_rows", "seq", "INTEGER NOT NULL DEFAULT 0"),
    ("work", "seq", "INTEGER NOT NULL DEFAULT 0"),
    ("test_runs", "seq", "INTEGER NOT NULL DEFAULT 0"),
    ("test_runs", "changed_seq", "INTEGER NOT NULL DEFAULT 0"),
    ("actions", "seq", "INTEGER NOT NULL DEFAULT 0"),
    ("report_deps", "cwd", "TEXT NOT NULL DEFAULT ''"),
    ("problems", "src_path", "TEXT NOT NULL DEFAULT ''"),
    ("problems", "cwd", "TEXT NOT NULL DEFAULT ''"),
    ("problems", "prov", "INTEGER NOT NULL DEFAULT 0"),
)


NEW_COLUMNS_11 = (
    ("work", "path", "TEXT NOT NULL DEFAULT ''"),
    ("work", "outside", "INTEGER NOT NULL DEFAULT 0"),
    ("work", "event_ref", "TEXT NOT NULL DEFAULT ''"),
    ("test_runs", "call_byte", "INTEGER"),
    ("pending_tests", "call_byte", "INTEGER"),
)


# Proof of done reads edits and runs by the instant they happened, newest first.
INDEXES_11 = (
    "CREATE INDEX IF NOT EXISTS work_time ON work (project, julianday(at), session, byte)",
    "CREATE INDEX IF NOT EXISTS tests_time ON test_runs (project, julianday(at), session, "
    "call_byte)",
)


# The latest run and the latest verdict, without walking the runs that share an instant or have no
# verdict. The row ID ends every index. Added at each connect, with no schema move, so an older
# Tabstop still reads the store.
LATEST_RUN_INDEXES = (
    "CREATE INDEX IF NOT EXISTS tests_time_id ON test_runs (project, julianday(at))",
    "CREATE INDEX IF NOT EXISTS tests_time_result ON test_runs (project, result, julianday(at))",
)


INDEXES_10 = (
    "CREATE INDEX IF NOT EXISTS sources_session ON sources (session, read_at)",
    # the first-prompt cursor reads the newest action of each authorized ref
    "CREATE INDEX IF NOT EXISTS actions_ref_seq ON actions (ref, seq)",
    # and the messages an erase scrubbed (the only messages that can carry an action)
    "CREATE INDEX IF NOT EXISTS events_erased ON event_rows (ref) WHERE text = ''",
    "CREATE INDEX IF NOT EXISTS events_turn ON event_rows (session, turn)",
    # the prompt hook's freshness check: the newest stored event of a session, one seek
    "CREATE INDEX IF NOT EXISTS events_session_time ON event_rows (session, at_key)",
    "CREATE INDEX IF NOT EXISTS events_how ON event_rows (session, how, at)",
    "CREATE INDEX IF NOT EXISTS events_first_seen ON event_rows (project, cwd, at) WHERE hidden = "
    "0",
    "CREATE INDEX IF NOT EXISTS events_active ON event_rows (project, cwd, at_key) WHERE hidden = "
    "0 AND text != '' AND ref NOT LIKE 'init-%'",
    "CREATE INDEX IF NOT EXISTS events_seq ON event_rows (seq)",
    "CREATE INDEX IF NOT EXISTS work_turn ON work (session, turn, project)",
    "CREATE INDEX IF NOT EXISTS work_seq ON work (seq)",
    "CREATE INDEX IF NOT EXISTS tests_seq ON test_runs (seq)",
    "CREATE INDEX IF NOT EXISTS tests_changed ON test_runs (changed_seq)",
    "CREATE INDEX IF NOT EXISTS tests_session ON test_runs (project, session)",
    "CREATE INDEX IF NOT EXISTS notes_ref ON note_rows (ref)",
    # whole, not partial: SQLite does not use a partial index for target = ?
    "CREATE INDEX IF NOT EXISTS notes_target ON note_rows (target)",
    "CREATE INDEX IF NOT EXISTS notes_named ON note_rows (named) WHERE named != ''",
    "CREATE INDEX IF NOT EXISTS notes_project_at ON note_rows (project, at)",
    "CREATE INDEX IF NOT EXISTS notes_seq ON note_rows (seq)",
    "CREATE INDEX IF NOT EXISTS notes_event ON note_rows (event_ref)",
    "CREATE INDEX IF NOT EXISTS actions_ref ON actions (ref)",
    "CREATE INDEX IF NOT EXISTS actions_seq ON actions (seq)",
    "CREATE INDEX IF NOT EXISTS problems_session ON problems (session, seq)",
)


STAMP = "UPDATE meta SET value = value + 1 WHERE key = 'seq'; "


REPAIR_INDEXES = (
    *(
        (statement.split()[5], statement)
        for statement in INDEXES_10
        if "sources_session" in statement
        or "actions_ref_seq" in statement
        or "events_erased" in statement
        or "events_session_time" in statement
    ),
    # the runs an older reader filed that still wait for their check (meta.PARKED), so asking
    # whether any waits reads no table
    (
        "tests_parked",
        "CREATE INDEX IF NOT EXISTS tests_parked ON test_runs (hidden) WHERE hidden = 2",
    ),
    ("work_parked", "CREATE INDEX IF NOT EXISTS work_parked ON work (hidden) WHERE hidden = 2"),
    # and those whose transcript was gone or off (meta.AWAY), to look for one that is back
    (
        "tests_away",
        "CREATE INDEX IF NOT EXISTS tests_away ON test_runs (source) WHERE hidden = 3",
    ),
    ("work_away", "CREATE INDEX IF NOT EXISTS work_away ON work (session) WHERE hidden = 3"),
)


TRIGGERS_10 = (
    # the folders inventory: every writer of a folder, present and future, fills it in the same
    # statement no insert triggers on event_rows, work, test_runs or actions: every product writer
    # stamps its rows itself (Stamp, next_seq), enforced by tests/test_single_writer.py
    *[
        f"CREATE TRIGGER IF NOT EXISTS {table}_folders_up AFTER UPDATE OF cwd ON {table} BEGIN "
        f"INSERT OR IGNORE INTO folders VALUES (NEW.cwd); END"
        for table in ("event_rows", "work", "test_runs")
    ],
    "CREATE TRIGGER IF NOT EXISTS sources_folders_in AFTER INSERT ON sources BEGIN INSERT OR "
    "IGNORE INTO folders VALUES (NEW.current_cwd); "
    "INSERT OR IGNORE INTO folders VALUES (NEW.folder); END",
    "CREATE TRIGGER IF NOT EXISTS sources_folders_up AFTER UPDATE OF current_cwd, folder ON "
    "sources BEGIN INSERT OR IGNORE INTO folders VALUES (NEW.current_cwd); "
    "INSERT OR IGNORE INTO folders VALUES (NEW.folder); END",
    f"CREATE TRIGGER IF NOT EXISTS test_runs_changed AFTER UPDATE OF project, session, ref, "
    f"event_ref, at, command, result, source, hidden, cwd, root ON test_runs WHEN OLD.project IS "
    f"NOT NEW.project OR OLD.session IS NOT NEW.session OR OLD.ref IS NOT NEW.ref OR OLD.event_ref "
    f"IS NOT NEW.event_ref OR OLD.at IS NOT NEW.at OR OLD.command IS NOT NEW.command OR OLD.result "
    f"IS NOT NEW.result OR OLD.source IS NOT NEW.source OR OLD.hidden IS NOT NEW.hidden OR OLD.cwd "
    f"IS NOT NEW.cwd OR OLD.root IS NOT NEW.root BEGIN {STAMP}"
    "UPDATE test_runs SET changed_seq = (SELECT value FROM meta WHERE key = 'seq') WHERE rowid = "
    "NEW.rowid; END",
    # a source's read error becomes a diagnostic when it is set, with the provenance it has then and
    # keeps: the source's folder and the folders its session ran in (events and file changes). One
    # problem per (source, error text); an unchanged error assigned again changes nothing, and the
    # problem goes when the error is cleared.
    *[
        f"CREATE TRIGGER IF NOT EXISTS sources_unreadable_{name} AFTER {when} ON sources WHEN "
        f"NEW.error != '' BEGIN {STAMP}"
        "INSERT OR IGNORE INTO problems (session, event_ref, kind, detail, at, seq, src_path, cwd, "
        "prov) "
        "VALUES (NEW.session, '', 'unreadable', NEW.path || '|' || NEW.error, NEW.read_at, (SELECT "
        "value FROM meta WHERE key = 'seq'), NEW.path, '', 1); "
        "INSERT INTO problem_folders SELECT p.id, f.cwd FROM problems p JOIN (SELECT "
        "NEW.current_cwd AS cwd UNION SELECT cwd FROM event_rows WHERE session = NEW.session "
        "UNION SELECT cwd FROM work WHERE session = NEW.session) f WHERE p.session = NEW.session "
        "AND p.event_ref = '' AND p.kind = 'unreadable' "
        "AND p.detail = NEW.path || '|' || NEW.error AND NOT EXISTS (SELECT 1 FROM problem_folders "
        "g WHERE g.problem = p.id); END"
        for name, when in (("in", "INSERT"), ("up", "UPDATE OF error"))
    ],
    "CREATE TRIGGER IF NOT EXISTS sources_unreadable_clear AFTER UPDATE OF error ON sources WHEN "
    "NEW.error = '' BEGIN "
    "DELETE FROM problem_folders WHERE problem IN (SELECT id FROM problems WHERE kind = "
    "'unreadable' AND src_path = NEW.path); "
    "DELETE FROM problems WHERE kind = 'unreadable' AND src_path = NEW.path; END",
    # the ignore generation moves only when a user command changes the ignore list
    "CREATE TRIGGER IF NOT EXISTS ignored_generation_in AFTER INSERT ON ignored BEGIN UPDATE meta "
    "SET value = value + 1 WHERE key = 'ignore_generation'; END",
    "CREATE TRIGGER IF NOT EXISTS ignored_generation_out AFTER DELETE ON ignored BEGIN UPDATE "
    "meta SET value = value + 1 WHERE key = 'ignore_generation'; END",
)


# sources where a line was left out for scope, to read again when it widens
SKIPS = "CREATE TABLE IF NOT EXISTS scope_skips (path TEXT PRIMARY KEY)"


AGENT_TABLES = (
    "CREATE TABLE IF NOT EXISTS agent_runs (run_id TEXT PRIMARY KEY, tool TEXT NOT NULL, "
    "session TEXT NOT NULL, "
    "agent_id TEXT NOT NULL DEFAULT '', parent_run TEXT NOT NULL DEFAULT '', "
    "spawn_ref TEXT NOT NULL DEFAULT '', event_ref TEXT NOT NULL DEFAULT '', "
    "kind TEXT NOT NULL, type TEXT NOT NULL DEFAULT '', depth INTEGER NOT NULL DEFAULT 0, "
    "task TEXT NOT NULL DEFAULT '', project TEXT NOT NULL DEFAULT '', "
    "cwd TEXT NOT NULL DEFAULT '', worktree TEXT NOT NULL DEFAULT '', "
    "hidden INTEGER NOT NULL DEFAULT 0, outside_children INTEGER NOT NULL DEFAULT 0, "
    "started_at TEXT NOT NULL DEFAULT '', ended_at TEXT NOT NULL DEFAULT '', "
    "last_at TEXT NOT NULL DEFAULT '', duration_ms INTEGER, tokens INTEGER, "
    "token_source TEXT NOT NULL DEFAULT '', finished INTEGER NOT NULL DEFAULT 0, "
    "stopped_by_user INTEGER NOT NULL DEFAULT 0, result_status TEXT NOT NULL DEFAULT '', "
    "result_error INTEGER NOT NULL DEFAULT 0, meta_stamp TEXT NOT NULL DEFAULT '')",
    "CREATE TABLE IF NOT EXISTS agent_edits (run_id TEXT NOT NULL, path TEXT NOT NULL, "
    "outside INTEGER NOT NULL, "
    "call_id TEXT NOT NULL, result_state TEXT NOT NULL, event_ref TEXT NOT NULL, "
    "at TEXT NOT NULL, byte INTEGER NOT NULL, PRIMARY KEY (run_id, call_id))",
    "CREATE TABLE IF NOT EXISTS agent_commits (run_id TEXT NOT NULL, sha TEXT NOT NULL, "
    "event_ref TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY (run_id, sha))",
    "CREATE TABLE IF NOT EXISTS agent_replay (path TEXT PRIMARY KEY, size INTEGER NOT NULL, "
    "started INTEGER NOT NULL DEFAULT 0)",
    "CREATE TABLE IF NOT EXISTS agent_cursors (path TEXT PRIMARY KEY, inode INTEGER NOT NULL, "
    "read_to INTEGER NOT NULL, root TEXT NOT NULL DEFAULT '', here TEXT NOT NULL DEFAULT '', "
    "head TEXT NOT NULL DEFAULT '', "
    "seen_mtime INTEGER NOT NULL DEFAULT 0)",
    "CREATE TABLE IF NOT EXISTS agent_pending (run_id TEXT NOT NULL, call_id TEXT NOT NULL, "
    "event_ref TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY (run_id, call_id))",
)

NEW_COLUMNS_12 = (
    ("test_runs", "agent", "TEXT NOT NULL DEFAULT ''"),
    ("pending_tests", "agent", "TEXT NOT NULL DEFAULT ''"),
)

NEW_COLUMNS_13 = (("test_runs", "failed_tests", "TEXT"),)

NEW_COLUMNS_14 = (
    ("agent_runs", "active_ms", "INTEGER"),
    ("agent_runs", "turn_at", "TEXT NOT NULL DEFAULT ''"),
    ("agent_runs", "turn_last", "TEXT NOT NULL DEFAULT ''"),
)

AGENT_INDEXES = (
    "CREATE INDEX IF NOT EXISTS agent_runs_time ON agent_runs (project, last_at)",
    "CREATE INDEX IF NOT EXISTS agent_runs_spawn ON agent_runs (session, spawn_ref)",
    "CREATE INDEX IF NOT EXISTS agent_edits_event ON agent_edits (event_ref)",
)


# What came from another machine's bundle, kept apart from what this machine read. `peer_notes` says
# where each imported note came from (a claim: anyone with the bundle's passphrase can write one),
# and holds the text only of a rule that is still a suggestion. `peer_todos` says which imported
# to-do ID came from which device, so an ID two devices happened to pick is never merged. Neither
# is derived, so a rebuild keeps both. Made at schema 17: 16 belongs to the wide note ID branch.
# `event_ref` is the message the note was written in, so erasing any note of a message reaches a
# suggestion from the same message. `erased_messages` holds every message an erase scrubbed, whether
# or not this store held it, so a note of that message that arrives later, from any bundle in any
# order, is refused by `states.message_erased`, the one gate.
PEER_TABLES = (
    "CREATE TABLE IF NOT EXISTS peer_notes (key TEXT PRIMARY KEY, ref TEXT NOT NULL, "
    "project TEXT NOT NULL, named TEXT NOT NULL DEFAULT '', type TEXT NOT NULL, "
    "text TEXT NOT NULL DEFAULT '', target TEXT NOT NULL DEFAULT '', "
    "target_key TEXT NOT NULL DEFAULT '', at TEXT NOT NULL, origin_device TEXT NOT NULL, "
    "origin_tool TEXT NOT NULL, origin_session TEXT NOT NULL, received_at TEXT NOT NULL, "
    "state TEXT NOT NULL CHECK (state IN ('stored', 'suggested', 'accepted')), "
    "event_ref TEXT NOT NULL, accepted_ref TEXT NOT NULL DEFAULT '', "
    "via_device TEXT NOT NULL DEFAULT '')",
    "CREATE INDEX IF NOT EXISTS peer_notes_ref ON peer_notes (ref)",
    "CREATE INDEX IF NOT EXISTS peer_notes_event ON peer_notes (event_ref)",
    "CREATE TABLE IF NOT EXISTS peer_todos (id TEXT PRIMARY KEY, origin_device TEXT NOT NULL, "
    "received_at TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS erased_messages (event_ref TEXT PRIMARY KEY)",
    # which local project a file's source project is: `link` is the device that made the file and
    # that device's own ID for the project, joined by a slash, and `project` is the one here. Set
    # once, by the person's `--project`, and never guessed from a git remote or a name.
    "CREATE TABLE IF NOT EXISTS project_links (link TEXT PRIMARY KEY, project TEXT NOT NULL)",
    # where an erase that a bundle brought for a note this store never held was written, so the
    # tombstone is forwarded in this store's own export (a store only passes on what it holds)
    "CREATE TABLE IF NOT EXISTS erased_notes (key TEXT PRIMARY KEY, ref TEXT NOT NULL, "
    "event_ref TEXT NOT NULL, position INTEGER NOT NULL, project TEXT NOT NULL, "
    "hlc_ms INTEGER NOT NULL, origin_device TEXT NOT NULL, origin_tool TEXT NOT NULL, "
    "origin_session TEXT NOT NULL)",
)


# The to-do list, kept by commands only. touched_at moves on every change, so an item untouched for
# 14 days can be told from one that is still being worked on. done_at is empty while an item
# is open.
TODO_TABLES = (
    "CREATE TABLE IF NOT EXISTS todos (id TEXT PRIMARY KEY, project TEXT NOT NULL, "
    "text TEXT NOT NULL, who TEXT NOT NULL, added_at TEXT NOT NULL, touched_at TEXT NOT NULL, "
    "done_at TEXT)",
    "CREATE INDEX IF NOT EXISTS todos_project ON todos (project, done_at)",
)


# Local gate evidence survives rebuilds and is never part of a sync bundle.
GATE_TABLES = (
    "CREATE TABLE IF NOT EXISTS gate_events (id INTEGER PRIMARY KEY AUTOINCREMENT, "
    "project TEXT NOT NULL, branch TEXT NOT NULL, gate TEXT NOT NULL, state TEXT NOT NULL, "
    "sha TEXT NOT NULL, link TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', "
    "at TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS gate_events_change ON gate_events (project, branch, id)",
)
