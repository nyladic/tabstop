"""Reduce: route every record in a closure and name each one's status."""

import sqlite3
from typing import TYPE_CHECKING

from tabstop.core.readtypes import Closure, Reduced, Want
from tabstop.core.slim import replace
from tabstop.core.viewfindings import stored_findings
from tabstop.core.viewnotes import (
    RETIRED_TYPES,
    apply_references,
    associated_statuses,
    note_homes,
    note_key,
    replacement_versions,
    status_item,
    without_retired,
)
from tabstop.core.viewtypes import WORK_NOTES, Finding, Status, finding_refs
from tabstop.store.states import ActionState


class ReduceMixin:
    """Route, count and name the status of every record a closure holds."""

    db: sqlite3.Connection
    allowed: frozenset
    _refresh: bool

    if TYPE_CHECKING:

        def _states(self, refs) -> dict[str, ActionState]: ...

    def invalidate_actions(self) -> None:
        """The caller wrote an action inside its own transaction: re-read the action states."""
        self._refresh = True

    def _route_all(self, closure: Closure) -> tuple[list, dict, set, list[Finding]]:
        """Route every known record: the kept ones, their destinations, the unresolved keys and the
        subjects' findings.
        """
        route = closure.route_fn  # type: ignore[attr-defined]
        subject_keys = {note_key(row) for row in closure.subjects}
        universe = [row for found in closure.uniq.values() for row in found]
        universe.sort(key=lambda row: (row["at"], row["position"], row["ref"], row["session"]))
        findings: list[Finding] = []
        kept, destination, unresolved = [], {}, set()
        for row in universe:
            found_destination, is_unresolved, row_findings = route(row)
            if found_destination is None:
                continue
            key = note_key(row)
            destination[key] = found_destination
            kept.append(row)
            if is_unresolved:
                unresolved.add(key)
            if key in subject_keys:
                findings += row_findings
        return kept, destination, unresolved, findings

    def _statuses(self, closure, kept, destination, unresolved, replaced_by, closed, want):
        """The status of each kept record that is a subject (or, for versions, an ancestor)."""
        states, erased, colliding_refs = closure.states, closure.erased, closure.colliding_refs
        subject_keys = {note_key(row) for row in closure.subjects}
        subjects, by_key = [], {}
        retired = frozenset(row["ref"] for row in kept if row["type"] in RETIRED_TYPES)
        for row in kept:
            key = note_key(row)
            if key not in subject_keys and not (want.versions and row.get("ancestry")):
                continue
            item = status_item(
                row,
                destination[key],
                states,
                erased,
                unresolved,
                colliding_refs,
                replaced_by,
                closed,
                retired,
            )
            by_key[key] = item
            if key in subject_keys:
                subjects.extend(associated_statuses(self.db, row, item, closure.meta.roots))
        return subjects, by_key

    def _collisions(self, closure, kept, destination, want) -> tuple[list[Finding], list[Finding]]:
        """The findings for a project name two folders share, and a ref two notes share."""
        shared = [
            Finding(
                project,
                "colliding-project",
                f"{project} is shared by two folders, so it names neither",
            )
            for project in sorted(closure.meta.collisions)
            if project in want.projects
        ]
        subject_refs = {row["ref"] for row in closure.subjects}
        colliding = []
        for ref in sorted(closure.colliding_refs & {row["ref"] for row in kept}):
            if ref in subject_refs:
                owner = next(destination[note_key(row)] for row in kept if row["ref"] == ref)
                colliding.append(
                    Finding(
                        owner,
                        "colliding-ref",
                        f"{ref} belongs to two different notes, so it resolves to neither",
                    )
                )
        return shared, colliding

    def _refresh_states(self, closure: Closure) -> None:
        """A caller-owned write between gather and reduce: never serve a stale status."""
        db = self.db
        if self._refresh or db.total_changes != closure.mark:
            closure.states = self._states(closure.touched)
            closure.erased = {ref for ref, state in closure.states.items() if state.erased}
            closure.mark, self._refresh = db.total_changes, False

    def _reference_findings(
        self, closure, kept, destination, unresolved
    ) -> tuple[dict, dict, list]:
        """Follow was: and done: from the subjects and their edges; keep subjects' findings."""
        found: list[Finding] = []
        producer_keys = {note_key(row) for row in closure.subjects + closure.edges}
        replaced_by, closed = apply_references(
            kept,
            destination,
            unresolved,
            closure.colliding_refs,
            closure.states,
            closure.erased,
            closure.meta.names,
            found,
            edges=[row for row in kept if note_key(row) in producer_keys],
            homes=lambda row: note_homes(
                self.db, row, destination, closure.meta.roots, closure.meta.shut
            ),
        )
        subject_refs = {row["ref"] for row in closure.subjects}
        found = [f for f in found if f.kind == "conflict" or (f.refs and f.refs[0] in subject_refs)]
        return replaced_by, closed, found

    def _with_versions(
        self, statuses, by_key, closure, replaced_by, want
    ) -> tuple[list, frozenset]:
        """The statuses with their versions, and the refs whose words a surface may use."""
        states, colliding_refs = closure.states, closure.colliding_refs
        authorized = frozenset(
            item.ref
            for item in by_key.values()
            if item.ref not in colliding_refs and item.status not in ("erased", "unresolved")
        )
        versions = {}
        if want.versions:
            usable = {ref for ref in authorized if (states.get(ref) or ActionState()).visible}
            versions = replacement_versions({item.ref for item in statuses}, replaced_by, usable)
        return [replace(item, version=versions.get(item.ref, 1)) for item in statuses], authorized

    def reduce(self, closure: Closure, want: Want) -> Reduced:
        meta = closure.meta
        self._refresh_states(closure)
        kept, destination, unresolved, row_findings = self._route_all(closure)
        shared, colliding = self._collisions(closure, kept, destination, want)
        replaced_by, closed, reference_findings = self._reference_findings(
            closure, kept, destination, unresolved
        )
        statuses_all, by_key = self._statuses(
            closure, kept, destination, unresolved, replaced_by, closed, want
        )
        statuses_all, authorized = self._with_versions(
            statuses_all, by_key, closure, replaced_by, want
        )
        statuses = [
            item for item in statuses_all if not want.projects or item.project in want.projects
        ]
        findings = [
            f
            for f in shared + row_findings + colliding + reference_findings
            if f.project in want.projects or bool(set(finding_refs(f)) & want.fresh_refs)
        ]
        if want.projects:
            findings += stored_findings(self.db, self.allowed, projects=want.projects)
        unnoted = None
        if want.unnoted:
            session, turn, project = want.unnoted
            unnoted = self._unnoted(closure, statuses_all, session, turn, project)
        statuses, findings = without_retired(statuses, findings)
        return Reduced(
            statuses,
            findings,
            replaced_by,
            closed,
            closure.states,
            authorized,
            meta.names,
            meta.roots,
            unnoted,
        )

    def _unnoted(
        self, closure: Closure, statuses: list[Status], session: str, turn: int, project: str
    ) -> bool:
        """An authorized work row exists for (session, turn, project) and no authorized copy in that
        turn covers it.
        """
        if not self.db.execute(
            "SELECT 1 FROM work WHERE session = ? AND turn = ? AND project = ? AND hidden = 0 AND "
            "cwd IN (SELECT cwd FROM allowed_folders) LIMIT 1",
            (session, turn, project),
        ).fetchone():
            return False
        in_turn = {ref for ref, _ in closure.turn_keys}
        return not any(
            item.type in WORK_NOTES
            and item.status != "unresolved"
            and item.project == project
            and item.ref in in_turn
            for item in statuses
        )
