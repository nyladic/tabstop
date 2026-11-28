"""Uninstall removes the hooks from the files install changed, wherever in the project they are,
and `folders` names the file install changed. Tags: see readlib."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import os
import sqlite3
import unittest

from test_cli import CliTest
from v2kit import World

MARK = "tabstop"


class Tracked(World):
    def settings_of(self, folder):
        path = folder / ".claude" / "settings.local.json"
        return json.loads(path.read_text()) if path.exists() else {}

    def hooked(self, folder) -> bool:
        return MARK in json.dumps(self.settings_of(folder).get("hooks", {}))

    def repo_with_app(self):
        repo = self.git_repo("repo")
        app = repo / "app"
        app.mkdir()
        return repo, app

    def test_uninstalling_the_project_removes_the_hooks_of_the_subfolder_it_was_installed_in(self):
        repo, app = self.repo_with_app()
        self.run_tabstop("install", str(app), tty=True)
        self.assertTrue(self.hooked(app))
        self.run_tabstop("uninstall", str(repo), tty=True)
        self.assertFalse(self.hooked(app), "the hooks stay behind in the subfolder")
        self.assertEqual(self.data("folders")["folders"], [])

    def test_folders_names_the_file_install_changed(self):
        _repo, app = self.repo_with_app()
        self.run_tabstop("install", str(app), tty=True)
        found = self.data("folders")["folders"][0]
        self.assertTrue(found["settings"].endswith("/repo/app/.claude/settings.local.json"), found)

    def test_every_folder_of_the_project_that_was_installed_is_cleaned(self):
        repo, app = self.repo_with_app()
        self.run_tabstop("install", str(repo), tty=True)
        self.run_tabstop("install", str(app), tty=True)
        self.assertTrue(self.hooked(repo) and self.hooked(app))
        found = self.data("folders")["folders"][0]
        self.assertEqual(len(found["settings_more"]), 1, found)
        self.run_tabstop("uninstall", str(app), tty=True)
        self.assertFalse(self.hooked(repo) or self.hooked(app))

    def test_other_hooks_stay(self):
        repo, app = self.repo_with_app()
        (app / ".claude").mkdir()
        other = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo mine"}]}]}}
        (app / ".claude" / "settings.local.json").write_text(json.dumps(other))
        self.run_tabstop("install", str(app), tty=True)
        self.run_tabstop("uninstall", str(repo), tty=True)
        self.assertEqual(self.settings_of(app), other)

    def test_hooks_of_other_tools_that_are_empty_stay(self):
        _repo, app = self.repo_with_app()
        (app / ".claude").mkdir()
        start = {"hooks": {"Notification": []}, "model": "x"}
        (app / ".claude" / "settings.local.json").write_text(json.dumps(start))
        self.run_tabstop("install", str(app), tty=True)
        self.assertEqual(self.settings_of(app)["hooks"]["Notification"], [])
        self.run_tabstop("uninstall", str(app), tty=True)
        self.assertEqual(self.settings_of(app), start)

    def test_a_store_that_cannot_be_opened_is_found_before_the_settings_change(self):
        import sqlite3

        _repo, app = self.repo_with_app()
        db = sqlite3.connect(self.env["TABSTOP_DB"])
        db.execute("PRAGMA user_version = 999")
        db.execute("CREATE TABLE t (x)")
        db.commit()
        db.close()
        done = self.run_tabstop("install", str(app), tty=True)
        self.assertNotEqual(done.returncode, 0)
        self.assertFalse((app / ".claude" / "settings.local.json").exists())

    def test_a_folder_with_codex_does_both(self):
        _repo, app = self.repo_with_app()
        done = self.run_tabstop("install", str(app), "--codex", tty=True)
        self.assertTrue(self.hooked(app), done.stdout)
        self.assertIn("codex", done.stdout.lower())

    def test_a_project_installed_before_records_were_kept_is_cleaned_too(self):
        import sqlite3

        repo, app = self.repo_with_app()
        self.run_tabstop("install", str(app), tty=True)
        db = sqlite3.connect(self.env["TABSTOP_DB"])
        db.execute("DELETE FROM installs")  # as a store from an earlier build has it
        db.commit()
        db.close()
        self.run_tabstop("uninstall", str(repo), tty=True)
        self.assertFalse(self.hooked(app))

    def test_settings_without_hooks_come_back_without_hooks(self):
        repo, app = self.repo_with_app()
        (app / ".claude").mkdir()
        start = {"permissions": {}}
        (app / ".claude" / "settings.local.json").write_text(json.dumps(start))
        self.run_tabstop("install", str(app), tty=True)
        self.run_tabstop("uninstall", str(app), tty=True)
        self.assertEqual(self.settings_of(app), start)
        self.run_tabstop("install", str(app), tty=True)
        self.run_tabstop("uninstall", str(repo), tty=True)
        self.assertEqual(self.settings_of(app), start)

    def test_an_empty_hooks_setting_comes_back(self):
        _repo, app = self.repo_with_app()
        (app / ".claude").mkdir()
        start = {"hooks": {}}
        (app / ".claude" / "settings.local.json").write_text(json.dumps(start))
        self.run_tabstop("install", str(app), tty=True)
        self.run_tabstop("uninstall", str(app), tty=True)
        self.assertEqual(self.settings_of(app), start)

    def test_hook_events_that_were_empty_come_back(self):
        _repo, app = self.repo_with_app()
        (app / ".claude").mkdir()
        start = {"hooks": {"Stop": [], "SessionStart": []}, "model": "x"}
        (app / ".claude" / "settings.local.json").write_text(json.dumps(start))
        self.run_tabstop("install", str(app), tty=True)
        self.run_tabstop("install", str(app), tty=True)
        self.run_tabstop("uninstall", str(app), tty=True)
        self.assertEqual(self.settings_of(app), start)

    def test_global_uninstall_with_a_store_that_cannot_be_opened_changes_nothing(self):
        import sqlite3

        settings = self.dir / ".claude" / "settings.json"
        settings.parent.mkdir(exist_ok=True)
        ours = {"type": "command", "command": "x # tabstop-hook"}
        hook = {"hooks": {"Stop": [{"hooks": [ours]}]}}
        settings.write_text(json.dumps(hook))
        db = sqlite3.connect(self.env["TABSTOP_DB"])
        db.execute("PRAGMA user_version = 999")
        db.execute("CREATE TABLE t (x)")
        db.commit()
        db.close()
        done = self.run_tabstop("uninstall", "--global", tty=True)
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(json.loads(settings.read_text()), hook)

    def forget_records(self):
        import sqlite3

        db = sqlite3.connect(self.env["TABSTOP_DB"])
        db.execute("DELETE FROM installs")  # as a store from an earlier build has it
        db.commit()
        db.close()

    def test_an_older_install_is_found_beside_a_newer_one(self):
        repo, app = self.repo_with_app()
        tools = repo / "tools"
        tools.mkdir()
        self.run_tabstop("install", str(app), tty=True)
        self.forget_records()
        self.run_tabstop("install", str(tools), tty=True)
        self.run_tabstop("uninstall", str(repo), tty=True)
        self.assertFalse(self.hooked(app) or self.hooked(tools))

    def test_an_older_install_deep_in_the_project_is_found(self):
        repo = self.git_repo("repo")
        deep = repo / "a" / "b" / "c" / "d"
        deep.mkdir(parents=True)
        self.run_tabstop("install", str(deep), tty=True)
        self.forget_records()
        self.run_tabstop("uninstall", str(repo), tty=True)
        self.assertFalse(self.hooked(deep))

    def test_an_older_install_in_a_linked_worktree_is_found(self):
        import subprocess

        repo = self.git_repo("repo")
        tree = self.dir / "linked"
        subprocess.run(
            ["git", "-C", str(repo), "worktree", "add", "-q", "-b", "side", str(tree)], check=True
        )
        self.run_tabstop("install", str(tree), tty=True)
        self.assertTrue(self.hooked(tree))
        self.forget_records()
        self.run_tabstop("uninstall", str(repo), tty=True)
        self.assertFalse(self.hooked(tree), "the hooks stay behind in the linked worktree")

    def test_a_linked_worktree_without_hooks_is_left_alone(self):
        import subprocess

        repo = self.git_repo("repo")
        tree = self.dir / "linked"
        subprocess.run(
            ["git", "-C", str(repo), "worktree", "add", "-q", "-b", "side", str(tree)], check=True
        )
        mine = tree / ".claude" / "settings.local.json"
        mine.parent.mkdir()
        mine.write_text(json.dumps({"permissions": {"allow": ["Bash(ls)"]}}))
        self.run_tabstop("install", str(repo), tty=True)
        self.forget_records()
        self.run_tabstop("uninstall", str(repo), tty=True)
        self.assertEqual(json.loads(mine.read_text()), {"permissions": {"allow": ["Bash(ls)"]}})

    def test_an_older_install_in_a_folder_named_build_is_found(self):
        repo = self.git_repo("repo")
        build = repo / "build"
        build.mkdir()
        self.run_tabstop("install", str(build), tty=True)
        self.forget_records()
        self.run_tabstop("uninstall", str(repo), tty=True)
        self.assertFalse(self.hooked(build))

    def test_global_uninstall_leaves_an_empty_hooks_setting_alone(self):
        settings = self.dir / ".claude" / "settings.json"
        settings.parent.mkdir(exist_ok=True)
        settings.write_text(json.dumps({"hooks": {}, "model": "x"}))
        self.run_tabstop("uninstall", "--global", tty=True)
        self.assertEqual(json.loads(settings.read_text()), {"hooks": {}, "model": "x"})

    def test_rich_search_lists_every_matching_note(self):
        session = self.make("pine", cwd="/work/pine", at=self.at(0))
        session.typed("start")
        session.ai("\n".join(f"tabstop decided: pineapple number {n}" for n in range(7)))
        self.run_tabstop("read")
        found = self.data("search", "pineapple")
        self.assertEqual(len(found["notes"]), 7)


class GlobalScope(CliTest):
    """The every-project install shows in `folders`, and a global uninstall tells the truth."""

    def global_env(self):
        self.env = {
            **self.env,
            "HOME": str(self.dir),
            "CLAUDE_CONFIG_DIR": str(self.dir / ".claude"),
            "PATH": os.environ["PATH"],
        }
        return self.dir / ".claude" / "settings.json"

    def set_global(self, on: bool):
        self.run_tabstop("folders")  # makes the store
        db = sqlite3.connect(self.env["TABSTOP_DB"])
        db.execute("DELETE FROM read_scope WHERE path = '*'")
        if on:
            db.execute("INSERT INTO read_scope (path, at) VALUES ('*', '2026-11-01T00:00:00Z')")
        db.commit()
        db.close()

    def seed_global(self):
        self.global_env()
        self.set_global(True)

    def test_folders_with_nothing_on_says_so(self):
        self.global_env()
        self.set_global(False)
        out = " ".join(self.run_tabstop("folders").stdout.split())
        self.assertIn("No folders are on", out)
        self.assertFalse(json.loads(self.run_tabstop("folders", "--json").stdout)["everything"])

    def test_folders_names_the_every_project_install_alone(self):
        self.seed_global()
        out = " ".join(self.run_tabstop("folders").stdout.split())
        self.assertIn("every-project install is on", out)
        self.assertNotIn("No folders are on", out)
        shown = json.loads(self.run_tabstop("folders", "--json").stdout)
        self.assertTrue(shown["everything"])
        self.assertEqual(shown["folders"], [])

    def test_folders_names_the_every_project_install_beside_a_folder(self):
        self.seed_global()
        (self.dir / "sub").mkdir()
        self.run_tabstop("install", str(self.dir / "sub"), tty=True)
        out = " ".join(self.run_tabstop("folders").stdout.split())
        self.assertIn("1 installed", out)
        self.assertIn("every-project install is on", out)

    def test_global_uninstall_on_a_fresh_store_says_it_was_already_off(self):
        self.global_env()
        self.set_global(False)
        out = " ".join(self.run_tabstop("uninstall", "--global", tty=True).stdout.split())
        self.assertIn("was already off", out)
        self.assertNotIn("Removed the every-project install", out)

    def test_global_uninstall_twice_removes_once_then_says_already_off(self):
        self.seed_global()
        first = " ".join(self.run_tabstop("uninstall", "--global", tty=True).stdout.split())
        self.assertIn("Removed the every-project install", first)
        second = " ".join(self.run_tabstop("uninstall", "--global", tty=True).stdout.split())
        self.assertIn("was already off", second)
        self.assertNotIn("Removed", second)

    def test_global_uninstall_with_only_hooks_left_still_removes_them(self):
        path = self.global_env()
        self.set_global(False)
        path.parent.mkdir(exist_ok=True)
        ours = {"type": "command", "command": "x # tabstop-hook"}
        path.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [ours]}]}}))
        out = " ".join(self.run_tabstop("uninstall", "--global", tty=True).stdout.split())
        self.assertIn("Removed the every-project install", out)

    def test_global_uninstall_with_a_folder_on_says_already_off_not_removed(self):
        self.global_env()
        self.set_global(False)
        (self.dir / "sub").mkdir()
        self.run_tabstop("install", str(self.dir / "sub"), tty=True)
        out = " ".join(self.run_tabstop("uninstall", "--global", tty=True).stdout.split())
        self.assertIn("already off", out)
        self.assertNotIn("removed", out.replace("already off", ""))


if __name__ == "__main__":
    unittest.main()
