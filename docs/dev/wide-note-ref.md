# Wide note refs

Status: design for schema 16. Spec: sync.md section 12 question 5 (widening approved 5 December 2026), sections 4.2 and 5.

## Problem

A note's display ref is one letter plus 8 hex of `sha1(event_ref + NUL + index)`, so 32 bits. Two notes collide at about 1 percent across 10,000 notes, and a collision hides the words of both notes and refuses `forget`, `done` and `erase` on that ref. Refs are written into notes by sessions (`was: <ref>`), so the shape cannot change after sync ships.

## Where a ref is made, parsed, matched or printed

- Made: `core/notes.py` `note_ref` (the only sha1 of event_ref and index). Callers: `parse_line` and `store/addnote.py` (a hand-added note uses a random event ref and index 0).
- Parsed: `core/notes.py` `WAS`, `DONE_TARGET` (`[sdorxqi][0-9a-f]+`), `STATE_TARGET` (`s[0-9a-f]{8}`).
- Stored: `note_rows.ref` and `note_rows.target` (the ref as the session wrote it), `actions.ref`, `report_deps.value` (kind note).
- Matched: `core/viewnotes.py` `apply_references`, `_reference_problem` (colliding-ref, unknown-target); `core/readgather.py` `_incoming`, `_walk_ancestry`, targets; `store/refs.py` `resolve_ref` (prefix of 6 or more, ambiguity error), `check_ref`; `store/states.py` `erased_refs`; `store/ingest.py` `store_event` and `add_notes` erase check; `cli/commands/search.py` and `contract.py` follow `note.target`.
- Printed: `store/refs.py` `short_ref` (cut anything over 12 characters to 8, which would cut a wide note ref), status, search tail, `show`, `resume`, delta lines, `cli/help.py` examples, `hooks/session.py` style text, `docs/reference.md`.

## Decision

1. Width: the letter plus 14 hex, 15 characters, 56 bits of the same sha1. The chance that any pair collides is about n squared over 2 to the 57: 6.9e-6 at 1,000,000 notes (negligible), against 0.18 percent for 12 hex. 16 hex (64 bits) is safer still but costs two more characters in every printed line and every `was:`, and 14 already leaves nothing to guard against. The scheme stays the same: `sha1(event_ref + NUL + index)`, so IDs stay deterministic from the event, and the old ref is always a prefix of the new one (same letter, first 8 hex).
2. Old refs keep resolving by prefix. A short ref (letter plus 8 to 13 hex) that is not a stored ref matches every stored ref that starts with it. One match replaces that note. Two or more matches is the existing `colliding-ref` finding and nothing is replaced. No match is `unknown-target`. A typed ref on the command line already resolves by unique prefix of 6 or more (`resolve_ref`) and keeps doing so, with the existing ambiguity error.
3. `target` is stored as written. Normalising it at read time would make copies of one note disagree on identity, so the resolution is done where targets are followed (`apply_references`, and the gather queries, which also match the 9-character legacy form of each wide ref).
4. Schema 16, one data-only step, no DDL (another branch takes schema 17 after this one). It rewrites each `note_rows.ref` to the wide ref, recomputed from `event_ref` and `position` and applied only when the stored ref is that note's own old ref (letter kept, 8 hex equal). Then `actions.ref` and `report_deps.value` of kind note that equal an old ref held by exactly one note become the wide ref. An action on an old ref that no note holds any more (an erased note) stays short, and `erased_refs` answers true for a wide ref whose 9-character legacy form is erased, so a transcript read again does not bring an erased note back. A short ref shared by two notes is left short, as it names neither (the collision rule). One transaction, so a failure leaves schema 15. `READABLE_FROM` stays 14: a contract read of an older store shows old short refs, which are still valid prefixes.
5. `short_ref` keeps a note ref whole (a letter and 8 to 14 hex); a message ID is still cut to 8.
6. Printed output: status, the start card, search, show and delta print the wide ref in full, since a printed ref must be typeable and usable in `was:`. The session style text says an ID is a letter and 14 hex, and to copy it whole. Old 8-hex IDs in earlier notes still work.

## Checks

`tests/test_wide_ref.py`: new width and determinism; an old 8-hex `was:` replaces the right note; an ambiguous old prefix is a `colliding-ref` finding and replaces nothing; migration from a schema 15 store keeps every note, action and ref resolvable.
