"""Project identity is the normalized git remote, so a Linux path and a Mac path are one project
."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401


import unittest

from synckit import PASSPHRASE, SyncCase


class Normalize(unittest.TestCase):
    def test_only_trivial_differences_are_the_same_remote(self):
        import importlib.util

        self.assertIsNotNone(importlib.util.find_spec("tabstop.sync"), "tabstop.sync exists")
        from tabstop.sync.identity import normalize_remote as norm

        same = (
            ("https://github.com/o/r", "HTTPS://GitHub.com/o/r.git/"),
            ("https://github.com/o/r", "https://github.com:443/o/r"),
            ("ssh://git@github.com/o/r", "ssh://git@GITHUB.com:22/o/r.git"),
            ("git@github.com:o/r", "git@github.com:o/r.git/"),
        )
        for one, other in same:
            self.assertEqual(norm(one), norm(other), (one, other))
            self.assertNotEqual(norm(one), "", one)
        self.assertEqual(norm(""), "")
        self.assertEqual(norm("/srv/git/local.git"), "")

    def test_different_spellings_are_different_projects(self):
        from tabstop.sync.identity import normalize_remote as norm

        apart = (
            ("ssh://alice@h.com/~/proj.git", "ssh://bob@h.com/~/proj.git"),
            ("alice@h.com:proj.git", "bob@h.com:proj.git"),
            ("git+ssh://git@h.com/o/r", "git@h.com:o/r"),
            ("git+ssh://git@h.com/o/r", "ssh://git@h.com/o/r"),
            ("https://h.com/o/r", "git@h.com:o/r"),
            ("https://h.com/o/r", "ssh://git@h.com/o/r"),
            ("ssh://git@h.com:2222/o/r", "ssh://git@h.com:3333/o/r"),
            ("ssh://git@h.com:2222/o/r", "ssh://git@h.com/o/r"),
            ("ssh://git@h.com/O/r", "ssh://git@h.com/o/r"),
        )
        for one, other in apart:
            self.assertNotEqual(norm(one), norm(other), (one, other))

    def test_a_credential_in_an_http_remote_is_never_a_key(self):
        from tabstop.sync.identity import normalize_remote as norm

        for url in ("https://token123@github.com/o/r", "https://ada:pw@github.com/o/r"):
            self.assertEqual(norm(url), "", url)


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

    def test_the_same_repository_spelled_another_way_needs_a_name(self):
        out = self.bundle()
        other = self.b.repo("ssh-shop", "git@github.com:o/shop.git")
        self.b.say(other, "Hello.\ntabstop state: B has started")
        self.b.read()
        before = self.b.digest()
        done = self.b.run("import", str(out), stdin=PASSPHRASE + "\nyes\n")
        self.assertEqual(done.returncode, 1)
        self.assertIn("--project NAME", done.stderr)
        self.assertEqual(self.b.digest(), before)
        done = self.b.run("import", str(out), "--project", "ssh-shop", stdin=PASSPHRASE + "\nyes\n")
        self.assertRan(done)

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
