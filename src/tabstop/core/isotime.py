"""The one reader of every ISO time Tabstop stores or receives, whatever its source: a transcript,
a bundle, a git log, a test run. Python 3.10's fromisoformat takes only a 3 or 6 digit fraction,
no trailing Z, no comma fraction, no compact date and time and no week date. This reader puts all
of them in the extended form first, on every Python, so one text reads the same everywhere and the
forms 3.11 and later accept are read on 3.10 too. No other module may keep a second reader."""

import re
from datetime import date, datetime

_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_FRACTION = re.compile(r"(?<=:\d\d)[.,](\d+)")
# a date as 2026-12-06, 20261206 or 2026-W49-7, then a time with seconds, then the rest (fraction,
# zone)
_FORM = re.compile(
    r"(\d{4})(?:-?W(\d{2})-?(\d)|-?(\d{2})-?(\d{2}))[T ](\d{2}):?(\d{2}):?(\d{2})(.*)", re.DOTALL
)


def _six(match: re.Match) -> str:
    return "." + match.group(1)[:6].ljust(6, "0")


def _extended(text: str) -> str:
    found = _FORM.fullmatch(text)
    if found is None:
        return text
    year, week, day, month, dom, hour, minute, second, rest = found.groups()
    date = (
        datetime.fromisocalendar(int(year), int(week), int(day))
        if week
        else datetime(int(year), int(month), int(dom))
    )
    # isoformat, not strftime: glibc writes the year 999 as 999, and the reader wants four digits
    return f"{date.date().isoformat()}T{hour}:{minute}:{second}{rest}"


def parse(text: str) -> datetime:
    """The time in `text`, or ValueError when it is not one. A zone-less time stays zone-less."""
    return datetime.fromisoformat(
        _FRACTION.sub(_six, _extended(text).replace("Z", "+00:00"), count=1)
    )


def parse_date(text: str) -> date:
    """The date in `text`, written only as YYYY-MM-DD, or ValueError. The shape is checked before
    parsing, because 3.10's date.fromisoformat takes only this form and 3.11 and later take more."""
    if not _DAY.fullmatch(text):
        raise ValueError(f"{text!r} is not a YYYY-MM-DD date")
    return date.fromisoformat(text)
