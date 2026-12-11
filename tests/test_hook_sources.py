"""One source of hooks: an unknown plugin state is never read as off, every tool runs in the home
Tabstop selected, trust is bound to what was shown, and the global remedy keeps reading on."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import os
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(HERE))

from tabstop.cli import codex_trust, coverage, plugins
from test_cli import CliTest


def finished(stdout="[]", code=0):
    return mock.Mock(returncode=code, stdout=stdout)


class SelectedHome(unittest.TestCase):
    """Every tool Tabstop starts gets the home or config folder Tabstop itself selected."""

    def setUp(self):
        plugins.forget()
        self.addCleanup(plugins.forget)

    def run_with(self, env, call):
        with (
            mock.patch.dict(os.environ, env, clear=False),
            mock.patch("shutil.which", return_value="/bin/tool"),
            mock.patch("subprocess.run", return_value=finished("[]")) as run,
        ):
            call()
        return run.call_args.kwargs["env"]

    def test_the_codex_list_runs_in_the_home_tabstop_selected(self):
        env = self.run_with(
            {"TABSTOP_CODEX_HOME": "/srv/chosen", "CODEX_HOME": "/srv/other"},
            lambda: coverage.codex_plugin("/srv/chosen"),
        )
        self.assertEqual(env["CODEX_HOME"], "/srv/chosen")

    def test_the_claude_list_runs_in_the_config_folder_tabstop_reads(self):
        env = self.run_with(
            {"CLAUDE_CONFIG_DIR": "/srv/claude"}, lambda: coverage.claude_plugin(str(ROOT))
        )
        self.assertEqual(env["CLAUDE_CONFIG_DIR"], "/srv/claude")

    def test_only_two_modules_start_codex_or_claude(self):
        starters = set()
        for path in (ROOT / "src" / "tabstop").rglob("*.py"):
            text = path.read_text()
            runs = re.search(r"subprocess\.(run|Popen|check_output|call)\(", text)
            tool = re.search(r"codex|claude", text, re.IGNORECASE)
            if runs and tool:
                starters.add(path.relative_to(ROOT / "src" / "tabstop").as_posix())
        starters.discard("ingest/reader.py")  # starts Tabstop's own reader, not another tool
        self.assertEqual(starters, {"cli/plugins.py", "cli/codex_trust.py"})


class TrustBoundToWhatWasShown(unittest.TestCase):
    def hook(self, digest, command="tabstop hook # tabstop-hook"):
        return {
            "key": "k:SessionStart:0:0",
            "currentHash": digest,
            "command": command,
            "trustStatus": "untrusted",
        }

    def test_trust_refuses_when_a_hook_changed_while_the_question_was_open(self):
        shown = [self.hook("h1")]
        with (
            mock.patch.object(codex_trust, "listed", return_value=[self.hook("h2")]),
            mock.patch.object(codex_trust, "commands", return_value={shown[0]["command"]}),
            mock.patch.object(codex_trust, "talk") as talk,
        ):
            self.assertEqual(codex_trust.trust("/home", shown), codex_trust.CHANGED)
        talk.assert_not_called()

    def test_trust_writes_exactly_the_hashes_that_were_shown(self):
        shown = [self.hook("h1")]
        with (
            mock.patch.object(codex_trust, "listed", return_value=[self.hook("h1")]),
            mock.patch.object(codex_trust, "commands", return_value={shown[0]["command"]}),
            mock.patch.object(codex_trust, "talk") as talk,
            mock.patch.object(codex_trust, "state", return_value=codex_trust.TRUSTED),
        ):
            self.assertEqual(codex_trust.trust("/home", shown), codex_trust.TRUSTED)
        edits = talk.call_args.args[1][0][1]["edits"]
        self.assertEqual([edit["value"] for edit in edits], ["h1"])

    def test_a_changed_listing_is_said_in_one_plain_line(self):
        from tabstop.cli.commands import codex as codex_command

        shown = [self.hook("h1")]
        with (
            mock.patch.object(codex_command.codex_trust, "waiting", return_value=shown),
            mock.patch.object(codex_command, "terminal", return_value=True),
            mock.patch.object(codex_command, "consent", return_value=True),
            mock.patch.object(codex_command.codex_trust, "trust", return_value=codex_trust.CHANGED),
            mock.patch.object(codex_command.emit, "line") as line,
        ):
            self.assertFalse(codex_command.trusted_after_asking("/home"))
        self.assertIn("changed", " ".join(str(call.args) for call in line.call_args_list))


class GlobalRemedy(CliTest):
    def setUp(self):
        super().setUp()
        self.claude = self.dir / "claude"
        self.claude.mkdir()
        self.env["CLAUDE_CONFIG_DIR"] = str(self.claude)
        self.old = {"type": "command", "command": "python3 /old/tabstop.py hook # tabstop-hook"}
        (self.claude / "settings.json").write_text(
            json.dumps({"model": "x", "hooks": {"SessionStart": [{"hooks": [self.old]}]}})
        )

    def test_the_warning_for_a_user_hook_names_the_command_that_keeps_reading_on(self):
        said = " ".join(self.run_tabstop("status").stderr.split())
        self.assertIn("tabstop uninstall --hooks-only --global", said)
        self.assertNotRegex(said, r"tabstop uninstall --global")

    def test_hooks_only_global_removes_the_hooks_and_leaves_the_rest(self):
        done = self.run_tabstop("uninstall", "--hooks-only", "--global", tty=True, stdin="yes\n")
        self.assertEqual(done.returncode, 0, done.stderr)
        kept = json.loads((self.claude / "settings.json").read_text())
        self.assertEqual(kept, {"model": "x"})
        self.assertIn("still reads", " ".join(done.stdout.split()))


# The sentences that say when install writes hooks. install.md holds every one word for word, and
# the README stays short and links to it, so there is one place that can be wrong.
INSTALL_SENTENCES = (
    "When the Tabstop plugin is on for a tool, `tabstop install` writes no hooks for that tool.",
    "When Tabstop cannot ask whether the plugin is on, it writes no hooks and says why.",
    "`tabstop install --hooks FOLDER` and `tabstop install --codex --hooks` write the hooks"
    " without asking.",
)


class ScreensReadHooksThroughCoverage(unittest.TestCase):
    def test_no_screen_reads_a_hooks_file_itself(self):
        # status and folders ask `cli/coverage.py`, which holds the one reader of each file
        for name in ("cli/commands/folders.py", "cli/commands/status.py"):
            text = (ROOT / "src" / "tabstop" / name).read_text()
            with self.subTest(file=name):
                self.assertNotIn("jsontext", text)
                self.assertNotRegex(text, r"(?<![_a-z])hooks_have_ours")
                self.assertNotIn("read_text", text)


class DocsStateTheInstallCases(unittest.TestCase):
    def test_the_install_guide_holds_the_sentences_and_the_readme_links_to_it(self):
        text = " ".join((ROOT / "docs/install.md").read_text().split())
        for sentence in INSTALL_SENTENCES:
            with self.subTest(sentence=sentence[:40]):
                self.assertIn(sentence, text)
        self.assertIn("(docs/install.md)", (ROOT / "README.md").read_text())

    def test_nothing_says_install_codex_always_writes_the_hooks(self):
        for name in ("README.md", "docs/install.md"):
            text = " ".join((ROOT / name).read_text().split())
            self.assertNotIn("`tabstop install --codex` writes the three hooks", text, name)


def doc_sentences():
    """Every sentence of the README, the guides and the newest CHANGELOG section, with its place."""
    names = ["README.md", *(p.as_posix() for p in sorted(Path("docs").glob("*.md")))]
    for name in names:
        if name.endswith("design.md"):
            continue
        text = (ROOT / name).read_text()
        yield from _split(name, text)
    log = (ROOT / "src/tabstop/CHANGELOG.md").read_text()
    top = log[: log.index("\n## [", log.index("\n## [") + 1)] if log.count("\n## [") > 1 else log
    yield from _split("src/tabstop/CHANGELOG.md", top)


def _split(name, text):
    for number, line in enumerate(text.splitlines(), 1):
        for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z`*])", line):
            yield name, number, sentence.strip()


INSTALL_VERB = re.compile(r"\b(writes?|adds?|trusts?|records?|put|puts|installs)\b", re.I)
HOOK_WORD = re.compile(r"\b(hooks?|trust)\b", re.I)
INSTALL_SUBJECT = re.compile(r"(?<!un)install\b(?! (with one|one of))|\bthe plugin\b", re.I)
CONDITION = re.compile(
    r"plugin (is |are )?(off|on|not on)|plugin off|plugin on|\bunknown\b|cannot ask|could not ask"
    r"|cannot be asked|--hooks|plugin is removed|remove the plugin|\bany hooks\b"
    r"|\bsays? yes\b|you say|\bterminal\b|\bno hooks\b",
    re.I,
)


class DocsNeverClaimInstallAlwaysWritesHooks(unittest.TestCase):
    """Install writes hooks only when the plugin is off, and records trust only after a yes at a
    terminal, so no document may say it always does. A sentence that says what install does with
    hooks or trust must carry its condition."""

    def test_every_install_sentence_about_hooks_or_trust_has_its_condition(self):
        bare = []
        for name, number, sentence in doc_sentences():
            if "install" not in sentence.lower() and "plugin" not in sentence.lower():
                continue
            if not (INSTALL_VERB.search(sentence) and HOOK_WORD.search(sentence)):
                continue
            if "`tabstop install" not in sentence and "`install --codex" not in sentence:
                continue
            if not CONDITION.search(sentence):
                bare.append(f"{name}:{number}: {sentence[:110]}")
        self.assertEqual("\n".join(bare), "")

    def test_the_unknown_scope_is_unknown_not_off(self):
        text = " ".join((ROOT / "docs/plugin-spec.md").read_text().split())
        self.assertNotRegex(text, r"no known scope \| Counts as none")
        self.assertNotRegex(text, r"unknown scope[^.|]*(counts as off|is off|writes the hooks)")


class DocsKeepNoDeletedPromise(unittest.TestCase):
    def test_no_doc_promises_a_silent_second_copy(self):
        pattern = re.compile(
            r"first copy of a call|second copy|second is silent|stayed silent|stays silent beside"
            r"|answers? (the call )?once",
            re.IGNORECASE,
        )
        hits = []
        for name in ("README.md", *(p.as_posix() for p in Path("docs").glob("*.md"))):
            if name.endswith("design.md"):
                continue
            for number, line in enumerate((ROOT / name).read_text().splitlines(), 1):
                if pattern.search(line):
                    hits.append(f"{name}:{number}: {line[:100]}")
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()
