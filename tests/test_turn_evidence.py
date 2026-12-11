"""T06-01 capture and storage, through the admitted transcript readers."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import hashlib
import json
import subprocess
from pathlib import Path
from unittest import mock

import codexfake as cf
import fake
from readlib import Case, new
from turn_evidence_cases import CASES


@new
class TurnEvidence(Case):
    def setUp(self):
        with mock.patch.object(fake, "READ_EVERYTHING", False):
            super().setUp()
        env = mock.patch.dict(
            "os.environ", {"TABSTOP_DB": str(self.db_path), "HOME": str(self.dir)}
        )
        env.start()
        self.addCleanup(env.stop)
        self.paths = {"S": str(self.dir)}
        self.aliases = {}
        for alias, files in {
            "cedar": ["main.go", "notes/a.txt", "billing/export.py"],
            "birch": ["README.md", "billing/export.py", "billing/pkg/util.py"],
            "tabstop": ["src/core.py"],
        }.items():
            root = self.dir / "work" / alias
            root.mkdir(parents=True)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            for name in files:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(name + "\n")
            self.paths[alias] = str(root)
            self.aliases[self.E.projects.project_id(str(root))] = alias
            self.E.store_scope.add_scope(self.db, str(root))
        self.cxhome = cf.make_home(self.dir)
        self.E.ingest_codex.register_home(self.db, str(self.cxhome))

    def rows(self, statement, args=()):
        return [tuple(row) for row in self.db.execute(statement, args)]

    def expand(self, value):
        if isinstance(value, str):
            for name, path in self.paths.items():
                value = value.replace("{" + name + "}", path)
            return value
        if isinstance(value, (list, tuple)):
            return [self.expand(v) for v in value]
        if isinstance(value, dict):
            return {self.expand(k): self.expand(v) for k, v in value.items()}
        return value

    def begin(self, number, args):
        source = args.get("source", "codex" if number in (10, 40) else "claude")
        self.source = source
        self.n = self.reply_n = 0
        self.offsets = []
        self.cwd = self.expand(args.get("entry_cwd", "{cedar}"))
        if source == "claude":
            self.sid = f"s{number}"
            self.fake = self.session(self.sid, self.paths["cedar"])
            self.path = self.fake.path
        else:
            self.path = cf.session(
                self.cxhome, number, self.paths["cedar"], [cf.context(self.paths["cedar"])]
            )
            self.sid = self.E.ingest_codex.admission_for(self.db, self.path).session

    def append(self, record):
        name, *args = self.expand(record)
        self.n += 1
        if name in ("U", "CX_USER"):
            self.offsets.append(self.path.stat().st_size if self.path.exists() else 0)
        if name.startswith("CX_"):
            self.append_codex(name, args)
            return
        if name == "U":
            self.fake.typed(*args)
        elif name == "ASSIST":
            self.reply_n += 1
            self.fake.ai(*args, uuid=f"{self.sid}-r{self.reply_n}")
        else:
            if name == "TOOL":
                ident, tool, inputs = args
                block = {"type": "tool_use", "id": ident, "name": tool, "input": inputs}
                role = "assistant"
            else:
                ident, text, error = args
                block = {
                    "type": "tool_result",
                    "tool_use_id": ident,
                    "content": text,
                    "is_error": error,
                }
                role = "user"
            entry = {"type": role, "message": {"role": role, "content": [block]}}
            if self.cwd is not None:
                entry["cwd"] = self.cwd
            self.fake._append(entry)
            if self.cwd is None:
                lines = self.path.read_text().splitlines()
                last = json.loads(lines[-1])
                last.pop("cwd")
                lines[-1] = json.dumps(last)
                self.path.write_text("\n".join(lines) + "\n")

    def append_codex(self, name, args):
        if name == "CX_USER":
            data = cf.user_item(args[0], f"u{self.n}")
        elif name == "CX_AGENT":
            data = cf.agent_item(args[0], f"r{self.n}", "final_answer")
        elif name == "CX_DONE":
            data = cf.task_complete(1000)
        else:
            shape, *values = args
            ident = f"call{self.n}"
            if name == "CX_CMD":
                argv, cwd, code = values
                payload = {
                    "type": "exec_command_end",
                    "call_id": ident,
                    "command": argv,
                    "cwd": cwd,
                    "exit_code": code,
                    "status": "completed" if code == 0 else "failed",
                    "source": "agent",
                    "aggregated_output": "",
                }
                item_type = "CommandExecution"
                if shape == "item" and cwd:
                    payload["cwd"] = "file://" + cwd
            else:
                changes, ok = values
                payload = {
                    "type": "patch_apply_end",
                    "call_id": ident,
                    "success": ok,
                    "changes": {p: {"type": k} for p, k in changes.items()},
                    "status": "completed" if ok else "failed",
                }
                item_type = "FileChange"
            if shape == "item":
                payload = {
                    "type": "item_completed",
                    "item": {**payload, "type": item_type, "id": ident},
                }
            data = cf.line("event_msg", payload)
        cf.append(self.path, data)

    def ingest(self):
        self.E.store_reader.read_file(self.db, self.path)
        errors = self.rows("SELECT error FROM sources WHERE session = ?", (self.sid,))
        self.assertEqual(errors, [("",)])

    def evidence(self):
        rows = self.rows(
            "SELECT kind, project, worktree_root FROM turn_evidence WHERE session = ? AND turn = ?",
            (self.sid, self.offsets[0]),
        )
        return sorted(
            [kind, self.aliases[project], Path(root).name] for kind, project, root in rows
        )

    def counts(self, expected):
        for table, count in expected.items():
            self.assertEqual(
                self.rows(f"SELECT COUNT(*) FROM {table} WHERE session = ?", (self.sid,))[0][0],
                count,
                table,
            )

    def run_case(self, ident, args):
        number = int(ident[-2:])
        self.begin(number, args)
        batches = args.get("batches", [args.get("transcript", [])])
        for index, batch in enumerate(batches):
            for record in batch:
                self.append(record)
            with (
                mock.patch("subprocess.Popen", side_effect=AssertionError("evidence spawned")),
                mock.patch("os.system", side_effect=AssertionError("evidence executed")),
            ):
                self.ingest()
            if "expected_after_each_read" in args:
                self.counts(args["expected_after_each_read"][index])
        expected = args.get("expected", args.get("expected_evidence", args.get("expected_final")))
        if expected is not None:
            self.assertEqual(self.evidence(), sorted(expected))
        if "expected_rows" in args:
            self.counts(args["expected_rows"])
            before = self.rows("SELECT * FROM turn_evidence WHERE session = ?", (self.sid,))
            for _ in range(args["reads"]):
                self.ingest()
            self.db.execute(
                "UPDATE sources SET read_to = 0, seen_size = 0 WHERE session = ?", (self.sid,)
            )
            self.ingest()
            self.counts(args["expected_rows"])
            self.assertEqual(
                self.rows("SELECT * FROM turn_evidence WHERE session = ?", (self.sid,)), before
            )
        if number == 34:
            self.assertNotIn("unregistered.txt", str(self.rows("SELECT * FROM turn_evidence")))
        if number == 41:
            self.assertFalse((self.dir / "pwned").exists())

    def test_turn_evidence(self):
        for ident, args in CASES:
            if int(ident[-2:]) <= 34:
                with self.subTest(ident):
                    self.run_case(ident, args)

    def test_split_batches(self):
        for ident, args in CASES:
            if 37 <= int(ident[-2:]) <= 40:
                with self.subTest(ident):
                    self.run_case(ident, args)

    def test_evidence_idempotent(self):
        for ident, args in CASES:
            if int(ident[-2:]) in (35, 36):
                with self.subTest(ident):
                    self.run_case(ident, args)

    def test_no_execution(self):
        for ident, args in CASES:
            if int(ident[-2:]) >= 41:
                with self.subTest(ident):
                    self.run_case(ident, args)

    def test_key_and_note_turn_bytes(self):
        self.begin(50, {})
        for record in [
            ("U", "café"),
            ("TOOL", "edit", "Edit", {"file_path": "{birch}/README.md"}),
            ("RESULT", "edit", "ok", False),
            ("ASSIST", "tabstop now: Billing works"),
            ("U", "next"),
        ]:
            self.append(record)
        self.ingest()
        key = hashlib.sha1(b"s50-2\x000\x00claude").hexdigest()
        self.assertEqual(
            self.rows("SELECT evidence_key FROM turn_evidence WHERE session = ?", (self.sid,)),
            [(key,)],
        )
        self.assertEqual(
            self.rows("SELECT turn FROM note_turns WHERE session = ?", (self.sid,)), [(0,)]
        )
        self.assertEqual(
            self.rows("SELECT state FROM note_attribution WHERE session = ?", (self.sid,)),
            [("resolved",)],
        )
        self.assertEqual(
            self.rows("SELECT project FROM note_projects WHERE session = ?", (self.sid,)),
            [(self.E.projects.project_id(self.paths["birch"]),)],
        )
        self.append(("ASSIST", "tabstop now: Second turn works"))
        self.append(("U", "third"))
        self.ingest()
        self.assertEqual(
            self.rows("SELECT turn FROM note_turns WHERE session = ? ORDER BY turn", (self.sid,)),
            [(0,), (self.offsets[1],)],
        )

    def test_stop_settles_unchanged_pending_file(self):
        self.begin(51, {})
        self.append(("U", "fix"))
        self.append(("TOOL", "a", "Edit", {"file_path": "{birch}/README.md"}))
        self.append(("RESULT", "a", "ok", False))
        self.append(("ASSIST", "tabstop now: Billing works"))
        self.ingest()
        self.counts({"note_rows": 1, "turn_evidence": 1})
        state = "SELECT state FROM attribution_turns WHERE session = ?"
        self.assertEqual(self.rows(state, (self.sid,)), [("pending",)])
        self.E.hooks_catchup.stop(
            json.dumps(
                {
                    "session_id": self.sid,
                    "transcript_path": str(self.path),
                    "cwd": self.paths["cedar"],
                }
            )
        )
        self.counts({"note_rows": 1, "turn_evidence": 1, "note_turns": 1})
        self.assertEqual(self.rows(state, (self.sid,)), [("settled",)])

    def test_the_turn_under_way_shows_at_once(self):
        """A check the agent runs in the same turn as its edit must see it."""
        self.begin(57, {})
        self.append(("U", "fix"))
        self.append(("TOOL", "a", "Edit", {"file_path": "{cedar}/main.go"}))
        self.append(("RESULT", "a", "ok", False))
        self.ingest()
        self.counts({"work": 1, "event_rows": 1})

    def test_the_turn_under_way_waits_while_a_folder_is_ignored(self):
        self.E.store_scope.ignore(self.db, self.paths["tabstop"])
        self.begin(58, {})
        self.append(("U", "fix"))
        self.append(("ASSIST", "tabstop now: Billing works"))
        self.ingest()
        self.counts({"note_rows": 0, "event_rows": 0, "attribution_turns": 0})
        self.append(("U", "next"))
        self.ingest()
        self.counts({"note_rows": 1, "attribution_turns": 1})

    def test_late_result_upgrades_same_key_without_downgrade(self):
        self.begin(52, {})
        self.append(("U", "fix"))
        self.append(("TOOL", "a", "Edit", {"file_path": "{birch}/README.md"}))
        self.append(("ASSIST", "tabstop now: Billing pending"))
        stop = json.dumps(
            {"session_id": self.sid, "transcript_path": str(self.path), "cwd": self.paths["cedar"]}
        )
        self.E.hooks_catchup.stop(stop)
        before = self.rows("SELECT evidence_key FROM turn_evidence WHERE session = ?", (self.sid,))
        self.assertEqual(self.evidence(), [["attempted_change", "birch", "birch"]])
        self.append(("RESULT", "a", "ok", False))
        self.ingest()
        self.assertEqual(self.evidence(), [["successful_change", "birch", "birch"]])
        self.append(("RESULT", "a", "error", True))
        self.ingest()
        self.assertEqual(self.evidence(), [["successful_change", "birch", "birch"]])
        self.assertEqual(
            self.rows("SELECT evidence_key FROM turn_evidence WHERE session = ?", (self.sid,)),
            before,
        )
        self.counts({"note_rows": 1, "note_turns": 1, "turn_evidence": 1})

    def test_note_mapping_failure_rolls_back_whole_batch(self):
        self.begin(53, {})
        for record in [
            ("U", "fix"),
            ("TOOL", "a", "Read", {"file_path": "{birch}/README.md"}),
            ("ASSIST", "tabstop now: Billing works"),
            ("U", "next"),
        ]:
            self.append(record)
        self.db.execute(
            "CREATE TEMP TRIGGER reject_mapping BEFORE INSERT ON note_turns "
            "BEGIN SELECT RAISE(ABORT, 'mapping failure'); END"
        )
        self.E.store_reader.read_file(self.db, self.path)
        self.counts({"note_rows": 0, "event_rows": 0, "turn_evidence": 0, "attribution_turns": 0})
        self.assertEqual(
            self.rows("SELECT read_to FROM sources WHERE session = ?", (self.sid,)), [(0,)]
        )
        self.db.execute("DROP TRIGGER reject_mapping")
        self.ingest()
        self.counts({"note_rows": 1, "note_turns": 1, "turn_evidence": 1})

    def test_small_batches_and_reopened_connection(self):
        self.begin(54, {})
        self.append(("U", "fix"))
        self.append(("TOOL", "a", "Edit", {"file_path": "{birch}/README.md"}))
        self.append(("ASSIST", "tabstop now: Billing works"))
        self.ingest()
        self.counts({"event_rows": 2, "turn_evidence": 1, "attribution_turns": 1})
        self.db.close()
        self.db = self.E.store_connection.connect(self.db_path)
        self.addCleanup(self.db.close)
        self.append(("RESULT", "a", "ok", False))
        self.append(("U", "next"))
        self.append(("TOOL", "b", "Read", {"file_path": "{tabstop}/src/core.py"}))
        self.append(("U", "third"))
        for _ in range(5):
            _, more = self.E.store_reader.read_batch(self.db, self.path, state={"limit": 1})
            if not more:
                break
        else:
            self.fail("turn boundary did not advance")
        self.assertEqual(self.evidence(), [["successful_change", "birch", "birch"]])
        self.counts({"note_rows": 1, "note_turns": 1, "turn_evidence": 2, "attribution_turns": 3})

    def test_structured_paths_and_results_do_not_cross_turns(self):
        self.begin(55, {})
        for record in [
            ("U", "fix"),
            ("TOOL", "a", "Edit", {"file_path": "{birch}/README.md"}),
            ("U", "next"),
            ("RESULT", "a", "ok", False),
            ("U", "third"),
        ]:
            self.append(record)
        self.ingest()
        self.assertEqual(self.evidence(), [["attempted_change", "birch", "birch"]])

    def test_unresolved_and_uncertain_counts_are_transient(self):
        self.begin(56, {})
        for record in [
            ("U", "fix"),
            ("TOOL", "a", "Bash", {"command": "cat $SECRET/file"}),
            ("RESULT", "a", "ok", False),
            ("U", "next"),
        ]:
            self.append(record)
        prepared = self.E.store_batch.prepare_batch(self.db, self.path, None, "full", None, {})
        self.assertEqual(prepared.evidence.turns[0].uncertain, 1)
        self.ingest()
        self.assertEqual(self.evidence(), [])
        self.assertNotIn("$SECRET", "\n".join(self.db.iterdump()))

    def test_malformed_envelopes_and_shell_comments_supply_no_evidence(self):
        self.begin(57, {})
        self.append(("U", "fix"))
        self.fake._append(
            {
                "type": "user",
                "message": {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "fake",
                            "name": "Edit",
                            "input": {"file_path": self.paths["birch"] + "/README.md"},
                        }
                    ],
                },
            }
        )
        self.append(("TOOL", "a", "Bash", {"command": "cat # {birch}/README.md"}))
        self.append(("RESULT", "a", "ok", False))
        self.append(("U", "next"))
        self.ingest()
        self.assertEqual(self.evidence(), [])

    def test_unresolved_paths_only_count_in_memory(self):
        self.begin(58, {})
        self.append(("U", "fix"))
        self.append(("TOOL", "a", "Read", {"file_path": "{S}/unregistered.txt"}))
        self.append(("U", "next"))
        prepared = self.E.store_batch.prepare_batch(self.db, self.path, None, "full", None, {})
        from readlib import NOW

        self.E.store_batch.commit_batch(self.db, self.path, prepared, NOW, None)
        self.assertEqual(prepared.evidence.unresolved, 1)
        self.assertNotIn("unregistered.txt", "\n".join(self.db.iterdump()))
