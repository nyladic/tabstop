"""Project identity is the normalized git remote, so a Linux path and a Mac path are one project
."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401


import unittest

from synckit import PASSPHRASE, SyncCase

# The 0.5.0 key format: a remote and the key it gets. A key is part of the file contract, so a
# change here makes every file made before it ask for --project.
KEYS = {
    "https://github.com/o/r": "https://github.com/o/r",
    "HTTPS://GitHub.com:443/o/r.git/": "https://github.com/o/r",
    "http://h.com:80/o/r": "http://h.com/o/r",
    "https://h.com:8443/o/r": "https://h.com:8443/o/r",
    "https://h.com:65535/o/r": "https://h.com:65535/o/r",
    "https://h.com:1/o/r": "https://h.com:1/o/r",
    "https://h.com/o%2Dp/r%41": "https://h.com/o-p/rA",
    "ssh://git@github.com:22/o/r.git": "ssh://git@github.com/o/r",
    "ssh://git@h.com:022/o/r": "ssh://git@h.com/o/r",
    "ssh://git@h.com:2222/team/app.git": "ssh://git@h.com:2222/team/app",
    "ssh://git@h.com/O/r": "ssh://git@h.com/O/r",
    "ssh://alice@h.com/proj.git": "ssh://alice@h.com/proj",
    "git+ssh://git@h.com:22/o/r.git": "git+ssh://git@h.com/o/r",
    "ssh+git://h.com/o/r": "ssh+git://h.com/o/r",
    "git://h.com:9418/o/r.git": "git://h.com/o/r",
    "git@github.com:o/r.git/": "scp://git@github.com/o/r",
    "alice@h.com:proj.git": "scp://alice@h.com/proj",
    "bob@h.com:proj.git": "scp://bob@h.com/proj",
    "git@H.com:o/r": "scp://git@h.com/o/r",
    "https://[2001:DB8::1]/o/r": "https://[2001:db8::1]/o/r",
    "ssh://git@[2001:db8::1]:2222/o/r": "ssh://git@[2001:db8::1]:2222/o/r",
    "ssh://git@[2001:db8::1]:22/o/r": "ssh://git@[2001:db8::1]/o/r",
}
REFUSED = (
    "",
    "/srv/git/local.git",
    "./local",
    "~/local",
    "file:///srv/git/app.git",
    "file://localhost/srv/git/app.git",
    "ftp://h.com/o/r",
    "git+https://h.com/o/r",
    # a home folder is each login's own
    "ssh://git@h.com/~/proj.git",
    "ssh://git@h.com/~alice/proj",
    "git@h.com:~/proj.git",
    "git@h.com:o/~r",
    "ssh://git@h.com/%7E/proj",
    "ssh://git@h.com/%7ealice/proj",
    # git sends an scp path relative to the login's home, and with no user the login is ours
    "h.com:o/r",
    "H.com:proj.git",
    # secrets
    "https://token@github.com/o/r",
    "https://@github.com/o/r",
    "https://ada:pw@github.com/o/r",
    "ssh://ada:pw@h.com/o/r",
    "git://ada@h.com/o/r",
    "https://h.com/",
    # a query or a fragment is never dropped silently
    "https://h.com/o/r?tab=x",
    "https://h.com/o/r#frag",
    "ssh://git@h.com/o/r?x",
    "git@h.com:o/r#x",
    "https://h.com/o/r%3Fx",
    "https://h.com/o/r%23x",
    "https://h.com/o/r%20x",
    # percent-encoding that is still there after one decoding, and any in an scp path or a host
    "https://h.com/o/r%2525",
    "git@h.com:o/r%20x",
    "https://h%2Ecom/o/r",
    "https://h.com/o/r%",
    "https://h.com/o/r%zz",
    "https://h.com/o/%ff",
    # ports
    "https://h.com:0/o/r",
    "https://h.com:65536/o/r",
    "https://h.com:99999999999/o/r",
    "https://h.com:http/o/r",
    "https://h.com:/o/r",
    "ssh://git@h.com:-1/o/r",
    "ssh://git@[2001:db8::1]:0/o/r",
    # white space, leading, trailing or inside
    " https://github.com/o/r",
    "https://github.com/o/r ",
    "https://github.com/o/r\n",
    "https://github.com/o/ r",
    "git@h.com:o/ r",
    # Windows paths and back slashes
    "C:\\repos\\app",
    "C:/repos/app",
    "c:\\repos\\app.git",
    "https://h.com/o\\r",
    "git@h.com:o\\r",
    # loopback and unspecified hosts name each machine itself
    "https://localhost/o/r",
    "https://LOCALHOST:8443/o/r",
    "ssh://git@localhost/o/r",
    "git@localhost:o/r",
    "https://127.0.0.1/o/r",
    "https://127.1.2.3/o/r",
    "ssh://git@127.0.0.1:2222/o/r",
    "git@127.0.0.1:o/r",
    "https://0.0.0.0/o/r",
    "https://[::1]/o/r",
    "ssh://git@[::1]:2222/o/r",
    "https://[::ffff:127.0.0.1]/o/r",
    "https://[::]/o/r",
    "https://foo.localhost/o/r",
    "https://localhost./o/r",
    "https://127.1/o/r",
    "https://2130706433/o/r",
    "https://0x7f.0.0.1/o/r",
)


class Normalize(unittest.TestCase):
    def test_the_key_of_every_accepted_form_is_frozen(self):
        import importlib.util

        self.assertIsNotNone(importlib.util.find_spec("tabstop.sync"), "tabstop.sync exists")
        from tabstop.sync.identity import normalize_remote

        for remote, key in KEYS.items():
            self.assertEqual(normalize_remote(remote), key, remote)

    def test_a_remote_that_does_not_name_one_thing_everywhere_has_no_key(self):
        from tabstop.sync.identity import normalize_remote

        for remote in REFUSED:
            self.assertEqual(normalize_remote(remote), "", remote)

    def test_different_spellings_are_different_projects(self):
        from tabstop.sync.identity import normalize_remote as norm

        apart = (
            ("ssh://alice@h.com/proj.git", "ssh://bob@h.com/proj.git"),
            ("alice@h.com:proj.git", "bob@h.com:proj.git"),
            ("git+ssh://git@h.com/o/r", "git@h.com:o/r"),
            ("git+ssh://git@h.com/o/r", "ssh://git@h.com/o/r"),
            ("https://h.com/o/r", "git@h.com:o/r"),
            ("https://h.com/o/r", "ssh://git@h.com/o/r"),
            ("ssh://git@h.com:2222/o/r", "ssh://git@h.com:3333/o/r"),
            ("ssh://git@h.com:2222/o/r", "ssh://git@h.com/o/r"),
            ("ssh://git@h.com/O/r", "ssh://git@h.com/o/r"),
            ("https://[2001:db8::1]/o/r", "https://[2001:db8::2]/o/r"),
        )
        for one, other in apart:
            self.assertNotEqual(norm(one), "", one)
            self.assertNotEqual(norm(one), norm(other), (one, other))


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
