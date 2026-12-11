"""Synthetic authorized repositories and transcript batches for T06-03."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import json
import subprocess
from pathlib import Path
from unittest import mock

import codexfake as cf
import fake
from readlib import Case


class AttributionCase(Case):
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
            self.fake.ai(*args, uuid=f"r{self.reply_n}")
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
            self.reply_n += 1
            data = cf.agent_item(args[0], f"r{self.reply_n}", "final_answer")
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
