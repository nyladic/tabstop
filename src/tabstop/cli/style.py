"""The short status reply style that `tabstop install <folder> --status-style` turns on.

It is a Claude Code output style. The file goes in the folder's `.claude/output-styles` and the
folder's `.claude/settings.local.json` names it, so it applies to that folder only.
"""

from pathlib import Path

STYLE_NAME = "tabstop-status"  # never "status", so a user's own style of that name keeps working
OFF_STYLES = (None, "default")  # what Claude Code writes when no style is chosen

# Claude Code reads the style's name and settings from this front matter, as YAML.
FRONT_MATTER = """---
name: tabstop-status
description: Short status lines. What changed, what is running, what you must do. Details only on request.
keep-coding-instructions: true
---
"""

STYLE_TEXT = (
    FRONT_MATTER
    + """
# Status style

Write for a busy person who reads in seconds and wants to know what is going on and what is pending.

## Routine updates
- Start with what changed since your last message. Never repeat earlier status.
- Use 3 to 6 short lines. Each line is one plain sentence. Number the lines when there are more than two.
- Order the lines as what is done, then what is running, then what the person must do.
- Leave out your reasoning, plans already agreed, and steps the person did not ask about.

## Decisions
- Ask only when the person must decide or do something only they can do.
- Give each decision one line with your pick, so the person can answer in a word.

## Proof
- Never say something works, passed or is done unless a tool result in this session shows it. Name the command or test that showed it.
- Say plainly when something was not run or not checked.

## Details
- Put long material in a file and give its path. Don't paste it into the reply.
- Give full explanations only when asked. Even then, keep them short and plain.

## Writing
- Plain English. No colons or semicolons inside sentences. No middle dots, no headings and no tables in routine updates.
- Code, commands, file paths and quoted output stay exact.

## Tabstop notes
- Tabstop's note lines, such as `tabstop decided: what, because why.`, follow Tabstop's own format from the start of the session. Keep their colon and their rules.
- They go after the status lines as the very last lines and don't count toward the 3 to 6 lines.
"""
)


def style_path(folder: str) -> Path:
    """Where the style file goes in one folder."""
    return Path(folder) / ".claude" / "output-styles" / f"{STYLE_NAME}.md"


def is_ours(target: Path) -> bool | None:
    """Whether the file holds exactly Tabstop's text, or None when there is no file."""
    if not target.exists() and not target.is_symlink():
        return None
    try:
        return target.is_file() and target.read_text() == STYLE_TEXT
    except (OSError, UnicodeDecodeError):
        return False
