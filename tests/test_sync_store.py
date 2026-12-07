"""What import leaves in the store survives a rebuild, and an erase reaches every copy
."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401


import subprocess
import sys

from synckit import PASSPHRASE, ROOT, SyncCase, age, forge, note_item


class Store(SyncCase):
    def bring(self, *makers):
        self.b.say(self.shop_b, "Hello.\ntabstop state: B has started")
        self.b.read()
        bundle = self.b.dir / f"forged{len(list(self.b.dir.glob('forged*')))}.tsb"
        bundle.write_bytes(age().encrypt(forge(makers), PASSPHRASE))
        return self.assertRan(
            self.b.run(
                "import", str(bundle), "--project", "elsewhere-shop", stdin=PASSPHRASE + "\nyes\n"
            )
        )

    def test_rebuild_keeps_what_a_bundle_brought(self):
        self.bring(
            lambda d: note_item(d, "keep1", "decided", "Kept across a rebuild"),
            lambda d: note_item(d, "keep2", "rule", "A rule that stays a suggestion"),
        )
        code = (
            f"import sys\nsys.path.insert(0, {str(ROOT / 'src')!r})\n"
            "from pathlib import Path\n"
            "from tabstop.store import connection, reader\n"
            "db = connection.connect()\n"
            f"reader.rebuild(db, Path({str(self.b.root)!r}), force=True)\n"
        )
        done = subprocess.run(
            [sys.executable, "-c", code], env=self.b.env, capture_output=True, text=True
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(
            self.b.sql("SELECT text FROM note_rows WHERE type = 'decided'"),
            [("Kept across a rebuild",)],
        )
        self.assertEqual(len(self.b.sql("SELECT 1 FROM peer_notes")), 2)
        self.assertEqual(len(self.b.sql("SELECT 1 FROM event_rows WHERE session LIKE 'imp-%'")), 1)

    def test_an_erase_blanks_a_suggested_rule(self):
        self.bring(lambda d: note_item(d, "sug1", "rule", "A rule to erase"))
        ref = self.b.sql("SELECT ref FROM peer_notes WHERE state = 'suggested'")[0][0]
        self.bring(
            lambda d: {
                "kind": "tombstone",
                "key": note_item(d, "sug1", "rule", "")["key"],
                "hlc": [1790000000001, 0, d],
                "origin": {"device": d, "tool": "claude-code", "session": "forged-session"},
                "ref": ref,
                "event_ref": "sug1",
                "position": 0,
            }
        )
        self.assertEqual(self.b.sql("SELECT text FROM peer_notes WHERE ref = ?", ref), [("",)])
        self.assertEqual(self.b.sql("SELECT action FROM actions WHERE ref = ?", ref), [("erase",)])
        listing = self.b.run("rules", "elsewhere-shop", tty=False).stdout
        self.assertNotIn("A rule to erase", listing)

    def test_a_forged_id_is_refused_whole(self):
        def liar(device):
            item = note_item(device, "lie1", "decided", "Pretends to be another note")
            item["ref"] = "d00000000"
            return item

        self.b.say(self.shop_b, "Hello.\ntabstop state: B has started")
        self.b.read()
        before = self.b.digest()
        bundle = self.b.dir / "liar.tsb"
        bundle.write_bytes(age().encrypt(forge([liar]), PASSPHRASE))
        done = self.b.run(
            "import", str(bundle), "--project", "elsewhere-shop", stdin=PASSPHRASE + "\nyes\n"
        )
        self.assertEqual(done.returncode, 1)
        self.assertIn("cannot be opened", done.stderr)
        self.assertEqual(self.b.digest(), before)
