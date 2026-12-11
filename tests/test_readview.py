"""purpose-specific reads. Tests tagged @preserves hold on view(); the API and bounds tests are @api
/ @new."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import inspect
import sqlite3
import unittest
from datetime import timedelta
from unittest import mock

import readlib
from readlib import (
    NOW,
    START,
    Case,
    api,
    finding_key,
    mark_delivered,
    new,
    preserves,
)
from tabstop.core import viewnotes
from test_readview_equiv import Equiv

R = readlib.readctx()


class Semantics(Case):
    """Traces whose expected answers are written by hand ; they hold ."""

    def two(self):
        a, b = "/work/pa", "/work/pb"
        self.talk("sa", a, "tabstop decided: in a")
        return a, b

    @preserves
    def test_colliding_ref_in_other_project_blocks_replace(self):
        a, b = "/work/pa", "/work/pb"
        self.talk("p1", a, "tabstop decided: use postgres", uuids=["t3-r1"])
        self.talk("q1", b, "tabstop decided: use mysql", uuids=["t3-r1"])
        self.talk("p2", a, f"tabstop decided: use sqlite, was: {self.ref('decided', 't3-r1')}")
        self.read()
        self.assertIn("colliding-ref", self.kinds())
        r1 = [s for s in self.view().statuses if s.ref == self.ref("decided", "t3-r1")]
        self.assertTrue(r1 and all(s.status == "standing" for s in r1))
        self.scope_only(a)
        self.assertNotIn(
            "colliding-ref", self.kinds(), "Q revoked: one copy, the replacement works"
        )
        self.assertEqual(self.statuses()[self.ref("decided", "t3-r1")].status, "replaced")
        self.E.store_scope.add_scope(self.db, b)
        self.ignore(b)
        self.assertNotIn("colliding-ref", self.kinds(), "Q hidden: same")

    @preserves
    def test_late_ingested_note_delivered_once(self):
        a = "/work/pa"
        self.talk("s1", a, "tabstop decided: old", uuids=["t5-r1"])
        self.talk(
            "s2",
            a,
            f"tabstop decided: second, was: {self.ref('decided', 't5-r1')}",
            uuids=["t5-r2"],
        )
        self.read()
        self.changes(a, "s1")  # delivered at the current top
        self.late_note(
            "s1",
            a,
            "d0000feed",
            "late replacer",
            target=self.ref("decided", "t5-r1"),
            at="2026-11-01T10:00:00+00:00",
        )
        first = self.changes(a, "s1")
        self.assertIn("late replacer", first)
        self.assertIn(
            "had no effect", first, "the fresh note is in a conflict with r2, so its writer is told"
        )
        self.assertEqual(self.changes(a, "s1"), "", "delivered once")

    @preserves
    def test_conflicting_replacers_both_loaded(self):
        a = "/work/pa"
        self.talk(
            "s1",
            a,
            "tabstop decided: base",
            "tabstop decided: X, was: " + self.ref("decided", "p6-r1"),
            "tabstop decided: Y, was: " + self.ref("decided", "p6-r1"),
            uuids=["p6-r1", "p6-r2", "p6-r3"],
        )
        self.read()
        conflict = [f for f in self.view().findings if f.kind == "conflict"]
        self.assertEqual(len(conflict), 1)
        self.assertEqual(
            set(conflict[0].refs) >= {self.ref("decided", "p6-r2"), self.ref("decided", "p6-r3")},
            True,
        )
        self.assertEqual(
            self.statuses()[self.ref("decided", "p6-r1")].status,
            "replaced",
            "marked replaced; no winner is selected",
        )
        self.sql("UPDATE event_rows SET hidden = 1 WHERE ref = 'p6-r3'")
        self.assertEqual(
            [f for f in self.view().findings if f.kind == "conflict"],
            [],
            "with the second replacer excluded there is no conflict",
        )

    @new
    def test_a_name_two_projects_share_files_a_note_under_neither(self):
        w, s1, s2 = "/work/w", "/w1/shop", "/w2/shop"
        self.raw_event(
            "early", "e-early", "/elsewhere", "early", at="2026-11-01T00:00:00+00:00", root=s1
        )  # same project S1, excluded folder, day 1
        self.talk("c1", s1, "tabstop state: s1 here", at=START + timedelta(days=7))
        self.talk("c2", s2, "tabstop state: s2 here", at=START + timedelta(days=2))
        self.talk("wr", w, "tabstop[shop] decided: which shop", at=START + timedelta(days=4))
        self.read()
        self.scope_only(w, s1, s2)
        self.assertNotIn("which shop", [s.text for s in self.view().statuses])
        self.assertEqual(
            [
                tuple(r)
                for r in self.sql("SELECT kind, detail FROM problems WHERE kind LIKE 'tag-%'")
            ],
            [("tag-ambiguous", "shop")],
            "two projects have the name, so the note is filed under neither",
        )

    @new
    def test_metadata_ignores_unauthorized_projects(self):
        self.talk("c1", "/w1/shop", "tabstop state: a")
        self.talk("c2", "/w2/shop", "tabstop state: b")
        self.read()
        self.scope_only("/w1/shop")
        self.assertEqual(
            self.view().names[self.project("/w1/shop")],
            "shop",
            "no byte of an excluded project's path lengthens the name",
        )


class ReductionApi(Equiv):
    def phase_store(self):
        a = "/work/pa"
        pid = self.project(a)
        self.db.execute(
            "INSERT OR IGNORE INTO project_paths (path, project) VALUES (?, ?)", (a + "-twin", pid)
        )
        self.talk(
            "s1",
            a,
            "tabstop[nowhere] decided: lost",
            "tabstop decided: base",
            "tabstop decided: X, was: " + self.ref("decided", "ph-r1"),
            "tabstop decided: Y, was: " + self.ref("decided", "ph-r1"),
            "tabstop decided: Z, was: d00000000",
            uuids=["ph-a", "ph-r1", "ph-r2", "ph-r3", "ph-d"],
        )
        self.talk("s2", a, "tabstop decided: twice", uuids=["ph-e"])
        self.talk("s3", a, "tabstop decided: twice over", uuids=["ph-e"])
        self.read()
        self.sql(
            "INSERT INTO problems (session, event_ref, kind, detail, at) VALUES ('s1', 'ph-a', "
            "'changed-text', 'stored one', '2026-11-01T10:05:00+00:00')"
        )
        return a

    @api
    def test_reduction_semantics_equal_full_view(self):
        a = self.phase_store()
        self.assert_project_equal(self.project(a))
        kinds = [f.kind for f in self.oracle_view().findings if f.project == self.project(a)]
        self.assertTrue(
            {"colliding-project", "tag-unknown", "colliding-ref", "unknown-target", "conflict"}
            <= set(kinds),
            kinds,
        )

    @api
    def test_finding_order_equals_full_view(self):
        a = self.phase_store()
        got = self.reduced(self.project(a))
        want = [finding_key(f) for f in self.oracle_view().findings if f.project == self.project(a)]
        self.assertEqual([finding_key(f) for f in got.findings], want)
        order = [f.kind for f in got.findings]
        self.assertLess(
            order.index("colliding-project"),
            order.index("colliding-ref"),
            "phase order: project collisions first",
        )

    @new
    def test_reduction_contract_structure(self):  # (structural)

        self.assertIn(
            "edges",
            inspect.signature(viewnotes.apply_references).parameters,
            "apply_references takes the subject/edge roles",
        )
        self.assertLessEqual(
            {"subjects", "edges", "witnesses"}, set(R.Closure.__dataclass_fields__)
        )
        self.phase_store()
        r2 = self.ref("decided", "ph-r2")
        ctx = self.ctx()
        closure = ctx.gather(R.Seeds(refs=frozenset({r2})))
        subjects, edges = {r["ref"] for r in closure.subjects}, {r["ref"] for r in closure.edges}
        self.assertEqual(subjects, {r2}, "only the seed is a subject")
        edge_only = edges - subjects
        self.assertIn(
            self.ref("decided", "ph-r3"), edge_only, "the competing replacer is loaded as an edge"
        )
        reduced = ctx.reduce(closure, R.Want(fresh_refs=frozenset({r2})))
        self.assertEqual(
            {s.ref for s in reduced.statuses}, subjects, "an edge never appears in Reduced.statuses"
        )
        self.assertFalse(
            [
                f
                for f in reduced.findings
                if f.kind not in ("conflict",) and set(f.refs) & edge_only
            ],
            "an edge originates no finding of its own",
        )

    @api
    def test_first_seen_equals_oracle(self):
        self.raw_event(
            "early",
            "e-early",
            "/elsewhere",
            "early",
            at="2026-10-01T00:00:00+00:00",
            root="/w1/shop",
        )
        for cwd, days in (("/w1/shop", 3), ("/w2/shop", 1), ("/w3/other", 5)):
            self.talk(
                cwd.replace("/", "-"), cwd, "tabstop state: here", at=START + timedelta(days=days)
            )
        self.read()
        self.scope_only("/w1/shop", "/w2/shop")
        ctx = self.ctx()
        first = ctx.gather(R.Seeds(project=self.project("/w1/shop"))).meta.first_seen
        scope = self.E.store_scope.scope_folders(self.db)
        brute = {}
        for row in self.sql("SELECT project, cwd, at FROM event_rows WHERE hidden = 0"):
            if self.E.projects.event_in_scope(row["cwd"], scope):
                brute[row["project"]] = min(brute.get(row["project"], row["at"]), row["at"])
        self.assertEqual(dict(first), brute)
        self.assertNotIn(self.project("/w3/other"), first, "a project present in no allowed folder")

    @new
    def test_first_seen_work_independent_of_excluded_prefix(self):
        steps, seen, stub = {}, {}, None
        for count in (100, 10000):
            self.fresh_store(f"p12b-{count}")
            self.talk("c1", "/w1/shop", "tabstop state: here", at=START + timedelta(days=3))
            self.read()
            self.db.execute("BEGIN")
            self.db.executemany(
                "INSERT INTO event_rows (ref, session, project, root, cwd, turn, hidden, at, who, "
                "how, text, byte) VALUES (?,?,?,?,?,?,0,?,'ai','reply','x',0)",
                [
                    (
                        f"x{i}",
                        "old",
                        self.project("/w1/shop"),
                        "/w1/shop",
                        "/excluded/dir",
                        1,
                        f"2026-10-01T00:{i // 60 % 60:02d}:{i % 60:02d}+00:00",
                    )
                    for i in range(count)
                ],
            )
            self.db.execute("COMMIT")
            self.scope_only("/w1/shop")
            seen[count] = vm_steps(self.db, lambda: self.E.view.view(self.db, NOW))
            try:
                steps[count] = vm_steps(
                    self.db,
                    lambda: (
                        self.ctx().gather(R.Seeds(project=self.project("/w1/shop"))).meta.first_seen
                    ),
                )
            except NotImplementedError as error:
                stub = error
        self.assertLessEqual(
            seen[10000],
            seen[100] * 1.05 + 50,
            "first-seen work grows with an excluded chronological prefix on today's view() (VM "
            f"steps {seen})",
        )
        if stub:
            raise stub
        self.assertLessEqual(steps[10000], steps[100] * 1.05 + 50, steps)


class DeltaAndUnnoted(Equiv):
    def pairs(self):
        return [
            (r["session"], r["project"])
            for r in self.sql(
                "SELECT DISTINCT session, project FROM event_rows WHERE project != ''"
            )
        ]

    def expected_delta(self, session, project, began=""):
        old = readlib.oracle()
        cursor = old.store_meta.delivered_to(self.db, session)
        top = old.store_meta.max_seq(self.db)
        if cursor is None:
            cursor = (
                self.db.execute(
                    "SELECT COALESCE(MAX(seq), 0) FROM note_rows WHERE at <= ?", (began,)
                ).fetchone()[0]
                if began
                else top
            )
        return old.render_delta._changes(self.db, project, session, began, NOW, cursor, top)

    def actual_delta(self, session, project, began=""):
        ctx = self.ctx(session)
        try:
            return R.prompt_delta(ctx, project, session, began).text
        finally:
            ctx.close()

    def assert_deltas_equal(self):
        for session, project in self.pairs():
            self.assertEqual(
                self.actual_delta(session, project),
                self.expected_delta(session, project),
                (session, project),
            )

    def parent_erase_store(self):
        self.talk("s1", "/work/pa", "tabstop decided: parent erased", uuids=["e3-p"])
        self.read()
        self.deliver_all("s1")
        self.sql(
            "INSERT INTO actions (ref, at, action) VALUES ('e3-p', '2026-11-01T11:00:00+00:00', "
            "'erase')"
        )  # on the EVENT ref: the stored fact, whatever the writer was
        return self.project("/work/pa")

    @api
    def test_prompt_delta_parent_event_erase_matches_oracle(self):
        project = self.parent_erase_store()
        self.assertEqual(self.actual_delta("s1", project), self.expected_delta("s1", project))
        self.assertNotIn("parent erased", self.actual_delta("s1", project))

    @api
    def test_unnoted_turn_equals_corrected_view(self):
        a = "/work/pa"
        fake = self.session("u1", a)
        shapes = {}

        def turn(name, reply=None):
            fake.typed(f"work {name}")
            fake.tool_edit()
            if reply:
                shapes[name] = fake.ai(reply)

        turn("none")
        turn("noted", "tabstop state: noted")
        turn("forgotten", "tabstop state: forgotten")
        turn("erased", "tabstop state: erased")
        turn("other", "tabstop[pb] state: elsewhere")
        turn("unresolved", "tabstop[nowhere] state: lost")
        turn("unresolved-forgotten", "tabstop[nowhere] state: lost too")
        self.talk("pbs", "/work/pb", "tabstop state: b exists")
        self.read()
        self.act(self.ref("state", shapes["forgotten"]), "forget")
        self.act(self.ref("state", shapes["erased"]), "erase")
        self.act(self.ref("state", shapes["unresolved-forgotten"]), "forget")
        self.assertGreater(len(self.sql("SELECT 1 FROM work")), 5)
        full = self.oracle_view()
        want = {item[:3] for item in full.unnoted}
        ctx = self.ctx()
        for session, turn_no, project in [
            tuple(r) for r in self.sql("SELECT DISTINCT session, turn, project FROM work")
        ]:
            self.assertEqual(
                R.unnoted_turn(ctx, session, turn_no, project),
                (session, turn_no, project) in want,
                (session, turn_no, project),
            )
        for index, shape in enumerate(readlib.SHAPES):
            self.fresh_store(f"e4-{index}")
            readlib.build_shape(self, shape, index + 1)
            self.read()
            full = self.oracle_view()
            want = {item[:3] for item in full.unnoted}
            ctx = self.ctx()
            for triple in [
                tuple(r) for r in self.sql("SELECT DISTINCT session, turn, project FROM work")
            ]:
                self.assertEqual(R.unnoted_turn(ctx, *triple), triple in want, (shape, triple))

    @api
    def test_prompt_output_equals_oracle_on_large_store(self):
        readlib.randomized(self, 11)
        for extra in range(30):
            self.talk(
                f"bulk{extra}",
                "/work/p11-bulk",
                *(f"tabstop decided: bulk {extra} {n}" for n in range(3)),
            )
        self.read()
        self.assert_deltas_equal()

    def prompt_cost(self, factor, delta):
        """One store: the requested project's first note, `factor` x unrelated rows (older allocator
        sequences), delivery up to there (the cursor sits ABOVE the
        unrelated notes), then a FIXED fresh delta of `delta` notes. Both prompt paths are measured
        from that same cursor, so the unrelated rows are never part of the
        legitimate delta. Returns today's (steps, rows, git_root calls) and the new path's (steps,
        realpath calls) or None while it is a stub."""
        from unittest import mock

        self.fresh_store(f"p8b-{factor}-{delta}")
        self.talk("mine", "/work/pa", "tabstop decided: requested project note", uuids=["p8b-mine"])
        self.read()
        project = self.project("/work/pa")
        self.db.execute("BEGIN")
        for i in range(
            50 * factor
        ):  # unrelated events in a GROWING set of sessions, half of them hidden rows
            self.db.execute(
                "INSERT INTO event_rows (ref, session, project, root, cwd, turn, hidden, at, who, "
                "how, text, byte) VALUES (?,?,?,?,?,?,?,?,?,?,?,0)",
                (
                    f"u{i}",
                    f"un{i % (7 * factor)}",
                    project,
                    "/work/pa",
                    "/work/pa",
                    1,
                    i % 2,
                    "2026-10-01T10:00:00+00:00",
                    "ai",
                    "reply",
                    "unrelated",
                ),
            )
        for i in range(
            20 * factor
            # and unrelated notes of other sessions in the same project, with sequences below the
            # cursor
        ):
            self.db.execute(
                "INSERT INTO event_rows (ref, session, project, root, cwd, turn, hidden, at, who, "
                "how, text, byte) VALUES (?,?,?,?,?,?,0,?,?,?,?,0)",
                (
                    f"nu{i}",
                    f"nus{i}",
                    project,
                    "/work/pa",
                    "/work/pa",
                    1,
                    "2026-10-01T10:00:00+00:00",
                    "ai",
                    "reply",
                    "note carrier",
                ),
            )
            self.db.execute(
                "INSERT INTO note_rows (session, event_ref, position, ref, project, named, type, "
                "text, target, at, seq) VALUES (?,?,0,?,?,'','open',?,'', "
                "'2026-10-01T10:00:00+00:00', ?)",
                (
                    f"nus{i}",
                    f"nu{i}",
                    f"o{i + 5000:08x}",
                    project,
                    f"unrelated note {i}",
                    self.E.store_meta.next_seq(self.db),
                ),
            )
        self.db.execute("COMMIT")
        self.deliver_all("mine")
        cursor = self.E.store_meta.max_seq(self.db)
        self.talk(
            "mine", "/work/pa", *(f"tabstop decided: fresh delta note {n}" for n in range(delta))
        )  # the same delta whatever the unrelated history
        self.read()
        self.assertGreater(
            self.sql(
                "SELECT count(*) FROM note_rows WHERE seq > ? AND project = ?", cursor, project
            )[0][0],
            delta - 1,
            "precondition: the delta is above the cursor",
        )
        self.assertEqual(
            self.sql(
                "SELECT count(*) FROM note_rows WHERE seq <= ? AND text LIKE 'unrelated note%'",
                cursor,
            )[0][0],
            20 * factor,
            "precondition: every unrelated note is at or below the cursor",
        )
        self.db.execute("DELETE FROM delivered")
        mark_delivered(self.db, "mine", cursor)
        rows = counted_rows(self.db)
        calls, wrapper = git_roots(self.E.projects)
        with mock.patch.object(self.E.projects, "git_root", wrapper):
            today = vm_steps(
                self.db,
                lambda: self.E.render_delta.changes_since_last_turn(
                    self.db, project, "mine", "", NOW
                ),
            )
        self.db.row_factory = sqlite3.Row
        today_cost = (today, rows[0], calls[0])
        self.db.execute("DELETE FROM delivered")
        mark_delivered(
            self.db, "mine", cursor
        )  # the same cursor the first measurement started from
        reals = []
        try:
            with mock.patch("os.path.realpath", lambda p, *_a, **_k: (reals.append(p), p)[1]):
                return today_cost, (
                    vm_steps(self.db, lambda: self.run_prompt("mine", project)),
                    len(reals),
                )
        except NotImplementedError:
            return today_cost, None

    @new
    def test_prompt_work_does_not_grow_with_unrelated_rows(
        self,
    ):  # unrelated growth only; the fresh delta is identical in both stores
        cost = {factor: self.prompt_cost(factor, 2) for factor in (1, 10)}
        today = {f: c[0] for f, c in cost.items()}
        self.assertLessEqual(
            today[10][0],
            1.2 * today[1][0] + 2000,
            f"today's prompt path does work that grows with unrelated rows (VM steps {today})",
        )
        self.assertLessEqual(
            today[10][1],
            1.2 * today[1][1] + 20,
            f"rows returned grow with unrelated rows ({today})",
        )
        self.assertLessEqual(
            today[10][2], today[1][2] + 5, f"git_root calls grow with unrelated rows ({today})"
        )
        if cost[10][1] is None:
            raise NotImplementedError("read_surface / prompt_delta are stubs")
        measured = {f: c[1] for f, c in cost.items()}
        self.assertLessEqual(measured[10][0], 1.2 * measured[1][0] + 2000, measured)
        self.assertLessEqual(measured[10][1], measured[1][1] + 5, measured)

    @new
    def test_prompt_work_for_the_delta_is_bounded(
        self,
        # unrelated history fixed, the legitimate delivery delta grows 2 -> 22 notes: bounded linear
        # growth, not flat
    ):
        cost = {delta: self.prompt_cost(1, delta) for delta in (2, 22)}
        per_note_steps, per_note_rows = (
            2000,
            10,
        )  # generous per-fresh-note allowances: authorization, routing and status for one note
        today = {d: c[0] for d, c in cost.items()}
        self.assertLessEqual(
            today[22][0] - today[2][0],
            20 * per_note_steps,
            f"today's cost per fresh note is unbounded ({today})",
        )
        self.assertLessEqual(today[22][1] - today[2][1], 20 * per_note_rows, today)
        self.assertLessEqual(
            today[22][2], today[2][2] + 5, f"git_root calls follow folders, not notes ({today})"
        )
        if cost[22][1] is None:
            raise NotImplementedError("read_surface / prompt_delta are stubs")
        measured = {d: c[1] for d, c in cost.items()}
        self.assertLessEqual(measured[22][0] - measured[2][0], 20 * per_note_steps, measured)
        self.assertLessEqual(measured[22][1], measured[2][1] + 5, measured)

    def add_dimension(self, dim, n, project):
        """Grow ONE dimension by n units next to the requested project's data."""
        self.db.execute("BEGIN")
        if dim == "folders":
            self.db.executemany(
                "INSERT INTO event_rows (ref, session, project, root, cwd, turn, hidden, at, who, "
                "how, text, byte) VALUES "
                "(?,?,?,?,?,1,0,'2026-10-01T10:00:00+00:00','ai','reply','x',0)",
                [(f"f{i}", f"fs{i}", project, "/work/pa", f"/work/pa/d{i}") for i in range(n)],
            )
        elif dim == "projects":
            for i in range(n):
                root = f"/work/other{i}"
                self.db.execute(
                    "INSERT OR IGNORE INTO project_paths (path, project) VALUES (?, ?)",
                    (root, self.E.projects.project_id(root)),
                )
                self.db.execute(
                    "INSERT INTO event_rows (ref, session, project, root, cwd, turn, hidden, at, "
                    "who, how, text, byte) VALUES "
                    "(?,?,?,?,?,1,0,'2026-10-01T10:00:00+00:00','ai','reply','x',0)",
                    (f"p{i}", f"ps{i}", self.E.projects.project_id(root), root, root),
                )
        else:
            for i in range(n):
                target = f"o{i - 1:08x}" if (dim == "chain" and i) else ""
                self.db.execute(
                    "INSERT INTO event_rows (ref, session, project, root, cwd, turn, hidden, at, "
                    "who, how, text, byte) VALUES "
                    "(?,?,?,?,?,?,0,'2026-10-01T10:00:00+00:00','ai','reply','n',0)",
                    (f"ne{dim}{i}", f"ns{dim}", project, "/work/pa", "/work/pa", i),
                )
                self.db.execute(
                    "INSERT INTO note_rows (session, event_ref, position, ref, project, named, "
                    "type, text, target, at, seq) VALUES (?,?,0,?,?, '', 'open', ?, ?, "
                    "'2026-10-01T10:00:00+00:00', ?)",
                    (
                        f"ns{dim}",
                        f"ne{dim}{i}",
                        f"o{i:08x}",
                        project,
                        f"n{i}",
                        target,
                        self.E.store_meta.next_seq(self.db),
                    ),
                )
        self.db.execute("COMMIT")

    @new
    def test_prompt_work_slopes_by_dimension(
        self,
        # +100 folders, +10 projects, +100 notes in the requested project, a longer chain; each
        # slope
        # against the provisional bound
    ):
        results = {}
        for dim, n in (("folders", 100), ("projects", 10), ("notes", 100), ("chain", 100)):
            row = {}
            for label, extra in (("base", 0), ("grown", n)):
                self.fresh_store(f"p8s-{dim}-{label}")
                self.talk(
                    "mine",
                    "/work/pa",
                    "tabstop decided: requested project note",
                    uuids=["p8s-mine"],
                )
                self.read()
                project = self.project("/work/pa")
                self.add_dimension(dim, extra, project)
                self.deliver_all("mine")
                self.talk("mine", "/work/pa", "tabstop decided: fresh note")
                self.read()
                rows = counted_rows(self.db)
                calls, wrapper = git_roots(self.E.projects)
                reals = []
                with (
                    mock.patch.object(self.E.projects, "git_root", wrapper),
                    mock.patch("os.path.realpath", lambda p, *_a, **_k: (reals.append(p), p)[1]),  # noqa: B023
                ):
                    row[label] = (
                        vm_steps(
                            self.db,
                            lambda: self.E.render_delta.changes_since_last_turn(
                                self.db,
                                project,  # noqa: B023
                                "mine",
                                "",
                                NOW,
                            ),
                        ),
                        rows[0],
                        calls[0],
                        len(reals),
                    )
                self.db.row_factory = sqlite3.Row
            results[dim] = row
        for dim, n in (("folders", 100), ("projects", 10), ("notes", 100), ("chain", 100)):
            slope = (results[dim]["grown"][0] - results[dim]["base"][0]) / n
            for idx, name, limit in (
                (1, "rows returned", 2.0),
                (2, "git_root calls", 0.2),
                (3, "realpath calls", 0.2),
            ):
                per_unit = (results[dim]["grown"][idx] - results[dim]["base"][idx]) / n
                self.assertLessEqual(
                    per_unit,
                    limit,
                    f"{dim}: {name} grow by {per_unit:.2f} per added unit (provisional bound "
                    f"{limit})",
                )
            self.assertLessEqual(
                slope,
                PROVISIONAL_STEPS[dim],
                f"{dim}: today's prompt path costs {slope:.0f} VM steps per added unit "
                f"(provisional bound {PROVISIONAL_STEPS[dim]}); "
                f"rows returned {results[dim]['base'][1]} -> {results[dim]['grown'][1]}, git_root "
                f"calls {results[dim]['base'][2]} -> {results[dim]['grown'][2]}, realpath "
                f"{results[dim]['base'][3]} -> {results[dim]['grown'][3]}",
            )

    def run_prompt(self, session, project):
        def render(ctx):
            return R.prompt_delta(ctx, project, session, "")

        return R.read_surface(self.db, render, session=session)


PROVISIONAL_STEPS = {
    "folders": 1500,
    "projects": 3000,
    "notes": 60,
    "chain": 60,
}  # steps per added unit; target 0.1 ms/folder, 0.2 ms/project at ~15M steps/s


def counted_rows(db):
    """Count the rows the connection hands back (a row factory that tallies)."""
    count = [0]

    def factory(cursor, row):
        count[0] += 1
        return sqlite3.Row(cursor, row)

    db.row_factory = factory
    return count


def git_roots(projects_module):
    """Wrap projects.git_root so its calls are counted; keeps cache_clear, which authorization
    calls."""
    calls = [0]
    real = projects_module.git_root

    def wrapper(folder):
        calls[0] += 1
        return real(folder)

    wrapper.cache_clear = real.cache_clear
    return calls, wrapper


def vm_steps(db, fn) -> int:
    count = [0]
    db.set_progress_handler(lambda: count.__setitem__(0, count[0] + 1) or 0, 1)
    try:
        fn()
    finally:
        db.set_progress_handler(None, 0)
    return count[0]


if __name__ == "__main__":
    unittest.main()
