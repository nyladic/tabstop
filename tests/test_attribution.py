"""T06-03 ordered attribution, tag grammar, identities and atomic settlement."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import json
import subprocess
from unittest import mock

from attribution_cases import CASES
from attributionlib import AttributionCase
from readlib import NOW, new


@new
class Attribution(AttributionCase):
    def pid(self, alias):
        return self.E.projects.project_id(self.paths[alias])

    def assoc(self):
        result = {}
        for ref, event, position, state, cross in self.rows(
            "SELECT n.ref, n.event_ref, n.position, a.state, a.cross_project "
            "FROM note_rows n JOIN note_attribution a USING (session, event_ref, position) "
            "WHERE n.session = ? ORDER BY n.position",
            (self.sid,),
        ):
            projects = self.rows(
                "SELECT project, provenance FROM note_projects "
                "WHERE session = ? AND event_ref = ? AND position = ?",
                (self.sid, event, position),
            )
            result[ref] = {
                "state": state,
                "cross": cross,
                "projects": sorted(
                    [self.aliases.get(p, "unregistered"), provenance] for p, provenance in projects
                ),
            }
        return result

    def problems(self):
        return [
            list(row)
            for row in self.rows(
                "SELECT kind, detail FROM problems WHERE session = ? ORDER BY kind, detail",
                (self.sid,),
            )
        ]

    def card(self, alias):
        text = self.E.render_card.card(self.db, self.pid(alias), NOW)
        ctx = self.E.core_readctx.ReadContext(self.db, now=NOW)
        try:
            snapshot = self.E.render_card.card(self.db, self.pid(alias), NOW, ctx=ctx)
        finally:
            ctx.close()
        self.assertEqual(snapshot, text)
        refs = {
            ref for (ref,) in self.rows("SELECT ref FROM note_rows WHERE session = ?", (self.sid,))
        }
        return [
            [
                ref,
                sorted(label for label in ("cross-project", "fallback", "legacy") if label in line),
            ]
            for line in text.splitlines()
            for ref in refs
            if ref in line
        ]

    def expected_ref(self, event):
        return self.E.notes.note_ref(
            "state", ("cx:" if self.source == "codex" else "") + event, 0, "now"
        )

    def expected_cards(self, cards):
        for alias, expected in cards.items():
            with self.subTest(card=alias):
                wanted = [
                    [self.expected_ref(token.split("_")[1]), labels] for token, labels in expected
                ]
                self.assertEqual(self.card(alias), wanted)

    def reset_cursor(self):
        self.db.execute(
            "UPDATE sources SET read_to = 0, seen_size = 0 WHERE session = ?", (self.sid,)
        )

    def prepare_case(self, number, args):
        if args.get("setup") == "dup":
            for parent in ("a", "b"):
                path = self.dir / "work" / parent / "app"
                path.mkdir(parents=True)
                subprocess.run(["git", "init", "-q", str(path)], check=True)
                self.E.store_scope.add_scope(self.db, str(path))
                self.db.execute(
                    "INSERT INTO project_paths VALUES (?, ?)",
                    (str(path), self.E.projects.project_id(str(path))),
                )
        self.begin(number, {**args, "source": args.get("source", "claude")})
        if args.get("start_alias") == "unregistered":
            start = self.dir / "elsewhere"
            start.mkdir()
            # The managed scratch root has a .git boundary. Block ancestor ownership here.
            (start / ".git").write_text("gitdir: missing\n")
            self.fake.cwd = str(start)
            self.E.store_scope.add_scope(self.db, str(start))
        # Tags name registered projects, even when they have not yet hosted a session.
        for alias in ("cedar", "birch", "tabstop"):
            self.db.execute(
                "INSERT OR IGNORE INTO project_paths VALUES (?, ?)",
                (self.paths[alias], self.pid(alias)),
            )

    def test_ordered_rules_and_cards(self):
        for ident, args in CASES:
            number = int(ident[-2:])
            if 20 <= number <= 30:
                continue
            with self.subTest(ident):
                for table in (
                    "sources",
                    "event_rows",
                    "note_rows",
                    "problems",
                    "turn_evidence",
                    "attribution_turns",
                    "work",
                ):
                    self.db.execute(f"DELETE FROM {table}")
                self.prepare_case(number, args)
                for record in args["transcript"]:
                    expanded = [
                        v.replace("PROJECT_ID_BIRCH", self.pid("birch"))
                        if isinstance(v, str)
                        else v
                        for v in record
                    ]
                    self.append(expanded)
                self.ingest()
                if "expected_assoc" in args:
                    ref = self.expected_ref("r1")
                    self.assertEqual(self.assoc(), {ref: args["expected_assoc"]})
                self.expected_cards(args.get("expected_cards", {}))
                if "expected_evidence" in args:
                    self.assertEqual(self.evidence(), args["expected_evidence"])
                if "expected_problems" in args:
                    self.assertEqual(self.problems(), args["expected_problems"])
                if number in (4, 5):
                    self.assertEqual(
                        [value["projects"] for value in self.assoc().values()],
                        [[["birch", "path"]], [["tabstop", "path"]]],
                    )
                # Each row is a separate synthetic store so identical fixed refs cannot collide.
                for table in (
                    "sources",
                    "event_rows",
                    "note_rows",
                    "problems",
                    "turn_evidence",
                    "attribution_turns",
                    "work",
                ):
                    self.db.execute(f"DELETE FROM {table}")

    def test_tag_grammar(self):
        for ident, args in CASES:
            if not 20 <= int(ident[-2:]) <= 30:
                continue
            with self.subTest(ident):
                notes, problems = self.E.notes.parse_reply(args["line"], "r1")
                if int(ident[-2:]) == 30:
                    self.assertEqual(
                        {
                            "notes": len(notes),
                            "problems": [[p.kind, p.detail] for p in problems],
                            "final_block_starts_at": self.E.notes.block_start(
                                args["line"].splitlines(), self.E.notes.ATTEMPT
                            ),
                        },
                        args["expected"],
                    )
                else:
                    self.assertEqual(
                        {
                            "kind": notes[0].type if notes else None,
                            "aliases": notes[0].project.split(",")
                            if notes and notes[0].project
                            else [],
                            "problem": problems[0].kind if problems else None,
                        },
                        args["expected"],
                    )

    def test_compatibility_and_malformed_attempts(self):
        rows = [
            ("old-list", "tabstop[birch,tabstop] now: Works", ["birch,tabstop"], []),
            ("both", "tabstop[birch] now [tabstop]: Works", [], ["tag-malformed"]),
            ("old-empty", "tabstop[] now: Works", [], ["tag-malformed"]),
            ("old-open", "tabstop[birch now: Works", [], ["tag-malformed"]),
            ("old-space", "tabstop[birch, tabstop] now: Works", [], ["tag-malformed"]),
            ("space-colon", "tabstop now [birch] : Works", [], ["tag-malformed"]),
            ("double-space", "tabstop now  [birch]: Works", [], ["tag-malformed"]),
            ("fenced", "```\ntabstop now [birch]: Works", [], []),
            ("not-final", "tabstop now [birch]: Works\nMore prose", [], ["not-at-end"]),
            ("retired", "tabstop[birch] todo: Old task", ["birch"], []),
        ]
        for ident, line, projects, errors in rows:
            with self.subTest(ident):
                notes, problems = self.E.notes.parse_reply(line, "r1")
                self.assertEqual([n.project for n in notes], projects)
                self.assertEqual([p.kind for p in problems], errors)

    def test_note_id_and_text_stability(self):
        target = self.E.notes.note_ref("state", "earlier", 0, "now")
        for spelling in ("", " [birch]", " [birch,tabstop]"):
            with self.subTest(spelling):
                lines = [
                    f"tabstop now{spelling}: Billing works, was: {target}",
                    f"tabstop decided{spelling}: Keep SQLite",
                    f"tabstop rule{spelling}: Validate exports",
                ]
                notes, problems = self.E.notes.parse_reply("\n".join(lines), "r1")
                self.assertEqual([(p.kind, p.detail) for p in problems], [])
                self.assertEqual(
                    [(n.ref, n.position, n.text, n.target) for n in notes],
                    [
                        (
                            self.E.notes.note_ref("state", "r1", 0, "now"),
                            0,
                            "Billing works",
                            target,
                        ),
                        (self.E.notes.note_ref("decided", "r1", 1), 1, "Keep SQLite", ""),
                        (self.E.notes.note_ref("rule", "r1", 2), 2, "Validate exports", ""),
                    ],
                )

    def test_split_settlement_reread_and_erase(self):
        self.prepare_case(36, {})
        batches = [
            [("U", "t1"), ("ASSIST", "tabstop now: Billing export works")],
            [
                ("TOOL", "e", "Edit", {"file_path": "{birch}/billing/export.py"}),
                ("RESULT", "e", "ok", False),
            ],
            [("U", "next")],
        ]
        for i, batch in enumerate(batches):
            for record in batch:
                self.append(record)
            self.ingest()
            self.counts(
                {
                    **dict.fromkeys(
                        ("note_rows", "note_projects", "note_attribution", "note_turns"), 1
                    ),
                    "turn_evidence": int(i > 0),
                    "attribution_turns": 1 + int(i == 2),
                }
            )
            # filed by the start folder until the turn touches a file, then by that
            shown = [["birch", "path"]] if i else [["cedar", "start_folder"]]
            self.assertEqual([one["projects"] for one in self.assoc().values()], [shown])
        ref = self.E.notes.note_ref("state", "r1", 0, "now")
        expected = {ref: {"state": "resolved", "cross": 0, "projects": [["birch", "path"]]}}
        self.assertEqual(self.assoc(), expected)
        for _ in range(3):
            self.reset_cursor()
            self.ingest()
            self.assertEqual(self.assoc(), expected)
            self.counts({"note_turns": 1, "note_rows": 1})
        self.E.store_actions.erase(self.db, ref, NOW)
        self.reset_cursor()
        self.ingest()
        self.counts({"note_projects": 0, "note_attribution": 0, "note_turns": 0})
        self.assertEqual(
            self.rows("SELECT text FROM note_rows WHERE session = ?", (self.sid,)), [("",)]
        )
        self.assertEqual(self.card("birch"), [])
        self.assertEqual(self.card("cedar"), [])

    def test_note_turn_bytes_and_transaction(self):
        for source in ("claude", "codex"):
            with self.subTest(source):
                self.prepare_case(38 if source == "claude" else 39, {"source": source})
                user, reply = ("U", "ASSIST") if source == "claude" else ("CX_USER", "CX_AGENT")
                self.append((user, "t1 é😀"))
                # Write real UTF-8 so byte and character offsets differ.
                records = [json.loads(line) for line in self.path.read_text().splitlines()]
                self.path.write_text(
                    "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records)
                )
                self.append((reply, "tabstop now: Billing works"))
                self.ingest()
                self.counts({"note_rows": 1})
                self.append((user, "t2"))
                second = self.offsets[1]
                self.append((reply, "tabstop decided: Keep SQLite"))
                self.append((user, "t3"))
                self.db.execute(
                    "CREATE TEMP TRIGGER fail_mapping BEFORE INSERT ON note_turns "
                    "BEGIN SELECT RAISE(ABORT, 'mapping failure'); END"
                )
                self.E.store_reader.read_file(self.db, self.path)
                self.counts({"note_rows": 1, "note_projects": 1, "attribution_turns": 1})
                self.db.execute("DROP TRIGGER fail_mapping")
                self.ingest()
                expected = [("r1", self.offsets[0]), ("r2", second)]
                actual = self.rows(
                    "SELECT event_ref, turn FROM note_turns WHERE session = ? ORDER BY turn",
                    (self.sid,),
                )
                if source == "codex":
                    # Codex event identity is source-qualified, the note ID uses that same identity.
                    self.assertEqual([turn for _, turn in actual], [self.offsets[0], second])
                else:
                    self.assertEqual(actual, expected)
                self.reset_cursor()
                self.ingest()
                self.assertEqual(
                    self.rows(
                        "SELECT event_ref, turn FROM note_turns WHERE session = ? ORDER BY turn",
                        (self.sid,),
                    ),
                    actual,
                )

    def test_legacy_reread_keeps_association_without_mapping(self):
        self.prepare_case(41, {})
        self.append(("U", "fix"))
        self.append(("TOOL", "e", "Read", {"file_path": "{birch}/README.md"}))
        self.append(("ASSIST", "tabstop now: Billing works"))
        self.append(("U", "next"))
        # Seed through the existing pre-attribution writer, as a schema 17 note upgraded to 18.
        with mock.patch.object(self.E.store_evidence, "store"):
            self.ingest()
        before = self.assoc()
        self.assertEqual(
            list(before.values()),
            [{"state": "legacy", "cross": 0, "projects": [["cedar", "legacy"]]}],
        )
        self.reset_cursor()
        self.ingest()
        self.assertEqual(self.assoc(), before)
        self.counts({"note_turns": 0})

    def test_worktrees_deduplicate_projects(self):
        self.prepare_case(43, {})
        root = self.paths["tabstop"]
        subprocess.run(["git", "-C", root, "add", "."], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                root,
                "-c",
                "user.name=T",
                "-c",
                "user.email=t@example.invalid",
                "commit",
                "-qm",
                "init",
            ],
            check=True,
        )
        self.append(("U", "fix"))
        for i in (1, 2):
            path = self.dir / "work" / f"tabstop-w{i}"
            subprocess.run(
                ["git", "-C", root, "worktree", "add", "-q", "-b", f"w{i}", str(path)], check=True
            )
            self.append(("TOOL", f"e{i}", "Edit", {"file_path": str(path / "src/core.py")}))
        self.append(("ASSIST", "tabstop now: Shared checks pass"))
        self.append(("U", "next"))
        self.ingest()
        self.assertEqual(
            list(self.assoc().values()),
            [{"state": "resolved", "cross": 0, "projects": [["tabstop", "path"]]}],
        )
        self.counts({"note_projects": 1, "turn_evidence": 2})
        self.assertEqual(
            self.rows(
                "SELECT start_project, state FROM attribution_turns WHERE session = ?", (self.sid,)
            ),
            [(self.pid("cedar"), "settled"), (self.pid("cedar"), "pending")],
        )
