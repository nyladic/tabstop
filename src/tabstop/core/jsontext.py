"""The one place Tabstop parses JSON that came from a file or another process."""

import json


class BadJSON(ValueError):
    """The text is not JSON Tabstop can read, whatever the reason."""


class TooDeep(BadJSON):
    """The text may be valid JSON, but Python gave up on it, for nesting too deep or too little
    memory. Unlike a syntax error, this says nothing about whether the text is damaged. A
    transcript scan skips such a line and counts it, and an erase treats it as damaged, since it
    cannot be read to tell what it holds."""


def loads(data):
    """Parse JSON text or bytes. Anything that goes wrong while parsing, a syntax error, bytes that
    are not UTF-8, or nesting too deep for Python, raises BadJSON, which is a ValueError. Nesting or
    memory limits raise its subclass TooDeep, so a caller can tell valid but huge from damaged."""
    try:
        return json.loads(data)
    except BadJSON:
        raise
    except (RecursionError, MemoryError) as error:
        raise TooDeep(type(error).__name__) from None
    except (ValueError, OverflowError) as error:
        raise BadJSON(str(error) or type(error).__name__) from None
    except Exception as error:  # any other parse-time fault is the same answer
        raise BadJSON(type(error).__name__) from None
