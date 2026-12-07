"""A file goes to the project the person linked it to, with --project. A git remote, a name or a
folder never chooses a project, and a bundle holds no remote."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import unittest

from synckit import PASSPHRASE, REAL, SyncCase


class Links(SyncCase):
    def bundle(self, name="o.tsb"):
        self.seed_notes()
        pass_file = self.a.dir / "p.txt"
        pass_file.write_text(PASSPHRASE + "\n")
        out = self.a.dir / name
        self.assertRan(
            self.a.run("export", "shop", "-o", str(out), "--passphrase-file", str(pass_file))
        )
        return out

    def bring_up(self, folder):
        self.b.say(folder, "Hello.\ntabstop state: B has started")
        self.b.read()

    def bring(self, out, *extra, answer="yes\n"):
        return self.b.run("import", str(out), *extra, stdin=PASSPHRASE + "\n" + answer)

    def decided(self):
        return len(self.b.sql("SELECT 1 FROM note_rows WHERE type = 'decided'"))

    def test_first_import_is_refused_naming_the_project_and_the_command(self):
        out = self.bundle()
        self.bring_up(self.shop_b)  # the same remote as the source, which counts for nothing
        before = self.b.digest()
        done = self.bring(out)
        self.assertEqual(done.returncode, 1)
        said = " ".join(done.stderr.split())
        self.assertIn("project shop", said)
        self.assertNotIn("github.com", said)  # the remote is never in the file or the message
        self.assertIn("tabstop import FILE --project NAME", said)
        self.assertEqual(self.b.digest(), before)

    def test_a_named_import_links_and_a_later_file_needs_no_name(self):
        out = self.bundle()
        self.bring_up(self.shop_b)
        self.assertRan(self.bring(out, "--project", "elsewhere-shop"))
        self.assertEqual(self.decided(), 2)
        self.a.say(self.shop_a, "More.\ntabstop decided: A third decision")
        self.a.read()
        newer = self.a.dir / "n.tsb"
        pass_file = self.a.dir / "p.txt"
        self.assertRan(
            self.a.run("export", "shop", "-o", str(newer), "--passphrase-file", str(pass_file))
        )
        done = self.assertRan(self.bring(newer))
        self.assertIn("elsewhere-shop", done.stdout)
        self.assertEqual(self.decided(), 3)

    def test_project_always_wins_and_moves_the_link(self):
        out = self.bundle()
        self.bring_up(self.shop_b)
        self.assertRan(self.bring(out, "--project", "elsewhere-shop"))
        other = self.b.repo("other-b", "https://github.com/o/shop")
        self.bring_up(other)
        first = self.b.sql("SELECT project FROM project_links")
        done = self.assertRan(self.bring(out, "--project", "other-b"))
        self.assertIn("other-b", done.stdout)
        moved = self.b.sql("SELECT project FROM project_links")
        self.assertEqual(len(moved), 1)
        self.assertNotEqual(moved, first)
        again = self.assertRan(self.bring(out))  # the link now names other-b
        self.assertIn("Nothing in this file is new here", again.stdout)

    def test_two_projects_with_one_remote_are_told_apart_by_the_link_alone(self):
        out = self.bundle()
        twin = self.b.repo("twin-b", "https://github.com/o/shop")
        self.bring_up(self.shop_b)
        self.bring_up(twin)
        self.assertEqual(self.bring(out).returncode, 1)
        self.assertRan(self.bring(out, "--project", "twin-b"))
        rows = self.b.sql("SELECT DISTINCT project FROM note_rows WHERE type = 'decided'")
        self.assertEqual(len(rows), 1)
        self.assertRan(self.bring(out))  # and now the link answers

    def test_a_file_that_names_no_source_project_is_refused(self):
        from tabstop.cli.commands import transfer

        body = {"device": {"id": "d"}, "project": {"name": "shop", "remote": "x"}}
        with self.assertRaises(SystemExit):
            transfer.source_of(body)
        body["project"]["id"] = "not-an-id"
        with self.assertRaises(SystemExit):
            transfer.source_of(body)
        body["project"]["id"] = "p1a2b3c4d"
        self.assertEqual(transfer.source_of(body), ("d", "p1a2b3c4d"))

    def test_a_link_to_a_project_that_is_gone_is_refused_with_the_next_step(self):
        import sqlite3

        out = self.bundle()
        self.bring_up(self.shop_b)
        self.assertRan(self.bring(out, "--project", "elsewhere-shop"))
        db = sqlite3.connect(self.b.db_path)
        db.execute(
            "INSERT INTO ignored (path, at) VALUES (?, ?)",
            (str(self.shop_b), "2026-12-06T00:00:00+00:00"),
        )
        db.commit()
        db.close()
        before = self.b.digest()
        done = self.bring(out)
        self.assertEqual(done.returncode, 1)
        said = " ".join(done.stderr.split())
        self.assertIn("linked to a project that Tabstop is not on for here", said)
        self.assertIn("Turn Tabstop on there, or say which with --project NAME", said)
        self.assertEqual(self.b.digest(), before)

    def test_the_erase_question_names_an_accepted_rule_it_also_blanks(self):
        import sqlite3

        out = self.bundle()
        self.bring_up(self.shop_b)
        self.assertRan(self.bring(out, "--project", "elsewhere-shop"))
        suggested = self.b.sql("SELECT ref FROM peer_notes WHERE state = 'suggested'")[0][0]
        self.b.say(self.shop_b, "Ok.\ntabstop rule: Keep the tests green")  # what accept makes
        self.b.read()
        accepted = self.b.sql("SELECT ref FROM note_rows WHERE type = 'rule' AND text != ''")[0][0]
        held = self.b.sql("SELECT ref, event_ref FROM note_rows WHERE text = 'B has started'")
        note, message = held[0]
        db = sqlite3.connect(self.b.db_path)  # the suggestion came from a message this store holds
        db.execute(
            "UPDATE peer_notes SET state = 'accepted', accepted_ref = ?, event_ref = ? "
            "WHERE ref = ?",
            (accepted, message, suggested),
        )
        db.commit()
        db.close()
        done = self.b.run("erase", note, stdin="no\n")
        said = " ".join((done.stdout + done.stderr).split())
        self.assertIn("It also blanks the 1 rule you accepted from it", said)
        self.assertIn(accepted[:6], said)
        self.assertNotIn("Erased", said)

    def test_a_repeat_import_shows_the_preview_and_says_nothing_is_new(self):
        out = self.bundle()
        self.bring_up(self.shop_b)
        self.assertRan(self.bring(out, "--project", "elsewhere-shop"))
        again = self.assertRan(self.bring(out))
        self.assertIn("Importing adds 0 notes", again.stdout)
        self.assertIn("Nothing in this file is new here", again.stdout)
        self.assertNotIn("already imported", again.stdout)

    def test_a_newer_forget_in_a_second_file_is_shown_and_applied(self):
        refs = self.seed_notes()
        pass_file = self.a.dir / "p.txt"
        pass_file.write_text(PASSPHRASE + "\n")

        def export(name):
            out = self.a.dir / name
            self.assertRan(
                self.a.run("export", "shop", "-o", str(out), "--passphrase-file", str(pass_file))
            )
            return out

        first = export("one.tsb")
        self.bring_up(self.shop_b)
        self.assertRan(self.bring(first, "--project", "elsewhere-shop"))
        self.assertRan(self.a.run("forget", refs["state"], "--yes"))
        second = export("two.tsb")
        shown = self.assertRan(self.bring(second, answer="no\n"))
        self.assertIn("forgets 1 note", shown.stdout)
        self.assertNotIn("Nothing in this file is new", shown.stdout)
        self.assertRan(self.bring(second))
        repeat = self.assertRan(self.bring(second, answer="no\n"))
        self.assertIn("Nothing in this file is new here", repeat.stdout)

    def test_a_repeat_of_a_file_with_an_erase_lists_no_erase_and_says_nothing_is_new(self):
        refs = self.seed_notes()
        self.assertRan(self.a.run("erase", refs["state"], "--yes"))
        pass_file = self.a.dir / "p.txt"
        pass_file.write_text(PASSPHRASE + "\n")
        out = self.a.dir / "e.tsb"
        self.assertRan(
            self.a.run("export", "shop", "-o", str(out), "--passphrase-file", str(pass_file))
        )
        self.bring_up(self.shop_b)
        first = self.assertRan(self.bring(out, "--project", "elsewhere-shop"))
        self.assertIn("3 erases", first.stdout)
        again = self.assertRan(self.bring(out, answer="no\n"))
        self.assertIn("0 erases", again.stdout)
        self.assertIn("Nothing in this file is new here", again.stdout)

    def test_an_erase_round_trip_ends_with_nothing_new_on_the_machine_that_made_it(self):
        refs = self.seed_notes()
        pass_file = self.a.dir / "p.txt"
        pass_file.write_text(PASSPHRASE + "\n")

        def export(machine, project, name):
            out = machine.dir / name
            self.assertRan(
                machine.run("export", project, "-o", str(out), "--passphrase-file", str(pass_file))
            )
            return out

        self.bring_up(self.shop_b)
        self.assertRan(self.bring(export(self.a, "shop", "one.tsb"), "--project", "elsewhere-shop"))
        self.assertRan(self.a.run("erase", refs["state"], "--yes"))
        self.assertRan(self.bring(export(self.a, "shop", "two.tsb")))
        back = export(self.b, "elsewhere-shop", "back.tsb")
        shown = self.assertRan(
            self.a.run("import", str(back), "--project", "shop", stdin=PASSPHRASE + "\nno\n")
        )
        # the one new note is B's own "B has started", so the line is not said, but A's own erase
        # that came back is held here and is not counted again
        self.assertIn("Importing adds 1 note, 0 rules, 0 erases", shown.stdout)

    def test_an_erase_after_a_relink_reaches_the_notes_the_old_link_brought(self):
        refs = self.seed_notes()
        pass_file = self.a.dir / "p.txt"
        pass_file.write_text(PASSPHRASE + "\n")
        first = self.a.dir / "one.tsb"
        self.assertRan(
            self.a.run("export", "shop", "-o", str(first), "--passphrase-file", str(pass_file))
        )
        self.bring_up(self.shop_b)
        self.assertRan(self.bring(first, "--project", "elsewhere-shop"))
        held = self.b.sql("SELECT text FROM note_rows WHERE ref = ?", refs["state"])
        self.assertEqual(held, [("The parser is half done",)])
        self.assertRan(self.a.run("erase", refs["state"], "--yes"))
        second = self.a.dir / "two.tsb"
        self.assertRan(
            self.a.run("export", "shop", "-o", str(second), "--passphrase-file", str(pass_file))
        )
        other = self.b.repo("other-b", "https://example.com/o/other")
        self.bring_up(other)
        self.assertRan(self.bring(second, "--project", "other-b"))
        self.assertEqual(
            self.b.sql("SELECT text FROM note_rows WHERE ref = ?", refs["state"]), [("",)]
        )
        self.assertNotIn(
            "half done", " ".join(r[0] for r in self.b.sql("SELECT text FROM event_rows"))
        )

    def test_a_relink_is_said_before_the_question(self):
        out = self.bundle()
        self.bring_up(self.shop_b)
        self.assertRan(self.bring(out, "--project", "elsewhere-shop"))
        other = self.b.repo("other-b", "https://example.com/o/other")
        self.bring_up(other)
        done = self.assertRan(self.bring(out, "--project", "other-b", answer="no\n"))
        self.assertIn(
            "This moves the link from elsewhere-shop to other-b. "
            "Notes already imported stay in elsewhere-shop.",
            " ".join(done.stdout.split()),
        )
        self.assertEqual(len(self.b.sql("SELECT project FROM project_links")), 1)

    def test_two_projects_sharing_a_folder_name_export_only_the_folder_name(self):
        import json

        from tabstop.sync import cipher

        pass_file = self.a.dir / "p.txt"
        pass_file.write_text(PASSPHRASE + "\n")
        for parent in ("one", "two"):
            (self.a.dir / parent).mkdir()
            folder = self.a.repo(f"{parent}/app")
            self.a.say(folder, "Ok.\ntabstop decided: Decision in " + parent)
        self.a.read()
        for parent in ("one", "two"):
            out = self.a.dir / f"{parent}.tsb"
            done = self.a.run(
                "export",
                "-o",
                str(out),
                "--passphrase-file",
                str(pass_file),
                cwd=self.a.dir / parent / "app",
            )
            self.assertRan(done)
            body = json.loads(_plain(cipher, out.read_bytes()))
            self.assertEqual(body["project"]["name"], "app")

    def test_a_folder_name_that_reads_as_a_path_is_refused_with_the_next_step(self):
        pass_file = self.a.dir / "p.txt"
        pass_file.write_text(PASSPHRASE + "\n")
        folder = self.a.repo("c:app")
        self.a.say(folder, "Ok.\ntabstop decided: A decision")
        self.a.read()
        out = self.a.dir / "o.tsb"
        done = self.a.run("export", "c:app", "-o", str(out), "--passphrase-file", str(pass_file))
        self.assertEqual(done.returncode, 1)
        said = " ".join(done.stderr.split())
        self.assertIn("could be read as a path", said)
        self.assertIn("Rename the folder, then export again. Nothing was written.", said)
        self.assertFalse(out.exists())


class NoRemote(SyncCase):
    def test_a_bundle_holds_no_remote_and_no_path(self):
        import json

        from tabstop.sync import cipher

        out = self.a.dir / "o.tsb"
        pass_file = self.a.dir / "p.txt"
        pass_file.write_text(PASSPHRASE + "\n")
        remotes = (
            "file:///srv/git/app.git",
            "C:\\repos\\app",
            "./relative/app.git",
            "https://tok:pw@h.com/o/r",
            "git@h.com:o/r.git",
        )
        for number, remote in enumerate(remotes):
            folder = self.a.repo(f"proj{number}", remote)
            self.a.say(folder, "Ok.\ntabstop decided: A decision " + str(number))
            self.a.read()
            self.assertRan(
                self.a.run(
                    "export",
                    f"proj{number}",
                    "-o",
                    str(out),
                    "--overwrite",
                    "--passphrase-file",
                    str(pass_file),
                )
            )
            plain = _plain(cipher, out.read_bytes()).decode()
            body = json.loads(plain)
            self.assertEqual(set(body["project"]), {"id", "name"})
            for secret in (remote, "tok:pw", str(folder), "/srv/git", "relative"):
                self.assertNotIn(secret, plain, (remote, secret))


def _plain(cipher, data):
    if REAL:
        return cipher.get().decrypt(data, PASSPHRASE)
    from fakesync import Age

    return Age().decrypt(data, PASSPHRASE)


if __name__ == "__main__":
    unittest.main()
