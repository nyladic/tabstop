"""Project identity is the normalized git remote, so a Linux path and a Mac path are one project
."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401


import unittest

from synckit import PASSPHRASE, SyncCase


class Normalize(unittest.TestCase):
    def test_spellings_of_one_remote_are_one(self):
        import importlib.util

        self.assertIsNotNone(importlib.util.find_spec("tabstop.sync"), "tabstop.sync exists")
        from tabstop.sync.identity import normalize_remote

        same = (
            "git@github.com:o/r.git",
            "https://github.com/o/r",
            "https://user@GitHub.com/o/r.git/",
            "ssh://git@github.com/o/r.git",
            "ssh://git@github.com:22/o/r",
            "git://github.com/o/r.git",
            "HTTP://GITHUB.COM/o/r",
        )
        for spelling in same:
            self.assertEqual(normalize_remote(spelling), "github.com/o/r", spelling)
        self.assertEqual(normalize_remote("git@github.com:o/r2.git"), "github.com/o/r2")
        self.assertEqual(normalize_remote(""), "")
        self.assertEqual(normalize_remote("/srv/git/local.git"), "")


class Ports(unittest.TestCase):
    def test_a_port_other_than_the_schemes_own_is_another_server(self):
        from tabstop.sync.identity import normalize_remote

        two = normalize_remote("ssh://git@example.com:2222/team/app.git")
        three = normalize_remote("ssh://git@example.com:3333/team/app.git")
        self.assertEqual(two, "example.com:2222/team/app")
        self.assertNotEqual(two, three)
        self.assertNotEqual(two, normalize_remote("git@example.com:team/app.git"))
        self.assertEqual(
            normalize_remote("https://example.com:443/team/app"), "example.com/team/app"
        )
        self.assertEqual(normalize_remote("ssh://example.com:022/team/app"), "example.com/team/app")


class Mapping(SyncCase):
    def bundle(self):
        self.seed_notes()
        pass_file = self.a.dir / "p.txt"
        pass_file.write_text(PASSPHRASE + "\n")
        out = self.a.dir / "o.tsb"
        self.assertRan(
            self.a.run("export", "shop", "-o", str(out), "--passphrase-file", str(pass_file))
        )
        return out

    def test_normalized_remote_maps_across_machines(self):
        out = self.bundle()
        self.b.say(self.shop_b, "Hello.\ntabstop state: B has started")
        self.b.read()
        done = self.b.run("import", str(out), stdin=PASSPHRASE + "\nno\n")
        self.assertRan(done)
        self.assertIn("elsewhere-shop", done.stdout)
        self.assertIn("Nothing was changed", done.stdout)
        self.assertEqual(self.b.sql("SELECT 1 FROM note_rows WHERE type = 'decided'"), [])
        done = self.b.run("import", str(out), stdin=PASSPHRASE + "\nyes\n")
        self.assertRan(done)
        self.assertEqual(len(self.b.sql("SELECT 1 FROM note_rows WHERE type = 'decided'")), 2)

    def test_another_remote_does_not_map(self):
        out = self.bundle()
        other = self.b.repo("r2", "git@github.com:o/shop2.git")
        self.b.say(other, "Hello.\ntabstop state: B has started")
        self.b.read()
        before = self.b.digest()
        done = self.b.run("import", str(out), stdin=PASSPHRASE + "\nyes\n")
        self.assertEqual(done.returncode, 1)
        self.assertIn("github.com/o/shop", done.stderr)
        self.assertEqual(self.b.digest(), before)

    def test_no_remote_asks_for_a_name(self):
        local = self.a.repo("plain")
        self.a.say(local, "x.\ntabstop decided: a plain decision")
        self.a.read()
        pass_file = self.a.dir / "p.txt"
        pass_file.write_text(PASSPHRASE + "\n")
        out = self.a.dir / "plain.tsb"
        self.assertRan(
            self.a.run("export", "plain", "-o", str(out), "--passphrase-file", str(pass_file))
        )
        target = self.b.repo("plain-b")
        self.b.say(target, "Hello.\ntabstop state: B has started")
        self.b.read()
        done = self.b.run("import", str(out), stdin=PASSPHRASE + "\nyes\n")
        self.assertEqual(done.returncode, 1)
        self.assertIn("--project", done.stderr)
        done = self.b.run("import", str(out), "--project", "plain-b", stdin=PASSPHRASE + "\nyes\n")
        self.assertRan(done)
