"""T06-05 one note, shown under each project its turn worked in."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import types

from attributionlib import AttributionCase
from readlib import NOW, new
from tabstop.cli.commands import status as cli_status
from tabstop.core import readctx, view
from tabstop.store import actions, attribution, search
from tabstop.sync import items

OLD = "d" + "1" * 14  # the ID of a note made before attribution


class Views(AttributionCase):
    """One Claude session that starts in cedar. Each note edits files in the projects it names."""

    def setUp(self):
        super().setUp()
        self.begin(1, {"source": "claude"})
        self.count = 0

    def note(self, line, *projects):
        """Write one turn whose reply ends with this line, and return the note's ID."""
        self.append(("U", f"step {self.count}"))
        for alias in projects:
            self.count += 1
            name = f"call{self.count}"
            self.append(("TOOL", name, "Edit", {"file_path": "{" + alias + "}/x.py"}))
            self.append(("RESULT", name, "ok", False))
        self.append(("ASSIST", line))
        self.append(("U", "next"))
        self.ingest()
        found = self.rows("SELECT ref FROM note_rows WHERE event_ref = ?", (f"r{self.reply_n}",))
        return found[0][0] if found else ""

    def pid(self, alias):
        return next(project for project, name in self.aliases.items() if name == alias)

    def old_note(self, alias, text):
        """A note from before attribution: it keeps the project it was filed under."""
        root = self.paths[alias]
        self.db.execute(
            "INSERT INTO event_rows (ref, session, project, root, cwd, turn, at, at_key, who, how,"
            " text, byte, seq) VALUES ('old', 'old', ?, ?, ?, 1, '2026-07-01T09:00:00Z',"
            " '2026-07-01T09:00:00Z', 'ai', 'reply', ?, 0, 1)",
            (self.pid(alias), root, root, text),
        )
        self.db.execute(
            "INSERT INTO note_rows (session, event_ref, position, ref, project, named, type, text,"
            " target, at, seq) VALUES ('old', 'old', 0, ?, ?, '', 'decided', ?, '',"
            " '2026-07-01T09:00:00Z', 1)",
            (OLD, self.pid(alias), text),
        )
        attribution.legacy_notes(
            self.db, self.db.execute("SELECT * FROM note_rows WHERE session = 'old'").fetchall()
        )
        return OLD

    def seen(self):
        return view.view(self.db, NOW)

    def shown(self, alias):
        """The standing notes of a project's view, as (ID, labels)."""
        return sorted(
            (note.ref, note.labels)
            for note in self.seen().statuses
            if note.project == self.pid(alias) and note.status == "standing"
        )

    def card(self, alias):
        return self.E.render_card.card(self.db, self.pid(alias), NOW)

    def on_card(self, alias):
        """The same notes as the start card prints them, in both of its readers."""
        text = self.card(alias)
        ctx = readctx.ReadContext(self.db, now=NOW)
        snapshot = self.E.render_card.card(self.db, self.pid(alias), NOW, ctx=ctx)
        ctx.close()
        self.assertEqual(snapshot, text)
        return text

    def five(self):
        refs = {
            "n1": self.note("tabstop decided: Birch exports as CSV", "birch"),
            "n2": self.note("tabstop decided: Cedar keeps its own store", "cedar"),
            "n3": self.note("tabstop decided: Both share one format", "birch", "tabstop"),
            "n4": self.note("tabstop decided: Nothing was touched here"),
        }
        refs["n5"] = self.old_note("cedar", "An old choice")
        return refs


@new
class Cards(Views):
    def test_project_cards(self):
        n = self.five()
        for alias, expected in (
            ("birch", [(n["n1"], ()), (n["n3"], ("cross-project",))]),
            ("tabstop", [(n["n3"], ("cross-project",))]),
            ("cedar", [(n["n2"], ()), (n["n4"], ("fallback",)), (n["n5"], ("legacy",))]),
        ):
            with self.subTest(alias):
                self.assertEqual(self.shown(alias), sorted(expected))
                card = self.on_card(alias)
                for ref, labels in expected:
                    self.assertEqual(card.count(ref), 1)
                    line = next(line for line in card.splitlines() if ref in line)
                    said = [label for label in labels if label != "legacy"]
                    self.assertIn(f"[{', '.join(said)}] " if said else f"{ref} ", line)
                    self.assertNotIn("legacy", line)
                for ref in set(n.values()) - {ref for ref, _ in expected}:
                    self.assertNotIn(ref, card)
        for alias in ("birch", "cedar"):  # the card is for an agent, which cannot file it again
            self.assertNotIn("before 0.6", self.card(alias))
        for word in (self.paths["birch"], "successful_change", "attempted_change", "worktree"):
            self.assertNotIn(word, self.card("birch"))

    def test_an_ignored_project_takes_its_shared_note_with_it(self):
        n = self.five()
        self.E.store_scope.ignore(self.db, self.paths["tabstop"], NOW)
        self.assertEqual(self.shown("birch"), [(n["n1"], ())])
        for alias in ("birch", "cedar"):
            self.assertNotIn("tabstop [", self.card(alias))
            self.assertNotIn(n["n3"], self.card(alias))


@new
class Status(Views):
    def test_project_status(self):
        n = self.five()
        data = {
            alias: cli_status.status_json(self.db, self.seen(), self.pid(alias), NOW)
            for alias in ("birch", "cedar")
        }
        self.assertEqual(
            [(one["id"], one["labels"]) for one in data["birch"]["decisions"]],
            [(n["n3"], ["cross-project"]), (n["n1"], [])],
        )
        self.assertEqual(
            {one["id"]: one["labels"] for one in data["cedar"]["decisions"]},
            {n["n2"]: [], n["n4"]: ["fallback"], n["n5"]: ["legacy"]},
        )
        # newest first, as before labels
        at = [one["at"] for one in data["cedar"]["decisions"]]
        self.assertEqual(at, sorted(at, reverse=True))


@new
class SharedState(Views):
    def test_a_valid_replacement_counts_in_every_view(self):
        old = self.note("tabstop decided: Both share one format", "birch", "tabstop")
        new_one = self.note(f"tabstop decided: Birch has its own format, was: {old}", "birch")
        self.assertEqual(self.shown("birch"), [(new_one, ())])
        self.assertEqual(self.shown("tabstop"), [])
        self.assertNotIn(old, self.on_card("tabstop"))
        self.assertIn(new_one, self.on_card("birch"))

    def test_a_replacement_needs_a_shared_project(self):
        old = self.note("tabstop decided: Cedar keeps its own store", "cedar")
        other = self.note(f"tabstop decided: Birch exports as CSV, was: {old}", "birch")
        self.assertEqual(self.shown("cedar"), [(old, ())])
        self.assertEqual(self.shown("birch"), [(other, ())])
        self.assertEqual([f.kind for f in self.seen().findings], ["wrong-project"])
        self.on_card("cedar")

    def test_an_ignored_shared_project_does_not_count(self):
        old = self.note("tabstop decided: Both share one format", "cedar", "tabstop")
        newer = self.note(f"tabstop decided: New format, was: {old}", "birch", "tabstop")
        self.assertEqual(self.shown("cedar"), [])
        self.E.store_scope.remove_scope(self.db, self.paths["tabstop"])
        self.assertIn((old, ("cross-project",)), self.shown("cedar"))
        self.assertIn((newer, ("cross-project",)), self.shown("birch"))

    def test_close_forget_and_erase_count_everywhere(self):
        held = self.note("tabstop decided: Both share one format", "birch", "tabstop")
        self.act(held, "forget")
        self.assertEqual((self.shown("birch"), self.shown("tabstop")), ([], []))
        self.act(held, "unforget")
        self.assertEqual(self.shown("birch"), self.shown("tabstop"))
        self.assertEqual(len(self.shown("birch")), 1)
        actions.erase(self.db, held)
        self.assertEqual((self.shown("birch"), self.shown("tabstop")), ([], []))
        self.counts({"note_projects": 0, "note_attribution": 0, "note_turns": 0})
        self.assertEqual(self.rows("SELECT text FROM note_rows"), [("",)])


@new
class Export(Views):
    def items(self, alias):
        here = types.SimpleNamespace(id="here")
        return items.collect(self.db, self.pid(alias), here, []).items

    def test_project_export(self):
        n = self.five()
        sent = self.items("birch")
        self.assertEqual(
            sorted(i["ref"] for i in sent if i["kind"] == "note"), sorted([n["n1"], n["n3"]])
        )
        self.assertNotIn(self.paths["tabstop"], str(sent))
        self.assertNotIn("turn_evidence", str(sent))
        # the start project of the session no longer sends what was filed elsewhere
        self.assertEqual(
            sorted(i["ref"] for i in self.items("cedar") if i["kind"] == "note"),
            sorted([n["n2"], n["n4"], n["n5"]]),
        )

    def test_a_tag_does_not_send_the_other_projects_name(self):
        self.note("Looked around.", "birch", "tabstop")  # both are known projects now
        self.note("tabstop decided [birch,tabstop]: Both share one format")
        self.assertEqual([i["named"] for i in self.items("birch") if i["kind"] == "note"], [""])

    def test_an_erase_leaves_with_every_project_that_had_the_note(self):
        held = self.note("tabstop decided: Both share one format", "birch", "tabstop")
        actions.erase(self.db, held)
        for alias in ("birch", "tabstop"):
            self.assertEqual(
                [(i["kind"], i["ref"]) for i in self.items(alias)], [("tombstone", held)]
            )

    def test_an_erase_still_reaches_a_project_the_note_has_left(self):
        held = self.note("tabstop decided: Both share one format", "birch", "tabstop")
        key = self.rows("SELECT session, event_ref, position FROM note_rows")[0]
        attribution.remember_projects(self.db, key)
        self.db.execute("DELETE FROM note_projects WHERE project = ?", (self.pid("birch"),))
        self.assertEqual(self.items("birch"), [])  # moved is not erased
        actions.erase(self.db, held)
        for alias in ("birch", "tabstop"):
            self.assertEqual([i["kind"] for i in self.items(alias)], ["tombstone"], alias)

    def test_search_finds_a_shared_note_once_in_each_project(self):
        self.note("tabstop decided: Quokka format is shared", "birch", "tabstop")
        for alias, count in (("birch", 1), ("tabstop", 1), ("cedar", 1)):
            found = search.search(self.db, "quokka", project=self.pid(alias))
            self.assertEqual(len(found), count, alias)
        self.assertEqual(len(search.search(self.db, "quokka")), 1)
