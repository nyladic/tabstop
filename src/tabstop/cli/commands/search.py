"""Find messages and standing notes that hold the words searched for."""

import shlex
from contextlib import redirect_stdout
from dataclasses import dataclass, field
from datetime import datetime, timezone

from tabstop.cli import emit
from tabstop.cli.output import match_style, screen_width, show_json, styler
from tabstop.cli.snapshot import capture, here_project, in_view, who_of
from tabstop.core import projects, secrets, textclean, viewprojects
from tabstop.render import grid, text
from tabstop.render import search as render_search
from tabstop.store import refs
from tabstop.store import scope as store_scope
from tabstop.store import search as store_search

NOTE_TYPES = ("state", "decided", "rule")
MAX_SEARCH_RESULTS = 20
SHOWN = 3  # notes, and messages, a screen lists before "and N more"


def note_version(note, by_ref: dict) -> int:
    """How many notes this one stands at the end of: itself, and each note it replaced before it."""
    count, seen = 1, {note.ref}
    while note.target in by_ref and note.target not in seen and note.type != "done":
        note = by_ref[note.target]
        seen.add(note.ref)
        count += 1
    return count


def search_reads(ctx) -> tuple:
    """Read what a search needs from the notes, inside the search's own snapshot.

    That is the authorized projects' names and roots and the notes' statuses. The full view is never
    built.
    """
    from tabstop.core import readtypes

    meta = ctx.meta
    reduced = ctx.reduce(
        ctx.gather(readtypes.Seeds(window=(0, ctx.snapshot.top))), readtypes.Want()
    )
    return meta.names, meta.roots, reduced.statuses


def search_projects(db, roots: dict) -> set[str]:
    """Return the projects whose words may show: the same rule as `visible_projects`, over the given
    roots.
    """
    ignored, scope = store_scope.ignored_paths(db), store_scope.scope_folders(db)
    return {
        project
        for project, root in roots.items()
        if project
        and not viewprojects.shut_out(root, ignored, scope, projects.snapshot_facts(db), db=db)
        and db.execute(
            "SELECT 1 FROM event_rows INDEXED BY events_first_seen WHERE hidden = 0 AND project = "
            "? LIMIT 1",
            (project,),
        ).fetchone()
    }


def note_matches(
    statuses: list, shown_projects: set[str], only: str, terms: list[str]
) -> tuple[str, list[tuple]]:
    """Return the standing notes that answer a search, with the mode of the match.

    The mode is "all" when some note holds every word exactly, else "partial", else "none". Notes
    are (note, words held, version), best first, before any cap.
    """
    by_ref = {note.ref: note for note in statuses}
    scored = []
    for note in statuses:
        if (
            note.status != "standing"
            or note.type not in NOTE_TYPES
            or note.project not in shown_projects
            or (only and note.project != only)
        ):
            continue
        tokens = store_search.note_tokens(text.shown(note.text, note.session))
        scored.append(
            (
                note,
                [
                    term
                    for term in dict.fromkeys(t.lower() for t in terms)
                    if store_search.term_hit(tokens, term, prefix=False)
                ],
                [
                    term
                    for term in dict.fromkeys(t.lower() for t in terms)
                    if store_search.term_hit(tokens, term)
                ],
            )
        )
    distinct = len(dict.fromkeys(term.lower() for term in terms))
    every = [
        (note, exact, note_version(note, by_ref))
        for note, exact, _ in scored
        if distinct and len(exact) == distinct
    ]
    mode, found = "all", every
    if not every:
        found = [(note, held, note_version(note, by_ref)) for note, _, held in scored if held]
        mode = "partial" if found else "none"
    found.sort(key=lambda item: item[0].ref)
    found.sort(key=lambda item: item[0].at, reverse=True)
    found.sort(key=lambda item: -len(item[1]))
    return mode, found


def search(
    db,
    words: str,
    as_json: bool = False,
    everywhere: bool = False,
    scripts: bool = False,
    full: bool = False,
) -> None:
    """Search inside one read snapshot, and print only after the user-command generations were
    rechecked.
    """
    from tabstop.core import readctx
    from tabstop.core import readtypes as core_readtypes

    real = emit.stdout()

    def build(ctx):
        out = capture(real)
        with redirect_stdout(out):
            search_render(db, ctx, words, as_json, everywhere, scripts, full)
        return core_readtypes.Rendered(out.getvalue())

    delivery = readctx.read_surface(db, build)
    if delivery is not None:
        emit.delivered(delivery.text, real)


@dataclass
class Hits:
    """What one search found, before any of it is printed."""

    words: str
    names: dict
    label: str
    only: str
    rows: list
    partial: list
    notes_mode: str
    notes: list
    lowered: list
    dropped: list
    json_rows: list = field(default_factory=list)
    json_partial: list = field(default_factory=list)
    everywhere: bool = False
    scripts: bool = False
    full: bool = False
    searched: str = ""  # the shown query minus the markers the masker wrote, for hints and marking
    hidden: frozenset = frozenset()  # matched words the shown query lacks: never printed

    @property
    def shown_words(self) -> str:
        """The query as masked for display: what the output may say."""
        return self.words

    @property
    def shown_lowered(self) -> list:
        return [term for term in self.lowered if term not in self.hidden]

    @property
    def shown_dropped(self) -> list:
        return [term for term in self.dropped if term not in self.hidden]

    def term_labels(self, held) -> list:
        return [store_search.term_label(term) for term in held if term.lower() not in self.hidden]

    @property
    def distinct(self) -> int:
        return len(dict.fromkeys(self.lowered))


def from_init(row) -> bool:
    """A message an older version imported from history: it only carries its notes, so search leaves it out."""
    return row["ref"].startswith("init-")


def mask_keeping_typed(words: str, held: str) -> str:
    """Mask a query, with each marker the user typed standing as `held`. The masker replaces the
    whole value after a credential key, so a typed marker there would vanish and its word with it.
    A marker is nothing secret, so each one the masker consumed is put back where the masker wrote
    its own marker. Only the masker's text is searched for the spot, never the query.
    """
    parts = words.split(secrets.REDACTED)
    masked = secrets.mask(held.join(parts))
    if len(parts) == 1:
        return masked
    lost = []
    for number in range(1, len(parts)):
        prefix = secrets.mask(held.join(parts[:number]) + held)
        if prefix.endswith(held):
            continue
        spot = len(prefix) - len(secrets.REDACTED)
        if prefix.endswith(secrets.REDACTED) and masked.startswith(prefix[:spot]):
            lost.append(spot)
    for spot in sorted(lost, reverse=True):
        if masked[spot : spot + len(secrets.REDACTED)] == secrets.REDACTED:
            masked = masked[:spot] + held + masked[spot + len(secrets.REDACTED) :]
    return masked


def query_texts(words: str) -> tuple[str, str, str]:
    """The query as three texts. The first is what is matched, in memory only: credentials masked
    and the markers the masker wrote removed, but home folders left whole so every word of a path
    still has to match. The second is what is shown, with home folders written as ~. The third is
    the shown text without the markers the masker wrote (no message holds them), for the words
    looked for and the full-results hint. A marker the user typed is kept as a word everywhere.
    """
    held = "\x00"
    masked = mask_keeping_typed(words, held)
    shown = textclean.home(masked)
    return (
        masked.replace(secrets.REDACTED, " ").replace(held, secrets.REDACTED),
        shown.replace(held, secrets.REDACTED),
        shown.replace(secrets.REDACTED, " ").replace(held, secrets.REDACTED),
    )


def find_hits(db, ctx, words: str, everywhere: bool, scripts: bool, full: bool = False) -> Hits:
    # `matched` holds raw words and stays here and in the store calls. Everything printed comes
    # from `words` and `searched` alone, and a raw word the shown query lacks is `hidden`.
    matched, words, searched = query_texts(words)
    names, roots, statuses = search_reads(ctx)
    shown_projects = search_projects(db, roots)
    here = "" if everywhere else here_project(db)
    only = here if here in shown_projects else ""
    typed, lowered, dropped = store_search.query_plan(matched)
    visible = {term.lower() for term in store_search.search_terms(searched)}
    hidden = frozenset(term for term in (*lowered, *dropped) if term not in visible)
    found = [
        row
        for row in store_search.search(db, " ".join(typed), only or None, scripts, shown_projects)
        if in_view(db, row, shown_projects)
    ]
    rows = [row for row in found if not from_init(row)]
    found_partial = (
        []
        if rows
        else [
            (row, held)
            for row, held in store_search.search_partial(
                db, typed, only or None, scripts, shown_projects
            )
            if in_view(db, row, shown_projects)
        ]
    )
    partial = [(row, held) for row, held in found_partial if not from_init(row)]
    notes_mode, notes = note_matches(statuses, shown_projects, only, typed)
    label = names[only] if only else "all projects"
    return Hits(
        words,
        names,
        label,
        only,
        rows,
        partial,
        notes_mode,
        notes,
        lowered,
        dropped,
        found,
        found_partial,
        everywhere,
        scripts,
        full,
        searched,
        hidden,
    )


def search_render(
    db,
    ctx,
    words: str,
    as_json: bool = False,
    everywhere: bool = False,
    scripts: bool = False,
    full: bool = False,
) -> None:
    """Print every message that holds all the words, else those that hold some.

    Matching standing notes come first.

    Inside a project's folder only that project is searched, unless every project was asked for.
    """
    hits = find_hits(db, ctx, words, everywhere, scripts, full)
    (print_json if as_json else print_text)(hits)


def json_message(row, names: dict, extra: dict | None = None, pattern=None) -> dict:
    stored = row["text"]  # the stored text as it is; JSON escapes what needs it
    return {
        "id": row["ref"],
        "short_id": refs.short_ref(row["ref"]),
        "project": names.get(row["project"], "-"),
        "at": row["at"],
        "who": who_of(row),
        "from_init": row["ref"].startswith("init-"),
        "text": stored,
        "excerpt": render_search.search_excerpt(stored, pattern),
        **({"codex": True} if row["session"].startswith("codex:") else {}),
        **(extra or {}),
    }


def print_json(hits: Hits) -> None:
    pattern = render_search.match_pattern(store_search.search_terms(hits.searched))
    if hits.json_rows:
        messages = [
            json_message(row, hits.names, None, pattern)
            for row in hits.json_rows[:MAX_SEARCH_RESULTS]
        ]
    else:
        messages = [
            json_message(
                row,
                hits.names,
                {
                    "matched": len(held),
                    "of": hits.distinct,
                    "terms": hits.term_labels(held),
                },
                pattern,
            )
            for row, held in hits.json_partial[:MAX_SEARCH_RESULTS]
        ]
    messages_mode = "all" if hits.json_rows else "partial" if hits.json_partial else "none"
    show_json(
        {
            "version": 1,
            "query": hits.shown_words,
            "range": hits.label,
            "more": max(len(hits.json_rows or hits.json_partial) - MAX_SEARCH_RESULTS, 0),
            "results": messages,
            "words": hits.shown_lowered,
            "dropped": hits.shown_dropped,
            "mode": {"messages": messages_mode, "notes": hits.notes_mode},
            "notes": [
                {
                    "id": note.ref,
                    "type": note.type,
                    "text": text.note_text(note.text, note.session),
                    "project": hits.names.get(note.project, "-"),
                    "day": text.local_day(note.at),
                    "replacement_version": version,
                    "matched": len(held),
                    "of": hits.distinct,
                }
                for note, held, version in hits.notes
            ],
        }
    )


def text_message(row, names: dict) -> dict:
    return {
        "ref": row["ref"],
        "at": row["at"],
        "project": names.get(row["project"], "-"),
        "who": who_of(row),
        "text": text.shown(row["text"]),
        "codex": row["session"].startswith("codex:"),
    }


def facts(hits: Hits) -> list[str]:
    counts = []
    if hits.notes:
        counts.append(text.counted(len(hits.notes), "note"))
    if hits.rows:
        counts.append(text.counted(len(hits.rows), "message"))
    elif hits.partial:
        counts.append(text.counted(len(hits.partial), "word match", "word matches"))
    query = text.printable(" ".join(hits.shown_words.split()))
    return [f'"{query}"', text.printable(hits.label), ", ".join(counts)]


def nothing_found(hits: Hits) -> str:
    query = text.printable(" ".join(hits.shown_words.split()))
    again = (
        "To search every project, run tabstop search <words> --all."
        if hits.only
        else "Try other words with tabstop search <words>."
    )
    in_label = f" in {text.printable(hits.label)}" if hits.only else ""
    return f'Nothing matches "{query}"{in_label}. {again}'


def full_command(searched: str, everywhere: bool, scripts: bool, hidden: bool = False) -> str:
    """The command that lists every result of this search: the same words, range and scripts.
    When a matched word is hidden (a home folder's parts), the shown words would search for less,
    so the command keeps a placeholder and the person adds the flags to their own search."""
    raw = ["<your", "words>"] if hidden else text.printable(searched).split()
    words = raw if hidden else [shlex.quote(word) for word in raw]
    flags = ["--all"] * everywhere + ["--scripts"] * scripts + ["--full"]
    if any(word.startswith("-") for word in raw):
        return " ".join(["tabstop search", *flags, "--", *words])
    return " ".join(["tabstop search", *words, *flags])


def message_groups(hits: Hits, today, pattern) -> list[list[tuple]]:
    """The message rows to show: up to three, then how many were left out, or word matches."""
    limit = None if hits.full else SHOWN
    command = full_command(hits.searched, hits.everywhere, hits.scripts, bool(hits.hidden))
    if hits.rows:
        rows = [text_message(row, hits.names) for row in hits.rows[:limit]]
        items = render_search.message_items(rows, today, pattern)
        return [items + render_search.more_item(len(hits.rows) - len(rows), command)]
    shown_ = hits.partial[:limit]
    results = [(text_message(row, hits.names), held) for row, held in shown_]
    groups = render_search.word_match_items(
        results, hits.distinct, today, pattern, hits.hidden
    )
    if groups:
        groups[-1] += render_search.more_item(len(hits.partial) - len(shown_), command)
    return groups


def notes_group(hits: Hits, today) -> list[tuple]:
    shown_ = hits.notes[: None if hits.full else SHOWN]
    items = render_search.note_items(shown_, hits.distinct, hits.notes_mode, today, hits.names)
    return items + render_search.more_item(
        len(hits.notes) - len(shown_),
        full_command(hits.searched, hits.everywhere, hits.scripts, bool(hits.hidden)),
    )


def project_names(hits: Hits) -> list[str]:
    """The projects of the rows shown, for the width of the name column. Rows left out for
    "and N more" do not widen it."""
    limit = None if hits.full else SHOWN
    rows = hits.rows[:limit] if hits.rows else [row for row, _ in hits.partial[:limit]]
    return [hits.names.get(row["project"], "-") for row in rows] + [
        hits.names.get(note.project, "-") for note, _, _ in hits.notes[:limit]
    ]


def print_text(hits: Hits) -> None:
    style, width = styler(emit.stdout()), screen_width()
    if not hits.rows and not hits.partial and not hits.notes:
        emit.line("\n".join(grid.wrapped(nothing_found(hits), width)))
        return
    today = datetime.now(timezone.utc).astimezone().date()
    pattern = render_search.match_pattern(store_search.search_terms(hits.searched))
    column = 0 if hits.only else grid.name_column(project_names(hits), width)
    lay = grid.Grid(width, column, style)
    messages = message_groups(hits, today, pattern) or [[]]
    groups = [notes_group(hits, today) + messages[0], *messages[1:]]
    mark = render_search.marker(pattern, match_style(emit.stdout()))
    laid = [
        render_search.lay_out(lay, group, mark, lambda name: grid.project_name(name, column))
        for group in groups
    ]
    heading = word_match_heading(width, style) if hits.partial and not hits.rows else []
    ignored = (
        grid.wrapped(f"Ignored the words {', '.join(hits.shown_dropped)}.", width)
        if hits.shown_dropped
        else []
    )
    first = next(item[3] for group in groups for item in group if len(item) > 3).split()[0]
    footer = grid.wrapped(f"To read a whole turn, run tabstop show {text.printable(first)}.", width)
    top = grid.title("search", facts(hits), width, style)
    emit.line("\n".join(grid.blocks(top, ignored, heading, *laid, footer)))


def word_match_heading(width: int, style) -> list[str]:
    lines = [style("heading", "Word matches (not an answer)")]
    return lines + grid.wrapped("No message matches every word exactly.", width)
