"""A file goes to the project the person linked it to, once, with --project. A git remote, a name
or a folder never chooses a project. The remote only appears as a word in a refusal."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import unittest

from synckit import PASSPHRASE, SyncCase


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
        self.assertIn("whose git remote was https://github.com/o/shop", said)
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

    def test_a_different_project_after_the_link_is_refused(self):
        out = self.bundle()
        self.bring_up(self.shop_b)
        self.assertRan(self.bring(out, "--project", "elsewhere-shop"))
        other = self.b.repo("other-b", "https://github.com/o/shop")
        self.bring_up(other)
        before = self.b.digest()
        done = self.bring(out, "--project", "other-b")
        self.assertEqual(done.returncode, 1)
        self.assertIn("already linked", " ".join(done.stderr.split()))
        self.assertEqual(self.b.digest(), before)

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


class Hint(SyncCase):
    def test_the_remote_hint_never_carries_a_secret(self):
        from tabstop.sync.identity import remote_hint

        for url, hint in (
            ("https://github.com/o/r", "https://github.com/o/r"),
            ("https://tok:pw@github.com/o/r", "https://github.com/o/r"),
            ("https://tok@github.com/o/r", "https://github.com/o/r"),
            ("git@github.com:o/r.git", "git@github.com:o/r.git"),
            ("https://github.com/o/r?token=abc", ""),
            ("https://github.com/o/r#x", ""),
            ("/srv/git/r.git", ""),
        ):
            folder = self.a.repo("hint-" + str(abs(hash(url)))[:6], url)
            self.assertEqual(remote_hint(str(folder)), hint, url)


if __name__ == "__main__":
    unittest.main()
