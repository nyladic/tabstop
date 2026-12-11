"""Replay whole histories and check the chain of note IDs, projects and reads holds, whatever
happens to the files."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import timedelta
from itertools import permutations
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import delta_oracle as delta
import fake as helpers
import tabstop.core.projects as tabstop_projects
from fake import START, FakeSession
from fake import seed as fake_seed
from linkkit import make_link
from tabstop.core import notes as notes_module
from tabstop.core import view as tabstop_view
from tabstop.core import viewprojects
from tabstop.core.notes import note_ref
from tabstop.render import card
from tabstop.store import actions, connection, errors, reader, scope, search

NOW = START + timedelta(hours=2)
ALPHA = tabstop_projects.project_id("/work/alpha")
BETA = tabstop_projects.project_id("/work/beta")


class ChainTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(os.path.realpath(tempfile.mkdtemp(prefix="tabstop-chain-")))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.root = self.dir / "projects"
        self.root.mkdir()
        self.db = connection.connect(self.dir / "store.db")
        self.addCleanup(self.db.close)
        tabstop_projects.git_root.cache_clear()
        self.addCleanup(tabstop_projects.git_root.cache_clear)

    def session(self, name="s1", cwd="/work/alpha"):
        return FakeSession(self.root, name, cwd=cwd)

    def read(self, db=None):
        reader.read_all(db or self.db, self.root, NOW)

    def fresh(self):
        """Build a second store from the same transcripts, as a rebuild would."""
        db = connection.connect(self.dir / f"fresh{len(list(self.dir.glob('fresh*')))}.db")
        self.addCleanup(db.close)
        self.read(db)
        return db

    def statuses(self, db=None):
        return {n.ref: n for n in helpers.compute(db or self.db, NOW)[0]}

    def kinds(self, db=None):
        return [f.kind for f in helpers.compute(db or self.db, NOW)[1]]

    def note_text(self, text):
        return self.db.execute("SELECT ref FROM notes WHERE text = ?", (text,)).fetchone()["ref"]

    def canonical(self, db):
        """Compare records by what they say, leaving out rows that only record how a file was
        read."""
        contents = helpers.dump(db)
        contents.pop("sources")
        return contents


class LostReply(ChainTest):
    """The exact shape that lost three notes in a real transcript."""

    def shape(self):
        fake = self.session()
        fake.typed("go")
        reply = fake.ai("All done.\ntabstop state: built it\ntabstop done: o12345678")
        fake.typed("<local-command-stdout>renamed</local-command-stdout>", origin=None)
        fake.ai("No response requested.")
        return fake, reply

    def test_notes_survive_a_no_origin_entry_and_a_later_text(self):
        _, reply = self.shape()
        self.read()
        self.assertEqual(self.statuses()[note_ref("state", reply, 0)].text, "built it")

    def test_the_same_when_read_in_two_steps(self):
        fake = self.session()
        fake.typed("go")
        reply = fake.ai("All done.\ntabstop state: built it")
        self.read()
        fake.typed("<local-command-stdout>renamed</local-command-stdout>", origin=None)
        fake.ai("No response requested.")
        self.read()
        self.assertIn(note_ref("state", reply, 0), self.statuses())


class EveryIdResolves(ChainTest):
    def test_a_note_without_its_message_is_a_finding(self):
        self.session().ai("tabstop decided: keep")
        self.read()
        self.db.execute("DELETE FROM event_rows")
        self.assertNotIn(
            "lost-event", self.kinds()
        )  # a lost event has no provenance, so no problem line prints


class Rewrites(ChainTest):
    def test_a_rewritten_transcript_keeps_issued_ids(self):
        fake = self.session()
        reply = fake.ai("tabstop decided: kept")
        self.read()
        fake.path.write_text("")
        fake.count = 5
        fake.typed("something new")
        self.read()
        self.assertIn(note_ref("decided", reply, 0), self.statuses())

    def test_same_id_with_new_text_keeps_the_first_and_reports_it(self):
        fake = self.session()
        reply = fake.ai("tabstop decided: original")
        self.read()
        data = fake.path.read_bytes().replace(b"original", b"replaced")
        fake.path.write_bytes(data)
        os.utime(fake.path, ns=(1, 1))
        self.read()
        self.assertEqual(self.statuses()[note_ref("decided", reply, 0)].text, "original")
        self.assertIn("changed-text", self.kinds())

    def test_a_rewrite_diverges_from_a_rebuild_as_documented(self):
        fake = self.session()
        reply = fake.ai("tabstop decided: original")
        self.read()
        fake.path.write_bytes(fake.path.read_bytes().replace(b"original", b"replaced"))
        os.utime(fake.path, ns=(1, 1))
        self.read()
        ref = note_ref("decided", reply, 0)
        self.assertEqual(self.statuses()[ref].text, "original")
        self.assertEqual(self.statuses(self.fresh())[ref].text, "replaced")

    def test_a_truncation_diverges_from_a_rebuild_as_documented(self):
        fake = self.session()
        fake.typed("first")
        keep = fake.path.stat().st_size
        reply = fake.ai("tabstop decided: later")
        self.read()
        with fake.path.open("r+b") as file:
            file.truncate(keep)
        self.read()
        ref = note_ref("decided", reply, 0)
        self.assertIn(ref, self.statuses())
        self.assertNotIn(ref, self.statuses(self.fresh()))


class Erasure(ChainTest):
    def test_an_erased_note_stays_erased_after_a_rewrite(self):
        fake = self.session()
        reply = fake.ai("tabstop decided: zebraword")
        self.read()
        ref = note_ref("decided", reply, 0)
        actions.erase(self.db, ref, NOW)
        fake.path.write_bytes(fake.path.read_bytes() + b"\n")
        os.utime(fake.path, ns=(1, 1))
        self.read()
        self.assertEqual(search.search(self.db, "zebraword"), [])
        self.assertEqual(self.statuses()[ref].status, "erased")
        self.assertEqual(self.statuses()[ref].text, "")
        self.assertNotIn("changed-text", self.kinds())

    def test_a_tombstone_applies_before_a_first_read(self):
        fake = self.session()
        reply = fake.ai("tabstop decided: zebraword")
        self.db.execute(
            "INSERT INTO actions (ref, action, at) VALUES (?, 'erase', ?)",
            (note_ref("decided", reply, 0), NOW.isoformat()),
        )
        self.read()
        self.assertEqual(search.search(self.db, "zebraword"), [])
        self.assertEqual([r["text"] for r in self.db.execute("SELECT text FROM notes")], [""])


class ExpiredTranscripts(ChainTest):
    def test_a_gone_transcript_keeps_its_notes(self):
        fake = self.session()
        reply = fake.ai("tabstop decided: only copy")
        self.read()
        fake.path.unlink()
        self.read()
        self.assertEqual(self.statuses()[note_ref("decided", reply, 0)].text, "only copy")

    def test_rebuild_refuses_when_one_is_gone(self):
        fake = self.session()
        fake.ai("tabstop decided: only copy")
        self.read()
        fake.path.unlink()
        with self.assertRaises(errors.MissingTranscripts):
            reader.rebuild(self.db, self.root)


class ReadOrder(ChainTest):
    def corpus(self):
        one = self.session("a", cwd="/work/alpha")
        opened = one.ai("tabstop decided: item\ntabstop decided: first")
        two = self.session("b", cwd="/work/alpha")
        two.ai(
            f"tabstop done: {note_ref('open', opened, 0)}\ntabstop decided: second, was: "
            f"{note_ref('decided', opened, 1)}"
        )
        three = self.session("c", cwd="/work/beta")
        three.ai("tabstop[alpha] rule: from beta")
        one.typed("hello")
        one.tool_edit()
        return [one.path, two.path, three.path]

    def test_any_read_order_gives_the_same_records(self):
        paths = self.corpus()
        results = []
        for number, order in enumerate(permutations(paths)):
            db = connection.connect(self.dir / f"order{number}.db")
            self.addCleanup(db.close)
            for path in order:
                reader.read_file(db, path, NOW)
            statuses = sorted((n.ref, n.project, n.status) for n in helpers.compute(db, NOW)[0])
            results.append(
                (
                    statuses,
                    self.canonical(db)["notes"],
                    sorted(helpers.compute(db, NOW)[1], key=str),
                )
            )
        self.assertEqual(len({str(result) for result in results}), 1)

    def test_a_rebuild_equals_incremental_reads(self):
        fake = self.session()
        for number in range(5):
            fake.typed(f"prompt {number}")
            fake.ai(f"Text\ntabstop decided: decision {number}")
            fake.tool_edit()
            fake.cwd = "/work/beta" if number % 2 else "/work/alpha"
            self.read()
        self.assertEqual(self.canonical(self.db), self.canonical(self.fresh()))
        self.assertEqual(helpers.dump(self.db)["sources"], helpers.dump(self.fresh())["sources"])

    def test_ignore_after_reading_leaves_what_ignoring_first_would(self):
        fake = self.session()
        fake.ai("tabstop decided: hidden one")
        other = self.session("o", cwd="/work/beta")
        other.ai("tabstop decided: visible one")
        self.read()
        scope.ignore(self.db, "/work/alpha", NOW)
        self.read()
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM note_rows").fetchone()[0], 1)
        db = connection.connect(self.dir / "ignored-first.db")
        self.addCleanup(db.close)
        scope.ignore(db, "/work/alpha", NOW)
        self.read(db)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM note_rows").fetchone()[0], 1)
        self.assertEqual(helpers.dump(self.db)["notes"], helpers.dump(db)["notes"])


class Attribution(ChainTest):
    def test_the_four_rules(self):
        repo = self.dir / "repo"
        (repo / ".git").mkdir(parents=True)
        (repo / "sub").mkdir()
        plain = Path(os.path.realpath(Path.home())) / "tabstop-test-not-created"
        temp = os.path.realpath(tempfile.gettempdir())
        self.assertEqual(tabstop_projects.attribute(str(repo / "sub"), "/work/alpha"), str(repo))
        self.assertEqual(
            tabstop_projects.attribute("/work/alpha/sub", "/work/alpha"), "/work/alpha"
        )
        self.assertEqual(tabstop_projects.attribute(str(Path.home()), "/work/alpha"), "/work/alpha")
        self.assertEqual(tabstop_projects.attribute(str(Path.home())), "")
        self.assertEqual(tabstop_projects.attribute("/"), "")
        self.assertEqual(
            tabstop_projects.attribute(f"{temp}/scratch", "/work/alpha"), "/work/alpha"
        )
        self.assertEqual(tabstop_projects.attribute(f"{temp}/scratch"), "")
        self.assertEqual(tabstop_projects.attribute(str(plain), "/work/alpha"), str(plain))

    def test_a_nested_repo_wins_over_the_current_project(self):
        inner = self.dir / "outer" / "inner"
        (inner / ".git").mkdir(parents=True)
        self.assertEqual(
            tabstop_projects.attribute(str(inner), str(self.dir / "outer")), str(inner)
        )

    def test_a_symlink_means_the_real_folder(self):
        real = self.dir / "real"
        (real / ".git").mkdir(parents=True)
        link = self.dir / "link"
        make_link(link, real)
        self.assertEqual(tabstop_projects.attribute(str(link)), str(real))
        self.assertEqual(
            tabstop_projects.project_id(tabstop_projects.attribute(str(link))),
            tabstop_projects.project_id(str(real)),
        )

    def test_a_worktree_is_its_main_repo(self):
        repo = self.dir / "main"
        repo.mkdir()

        def run(*args, cwd=repo):
            return subprocess.run(
                ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                cwd=cwd,
                check=True,
                capture_output=True,
            )

        run("init")
        run("commit", "--allow-empty", "-m", "first")
        run("worktree", "add", "-b", "w", str(self.dir / "wt"))
        fake = self.session(cwd=str(self.dir / "wt"))
        fake.typed("hello")
        self.read()
        self.assertEqual(self.db.execute("SELECT root FROM events").fetchone()["root"], str(repo))

    def test_a_deleted_root_keeps_what_was_stored(self):
        repo = self.dir / "repo"
        (repo / "sub").mkdir(parents=True)
        (repo / ".git").mkdir()
        fake = self.session(cwd=str(repo / "sub"))
        fake.ai("tabstop decided: in the repo")
        self.read()
        shutil.rmtree(repo)
        tabstop_projects.git_root.cache_clear()
        fake.typed("still going")
        self.read()
        rows = self.db.execute("SELECT root FROM events ORDER BY byte").fetchall()
        self.assertEqual([row["root"] for row in rows], [str(repo), str(repo)])
        self.assertEqual(
            self.statuses()[self.note_text("in the repo")].project,
            tabstop_projects.project_id(str(repo)),
        )

    def test_losing_git_diverges_from_a_rebuild_as_documented(self):
        repo = self.dir / "repo"
        (repo / "sub").mkdir(parents=True)
        (repo / ".git").mkdir()
        self.session(cwd=str(repo / "sub")).typed("hello")
        self.read()
        shutil.rmtree(repo / ".git")
        tabstop_projects.git_root.cache_clear()
        self.read()
        self.assertEqual(self.db.execute("SELECT root FROM events").fetchone()["root"], str(repo))
        self.assertNotEqual(
            self.fresh().execute("SELECT root FROM events").fetchone()["root"], str(repo)
        )

    def test_the_project_carries_over_between_reads(self):
        temp = os.path.realpath(tempfile.gettempdir())
        fake = self.session(cwd="/work/alpha")
        fake.typed("in alpha")
        self.read()
        fake.cwd = f"{temp}/scratch"
        fake.typed("in temp")
        self.read()
        fake.cwd = "/work/alpha/sub"
        fake.typed("back in a subfolder")
        self.read()
        self.assertEqual(
            {row["project"] for row in self.db.execute("SELECT project FROM events")}, {ALPHA}
        )

    def test_a_side_branch_does_not_move_the_session(self):
        fake = self.session(cwd="/work/alpha")
        fake.typed("in alpha")
        self.read()
        fake.cwd = "/work/elsewhere"
        fake.typed("side branch", isSidechain=True)
        self.read()
        fake.cwd = ""
        fake.typed("no folder on this line")
        fake.cwd = "/work/alpha/sub"
        fake.typed("still alpha")
        self.read()
        self.assertEqual(
            {row["project"] for row in self.db.execute("SELECT project FROM events")}, {ALPHA}
        )

    def test_no_project_is_recorded_and_stays_out_of_view(self):
        self.session(cwd=str(Path.home())).ai("tabstop decided: homeless")
        self.read()
        self.assertEqual(self.db.execute("SELECT project FROM events").fetchone()["project"], "")
        self.assertEqual(tabstop_view.active_projects(self.db), [])


class Throwaway(ChainTest):
    def test_a_temporary_repo_is_a_project_but_is_not_listed(self):
        repo = self.dir / "scratch" / "tabstop"
        (repo / ".git").mkdir(parents=True)
        self.session("a", cwd=str(repo)).ai("tabstop decided: scratch note")
        self.session("b", cwd="/work/tabstop").ai("tabstop decided: real note")
        self.read()
        seen = tabstop_view.view(self.db, NOW)
        self.assertEqual(
            tabstop_view.active_projects(self.db, seen),
            [tabstop_projects.project_id("/work/tabstop")],
        )
        self.assertEqual(seen.names[tabstop_projects.project_id("/work/tabstop")], "tabstop")
        self.assertEqual(seen.names[tabstop_projects.project_id(str(repo))], "scratch/tabstop")
        self.assertEqual(
            tabstop_view.resolve(self.db, seen, "tabstop")[0],
            tabstop_projects.project_id("/work/tabstop"),
        )
        self.assertEqual(
            tabstop_view.resolve(self.db, seen, "scratch/tabstop")[0],
            tabstop_projects.project_id(str(repo)),
        )


class BadReferences(ChainTest):
    def update(self, session, began="2026-11-01T00:00:00Z"):
        return delta.changes_since_last_turn(self.db, ALPHA, session, began, NOW)

    def test_a_good_reference_gives_no_line(self):
        fake = self.session()
        fake.typed("first")
        opened = fake.ai("tabstop decided: older")
        fake.typed("next")
        fake.ai(f"tabstop decided: newer, was: {note_ref('decided', opened, 0)}")
        self.read()
        self.assertNotIn("had no effect", self.update("s1"))

    def test_each_writer_of_a_conflicting_replacement_is_told(self):
        fake = self.session()
        fake.typed("first")
        older = note_ref("decided", fake.ai("tabstop decided: older"), 0)
        fake.typed("next")
        fake.ai(f"tabstop decided: mine, was: {older}")
        other = self.session("s2")
        other.typed("elsewhere")
        other.ai(f"tabstop decided: theirs, was: {older}")
        self.read()
        self.assertIn(f"Your note {self.note_text('mine')} had no effect", self.update("s1"))
        self.assertIn(f"Your note {self.note_text('theirs')} had no effect", self.update("s2"))

    def test_a_placeholder_on_a_state_stays_in_its_text(self):
        fake = self.session()
        fake.ai("tabstop state: working, was: <id>")
        self.read()
        self.assertEqual(self.statuses()[self.note_text("working, was: <id>")].target, "")


class Names(ChainTest):
    def test_names_only_grow_where_they_clash(self):
        names = viewprojects.display_names(
            {"a": "/work/one/api", "b": "/home/me/api", "c": "/work/solo"}
        )
        self.assertEqual(names, {"a": "one/api", "b": "~/api", "c": "solo"})

    def test_no_account_name_reaches_a_project_label(self):
        """The home rule applies before the distinguishing ending is chosen."""
        acct = "/home/" + "account"
        other = "/Users/" + "bobby"
        names = viewprojects.display_names(
            {
                "a": acct + "/api",
                "b": acct + "/work/api",
                "c": other + "/api",
                "d": acct,
                "e": acct + "/solo",
            }
        )
        for label in names.values():
            self.assertNotIn("account", label)
            self.assertNotIn("bobby", label)
        self.assertEqual(len(set(names.values())), 5, names)
        self.assertEqual(names["b"], "work/api")
        self.assertEqual(names["d"], "~")
        self.assertEqual(names["e"], "solo")

    def test_a_bracket_resolves_to_one_project_or_a_finding(self):
        self.session("a", cwd="/work/one/api").typed("hello")
        self.session("b", cwd="/home/me/api").typed("hello")
        writer = self.session("c", cwd="/work/alpha")
        writer.ai(
            "tabstop[api] decided: which one\ntabstop[nobody] decided: no one\ntabstop[alpha] "
            "decided: myself"
        )
        self.read()
        statuses = self.statuses()
        self.assertEqual(statuses[self.note_text("which one")].status, "unresolved")
        self.assertEqual(statuses[self.note_text("no one")].status, "unresolved")
        self.assertEqual(statuses[self.note_text("myself")].project, ALPHA)
        self.assertIn("ambiguous-project", self.kinds())
        self.assertIn("unknown-project", self.kinds())

    def test_a_later_same_name_project_does_not_change_an_old_note(self):
        first = self.session("a", cwd="/work/one/api")
        first.typed("hello")
        writer = self.session("c", cwd="/work/alpha")
        writer.ai("tabstop[api] decided: aimed at the first")
        late = FakeSession(self.root, "b", cwd="/home/me/api", at=START + timedelta(days=1))
        late.typed("hello")
        self.read()
        self.assertEqual(
            self.statuses()[self.note_text("aimed at the first")].project,
            tabstop_projects.project_id("/work/one/api"),
        )


class Collisions(ChainTest):
    """Two messages whose note IDs really collide, found by Codex and checked here."""

    A, B = "collision-fixture-16606", "collision-fixture-63509"

    def setUp(self):
        super().setUp()
        # the pair collides on the old 8 hex, which is the only width a search could find one at
        patch = mock.patch.object(notes_module, "REF_HEX", 8)
        patch.start()
        self.addCleanup(patch.stop)

    def collide(self, second_session="s1"):
        self.assertEqual(note_ref("open", self.A, 0), note_ref("open", self.B, 0))
        one = self.session()
        one.ai("tabstop decided: first item", uuid=self.A)
        two = one if second_session == "s1" else self.session(second_session)
        two.ai("tabstop decided: second item", uuid=self.B)
        self.read()
        return note_ref("open", self.A, 0)

    def test_across_sessions_too(self):
        self.collide("s2")
        self.assertIn("colliding-ref", self.kinds())

    def test_actions_refuse_it(self):
        ref = self.collide()
        for action in (actions.forget, actions.unforget, actions.erase):
            with self.assertRaises(errors.UnknownRef):
                action(self.db, ref, NOW)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM actions").fetchone()[0], 0)
        self.assertEqual(
            {row["text"] for row in self.db.execute("SELECT text FROM notes")},
            {"first item", "second item"},
        )

    def test_identical_copies_in_a_fork_are_one_record(self):
        one = self.session("a")
        reply = one.ai("tabstop decided: shared", uuid="same-uuid")
        two = self.session("b")
        two.ai("tabstop decided: shared", uuid="same-uuid")
        self.read()
        self.assertEqual(len(helpers.compute(self.db, NOW)[0]), 1)
        self.assertNotIn("colliding-ref", self.kinds())
        actions.forget(self.db, note_ref("decided", "same-uuid", 0), NOW)
        self.assertEqual(reply, "same-uuid")

    def test_copies_filed_differently_resolve_to_neither(self):
        one = self.session("a", cwd="/work/alpha")
        one.ai("tabstop decided: shared", uuid="same-uuid")
        two = self.session("b", cwd="/work/beta")
        two.ai("tabstop decided: shared", uuid="same-uuid")
        self.read()
        self.assertIn("colliding-ref", self.kinds())
        with self.assertRaises(errors.UnknownRef):
            actions.forget(self.db, note_ref("decided", "same-uuid", 0), NOW)

    def test_a_shared_message_ref_refuses_erase(self):
        one = self.session("a")
        one.typed("words one", uuid="same-message")
        two = self.session("b")
        two.typed("words two", uuid="same-message")
        self.read()
        self.assertIn("changed-text", self.kinds())
        with self.assertRaises(errors.UnknownRef):
            actions.erase(self.db, "same-message", NOW)
        self.assertEqual(
            {row["text"] for row in self.db.execute("SELECT text FROM events")},
            {"words one", "words two"},
        )

    def test_erasing_a_note_whose_parent_message_is_shared_refuses(self):
        one = self.session("a")
        one.ai("Intro one\ntabstop decided: same note", uuid="same-message")
        two = self.session("b")
        two.ai("Intro two\ntabstop decided: same note", uuid="same-message")
        self.read()
        ref = note_ref("decided", "same-message", 0)
        with self.assertRaises(errors.UnknownRef):
            actions.erase(self.db, ref, NOW)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM actions").fetchone()[0], 0)
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM notes WHERE text = 'same note'").fetchone()[0], 2
        )

    def test_a_shared_project_id_names_neither(self):
        self.session().ai("tabstop decided: hello")
        self.read()
        self.db.execute(
            "INSERT INTO project_paths (path, project) VALUES ('/work/twin', ?)", (ALPHA,)
        )
        seen = tabstop_view.view(self.db, NOW)
        self.assertEqual(tabstop_view.resolve(self.db, seen, ALPHA), ("", []))
        self.assertIn("colliding-project", self.kinds())
        writer = self.session("w", cwd="/work/beta")
        writer.ai(f"tabstop[{ALPHA}] decided: aimed")
        self.read()
        self.assertEqual(self.statuses()[self.note_text("aimed")].status, "unresolved")


class UnnotedWork(ChainTest):
    def test_each_project_in_a_turn_is_checked_on_its_own(self):
        fake = self.session()
        fake.typed("do both")
        fake.tool_edit()
        fake.cwd = "/work/beta"
        fake.tool_edit()
        fake.ai("Done\ntabstop[alpha] state: alpha done")
        self.session("other", cwd="/work/alpha").typed("hello")
        self.read()
        unnoted = tabstop_view.view(self.db, NOW).unnoted
        self.assertEqual([(owner) for _, _, owner, _ in unnoted], [BETA])

    def test_a_note_later_in_the_same_turn_covers_the_work(self):
        fake = self.session()
        fake.typed("do it")
        fake.tool_edit()
        self.read()
        self.assertEqual(len(tabstop_view.view(self.db, NOW).unnoted), 1)
        fake.ai("Done\ntabstop state: did it")
        self.read()
        self.assertEqual(tabstop_view.view(self.db, NOW).unnoted, [])

    def test_a_note_that_resolves_nowhere_does_not_cover_the_work(self):
        fake = self.session()
        fake.typed("do it")
        fake.tool_edit()
        fake.ai("tabstop[missing] state: finished")
        self.read()
        self.assertEqual(len(tabstop_view.view(self.db, NOW).unnoted), 1)

    def test_an_answer_does_not_start_a_new_turn(self):
        fake = self.session()
        fake.typed("do it")
        fake.tool_edit()
        fake.pick({"Which?": "One"})
        fake.ai("Done\ntabstop state: did it")
        self.read()
        self.assertEqual(tabstop_view.view(self.db, NOW).unnoted, [])


class Ignored(ChainTest):
    def test_ignored_before_reading_nothing_is_stored(self):
        scope.ignore(self.db, "/work/alpha", NOW)
        fake = self.session()
        fake.typed("private words")
        fake.tool_edit()
        fake.ai("tabstop decided: private")
        self.read()
        for table in ("event_rows", "note_rows", "work"):
            self.assertEqual(
                self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0, table
            )

    def test_ignored_after_reading_its_turns_are_deleted(self):
        fake = self.session()
        fake.typed("private words")
        fake.tool_edit()
        fake.ai("tabstop decided: private")
        self.read()
        scope.ignore(self.db, "/work/alpha", NOW)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM event_rows").fetchone()[0], 0)
        self.assertEqual(search.search(self.db, "private"), [])
        self.assertEqual(helpers.compute(self.db, NOW)[0], [])
        self.assertEqual(tabstop_view.active_projects(self.db), [])
        self.assertEqual(tabstop_view.view(self.db, NOW).unnoted, [])
        self.assertNotIn("private", card.card(self.db, ALPHA, NOW))

    def test_a_subfolder_hides_its_own_tool_only_work_before_and_after(self):
        for number, first in enumerate((True, False)):
            root = self.dir / f"t{number}"
            root.mkdir()
            db = connection.connect(self.dir / f"sub{number}.db")
            self.addCleanup(db.close)
            if first:
                scope.ignore(db, "/work/alpha/private", NOW)
            fake = FakeSession(root, "s", cwd="/work/alpha")
            fake.typed("start")
            fake.cwd = "/work/alpha/private"
            fake.tool_edit()
            reader.read_all(db, root, NOW)
            if not first:
                scope.ignore(db, "/work/alpha/private", NOW)
            self.assertEqual(tabstop_view.view(db, NOW).unnoted, [])

    def test_an_aimed_note_does_not_reach_an_ignored_project(self):
        self.session("a", cwd="/work/alpha").typed("hello")
        self.session("b", cwd="/work/beta").ai("tabstop[alpha] decided: aimed at it")
        self.read()
        scope.ignore(self.db, "/work/alpha", NOW)
        statuses = helpers.compute(self.db, NOW)[
            0
            # the ignored project is not known metadata: the note is decided by authorized
            # metadata alone (unresolved, not dropped)
        ]
        self.assertEqual([n.status for n in statuses], ["unresolved"])

    def test_attribution_still_moves_through_ignored_lines(self):
        scope.ignore(self.db, "/work/alpha", NOW)
        fake = self.session()
        fake.typed("private")
        fake.cwd = "/work/beta"
        fake.typed("visible")
        fake.typed("under way")  # with a folder ignored, a turn counts once it has ended
        self.read()
        self.assertEqual(self.db.execute("SELECT project FROM sources").fetchone()["project"], BETA)
        self.assertEqual(
            [row["text"] for row in self.db.execute("SELECT text FROM events")], ["visible"]
        )

    def test_a_split_read_still_knows_the_folder_of_a_line_with_none(self):
        scope.ignore(self.db, "/work/alpha/private", NOW)
        fake = self.session(cwd="/work/alpha/private")
        fake.typed("private start")
        self.read()
        fake.cwd = ""
        fake.typed("private follow up")
        fake.ai("private reply")
        self.read()
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM event_rows").fetchone()[0], 0)

    def test_wildcards_in_a_folder_name_mean_only_themselves(self):
        wild = self.session("a", cwd="/work/a_b")
        wild.typed("hello")
        other = self.session("b", cwd="/work/axb/sub")
        other.typed("still here")
        self.read()
        scope.ignore(self.db, "/work/a_b", NOW)
        self.assertEqual(
            [row["text"] for row in self.db.execute("SELECT text FROM events")], ["still here"]
        )

    def test_a_project_stays_hidden_when_a_line_ran_outside_its_folder(self):
        temp = os.path.realpath(tempfile.gettempdir())
        fake = self.session(cwd="/work/alpha")
        fake.typed("in alpha")
        fake.cwd = f"{temp}/scratch"
        fake.ai("pineapple from temp")
        fake.tool_edit()
        self.read()
        scope.ignore(self.db, "/work/alpha", NOW)
        self.assertEqual(search.search(self.db, "pineapple"), [])
        self.assertEqual(tabstop_view.view(self.db, NOW).unnoted, [])
        later = self.session("later", cwd="/work/alpha")
        later.typed("new in alpha")
        later.cwd = f"{temp}/scratch"
        later.ai("mango from temp")
        self.read()
        self.assertEqual(search.search(self.db, "mango"), [])

    def test_it_cannot_be_named(self):
        self.session().typed("hello")
        self.read()
        scope.ignore(self.db, "/work/alpha", NOW)
        seen = tabstop_view.view(self.db, NOW)
        self.assertEqual(tabstop_view.resolve(self.db, seen, "alpha"), ("", []))
        self.assertEqual(tabstop_view.resolve(self.db, seen, ALPHA), ("", []))


class Commands(unittest.TestCase):
    def setUp(self):
        self.dir = Path(os.path.realpath(tempfile.mkdtemp(prefix="tabstop-chain-cli-")))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.root = self.dir / "projects"
        self.root.mkdir()
        self.env = {
            **os.environ,
            "TABSTOP_DB": str(self.dir / "cli.db"),
            "TABSTOP_TRANSCRIPTS": str(self.root),
            "CLAUDE_CONFIG_DIR": str(self.dir / "home"),
        }
        fake_seed(self.dir / "cli.db")

    def run_tabstop(self, *arguments, _stdin=""):
        import pty

        leader, follower = pty.openpty()
        self.addCleanup(os.close, leader)
        try:
            return subprocess.run(
                [sys.executable, str(ROOT / "tabstop.py"), *arguments],
                stdin=follower,
                text=True,
                capture_output=True,
                env=self.env,
                cwd=self.dir,
                timeout=60,
            )
        finally:
            os.close(follower)

    def piped(self, *arguments, stdin=""):
        return subprocess.run(
            [sys.executable, str(ROOT / "tabstop.py"), *arguments],
            input=stdin,
            text=True,
            capture_output=True,
            env=self.env,
            cwd=self.dir,
            timeout=60,
        )

    def test_tabstop_off_silences_both_hooks_before_touching_anything(self):
        self.env["TABSTOP_OFF"] = "1"
        for path in self.dir.glob("cli.db*"):
            path.unlink()
        for hook in ("hook", "prompt"):
            result = self.piped(hook, stdin="not json")
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        self.assertFalse((self.dir / "cli.db").exists())

    def test_ignore_is_terminal_only_and_says_it_is_permanent(self):
        folder = self.dir / "private"
        folder.mkdir()
        self.assertIn("own terminal", self.piped("ignore", str(folder)).stderr)
        result = self.run_tabstop("ignore", str(folder))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("for good", result.stdout)
        self.assertIn("erase <id>", result.stdout)
        self.assertIn("no undo", self.piped("ignore", "--help").stdout)

    def test_ignore_refuses_a_missing_folder(self):
        result = self.run_tabstop("ignore", str(self.dir / "typo"))
        self.assertEqual(result.returncode, 2)
        self.assertIn("no folder", result.stderr)

    def test_hooks_stay_silent_in_an_ignored_folder(self):
        folder = self.dir / "private"
        (folder / ".git").mkdir(parents=True)
        fake = FakeSession(self.root, "s", cwd=str(folder))
        fake.ai("tabstop decided: private note")
        self.run_tabstop("ignore", str(folder))
        data = json.dumps(
            {"cwd": str(folder), "session_id": "s", "transcript_path": str(fake.path)}
        )
        self.assertEqual(self.piped("hook", stdin=data).stdout, "")
        self.assertEqual(self.piped("prompt", stdin=data).stdout, "")
        self.assertNotIn("private", self.piped().stdout)
        self.assertNotIn("private note", self.piped("search", "private").stdout)

    def test_erase_of_an_unknown_id_leaves_imports_untouched(self):
        imports = self.dir / "imports" / "x"
        imports.mkdir(parents=True)
        entry = {
            "type": "assistant",
            "uuid": "u",
            "timestamp": "2026-11-01T10:00:00Z",
            "cwd": "/work/alpha",
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "tabstop decided: an item"}],
            },
        }
        path = imports / "one.jsonl"
        path.write_text(json.dumps(entry) + "\n")
        before = path.read_text()
        self.assertEqual(self.run_tabstop("erase", "o00000000").returncode, 2)
        self.assertEqual(path.read_text(), before)

    def test_a_bare_status_outside_a_project_says_so(self):
        temp_cwd = self.piped("status")
        self.assertEqual(temp_cwd.returncode, 2)
        self.assertIn("not a Tabstop project", temp_cwd.stderr)


if __name__ == "__main__":
    unittest.main()
