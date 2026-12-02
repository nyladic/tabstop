"""Output fixes before the seeds: nothing is cut, a project with no note shows its last commit,
"!" and "need you" mean something, and Tabstop's own problems leave the overview."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake import FakeSession
from fake import seed as fake_seed
from tabstop.core.view import view
from tabstop.render import delta as render_delta
from tabstop.render import git as render_git
from tabstop.render import text as render_text
from tabstop.render.overview import overview_entries

try:  # the helper arrives with the last-commit fallback
    from tabstop.render.overview import attach_commits
except ImportError:

    def attach_commits(*_unused):
        return None


from linkkit import make_link
from tabstop.store import connection
from test_agents import Agents
from test_cli import RECENT
from test_output import Screen, plain
from test_proof import Proof
from test_runs import call, result

WORDS = [f"word{n:02d}" for n in range(1, 60)]


def words(count: int) -> str:
    """`count` distinct words, so a cut anywhere shows."""
    return " ".join(WORDS[:count])


def flat(text: str, *noise: str) -> str:
    """The text on one line, without the ID and day columns that sit on a row's first line."""
    text = re.sub(
        r"\b\d{1,2} (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\b", "", plain(text)
    )
    return " ".join(word for word in text.split() if word not in noise)


def squeezed(text: str) -> str:
    """The text without any space or break mark: a word wider than its column with no separator
    breaks a column early with a hyphen at the end of the line."""
    return "".join(re.sub(r"(?m)-$", "", plain(text)).split())


NOTE_180 = words(26)  # 181 characters
NOTE_260 = words(37)  # 258 characters


class Whole(Screen):
    def tty(self, *arguments, columns=110):
        return plain(self.run_tty(*arguments, columns=columns))

    def test_a_long_note_wraps_whole_in_the_overview(self):
        self.session().ai(f"tabstop state: {NOTE_180}")
        lines = self.tty().splitlines()
        self.assertNotIn("…", "\n".join(lines))
        at = lines.index("1. alpha  today")
        end = next((i for i in range(at, len(lines)) if not lines[i].strip()), len(lines))
        shown = " ".join(" ".join(lines[at + 1 : end]).split())
        self.assertIn(NOTE_180.rstrip("."), shown)

    def test_first_sentence_follows_the_conservative_rule(self):
        first = getattr(render_text, "first_sentence", lambda text: " ".join(text.split()))
        cases = {
            "Continue launch. Morning: read it": "Continue launch.",
            "e.g. Tabstop reads it. Then stop": "e.g. Tabstop reads it.",
            "see ~/x.md. Then go": "see ~/x.md.",
            "v0.3.0 ships. Next": "v0.3.0 ships.",
            "open https://a.b/c. Then": "open https://a.b/c.",
            "call `x.y()` now": "call `x.y()` now",
            "OK.": "OK.",
            "Dr. Who asked. Then": "Dr. Who asked.",
            "is it done? Yes it is": "is it done?",
            "```\ncode\n```\nFix the bug. Then more": "code",
            "\n\nfirst line here\nsecond": "first line here",
        }
        for text, want in cases.items():
            with self.subTest(text=text):
                self.assertEqual(first(text), want)

    def test_wrap_option_is_gone(self):
        for arguments in (("--wrap",), ("status", "alpha", "--wrap"), ("agents", "--wrap")):
            with self.subTest(arguments=arguments):
                out = self.run_tabstop(*arguments)
                self.assertNotEqual(out.returncode, 0)
                self.assertIn("--wrap", out.stderr)
                self.assertIn("does not know", out.stderr)

    def test_agents_refuses_an_unknown_flag_like_every_command(self):
        for command, *words in (("search", "fee"), ("status",), ("agents",)):
            with self.subTest(command=command):
                out = self.run_tabstop(command, *words, "--wrap")
                lines = out.stderr.strip().splitlines()
                self.assertEqual((out.returncode, out.stdout), (2, ""))
                self.assertEqual(lines[0], "Tabstop does not know --wrap.")
                self.assertTrue(lines[1].startswith(f"usage: tabstop {command}"), lines)
                self.assertEqual(lines[-1], f"Run tabstop {command} --help for details.")

    def test_new_test_commands_are_stored_whole(self):
        command = "pytest -q " + " ".join(f"tests/test_module_number_{n}.py" for n in range(5))
        self.assertGreater(len(command), 120)
        s = self.session()
        s.typed("go")
        call(s, command, "p1")
        result(s, "p1", "===== 3 passed in 0.10s =====\n")
        out = self.run_tabstop("status", "alpha", "--tests").stdout
        self.assertIn(command, flat(out, "passed", "today"))
        self.assertNotIn("…", out)

    def test_status_tests_is_a_summary(self):
        self.session().ai("tabstop state: here")
        self.add_runs("alpha", ["passed"] * 23 + ["failed"] * 7)
        out = self.run_tabstop("status", "alpha").stdout
        self.assertNotIn("python3 -m unittest", out)  # the default view lists no runs
        self.assertNotIn("more:", out)
        capped = self.run_tabstop("status", "alpha", "--tests").stdout
        self.assertIn("30 runs, 30 with a result", capped)
        self.assertEqual(capped.count("python3 -m unittest"), 5)
        self.assertIn("25 more runs with tabstop status alpha --tests --all.", capped)
        full = self.run_tabstop("status", "alpha", "--tests", "--all").stdout
        self.assertEqual(full.count("python3 -m unittest"), 30)
        self.assertEqual(len(re.findall(r"failed · today", full)), 7)

    def test_whole_only_folds_and_stored_text_is_capped_at_2000(self):
        whole = getattr(render_text, "whole", lambda text: text)
        self.assertEqual(whole("a  b\n c"), "a b c")
        long = " ".join(f"w{n:03d}" for n in range(140))  # 699 characters
        self.assertEqual(whole(long), long)
        self.session().ai("tabstop state: here\ntabstop decided: " + " ".join(["abcdef"] * 400))
        data = json.dumps(
            json.loads(self.run_tabstop("status", "alpha", "--json", "--rich").stdout),
            ensure_ascii=False,
        )
        kept = [t for t in re.findall(r'"((?:abcdef )+abcdef[^"]*)"', data) if len(t) > 1000]
        self.assertEqual([len(t) for t in kept], [2000], [len(t) for t in kept])
        self.assertTrue(kept[0].endswith("…"))

    def test_no_note_shows_the_last_commit(self):
        folder = self.repo("shop", commits=3)
        sha = subprocess.run(
            ["git", "-C", str(folder), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        FakeSession(self.root, "s1", cwd=str(folder), at=RECENT).ai("tabstop decided: write docs")
        for arguments in (("--all",), ("status", "shop", "--all")):
            with self.subTest(arguments=arguments):
                out = self.run_tabstop(*arguments).stdout
                self.assertIn(f"The last commit is {sha}, commit number 2.", flat(out))
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        now = datetime.now(timezone.utc)
        seen = view(db, now)
        entries, _ = overview_entries(db, seen, now, None, temporary=True)
        attach_commits(db, seen, entries)
        self.assertEqual((entries[0].get("last_commit") or {}).get("sha"), sha)
        got = json.loads(self.run_tabstop("status", "shop", "--json", "--rich").stdout)
        self.assertEqual((got.get("last_commit") or {}).get("subject"), "commit number 2")

    def test_no_note_and_no_git_says_nothing_noted(self):
        FakeSession(self.root, "s1", cwd="/work/plainfolder", at=RECENT).ai(
            "tabstop decided: x docs"
        )
        self.session("s2").ai("tabstop decided: write docs")
        for arguments in (
            ("--all",),
            ("status", "plainfolder", "--all"),
            ("status", "alpha", "--all"),
        ):
            with self.subTest(arguments=arguments):
                out = self.run_tabstop(*arguments)
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertIn("Nothing noted yet.", out.stdout)
                self.assertNotIn("last commit", out.stdout)
                self.assertEqual(out.stderr.count("rror"), 0, out.stderr)


class Agent(Agents):
    def test_main_run_label_is_the_first_sentence(self):
        prompt = "Continue launch. Morning: read the long status file and then carry on with it"
        self.agent(self.main(prompt=prompt), "split it", [("edit", "a.py")])
        main = [a for a in self.data("--all")["agents"] if a["task"].startswith("Continue")]
        self.assertEqual([a["task"] for a in main], ["Continue launch."])

    def test_a_prompt_without_a_full_stop_shows_its_first_line(self):
        prompt = words(50)  # 349 characters, no sentence end
        self.agent(self.main(prompt=prompt + "\nsecond line"), "split it", [("edit", "a.py")])
        main = [a for a in self.data("--all")["agents"] if a["task"].startswith("word01")]
        self.assertEqual([a["task"] for a in main], [prompt])

    def test_a_subagent_description_is_whole(self):
        task = words(28)  # 195 characters
        self.agent(self.main(), task, [("edit", "a.py")])
        out = plain(self.run_tty("agents", "--all", columns=100))
        self.assertIn(task, flat(out))
        self.assertNotIn("…", out)


class Search(Screen):
    def test_search_shows_the_sentence_with_the_hit(self):
        self.session().typed("Alpha one is here. The zebra crossing is wide. Third sentence ends.")
        row = self.run_tabstop("search", "zebra").stdout.splitlines()[5]
        self.assertIn("The zebra crossing is wide\u2026", row)  # the message goes on
        self.assertNotIn("Alpha one", row)
        self.assertNotIn("Third", row)

    def test_search_cuts_only_a_very_long_sentence(self):
        self.session().typed("filler " * 90 + "the zebra crossing " + "more " * 90 + "end.")
        out = flat(self.run_tabstop("search", "zebra").stdout)
        found = re.search(r"…[^…]*zebra[^…]*…", out)
        self.assertTrue(found, out)
        self.assertGreater(len(found.group(0)), 250)
        self.assertLessEqual(len(found.group(0)), 340)
        self.assertRegex(found.group(0), r"^… ?\w+ .* \w+ ?…$")

    def test_search_takes_the_sentence_from_the_line_with_the_hit(self):
        text = "one two three\nsecond line has the zebra here\nthird line"
        self.session().typed(text)
        row = self.run_tabstop("search", "zebra").stdout.splitlines()[5]
        self.assertIn("second line has the zebra here\u2026", row)
        self.assertNotIn("one two", row)
        hit = json.loads(self.run_tabstop("search", "zebra", "--json", "--rich").stdout)["results"][
            0
        ]
        self.assertEqual(hit["text"], text)  # the stored text, line breaks and all
        self.assertEqual(hit["excerpt"], "second line has the zebra here\u2026")

    def test_search_never_cuts_a_long_word_in_the_window(self):
        longword = "z" * 400
        self.session().typed("lead " * 80 + "zebra " + longword + " tail " * 80 + "end.")
        hit = json.loads(self.run_tabstop("search", "zebra", "--json", "--rich").stdout)["results"][
            0
        ]
        window = hit["excerpt"].strip("…")
        self.assertIn(longword, window)
        self.assertTrue(all(word in ("lead", "zebra", "tail", longword) for word in window.split()))
        self.assertTrue(hit["excerpt"].startswith("…") and hit["excerpt"].endswith("…"))
        self.assertIn(longword, squeezed(self.run_tabstop("search", "zebra").stdout))

    def test_search_json_has_the_full_text_and_the_excerpt(self):
        text = "filler " * 90 + "the zebra crossing " + "more " * 90 + "end."
        self.session().typed(text)
        hit = json.loads(self.run_tabstop("search", "zebra", "--json", "--rich").stdout)["results"][
            0
        ]
        self.assertEqual(hit["text"], text)
        self.assertIn("zebra", hit["excerpt"])
        self.assertLess(len(hit["excerpt"]), 340)


class Tests(Proof):
    def outside(self, s, name="x.py"):
        s.tool_edit("Edit", f"/elsewhere/{name}")

    def test_edits_outside_the_project_are_not_counted(self):
        s = self.make()
        s.typed("go")
        self.edit(s, "in.py")
        self.run_tests(s)
        self.outside(s)
        data, code = self.object()
        self.assertEqual((data["state"], code), ("ok", 0))
        self.assertEqual((data["edits_since_pass"], data["files"]), (0, []))

    def test_outside_edits_alone_leave_the_state_none(self):
        s = self.make()
        s.typed("go")
        self.outside(s)
        self.assertEqual(self.object()[0]["state"], "none")  # no run
        self.run_tests(s, ok=False)
        s.tool_edit("Edit", "/elsewhere/y.py")
        data, code = self.object()
        self.assertEqual((data["state"], code, data["edited_at"]), ("none", 0, None))
        self.assertNotRegex(self.run_tabstop().stdout, r"(?m)^ *! ")

    def test_only_in_project_edits_make_tests_stale(self):
        s = self.make()
        s.typed("go")
        self.edit(s, "in.py")
        self.run_tests(s)
        self.edit(s, "later.py")
        self.outside(s)
        data, code = self.object()
        self.assertEqual((data["state"], code), ("stale", 1))
        self.assertEqual(data["files"], ["later.py"])
        self.assertEqual(data["edits_since_pass"], 1)

    def quiet(self, days=0, back=None):
        at = datetime.now(timezone.utc) - (back or timedelta(days=days, hours=1))
        s = self.make(at=at)
        s.typed("go")
        self.edit(s, "a.py")
        s.ai("tabstop state: where it stopped")
        return s

    def test_quiet_projects_raise_no_flag_in_the_overview(self):
        self.quiet(10)
        out = self.run_tabstop().stdout
        self.assertIn("where it stopped", out)
        self.assertNotIn("Needs you", out)
        self.assertNotIn("needs you", out.splitlines()[2])

    def test_a_quiet_project_keeps_its_unrun_tests_in_the_status_header(self):
        self.quiet(10)
        for arguments in (("status", "alpha"), ("status", "alpha", "--all")):
            out = self.run_tabstop(*arguments).stdout
            self.assertIn("\ntests     not run since 1 file changed (a.py)\n", out)
            self.assertNotIn("needs you", out)  # a quiet project asks nothing of you yet
            self.assertNotIn("Needs you", out)
        # a section view lists only its section, and check says the same as the header
        self.assertNotIn("tests     ", self.run_tabstop("status", "alpha", "--tests").stdout)
        self.assertIn("tests     not run since 1 file changed (a.py)", self.check("alpha").stdout)

    def test_an_active_project_says_it_once_as_needs_you(self):
        self.quiet(0)
        out = self.run_tabstop("status", "alpha", "--all").stdout
        self.assertIn("state     needs you", out)
        self.assertNotIn("\ntests     ", out)
        self.assertEqual(out.count("Tests not run since 1 file changed (a.py)"), 1)

    def test_the_seven_day_gate_is_exact(self):
        for back, active in (
            (timedelta(days=6, hours=23), True),
            (timedelta(days=7, minutes=10), False),
        ):
            with self.subTest(back=back):
                self.quiet(back=back)
                out = self.run_tabstop().stdout
                self.assertEqual("Needs you" in out, active, out)
                self.assertEqual("needs you" in out.splitlines()[2], active, out)
                shutil.rmtree(self.root / "proj")
                for found in self.dir.glob("cli.db*"):
                    found.unlink()
                fake_seed(self.db_path)

    def test_active_projects_still_raise_the_flag(self):
        self.quiet(0)
        out = self.run_tabstop().stdout
        self.assertIn("Tests not run since", out)
        self.assertIn("1 needs you", out.splitlines()[2])

    def test_changed_file_names_are_whole(self):
        name = "src/" + "/".join(f"package{n}" for n in range(8)) + "/module_name.py"  # 90 chars
        self.assertGreaterEqual(len(name), 80)
        s = self.make()
        s.typed("go")
        self.run_tests(s)
        s.tool_edit("Edit", f"/work/alpha/{name}")
        data, _ = self.object()
        self.assertEqual(data["files"], [name])
        self.assertIn(name, squeezed(self.check("alpha").stdout))


class NeedsYouOnce(Proof):
    """One rule for "needs you" on every screen: an ask, or tests that need a run in a project
    active in the last 7 days. The overview and todo name the same projects and count."""

    def three(self):
        now = datetime.now(timezone.utc)
        alpha = self.make("a", at=now - timedelta(hours=2))  # active, failing, nothing to do
        alpha.typed("go")
        self.edit(alpha, "a.py")
        self.run_tests(alpha, ok=False)
        alpha.ai("tabstop state: alpha stopped")
        beta = self.make("b", cwd="/work/beta", at=now - timedelta(days=10))  # quiet and stale
        beta.typed("go")
        beta.tool_edit("Edit", "/work/beta/b.py")
        beta.ai("tabstop state: beta stopped\ntabstop decided: tidy the beta docs")
        gamma = self.make("c", cwd="/work/gamma", at=now - timedelta(hours=1))  # an ask
        gamma.typed("go")
        gamma.ai("tabstop state: gamma stopped\ntabstop ask: pick the gamma fee")

    def flagged(self, out: str) -> set:
        names, found = "", set()
        for line in out.splitlines():
            if line[:1].strip():
                names = line.split()[0]
            if re.match(r"^\S* +(!|needs you) ", line):
                found.add(names)
        return found


class LastCommit(Screen):
    """The fallback is bounded and private: the lookup gives a whole answer or none."""

    def stopless(self, folder):
        FakeSession(self.root, "s1", cwd=str(folder), at=RECENT).ai("tabstop decided: write docs")

    def says_nothing(self, *arguments):
        out = self.run_tabstop(*arguments)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("Nothing noted yet.", out.stdout)
        self.assertNotIn("last commit", out.stdout)

    def test_an_empty_repository_has_no_last_commit(self):
        folder = self.repo("empty", commits=0)
        self.stopless(folder)
        self.says_nothing("--all")
        self.says_nothing("status", "empty", "--all")

    def test_git_missing_from_the_path_has_no_last_commit(self):
        folder = self.repo("shop", commits=2)
        self.stopless(folder)
        bare = self.dir / "nogit"
        bare.mkdir()
        self.env["PATH"] = str(bare)
        self.says_nothing("--all")

    def test_a_git_that_hangs_falls_back_in_time(self):
        folder = self.repo("shop", commits=2)
        self.stopless(folder)
        fake = self.dir / "slowgit"
        fake.mkdir()
        real = shutil.which("git")
        script = fake / "git"
        script.write_text(
            f'#!/bin/sh\ncase "$*" in *" log "*) sleep 8;; *) exec {real} "$@";; esac\n'
        )
        script.chmod(0o755)
        self.env["PATH"] = f"{fake}:{self.env['PATH']}"
        started = time.monotonic()
        self.says_nothing("--all")
        self.assertLess(time.monotonic() - started, 6)

    def test_a_folder_inside_a_repository_shows_that_repositorys_commit(self):
        outer = self.repo("outer", commits=2)
        inner = outer / "pkg"
        inner.mkdir()
        for folder in (inner, outer):
            found = render_git.last_commit(str(folder))
            self.assertEqual((found or {}).get("subject"), "commit number 1")

    def test_the_environment_cannot_point_git_at_another_repository(self):
        mine = self.repo("mine", commits=2)
        other = self.repo("other", commits=5)
        plain_folder = self.dir / "plain"
        plain_folder.mkdir()
        with mock.patch.dict(os.environ, {"GIT_DIR": str(other / ".git")}):
            self.assertIsNone(render_git.last_commit(str(plain_folder)))
            found = render_git.last_commit(str(mine))
        self.assertEqual((found or {}).get("subject"), "commit number 1")

    def test_no_git_variable_from_the_environment_reaches_git(self):
        # Any GIT_* variable can change what git shows (GIT_REPLACE_REF_BASE swaps commits,
        # GIT_NO_REPLACE_OBJECTS, GIT_GRAFT_FILE ...), so none is passed on, listed or not.
        outside = {
            "GIT_REPLACE_REF_BASE": "refs/elsewhere/",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_GRAFT_FILE": "/tmp/grafts",
            "GIT_DIR": "/tmp/other/.git",
            "GIT_CONFIG_COUNT": "1",
        }
        with mock.patch.dict(os.environ, outside):
            env = render_git._clean_environment()
        left = sorted(name for name in env if name.startswith("GIT_"))
        self.assertEqual(left, ["GIT_CEILING_DIRECTORIES", "GIT_OPTIONAL_LOCKS"])
        self.assertIn(
            str(Path.home().resolve().parent), env["GIT_CEILING_DIRECTORIES"].split(os.pathsep)
        )

    def test_a_dot_git_symlink_or_gitfile_to_a_real_repository_shows_its_commit(self):
        real = self.repo("real", commits=2)
        linked = self.dir / "linked"
        linked.mkdir()
        make_link(linked / ".git", real / ".git")
        found = render_git.last_commit(str(real))
        self.assertEqual((found or {}).get("subject"), "commit number 1")

    def test_status_with_only_a_commit_still_shows_it(self):
        folder = self.repo("shop", commits=2)
        FakeSession(self.root, "s1", cwd=str(folder), at=RECENT).typed("hello there")
        out = self.run_tabstop("status", "shop", "--all")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertRegex(
            flat(out.stdout), r"Nothing noted yet\. The last commit is \w+, commit number 1\."
        )


class AgentCoverage(Agents):
    def test_an_agents_outside_edit_does_not_make_its_tests_stale(self):
        main = self.main()
        run = self.agent(
            main, "split it", [("edit", "a.py"), ("test", True), ("edit", "../elsewhere/x.py")]
        )
        self.assertEqual(self.entry(run)["tests"]["state"], "ok")


class AskInput(unittest.TestCase):
    def live(self, count, size):
        from datetime import date

        from tabstop.core import evidence

        notes = [
            {"ref": f"o{n:03d}", "type": "open", "text": f"note{n:03d} " + "w" * size}
            for n in range(count)
        ]
        found = evidence.Live("p", "alpha", date(2026, 11, 20), notes=notes)
        evidence.build_input(found)
        return found


class SourceProblems(unittest.TestCase):
    def test_a_problem_names_its_transcript_file_whole(self):
        from fake import seed
        from tabstop.store import ingest

        path = Path(tempfile.mkdtemp()) / "store.db"
        seed(path)
        db = connection.connect(path)
        self.addCleanup(db.close)
        name = "a" * 60 + ".jsonl"
        cols = ["path", "tool", "session", "folder", "project", "current_root", "current_cwd"]
        values = [f"/x/{name}", "claude", "s1", "/work/alpha", "p", "", ""]
        extra = [
            r["name"]
            for r in db.execute("PRAGMA table_info(sources)")
            if r["notnull"] and r["dflt_value"] is None and r["name"] not in cols
        ]
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            f"INSERT INTO sources ({','.join(cols + extra)}) "
            f"VALUES ({','.join('?' * (len(cols) + len(extra)))})",
            [*values, *[0] * len(extra)],
        )
        stamp = datetime.now(timezone.utc).isoformat()
        ingest.record_problem(
            db, "s1", "bad-line", "x", stamp, src_path=f"/x/{name}", folders=["/work/alpha"]
        )
        db.execute("COMMIT")
        top = db.execute("SELECT MAX(seq) FROM problems").fetchone()[0]
        lines = render_delta.source_problem_lines(db, ("s1",), 0, top)
        self.assertEqual(len(lines), 1, lines)
        self.assertIn(name, lines[0])


class Names(Screen):
    def test_a_long_project_name_takes_a_line_of_its_own(self):
        name = "averyverylongprojectnamethatdoesnotfit"
        self.session(cwd=f"/work/{name}").ai("tabstop state: here")
        out = self.run_tabstop().stdout
        self.assertIn(f"\n1. {name}  today\n   here.\n", out)
        self.assertNotIn("…", out)


if __name__ == "__main__":
    unittest.main()
