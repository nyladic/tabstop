"""The shell scripts run on macOS, whose bash is 3.2, so they use nothing that bash 4 added.

A bash 4 name under set -u fails there as an unbound variable, which hid a whole proof run on the
macOS runners. Test fixtures that print paths also stay inside the screen width there, where the
temporary root resolves through /private."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

BASH4 = {
    "BASHPID": r"\bBASHPID\b",
    "associative arrays": r"\bdeclare\s+-A\b|\blocal\s+-A\b",
    "mapfile or readarray": r"\b(?:mapfile|readarray)\b",
    "case changing expansion": r"\$\{[A-Za-z_][A-Za-z0-9_]*(?:,,|\^\^)\}",
    "coproc": r"\bcoproc\b",
}


class Bash32(unittest.TestCase):
    def test_scripts_use_nothing_from_bash_4(self):
        scripts = sorted((ROOT / "scripts").glob("*.sh"))
        self.assertTrue(scripts)
        for script in scripts:
            text = script.read_text()
            for name, pattern in BASH4.items():
                for number, line in enumerate(text.splitlines(), 1):
                    if not line.lstrip().startswith("#"):
                        self.assertIsNone(
                            re.search(pattern, line), f"{script.name}:{number} uses {name}"
                        )


class MacFixtureWidth(unittest.TestCase):
    def test_cli_fixture_root_fits_under_the_longest_mac_base(self):
        # macOS resolves /var/tmp to /private/var/tmp; the runner's base adds one short folder.
        longest_base = "/private/var/tmp/t822"
        text = (ROOT / "tests" / "test_cli.py").read_text()
        prefix = re.search(r'mkdtemp\(prefix="([^"]+)"', text).group(1)
        root = f"{longest_base}/{prefix}" + "x" * 8  # mkdtemp adds eight characters
        self.assertLessEqual(len(root), 40, root)


if __name__ == "__main__":
    unittest.main()
