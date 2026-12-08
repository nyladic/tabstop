"""Forget, unforget and erase, each with a preview and a confirmation."""

import shlex
from datetime import datetime, timezone

from tabstop.cli import emit
from tabstop.cli.output import say
from tabstop.cli.snapshot import in_view, visible_projects
from tabstop.core import view as views
from tabstop.render import text as render_text
from tabstop.store import actions as store_actions
from tabstop.store import checkpoint, errors, refs, states
from tabstop.store.importfiles import scrub_imports
from tabstop.store.meta import meta_value

TYPE_WORDS = {"decided": "decision", "rule": "rule", "state": "stopped note"}


def describe(db, seen, ref: str) -> str:
    """Name a note for a sentence: its type word, its ID and its text."""
    shown_ref = render_text.printable(refs.short_ref(ref))
    note = next((one for one in seen.statuses if one.ref == ref), None)
    if note is None:
        return f"{'note' if refs.authorized_notes(db, ref) else 'message'} {shown_ref}"
    if ref not in seen.authorized:
        return f"record {shown_ref}, not shown"
    text = render_text.whole(render_text.note_text(note.text, note.session))
    if text.endswith(".") and not text.endswith(".."):  # the question mark ends the sentence
        text = text[:-1]
    return f"{TYPE_WORDS.get(note.type, note.type)} {shown_ref}, {text}"


def confirmed(db, command: str, ref: str, yes: bool) -> str | None:
    """Ask "Forget decision <id>, <text>? [y/N]" unless --yes was given.

    A note that also changes others (a closing note that reopens an item) says so. The question is
    built under the read lock and printed only from the value `guarded_preview` returns.
    """
    from tabstop.core import readctx, readtypes

    now = datetime.now(timezone.utc)

    def build(_ctx):
        seen = views.view(db, now)
        others = [
            after
            for note, after in views.preview(db, ref, command, now)
            if note.ref != ref and note.ref in seen.authorized
        ]
        effect = "brings back" if "standing" in others else "hides"
        tail = f", which also {effect} {render_text.counted(len(others), 'other note')}"
        return readtypes.Rendered(describe(db, seen, ref) + (f"\n{tail}" if others else ""))

    text = readctx.guarded_preview(db, build)
    if text is None:
        say("Something changed while this ran. Nothing was changed. Run it again.")
        return None
    described, _, tail = text.partition("\n")
    word = {"forget": "forget", "unforget": "bring back"}[command]
    return described if agreed(word, described, yes, tail) else None


def named(db, seen, ref: str) -> str:
    """Name a note for a message printed after a write: its type word and ID, never its text."""
    shown_ref = render_text.printable(refs.short_ref(ref))
    note = next((one for one in seen.statuses if one.ref == ref), None)
    if note is None:
        return f"{'note' if refs.authorized_notes(db, ref) else 'message'} {shown_ref}"
    if ref not in seen.authorized:
        return f"record {shown_ref}"
    return f"{TYPE_WORDS.get(note.type, note.type)} {shown_ref}"


def confirm_after_write(db, build) -> None:
    """Print a confirmation built from its own snapshot, after its write committed. The write is
    never repeated.
    """
    from tabstop.core import readctx
    from tabstop.core import readtypes as core_readtypes

    now = datetime.now(timezone.utc)
    delivery = readctx.read_surface(
        db, lambda _ctx: core_readtypes.Rendered(build(views.view(db, now)))
    )
    if delivery is not None:
        say(delivery.text)


def agreed(word: str, described: str, yes: bool, tail: str = "", on_stderr: bool = False) -> bool:
    """Ask "Word <what>? [y/N]" unless --yes was given; anything but y or yes changes nothing.
    With on_stderr the question goes to stderr and nothing is said on stdout, so a --json caller
    keeps stdout to its one document."""
    if yes:
        return True
    try:
        answer = emit.ask(f"{word.capitalize()} {described}{tail}? [y/N] ", on_stderr=on_stderr)
    except EOFError:  # no answer came, so end the prompt's line before saying so
        if on_stderr:
            emit.err("")
        else:
            emit.line()
        answer = ""
    if answer.strip().lower() in ("y", "yes"):
        return True
    if not on_stderr:
        say("Nothing was changed.")
    return False


def note_attempt(line: str) -> bool:
    """Whether the note parser takes this line for a note, or for an attempt at one."""
    from tabstop.core.notes import ATTEMPT

    return bool(ATTEMPT.match(line.strip()))


def erase_source(db, ref: str, copies: list, allowed) -> tuple:
    """Find the message an erase removes and the session its notes came from."""
    from tabstop.core import history as past

    if copies:
        row, _ = past.source_turn(db, ref, allowed)
        return row, min(copies, key=lambda copy: (copy["session"], copy["event_ref"]), default=None)
    row, _ = refs.turn_rows(db, ref)
    source = (
        db.execute(
            "SELECT ? AS event_ref, e.session FROM event_rows e WHERE e.ref = ? AND "
            + refs.AUTHORIZED_MESSAGE
            + " ORDER BY e.session LIMIT 1",
            (ref, ref),
        ).fetchone()
        or None
    )
    return (row if row is not None and allowed(row) else None), source


def erase_preview(db, ref: str) -> str:
    """Say what an erase removes: a warning line, then what the question names.

    A note ID also removes the whole message it was written in and every note from it. Text that
    may not be shown is named, never printed.
    """
    seen = views.view(db, datetime.now(timezone.utc))
    shown_projects = visible_projects(db, seen)

    def allowed(member):
        return in_view(db, member, shown_projects)

    copies = refs.authorized_notes(db, ref)
    row, source = erase_source(db, ref, copies, allowed)
    count = erased_notes(db, source)
    notes = f"the {render_text.counted(count, 'note')} written in it"
    if copies:
        described = (
            describe(db, seen, ref) if ref in seen.authorized else "record that is not shown"
        )
        where = (
            f"message {render_text.printable(refs.short_ref(row['ref']))}" if row else "the message"
        )
        warning = f"It also removes {where} and {notes}."
    else:
        from tabstop.core import textclean

        # the message's first real sentence with its marks gone, as every excerpt has it, and no
        # ellipsis, since the question goes on to name what erase removes
        body = "\n".join(  # never a note line, which may be a hidden note
            line
            for line in render_text.shown(row["text"] if row else "").splitlines()
            if not note_attempt(line)
        )
        sentence = render_text.first_real_sentence(
            render_text.plain_markdown(render_text.without_pastes(body))
        )
        text = textclean.clean(sentence, "NOTE") or "only notes"
        described = f"message {render_text.printable(refs.short_ref(ref))}, {text}"
        warning = f"It also removes {notes}." if count else ""
    return "\n".join(part for part in (warning, accepted_line(db, ref), described) if part)


def accepted_line(db, ref: str) -> str:
    """The rules this erase also blanks because they were accepted from the erased message, each by
    ID, or an empty string. The yes the person gives covers them, so they are named."""
    named = sorted(store_actions.accepted_copies(db, store_actions.scrub_targets(db, ref)))
    if not named:
        return ""
    ids = ", ".join(render_text.printable(refs.short_ref(one)) for one in named)
    return (
        f"It also blanks the {render_text.counted(len(named), 'rule')} you accepted from it, {ids}."
    )


def erased_notes(db, source) -> int:
    """How many notes were written in the message an erase removes."""
    if not source:
        return 0
    return db.execute(
        "SELECT COUNT(DISTINCT n.ref) FROM note_rows n JOIN event_rows e ON e.session = "
        "n.session AND e.ref = n.event_ref "
        "WHERE n.event_ref = ? AND n.session = ? AND " + refs.AUTHORIZED_NOTE,
        (source["event_ref"], source["session"]),
    ).fetchone()[0]


def erased_words(shown: str, journal_clean: bool, files_pending: bool) -> str:
    """What an erase says when it is done, and what is still owed."""
    return (
        f"Erased {shown}. This cannot be undone. "
        "The session's own transcript, kept by Claude Code or Codex, may still hold it."
        + ("" if journal_clean else f"\n{checkpoint.BUSY_WORDS}")
        + (f"\n{checkpoint.FILES_WORDS}" if files_pending else "")
    )


def correct(db, command: str, ref: str, yes: bool = False) -> bool:
    """Apply forget, unforget or erase, and say what happened and how to undo it where that is
    possible.
    """
    ref = refs.resolve_ref(db, ref, retired=True)
    if command in ("forget", "unforget") and not refs.eligible_ref(db, ref):
        raise errors.UnknownRef(f"No note or message has the ID {ref}")
    if command == "erase":
        erased = (states.action_states(db).get(ref) or states.ActionState()).erased
        if erased and meta_value(db, store_actions.FILES_OWED):
            done = store_actions.erase(db, ref, files=scrub_imports)  # retry the owed copies
            shown = render_text.printable(refs.short_ref(ref))
            say(erased_words(shown, done.journal_clean, not done.files_done))
            return done.files_done
        refs.check_ref(db, ref, "erase")
        from tabstop.core import readctx

        text = readctx.guarded_preview(db, lambda _ctx: readctx.Rendered(erase_preview(db, ref)))
        if text is None:
            say("Something changed while this ran. Nothing was changed. Run it again.")
            return True
        *warning, described = text.split("\n")
        if warning and not yes:
            for line in warning:
                say(line)
        if not agreed("erase", described, yes, ", for good"):
            return True
    else:
        refs.check_ref(
            db, ref, command
        )  # unknown, erased, a message or a shared ID is refused before "nothing to do" can be said
        visible = (states.action_states(db).get(ref) or states.ActionState()).visible
        if (command == "forget" and not visible) or (command == "unforget" and visible):
            say(
                f"{render_text.printable(refs.short_ref(ref))} is "
                f"{'already forgotten' if command == 'forget' else 'not forgotten'}. Nothing was "
                "changed."
            )
            return True
        if confirmed(db, command, ref, yes) is None:
            return True
    journal_clean = True
    files_pending = False
    if command == "erase":  # inside its write transaction it checks the ID again, then blanks files
        done = store_actions.erase(db, ref, strict=True, files=scrub_imports)
        journal_clean = done.journal_clean
        files_pending = not done.files_done
    else:
        getattr(store_actions, command)(db, ref)
    shown = render_text.printable(refs.short_ref(ref))

    def build(seen) -> str:
        what = named(db, seen, ref)
        return {
            "forget": f"Forgot {what}.\nTo undo it, run tabstop unforget {shlex.quote(shown)}.",
            "unforget": f"Brought back {what}.",
            "erase": erased_words(shown, journal_clean, files_pending),
        }[command]

    confirm_after_write(db, build)
    return not files_pending
