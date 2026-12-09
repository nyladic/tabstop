"""The one reader of every ISO time Tabstop stores or receives, whatever its source: a transcript,
a bundle, a git log, a test run. Tabstop owns the grammar, so no Python version changes it: the
standard library's fromisoformat takes different forms on 3.10, 3.11 and 3.12, and is never called.

The one accepted form is YYYY-MM-DDTHH:MM:SS, an optional fraction of any length (cut to
microseconds, not rounded) and an optional zone, Z or +HH:MM or -HH:MM. A time with no zone stays
zone-less. Every other text is a ValueError on every Python: no compact date, no week date, no
comma fraction, no space for the T, no missing seconds, no offset without its colon.
No other module may keep a second reader."""

import re
from datetime import date, datetime, timedelta, timezone

_DAY = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})", re.ASCII)
_TIME = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})"
    r"(?:\.([0-9]+))?(?:(Z)|([+-])([0-9]{2}):([0-9]{2}))?",
    re.ASCII,
)


def parse(text: str) -> datetime:
    """The time in `text`, or ValueError when it is not one. A zone-less time stays zone-less."""
    found = _TIME.fullmatch(text)
    if found is None:
        raise ValueError(f"{text!r} is not a YYYY-MM-DDTHH:MM:SS time")
    year, month, day, hour, minute, second, fraction, zulu, sign, off_h, off_m = found.groups()
    zone = None
    if zulu:
        zone = timezone.utc
    elif sign:
        if int(off_m) > 59:
            raise ValueError(f"{text!r} has an offset with more than 59 minutes")
        offset = timedelta(hours=int(off_h), minutes=int(off_m))
        zone = timezone(-offset if sign == "-" else offset)
    micro = int((fraction or "0")[:6].ljust(6, "0"))
    return datetime(
        int(year), int(month), int(day), int(hour), int(minute), int(second), micro, zone
    )


def parse_date(text: str) -> date:
    """The date in `text`, written only as YYYY-MM-DD, or ValueError."""
    found = _DAY.fullmatch(text)
    if found is None:
        raise ValueError(f"{text!r} is not a YYYY-MM-DD date")
    return date(*(int(part) for part in found.groups()))
