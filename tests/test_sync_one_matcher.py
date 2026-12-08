"""Every spelling of a project's folder is swapped for the token in a real export, proved on the
decrypted bundle: the one matcher in core/pathmatch.py serves export and home masking."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import json
import os
import unicodedata
from pathlib import Path

from synckit import PASSPHRASE, SyncCase, age

TOKEN = "<tabstop:project-folder>"


class OneMatcher(SyncCase):
    def exported(self, project: str) -> str:
        passphrase = self.a.dir / "pass.txt"
        passphrase.write_text(PASSPHRASE + "\n")
        out = self.a.dir / f"{project}.tsb"
        self.assertRan(
            self.a.run("export", project, "-o", str(out), "--passphrase-file", str(passphrase))
        )
        body = json.loads(age().decrypt(out.read_bytes(), PASSPHRASE).decode())
        return " ".join(item.get("text", "") for item in body["items"])

    def test_every_spelling_of_the_root_is_gone_from_the_bundle(self):
        real = str(self.shop_a)
        forms = {
            "flag-I": f"gcc -I{real}/include -L{real}/lib",
            "flag-C": f"git -C{real} status",
            "double-slash-lead": f"//{real.lstrip('/')}/x",
            "double-slash-mid": real.replace("/", "//") + "/x",
            "json-slash": real.replace("/", "\\/") + "\\/x",
            "percent-2F": real.replace("/", "%2F") + "%2Fx",
            "percent-2f": real.replace("/", "%2f") + "%2fx",
            "file-url": f"file://{real}/x",
        }
        say = "Done.\n" + "\n".join(f"tabstop state: {name} {text}" for name, text in forms.items())
        self.a.say(self.shop_a, say)
        self.a.read()
        text = self.exported("shop")
        for name in forms:
            with self.subTest(form=name):
                self.assertIn(name, text)  # the note survived
        self.assertNotIn(self.shop_a.name + "/", text.replace(TOKEN, ""))
        self.assertNotIn(str(self.a.dir), text)
        self.assertNotIn(str(self.a.dir).replace("/", "%2F"), text)
        self.assertNotIn(str(self.a.dir).replace("/", "%2f"), text)
        self.assertNotIn(str(self.a.dir).replace("/", "\\/"), text)
        self.assertEqual(text.count(TOKEN), 9)

    def test_a_link_that_is_not_registered_is_left_as_written_and_the_doc_says_so(self):
        real = str(self.shop_a)
        near = self.a.dir / "alias"
        os.symlink(real, near)
        deep = self.a.dir
        for part in ("d1", "d2", "d3", "d4", "d5", "d6", "d7", "d8", "d9", "d10", "d11", "d12"):
            deep = deep / part
        deep.parent.mkdir(parents=True)
        os.symlink(real, deep)  # more than 12 components below the root
        self.a.say(
            self.shop_a, f"Done.\ntabstop state: near {near}/src far {deep}/src plain {real}/x"
        )
        self.a.read()
        text = self.exported("shop")
        self.assertIn(f"{near}/src", text)
        self.assertIn(f"{deep}/src", text)
        self.assertEqual(text.count(TOKEN), 1)  # only the registered spelling
        reference = (Path(__file__).resolve().parents[1] / "docs" / "reference.md").read_text()
        self.assertIn("is not recognized and stays as the note wrote it", reference)

    def test_composed_and_decomposed_names_and_any_case_escapes(self):
        folder = self.a.repo("café", "https://github.com/o/cafe")
        decomposed = unicodedata.normalize("NFD", str(folder))
        lower = str(folder).replace("é", "%c3%a9")
        upper = str(folder).replace("é", "%C3%A9")
        self.a.say(
            folder,
            f"Done.\ntabstop state: nfd {decomposed}/x\ntabstop state: low {lower}/x\n"
            f"tabstop state: up {upper}/x",
        )
        self.a.read()
        text = self.exported("café")
        for name in ("nfd", "low", "up"):
            self.assertIn(name, text)
        self.assertNotIn("caf", text.replace("cafe", ""))
        self.assertEqual(text.count(TOKEN), 3)
