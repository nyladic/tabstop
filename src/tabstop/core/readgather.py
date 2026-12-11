"""Gather: read the closure of records a set of seeds names."""

import sqlite3
from collections.abc import Callable
from typing import TYPE_CHECKING

from tabstop.core.notes import LEGACY_LENGTH, NOTE_ID, REF_HEX
from tabstop.core.readtypes import AUTH, NOTE_FROM, Closure, Seeds, _chunks, _marks, reduce_actions
from tabstop.core.viewnotes import file_notes, note_key
from tabstop.core.viewtypes import Finding
from tabstop.store.states import ActionState, note_identity

if TYPE_CHECKING:
    from tabstop.core.readtypes import Meta


class GatherMixin:
    """The closure of records a set of seeds names, read through the snapshot's allowed folders."""

    db: sqlite3.Connection

    if TYPE_CHECKING:

        @property
        def meta(self) -> "Meta": ...

    def _copies(self, refs, into: dict[str, list]) -> None:
        """Every authorized copy of each ref in session order, into `into`.

        Refs already there are not read again.
        """
        need = [ref for ref in refs if ref not in into]
        for ref in need:
            into[ref] = []
        for chunk in _chunks(need):
            for row in self.db.execute(
                f"SELECT n.*, e.turn AS turn {NOTE_FROM} WHERE n.ref IN ({_marks(chunk)}) AND "
                f"{AUTH} "
                f"ORDER BY n.session, n.event_ref, n.position",
                chunk,
            ):
                into[row["ref"]].append(dict(row))

    def _widen(self, refs) -> set[str]:
        """The refs, with each short one (made before schema 16) replaced by the stored refs it
        starts. One that starts none stays, so it reads as not a known note."""
        found: set[str] = set()
        for ref in refs:
            if len(ref) < 1 + REF_HEX and NOTE_ID.fullmatch(ref):
                found |= set(
                    self._refs(
                        "SELECT DISTINCT n.ref FROM note_rows n WHERE n.ref >= ? AND n.ref < ? "
                        "AND n.ref != ?",
                        (ref, ref + "\U0010ffff", ref),
                    )
                )
            found.add(ref)
        return found

    @staticmethod
    def _distinct(copies: list[dict]) -> list[dict]:
        """The ref's distinct records: identical copies count once (the first by session), each
        carrying the first sequence of any copy.
        """
        first = min((c["seq"] for c in copies), default=0)
        seen: dict[tuple, dict] = {}
        for copy in copies:
            seen.setdefault(note_identity(copy), copy)
        out = []
        for found in seen.values():
            row = dict(found)
            row["first_seq"] = first
            out.append(row)
        return out

    def _refs(self, sql: str, args: tuple = ()) -> list[str]:
        return [row[0] for row in self.db.execute(sql, args)]

    def _states(self, refs) -> dict[str, ActionState]:
        rows = []
        for chunk in _chunks(sorted(refs)):
            rows += self.db.execute(
                f"SELECT id, ref, at, action FROM actions WHERE ref IN ({_marks(chunk)}) ORDER BY "
                f"id",
                chunk,
            ).fetchall()
        rows.sort(key=lambda row: row["id"])
        return reduce_actions(rows)

    def _seed_refs(self, seeds: Seeds) -> tuple[set[str], set[tuple[str, tuple]]]:
        """The refs the seeds name, and the (ref, identity) of each record a turn seed names."""
        wanted: set[str] = set(seeds.refs)
        turn_idents: set[tuple[str, tuple]] = set()
        if seeds.window:
            wanted |= set(
                self._refs(
                    f"SELECT DISTINCT n.ref {NOTE_FROM} WHERE n.seq > ? AND n.seq <= ? AND {AUTH}",
                    tuple(seeds.window),
                )
            )
        if seeds.actions_window:
            wanted |= set(
                self._refs(
                    "SELECT DISTINCT ref FROM actions WHERE seq > ? AND seq <= ?",
                    tuple(seeds.actions_window),
                )
            )
        if seeds.turn:
            for row in self.db.execute(
                f"SELECT n.*, e.turn AS turn {NOTE_FROM} WHERE e.session = ? AND e.turn = ? AND "
                f"{AUTH}",
                tuple(seeds.turn),
            ):
                wanted.add(row["ref"])
                turn_idents.add((row["ref"], note_identity(row)))
        return wanted, turn_idents

    def _project_refs(self, seeds: Seeds) -> set[str]:
        if not seeds.project:
            return set()
        refs = set(
            self._refs(
                f"SELECT DISTINCT n.ref {NOTE_FROM} WHERE n.project = ? AND n.named = '' AND "
                f"{AUTH}",
                (seeds.project,),
            )
        )
        refs.update(
            self._refs(
                f"SELECT DISTINCT n.ref {NOTE_FROM} JOIN note_projects p "
                "ON p.session = n.session AND p.event_ref = n.event_ref "
                "AND p.position = n.position "
                f"WHERE p.project = ? AND {AUTH}",
                (seeds.project,),
            )
        )
        return refs | set(
            self._refs(f"SELECT DISTINCT n.ref {NOTE_FROM} WHERE n.named != '' AND {AUTH}")
        )

    def _router(self) -> tuple[Callable, dict]:
        """A memoized `route(row)` giving (destination, unresolved, findings), and its memo."""
        db, meta = self.db, self.meta
        memo: dict[tuple, tuple] = {}
        first_box: list = []

        def route(row):
            key = note_key(row)
            if key not in memo:
                if row["named"] and not first_box:
                    first_box.append(meta.first_seen)
                findings: list[Finding] = []
                kept, destination, unresolved = file_notes(
                    db,
                    [row],
                    meta.roots,
                    meta.names,
                    meta.collisions,
                    findings,
                    meta.shut,
                    first=first_box[0] if first_box else {},
                )
                memo[key] = (destination.get(key) if kept else None, key in unresolved, findings)
            return memo[key]

        return route, memo

    def _incoming(self, refs: set[str]) -> set[str]:
        """The refs of notes that point at any of `refs`."""
        found: set[str] = set()
        # a note written before schema 16 may name its target by the first 9 characters
        named = sorted(refs | {ref[:LEGACY_LENGTH] for ref in refs if NOTE_ID.fullmatch(ref)})
        for chunk in _chunks(named):
            found |= set(
                self._refs(
                    f"SELECT DISTINCT n.ref {NOTE_FROM} WHERE n.target IN ({_marks(chunk)}) AND "
                    f"{AUTH}",
                    tuple(chunk),
                )
            )
        return found

    def _walk_ancestry(self, subject_refs, targets, copies, uniq, route, edges, edge_refs) -> None:
        """Follow each target up its chain of targets, adding every routable record as an edge."""
        walked = set(subject_refs)
        queue = sorted(targets)
        while queue:
            ref = queue.pop(0)
            if ref in walked:
                continue
            walked.add(ref)
            self._copies([ref], copies)
            uniq.setdefault(ref, self._distinct(copies[ref]))
            for row in uniq[ref]:
                if row["target"]:
                    queue.extend(sorted(self._widen([row["target"]])))
                if route(row)[0] is not None:
                    row["ancestry"] = True  # set even on an existing edge: versions need its status
                    if row not in edges:
                        edges.append(row)
                    edge_refs.add(ref)

    def gather(self, seeds: Seeds) -> Closure:
        db, meta = self.db, self.meta
        copies: dict[str, list] = {}
        wanted, turn_idents = self._seed_refs(seeds)
        project_refs = self._project_refs(seeds)
        self._copies(wanted | project_refs, copies)
        uniq = {ref: self._distinct(found) for ref, found in copies.items()}
        route, route_memo = self._router()

        # Refs seeded by something other than a turn count every record of them.
        direct = wanted - {ref for ref, _ in turn_idents} | set(seeds.refs)
        subjects: list[dict] = []
        for ref in sorted(wanted | project_refs):
            for row in uniq.get(ref, []):
                destination = route(row)[0]
                if destination is None:
                    continue
                if (
                    (
                        seeds.project
                        and (
                            destination == seeds.project
                            or db.execute(
                                "SELECT 1 FROM note_projects WHERE session = ? AND event_ref = ? "
                                "AND position = ? AND project = ?",
                                (*note_key(row), seeds.project),
                            ).fetchone()
                            is not None
                        )
                    )
                    or ref in direct
                    or (ref, note_identity(row)) in turn_idents
                ):
                    subjects.append(row)
        subject_refs = {row["ref"] for row in subjects}

        targets = self._widen({row["target"] for row in subjects if row["target"]})
        edge_refs = self._incoming(subject_refs | targets) - subject_refs
        self._copies(targets | edge_refs, copies)
        for ref in targets | edge_refs:
            uniq[ref] = self._distinct(copies[ref])
        edges = [row for ref in sorted(edge_refs) for row in uniq[ref] if route(row)[0] is not None]
        if seeds.with_ancestry:
            self._walk_ancestry(subject_refs, targets, copies, uniq, route, edges, edge_refs)
        loaded = set(copies)
        witnesses = [copy for ref in sorted(loaded) for copy in copies[ref]]
        touched = loaded | {row["event_ref"] for row in subjects + edges}
        mark = db.total_changes
        states = self._states(touched)
        erased = {ref for ref, state in states.items() if state.erased}
        closure = Closure(
            subjects,
            edges,
            witnesses,
            states,
            erased,
            meta,
            uniq,
            {ref for ref, found in uniq.items() if len(found) > 1},
            frozenset(touched),
            mark,
            frozenset(turn_idents),
        )
        closure.route = route_memo  # type: ignore[attr-defined]
        closure.route_fn = route  # type: ignore[attr-defined]
        return closure
