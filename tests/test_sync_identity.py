"""A file goes to the project the person linked it to, once, with --project. A git remote, a name
or a folder never chooses a project. The remote only appears as a word in a refusal."""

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
        self.assertIn("already imported", again.stdout)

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
            for secret in (remote, "tok", str(folder), "/srv/git", "relative"):
                self.assertNotIn(secret, plain, (remote, secret))


def _plain(cipher, data):
    if REAL:
        return cipher.get().decrypt(data, PASSPHRASE)
    from fakesync import Age

    return Age().decrypt(data, PASSPHRASE)


if __name__ == "__main__":
    unittest.main()
