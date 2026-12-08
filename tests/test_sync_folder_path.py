"""The project's own folder never leaves in a bundle: export swaps it for one fixed token inside
note text, and import puts the folder it runs in back. Any other absolute path stays as written."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import json

from synckit import PASSPHRASE, SyncCase, age

TOKEN = "<tabstop:project-folder>"  # the literal the README and reference document


class FolderPath(SyncCase):
    def export_body(self) -> tuple[dict, str]:
        passphrase = self.a.dir / "pass.txt"
        passphrase.write_text(PASSPHRASE + "\n")
        out = self.a.dir / "out.tsb"
        self.assertRan(
            self.a.run("export", "shop", "-o", str(out), "--passphrase-file", str(passphrase))
        )
        raw = age().decrypt(out.read_bytes(), PASSPHRASE).decode()
        return json.loads(raw), out.as_posix()

    def say_paths(self):
        other = "/srv/elsewhere/tool"
        sibling = f"{self.shop_a}2/build"
        self.a.say(
            self.shop_a,
            f"Done.\ntabstop decided: the build is in {self.shop_a}/out and {self.shop_a}.\n"
            f"tabstop state: see {other} and {sibling} but not {self.shop_a}.git",
        )
        self.a.read()
        return other, sibling

    def test_the_project_folder_is_a_token_in_the_file_and_other_paths_stay(self):
        other, sibling = self.say_paths()
        body, _ = self.export_body()
        texts = " ".join(item.get("text", "") for item in body["items"])
        self.assertNotIn(str(self.shop_a) + "/out", texts)
        self.assertNotIn(str(self.shop_a) + " ", texts)
        self.assertIn(f"the build is in {TOKEN}/out and {TOKEN}.", texts)
        self.assertIn(other, texts)  # a different path is the person's own words
        self.assertIn(sibling, texts)  # shop2 is another folder, not a part of shop
        self.assertIn(f"{self.shop_a}.git", texts)

    def test_the_token_becomes_the_folder_import_runs_in(self):
        self.say_paths()
        _, out = self.export_body()
        self.b.say(self.shop_b, "Hello.\ntabstop state: B has started")
        self.b.read()
        import shutil

        moved = self.b.dir / "in.tsb"
        shutil.copy(out, moved)
        done = self.b.run(
            "import", str(moved), "--project", "elsewhere-shop", stdin=PASSPHRASE + "\nyes\n"
        )
        self.assertRan(done)
        stored = " ".join(row[0] for row in self.b.sql("SELECT text FROM note_rows"))
        self.assertIn(f"the build is in {self.shop_b}/out and {self.shop_b}.", stored)
        self.assertNotIn(TOKEN, stored)
        self.assertNotIn(f"is in {self.shop_a}", stored)

    def test_a_file_url_with_any_host_part_is_swapped_and_the_host_is_dropped(self):
        from tabstop.sync import items

        folder = "/srv/my shop"
        for host in ("", "localhost", "my-laptop.local", "user@box", "127.0.0.1:80"):
            for scheme in ("file", "FILE", "File"):
                for path in ("/srv/my shop", "/srv/my%20shop"):
                    with self.subTest(host=host, scheme=scheme, path=path):
                        got = items.clean_text(f"see {scheme}://{host}{path}/x.", [folder])
                        self.assertEqual(got, f"see {scheme}://{TOKEN}/x.")
        self.assertEqual(
            items.clean_text("file://localhost//srv/my shop/x", [folder]), f"file://{TOKEN}/x"
        )
        for other in ("file://localhost/srv/my shop2/x", "file://h/a/srv/my shop"):
            with self.subTest(other=other):
                self.assertEqual(items.clean_text(other, [folder]), other)

    def test_a_file_url_and_a_darwin_case_difference_are_swapped_too(self):
        from unittest import mock

        from tabstop.sync import items

        folder = "/srv/shop"
        self.assertEqual(
            items.clean_text("see file:///srv/shop/x and (/srv/shop)", [folder]),
            f"see file://{TOKEN}/x and ({TOKEN})",
        )
        self.assertEqual(items.clean_text("a/srv/shop b", [folder]), "a/srv/shop b")
        with mock.patch("sys.platform", "linux"):
            self.assertEqual(items.clean_text("/SRV/Shop/x", [folder]), "/SRV/Shop/x")
        with mock.patch("sys.platform", "darwin"):
            self.assertEqual(items.clean_text("/SRV/Shop/x", [folder]), f"{TOKEN}/x")
