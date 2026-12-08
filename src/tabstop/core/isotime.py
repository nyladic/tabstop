"""One reader for the ISO times Tabstop stores and receives. Python 3.10's fromisoformat takes
only a 3 or 6 digit fraction and no trailing Z, so both are put right first and every Python
reads the same text the same way."""

import re
from datetime import datetime

_FRACTION = re.compile(r"(?<=:\d\d)\.(\d+)")


def _six(match: re.Match) -> str:
    return "." + match.group(1)[:6].ljust(6, "0")


def parse(text: str) -> datetime:
    """The time in `text`, or ValueError when it is not one. A zone-less time stays zone-less."""
    return datetime.fromisoformat(_FRACTION.sub(_six, text.replace("Z", "+00:00"), count=1))
