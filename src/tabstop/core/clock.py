"""A stored time as the reader's own time of day, with its day when that isn't today."""

from datetime import date, datetime

from tabstop.core import isotime
from tabstop.render.text import MONTHS


def _local(at: str) -> datetime | None:
    try:
        return isotime.parse(at).astimezone()
    except (ValueError, OverflowError, OSError):  # a year the local zone cannot show
        return None


def clock(at: str) -> str:
    """A run's time of day, in the reader's own zone, for a line that already says the day."""
    local = _local(at)
    return local.strftime("%H:%M") if local else "--:--"


def _day(local: datetime, today: date) -> str:
    text = f"{local.day} {MONTHS[local.month - 1]}"
    return text if local.year == today.year else f"{text} {local.year}"


def _today(today: date | None) -> date:
    return today or datetime.now().astimezone().date()


def stamp(at: str, today: date | None = None) -> str:
    """A past time as "13:37" when it fell on `today` (the reader's today by default), and as
    "23 Nov 13:37" on any other day, so an old result never reads as today's."""
    local, today = _local(at), _today(today)
    if local is None:
        return "--:--"
    hm = local.strftime("%H:%M")
    return hm if local.date() == today else f"{_day(local, today)} {hm}"


def at_stamp(at: str, today: date | None = None) -> str:
    """The same time after a verb: "at 13:37" today, "on 23 Nov at 13:37" on another day."""
    local, today = _local(at), _today(today)
    if local is None:
        return "at --:--"
    hm = local.strftime("%H:%M")
    return f"at {hm}" if local.date() == today else f"on {_day(local, today)} at {hm}"
