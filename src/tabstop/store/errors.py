"""Errors the store raises."""


class SchemaMismatch(Exception):
    """The store was made by a different version of Tabstop."""


class Outdated(Exception):
    """The store needs an upgrade that only a command allowed to write it may make."""


class UnknownRef(Exception):
    """An action named something the store does not hold, or an erased item. `reason` tells a
    collision and an erased ID from the rest.
    """

    reason = "unknown"

    next_step = "Find IDs with tabstop search <words>."


class Refused(ValueError):
    """A change the owner asked for cannot be made. Its words are Tabstop's own, never data."""


def attempt(call, *args, **named):
    """Call it, and give (what it returned, the words of a refusal or nothing)."""
    try:
        return call(*args, **named), ""
    except Refused as refused:
        return None, refused.args[0]


class RebuildBusy(Exception):
    """Another reader or rebuild holds the reader lock, so a rebuild cannot start."""


class MissingTranscripts(Exception):
    """A rebuild would lose sessions whose transcripts no longer exist."""


class RealStoreInTest(Exception):
    """A test run tried to open the real Tabstop data folder."""
