"""A folder can be reached by more than one path: macOS keeps /var, /etc and /tmp as links into
/private, and a home folder can be
a link. Tabstop names folders by their real path, so every place that compares or prints one must
agree across the aliases."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))

from linkkit import make_link
from tabstop.core import projects
from tabstop.render import text
from tabstop.store import paths


class Aliases(unittest.TestCase):
    def setUp(self):
        # Under the checkout, not under /tmp: a path in /tmp is a temporary folder whatever it is
        # called, which would hide the aliases.
        self.base = Path(
            os.path.realpath(tempfile.mkdtemp(prefix="tabstop-alias-", dir=HERE.parent))
        )
        self.addCleanup(shutil.rmtree, self.base, True)
        self.real = self.base / "real"
        (self.real / "shop").mkdir(parents=True)
        self.link = self.base / "link"
        make_link(self.link, self.real)

    def test_a_home_reached_through_a_link_still_prints_with_a_tilde(self):
        for home in (str(self.link), str(self.real)):
            with mock.patch.dict(os.environ, {"HOME": home}):
                self.assertEqual(text.tilde(str(self.real / "shop")), "~/shop", home)
                self.assertEqual(text.tilde(str(self.link / "shop")), "~/shop", home)
                self.assertEqual(paths.tilde(self.real / "shop"), "~/shop", home)
                self.assertEqual(text.tilde("/elsewhere/shop"), "/elsewhere/shop")

    def test_a_temporary_folder_given_as_a_link_is_compared_by_its_real_path(self):
        with mock.patch.object(
            tempfile, "gettempdir", lambda: str(self.link)
        ):  # TMPDIR through a link, the project's real path under it
            self.assertTrue(projects.is_throwaway(str(self.real / "shop")))
            self.assertFalse(projects.is_throwaway("/elsewhere/shop"))

    def test_a_transcript_folder_named_from_the_macos_alias_still_belongs_to_the_real_root(self):
        root = "/private/var/folders/xy/T/shop"
        with mock.patch.object(os.path, "islink", lambda path: path == "/var"):  # as on macOS
            self.assertTrue(projects.holds_slug(root, projects.slug("/var/folders/xy/T/shop")))
            self.assertTrue(projects.holds_slug(root, projects.slug(root)))
            self.assertFalse(projects.holds_slug(root, projects.slug("/var/folders/xy/T/shop2")))
            self.assertFalse(projects.holds_slug("/home/me/var/shop", projects.slug("/var/shop")))
            # only a verified alias counts: /private/work is a real folder, not a link to /work
            self.assertFalse(projects.holds_slug("/private/work/shop", projects.slug("/work/shop")))
            self.assertFalse(
                projects.holds_slug("/private/etc/shop", projects.slug("/etc/shop"))
            )  # /etc is no link here
        with mock.patch.object(
            os.path,
            "islink",
            lambda _path: False,
        ):  # explicit, whatever this host's /var is
            self.assertFalse(
                projects.holds_slug(root, projects.slug("/var/folders/xy/T/shop")),
                "no alias where /var is no link",
            )

    def test_a_name_from_the_macos_alias_is_checked_against_the_owners_under_private(self):
        """real_owners does not follow the /var link, so the alias name alone finds no owner and
        would be admitted without the ownership
        check; the folders under /private own it, and an independent repository nested in the chosen
        root must still be refused."""
        seen = []
        links = mock.patch.object(os.path, "islink", lambda path: path == "/var")  # as on macOS
        links.start()
        self.addCleanup(links.stop)
        owners = {
            "-private-var-folders-xy-T-shop-inner": [
                "/private/var/folders/xy/T/shop/inner",
                "/private/var/folders/xy/T/shop-inner",
            ]
        }
        with (
            mock.patch.object(
                projects, "real_owners", lambda name: seen.append(name) or owners.get(name, [])
            ),
            mock.patch.object(projects, "worktrees", lambda _folder: []),
            mock.patch.object(projects, "listing", lambda _folder: ["inner"]),
        ):
            found = projects.hold_owners(
                "-var-folders-xy-T-shop-inner", ["/private/var/folders/xy/T/shop"]
            )
            self.assertIn("-private-var-folders-xy-T-shop-inner", seen)
            self.assertEqual(found, frozenset(owners["-private-var-folders-xy-T-shop-inner"]))
            self.assertFalse(
                projects.owners_in_scope(found, ["/private/var/folders/xy/T/shop"]),
                "two folders share the name: it proves nothing",
            )


if __name__ == "__main__":
    unittest.main()
