"""T06-02 exact resolution expectations from the frozen design.

The turn parser and note attribution are separate steps. These tests supply their structured
operands and existing associations at the store boundary, without inventing transcript parsing.
"""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import hashlib
import importlib
import os
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from readlib import Case, new
from tabstop.core import projects

# case id, operand, exact project alias, exact physical worktree root
CASES = (
    ("T06-02-C01", "tabstop-w1/src/core.py", "tabstop", "tabstop-w1"),
    ("T06-02-C02", "tabstop-clone/src/core.py", "tabstop-clone", "tabstop-clone"),
    ("T06-02-C03", "tabstop/src/core.py", "tabstop", "tabstop"),
    ("T06-02-C13", "tabstop-w2/src/core.py", "tabstop", "tabstop-w2"),
    ("T06-02-C14", "birch/vendor/lib/lib.go", "lib", "birch/vendor/lib"),
    ("T06-02-C15", "birch/billing/pkg/util.py", "birch", "birch"),
    ("T06-02-C16", "birch/sub/file.txt", "sub", "birch/sub"),
    ("T06-02-C17", "cedar/link/export.py", "birch", "birch"),
    ("T06-02-C18", "birch/billing/gone.py", "birch", "birch"),
    ("T06-02-C19", "birch/newdir/new.py", "birch", "birch"),
    ("T06-02-C21", "cedar/dead/x.py", None, None),
    ("T06-02-C22", "cedar/out/x.py", None, None),
)


class Fixture(Case):
    def setUp(self):
        super().setUp()
        env = mock.patch.dict("os.environ", {"TABSTOP_DB": str(self.db_path)})
        env.start()
        self.addCleanup(env.stop)
        self.work = self.dir / "work"
        self.work.mkdir()
        self.db.execute("DELETE FROM read_scope")
        self.paths = {}
        self.ids = {}
        for name in ("tabstop", "birch", "cedar"):
            self.repo(name)
        for name in ("tabstop-w1", "tabstop-w2"):
            self.git("-C", str(self.paths["tabstop"]), "worktree", "add", "-q", "../" + name)
            self.paths[name] = self.work / name
        self.git("clone", "-q", str(self.paths["tabstop"]), str(self.work / "tabstop-clone"))
        self.register("tabstop-clone", self.work / "tabstop-clone")

    def git(self, *args):
        subprocess.run(["git", *args], check=True, capture_output=True)

    def register(self, alias, path):
        self.paths[alias] = path
        self.ids[alias] = projects.project_id(str(path))
        self.db.execute("INSERT INTO project_paths VALUES (?, ?)", (str(path), self.ids[alias]))
        self.db.execute("INSERT OR IGNORE INTO read_scope VALUES (?, '')", (str(path),))

    def repo(self, name):
        path = self.work / name
        path.mkdir(parents=True)
        self.git("init", "-q", str(path))
        (path / "src").mkdir()
        (path / "src/core.py").write_text("pass\n")
        self.git("-C", str(path), "add", ".")
        self.git(
            "-C",
            str(path),
            "-c",
            "user.name=T",
            "-c",
            "user.email=t@example.invalid",
            "commit",
            "-qm",
            "init",
        )
        self.register(path.name, path)
        return path

    def resolution(self):
        return importlib.import_module("tabstop.store.resolution")

    def evidence(self):
        aliases = {value: key for key, value in self.ids.items()}
        return sorted(
            [
                row["kind"],
                aliases[row["project"]],
                str(Path(row["worktree_root"]).relative_to(self.work)),
            ]
            for row in self.db.execute("SELECT * FROM turn_evidence")
        )

    def remember(self, operand, key="edit-0"):
        return self.resolution().remember_evidence(
            self.db, "s1", 0, key, "successful_change", str(self.work / operand)
        )

    def hashes(self):
        return tuple(
            hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None
            for p in (self.db_path, Path(str(self.db_path) + "-wal"))
        )


@new
class Resolution(Fixture):
    def test_worktrees_and_clones(self):
        for case_id, operand, alias, tree in CASES[:4]:
            with self.subTest(case_id):
                self.db.execute("DELETE FROM turn_evidence")
                self.remember(operand)
                self.assertEqual(self.evidence(), [["successful_change", alias, tree]])
        self.db.execute("DELETE FROM turn_evidence")
        self.remember("tabstop-w1/src/core.py", "w1")
        self.remember("tabstop-w2/src/core.py", "w2")
        self.assertEqual(
            self.evidence(),
            [
                ["successful_change", "tabstop", "tabstop-w1"],
                ["successful_change", "tabstop", "tabstop-w2"],
            ],
        )
        self.assertEqual(
            self.db.execute("SELECT count(DISTINCT project) FROM turn_evidence").fetchone()[0], 1
        )

    def test_relative_and_absolute_common_directory(self):
        pointer = self.paths["tabstop-w1"] / ".git"
        gitdir = Path(pointer.read_text().strip().removeprefix("gitdir: "))
        pointer.write_text("gitdir: " + os.path.relpath(gitdir, pointer.parent) + "\n")
        for common in ("../..", str(self.paths["tabstop"] / ".git")):
            with self.subTest("T06-02-C04", common=common):
                (gitdir / "commondir").write_text(common + "\n")
                self.db.execute("DELETE FROM turn_evidence")
                self.remember("tabstop-w1/src/core.py")
                self.assertEqual(self.evidence(), [["successful_change", "tabstop", "tabstop-w1"]])

    def test_shared_directory_not_gitdir_spelling_defines_main(self):
        tree = self.paths["tabstop-w1"]
        marker = tree / ".git"
        original = Path(marker.read_text().strip().removeprefix("gitdir: "))
        admin = self.dir / "git-admin"
        original.rename(admin)
        (admin / "commondir").write_text(str(self.paths["tabstop"] / ".git") + "\n")
        marker.write_text("gitdir: " + str(admin) + "\n")
        for root in (projects.git_root(str(tree)), projects.Facts().git_root(str(tree))):
            self.assertEqual(root, str(self.paths["tabstop"]))
        self.remember("tabstop-w1/src/core.py")
        self.assertEqual(self.evidence(), [["successful_change", "tabstop", "tabstop-w1"]])

    def test_unauthorized_or_missing_main_is_unresolved(self):
        for change in ("off", "gone"):
            with self.subTest("T06-02-C05", change=change):
                if change == "off":
                    self.db.execute(
                        "DELETE FROM read_scope WHERE path = ?", (str(self.paths["tabstop"]),)
                    )
                else:
                    shutil.rmtree(self.paths["tabstop"])
                self.remember("tabstop-w1/src/core.py")
                self.assertEqual(self.evidence(), [])
                self.assertNotIn(
                    str(self.paths["tabstop-w1"]),
                    [r[0] for r in self.db.execute("SELECT path FROM project_paths")],
                )

    def test_nested_repo(self):
        self.repo("birch/vendor/lib")
        sub = self.work / "birch/sub"
        sub.mkdir()
        (self.work / "birch/.git/modules/sub").mkdir(parents=True)
        (sub / ".git").write_text("gitdir: ../.git/modules/sub\n")
        self.register("sub", sub)
        for case_id, operand, alias, tree in CASES[4:7]:
            with self.subTest(case_id):
                self.db.execute("DELETE FROM turn_evidence")
                self.remember(operand)
                self.assertEqual(self.evidence(), [["successful_change", alias, tree]])

    def test_path_edges(self):
        (self.paths["birch"] / "billing").mkdir()
        (self.paths["cedar"] / "link").symlink_to(self.paths["birch"] / "billing")
        (self.paths["cedar"] / "dead").symlink_to(self.work / "missing")
        (self.work / "elsewhere").mkdir()
        (self.paths["cedar"] / "out").symlink_to(self.work / "elsewhere")
        for case_id, operand, alias, tree in CASES[7:]:
            with self.subTest(case_id):
                self.db.execute("DELETE FROM turn_evidence")
                self.remember(operand)
                expected = [] if alias is None else [["successful_change", alias, tree]]
                self.assertEqual(self.evidence(), expected)
        self.db.execute("DELETE FROM turn_evidence")
        self.remember("birch/billing/export.py")
        self.paths["birch"].rename(self.work / "birch-moved")
        self.remember("birch/billing/export.py")
        self.assertEqual(self.evidence(), [["successful_change", "birch", "birch"]])
        self.db.execute("DELETE FROM turn_evidence")
        self.remember("birch/billing/export.py")
        self.assertEqual(self.evidence(), [])

    def test_missing_nested_boundary_does_not_fall_back(self):
        nested = self.repo("birch/vendor/lib")
        shutil.rmtree(nested / ".git")
        self.remember("birch/vendor/lib/lib.go")
        self.assertEqual(self.evidence(), [])

    def test_registered_worktree_keeps_its_own_authorization(self):
        self.register("tabstop-w1", self.paths["tabstop-w1"])
        self.db.execute("DELETE FROM read_scope WHERE path != ?", (str(self.paths["tabstop-w1"]),))
        self.remember("tabstop-w1/src/core.py")
        self.assertEqual(self.evidence(), [["successful_change", "tabstop-w1", "tabstop-w1"]])

    def test_lexical_and_physical_exclusions(self):
        (self.paths["birch"] / "billing").mkdir()
        link = self.paths["cedar"] / "link"
        link.symlink_to(self.paths["birch"] / "billing")
        for excluded in (link, self.paths["birch"]):
            with self.subTest(excluded=excluded.name):
                self.db.execute("DELETE FROM ignored")
                self.db.execute("INSERT INTO ignored VALUES (?, '')", (str(excluded),))
                self.remember("cedar/link/export.py")
                self.assertEqual(self.evidence(), [])


@new
class ExistingWorktrees(Fixture):
    def setUp(self):
        super().setUp()
        for name in ("tabstop-w1", "tabstop-w2"):
            self.register(name, self.paths[name])
        for number, name in enumerate(("tabstop-w1", "tabstop-w2")):
            self.db.execute(
                "INSERT INTO note_rows (session, event_ref, position, ref, project, named, "
                "type, text, target, at) "
                "VALUES ('s1', ?, 0, ?, ?, '', 'state', 'Checks pass', '', '2026-10-01')",
                (f"r{number}", f"n{number}", self.ids[name]),
            )
            self.db.execute(
                "INSERT INTO note_attribution VALUES ('s1', ?, 0, 'resolved', 0)", (f"r{number}",)
            )
            self.db.execute(
                "INSERT INTO note_projects VALUES ('s1', ?, 0, ?, 'path')",
                (f"r{number}", self.ids[name]),
            )
        self.db.execute(
            "INSERT INTO actions (ref, at, action) VALUES ('n1', '2026-10-02', 'forget')"
        )
        self.db.execute(
            "INSERT INTO note_projects VALUES ('s1', 'r0', 0, ?, 'path')", (self.ids["tabstop-w2"],)
        )
        self.db.execute("UPDATE note_attribution SET cross_project = 1 WHERE event_ref = 'r0'")

    def rows(self, table):
        return [tuple(row) for row in self.db.execute(f"SELECT * FROM {table}")]

    def test_reading_does_not_join_worktrees(self):
        before = self.rows("project_paths"), self.rows("note_rows"), self.rows("actions")
        for _ in range(2):
            self.remember("tabstop-w1/src/core.py", "w1")
            self.remember("tabstop-w2/src/core.py", "w2")
        self.assertEqual(
            self.evidence(),
            [
                ["successful_change", "tabstop-w1", "tabstop-w1"],
                ["successful_change", "tabstop-w2", "tabstop-w2"],
            ],
        )
        self.assertEqual(
            before, (self.rows("project_paths"), self.rows("note_rows"), self.rows("actions"))
        )

    def test_reader_preserves_registered_identity(self):
        self.talk("reader", str(self.paths["tabstop-w2"]), "tabstop now: Reader checks pass")
        before = self.rows("project_paths")
        self.read()
        self.assertEqual(self.rows("project_paths"), before)
        self.assertEqual(
            {
                r[0]
                for r in self.db.execute("SELECT project FROM note_rows WHERE session = 'reader'")
            },
            {self.ids["tabstop-w2"]},
        )


if __name__ == "__main__":
    unittest.main()
