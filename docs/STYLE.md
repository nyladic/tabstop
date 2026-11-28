# Documentation style

How every Markdown file in this repository is written, so the docs read as one set.

## Structure

- One H1 per file, then one sentence that says what the file is for.
- Use H2 and H3 only. Never skip a level.
- Write headings in sentence case, and capitalize only the first word and proper names.
- Put a blank line between blocks (headings, paragraphs, lists, code fences, tables). Never use two.
- No trailing spaces. End each file with a single newline.

## Text

- Do not hard wrap. A paragraph or a list item is one line, however long.
- A paragraph has at most about 4 sentences and about 80 words. Split anything longer.
- Three or more parallel items, steps or caveats become a list, not a long sentence. A short run of plain names (commands, flags, keys) may stay in a sentence.
- Use plain words and short sentences. Prefer "use" to "utilize" and say what a thing does.
- Do not use italics or bold for emphasis.
- Bold is only for a lead-in label, written as `**Label.** Text`, with the period inside the bold. Use it the same way everywhere, in lists and in paragraphs.

## Punctuation

- No semicolons anywhere in text Tabstop prints or in its docs.
- No colons inside sentences or as label separators. Colons stay only where they are not prose, such as clock times (17:08), ISO dates and times, file:line references, URLs, commands and code shown literally, and the `--json` output.
- A line that introduces a list or a code block ends with a full stop, not a colon. Headings may stay as they are.
- Stored user data is never rewritten. Notes, messages and test names show as they were recorded.
- A hint is one short sentence, such as `To turn it off, run tabstop uninstall ~/x.`
- An error is plain sentences with no `tabstop:` prefix, saying what went wrong and then what to do next.
- Two sentences joined by a comma become two sentences.
- `tests/test_plain_prose.py` checks the program's own text for these rules.

## Lists

- Bullets use `-`. Numbers (`1.`) are only for steps in a fixed order.
- Punctuate a list one way, so either every item ends with a period or none does. A list of fragments has no trailing periods.
- A `name`: description list item is a fragment, and the description starts in lowercase. Code names stay in inline code.
- Indent a code fence or a second paragraph that belongs to a list item to the item's text.

## Screens

- Every item Tabstop prints (a note, decision, rule or commit) starts with `- `, so a wrapped second line never reads as a new item.
- An item's wrapped lines hang under its text, two columns past the bullet, never back under the label.
- A fact row, such as tests, sessions or changed, and an `and N more` line have no bullet.
- A one-project screen puts a blank line between its groups, and a screen of several projects puts one between projects.
- The bullet is a plain `-`, so it reads the same with `NO_COLOR` and on any terminal, and narrow screens wrap under it the same way.

## Code

- Use inline code for commands, flags, paths, environment variables, file names and literal output.
- Every code fence has a language.
- `sh` is for commands alone, with no `$ ` prompt. Several commands in one block are fine.
- `console` is for a command with its output. Each command starts with `$ `, and the output follows it unchanged.
- `text` is for sample output or file contents with no command, such as a card, a note line or a layout tree.
- Sample output is copied from the real program. Do not retouch it.

## Tables

- Use a table only to compare the same facts across a few columns, such as supported tools.
- A command list or a file list is a list of `` `name`: description `` items, not a table. Use bullets, or numbers when the order is the point, such as a reading order.
- Keep cells brief, one fact or a short run of facts joined plainly.

## Links

- Link to other files in this repository with relative paths, such as `[reference](docs/reference.md)`.
- Use the inline form `[text](target)`. Do not paste bare URLs, except inside a code fence.
- Link text names the target, never "here".
- Only the changelog uses reference-style links, as Keep a Changelog does.
