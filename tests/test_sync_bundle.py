"""Phase 1 of sync, `tabstop export` and `tabstop import`, one test per acceptance row. Every test
drives the real command line against scratch stores. Fake crypto stands in for the age module and
`cryptography` unless TABSTOP_TEST_SYNC=real."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import json
import os
import re
import shutil
import unittest
from pathlib import Path

from synckit import PASSPHRASE, REAL, SyncCase, have_cryptography, refs_of

FIXTURES = Path(__file__).resolve().parent / "fixtures"
DATA = FIXTURES.parent / "data"
SENTENCE = "That file cannot be opened"  # the one fixed sentence every refusal says


class Export(SyncCase):
    def export(self, *extra, name="out.tsb", stdin="", project="shop", cwd=None):
        passphrase = self.a.dir / "pass.txt"
        passphrase.write_text(PASSPHRASE + "\n")
        out = self.a.dir / name
        done = self.a.run(
            "export",
            project,
            "-o",
            str(out),
            "--passphrase-file",
            str(passphrase),
            *extra,
            stdin=stdin,
            cwd=cwd,
        )
        return done, out

    def bring_b_up(self):
        self.b.say(self.shop_b, "Hello.\ntabstop state: B has started")
        self.b.read()

    def import_on_b(self, bundle: Path, answer="yes\n", *extra):
        named = extra or ("--project", "elsewhere-shop")
        return self.b.run("import", str(bundle), *named, stdin=PASSPHRASE + "\n" + answer)


class Guard(SyncCase):
    def test_export_is_a_command_after_this_change(self):
        # each command is known, so its help exits zero
        for command in ("export", "import"):
            self.assertRan(self.a.run(command, "--help", tty=False), 0)


class UndatedNote(Export):
    def test_export_names_the_note_why_and_the_next_step_and_writes_nothing(self):
        import sqlite3

        refs = self.seed_notes()
        db = sqlite3.connect(self.a.db_path)
        db.execute("UPDATE note_rows SET at = '' WHERE ref = ?", (refs["state"],))
        db.commit()
        db.close()
        done, out = self.export()
        self.assertEqual(done.returncode, 1)
        self.assertIn(refs["state"], done.stderr)
        self.assertIn("its time is missing", done.stderr)
        self.assertIn(f"tabstop erase {refs['state']}", done.stderr)
        self.assertIn("Nothing was written", " ".join(done.stderr.split()))
        self.assertFalse(out.exists())

    def test_a_to_do_with_a_far_future_time_is_named_with_the_command_that_removes_it(self):
        import sqlite3

        self.seed_notes()
        db = sqlite3.connect(self.a.db_path)
        ident = db.execute("SELECT id FROM todos").fetchone()[0]
        db.execute("UPDATE todos SET touched_at = '2999-01-01T00:00:00+00:00'")
        db.commit()
        db.close()
        done, out = self.export()
        self.assertEqual(done.returncode, 1)
        self.assertIn(f"To-do item {ident}", done.stderr)
        self.assertIn(f"tabstop todo remove {ident}", " ".join(done.stderr.split()))
        self.assertFalse(out.exists())


class RoundTrip(Export):
    def test_round_trip_keeps_refs_and_status(self):
        refs = self.seed_notes()
        self.a.run("forget", refs["state"], "--yes")
        self.a.run("todo", "add", "Second item", cwd=self.shop_a)
        self.a.say(
            self.a.repo("other", "https://github.com/o/other"), "x.\ntabstop state: other one"
        )
        self.a.read()
        done, out = self.export()
        self.assertRan(done)
        self.bring_b_up()
        done = self.assertRan(self.import_on_b(out))
        self.assertIn("3 notes", done.stdout)
        self.assertIn("1 rule", done.stdout)
        mine = refs_of(self.b)
        for name in ("state", "old", "new"):
            self.assertIn(refs[name], mine, name)
        self.assertEqual(mine[refs["new"]][2], refs["old"], "the replacement keeps its target")
        self.assertNotIn(refs["rule"], mine, "a rule is a suggestion, not a note")
        # statuses: the replaced decision and the forgotten note are not standing on B
        status = self.b.run("status", "elsewhere-shop", "--all", tty=False).stdout
        self.assertIn("Use postgres for the store", status)
        self.assertNotIn("Use sqlite for the store", status)
        self.assertNotIn("The parser is half done", status)
        self.assertNotIn("Never push on a Friday", status)
        self.assertEqual(
            self.b.sql("SELECT action FROM actions WHERE ref = ?", refs["state"]), [("forget",)]
        )
        self.assertEqual(len(self.b.sql("SELECT 1 FROM todos")), 2)
        rules = self.b.run("rules", "elsewhere-shop", tty=False).stdout
        self.assertIn("Never push on a Friday", rules)
        self.assertIn(refs["rule"], rules)
        # the other projects never left A
        text = self.b.run("search", "other one", tty=False).stdout
        self.assertIn("Nothing matches", text)


class Corruption(Export):
    def test_any_change_is_refused_and_writes_nothing(self):
        self.seed_notes()
        done, out = self.export()
        self.assertRan(done)
        self.bring_b_up()
        good = out.read_bytes()
        before = self.b.digest()
        cases = {"wrong passphrase": (good, "not the passphrase\n")}
        for at in (0, 5, len(good) // 3, len(good) // 2, len(good) - 40, len(good) - 1):
            data = bytearray(good)
            data[at] ^= 0x01
            cases[f"flip {at}"] = (bytes(data), PASSPHRASE + "\n")
        for cut in (0, 10, len(good) // 2, len(good) - 1):
            cases[f"cut {cut}"] = (good[:cut], PASSPHRASE + "\n")
        for label, (data, secret) in cases.items():
            bad = self.b.dir / "bad.tsb"
            bad.write_bytes(data)
            done = self.b.run("import", str(bad), stdin=secret + "yes\n")
            self.assertEqual(done.returncode, 1, f"{label}: {done.stdout!r} {done.stderr!r}")
            self.assertIn(SENTENCE, done.stderr, label)
            self.assertEqual(self.b.digest(), before, f"{label} changed the store")

    def test_work_factor_above_cap_is_refused_before_work(self):
        self.seed_notes()
        self.bring_b_up()
        if REAL:
            self.skipTest("the fake container writes the work factor by hand")
        from fakesync import Age

        data = bytearray(Age().encrypt(b"x" * 40, PASSPHRASE, log_n=21))
        bad = self.b.dir / "heavy.tsb"
        bad.write_bytes(bytes(data))
        before = self.b.digest()
        done = self.b.run("import", str(bad), stdin=PASSPHRASE + "\nyes\n")
        self.assertEqual(done.returncode, 1)
        self.assertIn("work factor", done.stderr.lower())
        self.assertEqual(self.b.digest(), before)


class Erase(Export):
    def erased_note_bundle(self):
        refs = self.seed_notes()
        done, out = self.export()
        self.assertRan(done)
        return refs, out

    def test_old_bundle_cannot_bring_back_an_erase(self):
        refs = self.seed_notes()
        done, out = self.export()
        self.assertRan(done)
        self.bring_b_up()
        self.assertRan(self.import_on_b(out))
        self.b.run("erase", refs["old"], "--yes")
        done = self.assertRan(self.import_on_b(out))
        self.assertIn("3 notes skipped, erased here", done.stdout)
        self.assertEqual(
            self.b.sql("SELECT text FROM note_rows WHERE ref = ?", refs["old"]), [("",)]
        )

    def test_stale_bundle_cannot_resurrect_a_local_erase(self):
        # B read the note from its own transcript, then erased it; the bundle carries the same note
        refs = self.seed_notes()
        done, out1 = self.export(name="one.tsb")
        self.assertRan(done)
        self.b.say(
            self.shop_b,
            "Done.\ntabstop state: The parser is half done\n"
            "tabstop decided: Use sqlite for the store\ntabstop rule: Never push on a Friday",
            uuids=["e1"],
        )
        self.b.read()
        self.assertRan(self.b.run("erase", refs["old"], "--yes"))
        done = self.assertRan(self.import_on_b(out1))
        self.assertIn("3 notes skipped, erased here", done.stdout)
        self.assertEqual(
            self.b.sql("SELECT text FROM note_rows WHERE ref = ?", refs["old"]), [("",)]
        )
        # A erases the note, exports again; B applies the tombstone without error
        self.assertRan(self.a.run("erase", refs["old"], "--yes"))
        done, out2 = self.export(name="two.tsb")
        self.assertRan(done)
        self.assertRan(self.import_on_b(out2))
        self.assertEqual(
            self.b.sql("SELECT text FROM note_rows WHERE ref = ?", refs["old"]), [("",)]
        )

    def test_tombstone_also_stops_notes_imported_later(self):
        refs = self.seed_notes()
        done, old = self.export(name="old.tsb")
        self.assertRan(done)
        self.assertRan(self.a.run("erase", refs["state"], "--yes"))
        done, new = self.export(name="new.tsb")
        self.assertRan(done)
        self.bring_b_up()
        self.assertRan(self.import_on_b(new))
        erased = "SELECT 1 FROM actions WHERE ref = ? AND action = 'erase'"
        self.assertEqual(self.b.sql(erased, refs["state"]), [(1,)])
        done = self.assertRan(self.import_on_b(old))
        self.assertIn("skipped, erased here", done.stdout)
        self.assertEqual(self.b.sql("SELECT text FROM note_rows WHERE ref = ?", refs["state"]), [])


class Passphrases(Export):
    def test_generated_passphrase_and_short_ones_refused(self):
        self.seed_notes()
        out = self.a.dir / "gen.tsb"
        done = self.assertRan(self.a.run("export", "shop", "-o", str(out)))
        words = re.findall(r"The passphrase is (\S+)", done.stdout)
        self.assertEqual(len(words), 1, done.stdout)
        self.assertGreaterEqual(len(words[0]), 12)
        for label, content in (("empty", ""), ("short", "short\n")):
            file = self.a.dir / f"{label}.txt"
            file.write_text(content)
            target = self.a.dir / f"{label}.tsb"
            done = self.a.run("export", "shop", "-o", str(target), "--passphrase-file", str(file))
            self.assertEqual(done.returncode, 1, label)
            self.assertFalse(target.exists(), label)

    def test_typed_passphrase_is_asked_twice(self):
        self.seed_notes()
        out = self.a.dir / "typed.tsb"
        done = self.a.run(
            "export",
            "shop",
            "-o",
            str(out),
            "--type-passphrase",
            stdin=PASSPHRASE + "\nanother passphrase here\n",
        )
        self.assertEqual(done.returncode, 1)
        self.assertFalse(out.exists())
        done = self.a.run(
            "export", "shop", "-o", str(out), "--type-passphrase", stdin=(PASSPHRASE + "\n") * 2
        )
        self.assertRan(done)
        self.assertTrue(out.exists())


class Clear(Export):
    def test_bundle_holds_no_project_name_in_clear(self):
        folder = self.a.repo("zephyrquartz-app", "https://example.org/zq/zephyrquartz-secret-repo")
        self.a.say(folder, "x.\ntabstop state: working on it")
        self.a.read()
        done = self.a.run("export", "zephyrquartz-app", "--passphrase-file", str(self._pass()))
        self.assertRan(done)
        name = re.search(r"(tabstop-\d{4}-\d{2}-\d{2}\.tsb)", done.stdout).group(1)
        data = (self.a.dir / name).read_bytes()
        for word in (b"zephyrquartz", b"zq/", b"example.org", b"tabstop-bundle"):
            self.assertNotIn(word, data)
        self.assertNotIn("zephyrquartz", name)
        from datetime import datetime, timezone

        self.assertEqual(name, f"tabstop-{datetime.now(timezone.utc):%Y-%m-%d}.tsb")

    def _pass(self):
        file = self.a.dir / "pass.txt"
        file.write_text(PASSPHRASE + "\n")
        return file


class OutputFile(Export):
    def test_output_file_is_safe(self):
        self.seed_notes()
        done, out = self.export()
        self.assertRan(done)
        self.assertEqual(oct(out.stat().st_mode & 0o777), "0o600")
        again, _ = self.export()
        self.assertEqual(again.returncode, 1)
        self.assertIn("--overwrite", again.stderr)
        self.assertRan(self.export("--overwrite")[0])
        self.assertEqual([p.name for p in self.a.dir.glob(".*tmp*")], [], "no partial file is left")

    def test_first_export_says_it_made_keys(self):
        self.seed_notes()
        self.assertFalse(self.a.sync_dir.exists())
        done, _ = self.export()
        self.assertRan(done)
        self.assertIn("made this device's keys", done.stdout.lower())
        self.assertEqual(oct(self.a.sync_dir.stat().st_mode & 0o777), "0o700")
        names = sorted(p.name for p in self.a.sync_dir.iterdir())
        self.assertEqual(names, ["agreement.key", "device.json", "signing.key"])
        for key in ("agreement.key", "signing.key"):
            self.assertEqual(oct((self.a.sync_dir / key).stat().st_mode & 0o777), "0o600")
        first = json.loads((self.a.sync_dir / "device.json").read_text())
        self.assertRan(self.export("--overwrite")[0])
        self.assertIn("made", done.stdout.lower())
        again = json.loads((self.a.sync_dir / "device.json").read_text())
        self.assertEqual(first["id"], again["id"], "the second export keeps the device")
        self.assertNotIn("made this device's keys", self.export("--overwrite")[0].stdout.lower())


class Missing(Export):
    def test_clear_message_without_cryptography(self):
        self.seed_notes()
        done = self.a.run(
            "export",
            "shop",
            "-o",
            str(self.a.dir / "x.tsb"),
            "--passphrase-file",
            str(self._pass()),
            nocrypto=True,
        )
        self.assertEqual(done.returncode, 1)
        self.assertIn("tabstop[sync]", done.stderr)
        self.assertFalse((self.a.dir / "x.tsb").exists())

    def _pass(self):
        file = self.a.dir / "pass.txt"
        file.write_text(PASSPHRASE + "\n")
        return file


class PlainInstall(Export):
    """An install without the [sync] extra, with the real age module and no cryptography."""

    def test_export_names_the_extra_and_writes_nothing(self):
        self.seed_notes()
        out = self.a.dir / "plain.tsb"
        done = self.a.run("export", "shop", "-o", str(out), plain=True, nocrypto=True)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("uv tool install 'tabstop[sync]'", " ".join(done.stderr.split()))
        self.assertFalse(out.exists())


class ImportIntoAFolderOfAnotherName(Export):
    def test_a_project_nobody_has_says_nothing_was_imported_and_how_to_fix_it(self):
        self.seed_notes()
        done, out = self.export()
        self.assertRan(done)
        self.bring_b_up()
        done = self.import_on_b(out, "yes\n", "--project", "shop")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        said = " ".join(done.stderr.split())
        self.assertIn("Nothing was imported", said)
        self.assertIn("no project named shop", said)
        self.assertIn("folder", said)
        self.assertIn("--project", said)


class Golden(SyncCase):
    def golden(self) -> bytes:
        return (FIXTURES / "golden-bundle-body.json").read_bytes()

    def test_golden_body_names_every_kind_and_field(self):
        body = json.loads(self.golden())
        self.assertEqual(body["format"], "tabstop-bundle")
        self.assertEqual(body["v"], 1)
        kinds = {item["kind"] for item in body["items"]}
        self.assertEqual(kinds, {"note", "action", "tombstone", "todo"})
        fields = {
            "note": {
                "kind",
                "key",
                "hlc",
                "origin",
                "ref",
                "event_ref",
                "position",
                "type",
                "named",
                "text",
                "target",
                "target_key",
                "at",
            },
            "action": {"kind", "key", "hlc", "origin", "ref", "action", "at"},
            "tombstone": {"kind", "key", "hlc", "origin", "ref", "event_ref", "position"},
            "todo": {
                "kind",
                "key",
                "hlc",
                "origin",
                "id",
                "text",
                "who",
                "added_at",
                "touched_at",
                "done_at",
            },
        }
        for item in body["items"]:
            self.assertEqual(set(item), fields[item["kind"]], item["kind"])
        self.assertEqual(set(body), {"format", "v", "created", "device", "project", "items", "sig"})

    @unittest.skipUnless(have_cryptography(), "the frozen signature is a real Ed25519 one")
    def test_golden_bundle_still_imports(self):
        import importlib.util

        from fakesync import Age
        from tabstop.core.notes import note_ref

        self.assertIsNotNone(importlib.util.find_spec("tabstop.sync"), "tabstop.sync exists")
        from tabstop.sync import cipher

        age = cipher.get() if REAL else Age()
        self.b.say(self.shop_b, "Hello.\ntabstop state: B has started")
        self.b.read()
        bundle = self.b.dir / "golden.tsb"
        if REAL:  # the frozen file, written once by the real module and opened as it is
            bundle.write_bytes((DATA / "golden-bundle.tsb").read_bytes())
        else:
            bundle.write_bytes(age.encrypt(self.golden(), PASSPHRASE))
        done = self.b.run(
            "import",
            str(bundle),
            "--project",
            "elsewhere-shop",
            stdin=PASSPHRASE + "\nyes\n",
            real_sign=True,
        )
        self.assertRan(done)
        refs = refs_of(self.b)
        self.assertEqual(refs[note_ref("state", "g1", 0)][1], "Golden state note")
        self.assertEqual(
            refs[note_ref("open", "g3", 0)][2],
            note_ref("open", "g2", 0),
            "the replacement targets the old note",
        )
        self.assertEqual(refs[note_ref("open", "g2", 0)][1], "Golden item one")
        self.assertNotIn(note_ref("rule", "g4", 0), refs)
        self.assertEqual(
            self.b.sql("SELECT action FROM actions WHERE ref = ?", note_ref("state", "g1", 0)),
            [("forget",)],
        )
        self.assertEqual(
            self.b.sql("SELECT action FROM actions WHERE ref = ?", note_ref("state", "g6", 0)),
            [("erase",)],
        )
        self.assertEqual(
            self.b.sql("SELECT text FROM todos WHERE id = 't0000000a'"), [("Golden todo",)]
        )
        self.assertEqual(
            self.b.sql(
                "SELECT text, state FROM peer_notes WHERE ref = ?", note_ref("rule", "g4", 0)
            ),
            [("Golden rule one", "suggested")],
        )


@unittest.skipUnless(REAL, "needs the real age module: TABSTOP_TEST_SYNC=real")
class RealAge(Export):
    def test_frozen_golden_file_opens_to_the_golden_body(self):
        from tabstop.sync import age

        frozen = (DATA / "golden-bundle.tsb").read_bytes()
        self.assertEqual(age.decrypt(frozen, PASSPHRASE), self.golden())

    def golden(self) -> bytes:
        return (FIXTURES / "golden-bundle-body.json").read_bytes()

    def test_bundle_is_a_valid_age_file(self):
        self.seed_notes()
        done, out = self.export()
        self.assertRan(done)
        self.assertTrue(out.read_bytes().startswith(b"age-encryption.org/v1\n-> scrypt "))


@unittest.skipUnless(
    REAL and shutil.which("age") and hasattr(os, "fork"),
    "needs TABSTOP_TEST_SYNC=real and the age tool on PATH",
)
class AgeTool(Export):
    """The age command opens what an export writes and what the frozen golden file holds."""

    def test_age_opens_an_exported_bundle(self):
        from test_sync_age import pty_run

        self.seed_notes()
        done, out = self.export()
        self.assertRan(done)
        code, shown = pty_run(
            ["age", "-d", "-o", "plain.json", out.name], PASSPHRASE, str(out.parent)
        )
        self.assertEqual(code, 0, shown)
        body = json.loads((out.parent / "plain.json").read_bytes())
        self.assertEqual(body["format"], "tabstop-bundle")
        self.assertTrue(body["items"])

    def test_age_opens_the_frozen_golden_file(self):
        from test_sync_age import pty_run

        shutil.copy(DATA / "golden-bundle.tsb", self.a.dir / "golden.tsb")
        code, shown = pty_run(
            ["age", "-d", "-o", "plain.json", "golden.tsb"], PASSPHRASE, str(self.a.dir)
        )
        self.assertEqual(code, 0, shown)
        self.assertEqual((self.a.dir / "plain.json").read_bytes(), self.golden())

    def golden(self) -> bytes:
        return (FIXTURES / "golden-bundle-body.json").read_bytes()


if __name__ == "__main__":
    unittest.main()
