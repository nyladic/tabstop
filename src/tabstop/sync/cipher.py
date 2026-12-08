"""The one place Tabstop reaches the age module, so a test can put a stand-in with the same API
in its place. The API is `encrypt`, `decrypt`, `generate_passphrase`, `MIN_PASSPHRASE` and the
exceptions `AgeError`, `WrongPassphrase`, `WorkFactorTooHigh`, `Malformed`, `MissingDependency`."""

import importlib
from types import ModuleType

WRITE_LOG_N = 18  # the work factor a bundle is written with, as log2
MAX_LOG_N = 20  # a bundle that asks for more is refused before any work is done

_held: dict = {}


class Unavailable(Exception):
    """The age module is not part of this install."""


def use(module: object | None) -> None:
    """Use `module` instead of tabstop.sync.age, or the real one again when None."""
    _held["module"] = module


def get() -> ModuleType:
    if _held.get("module") is not None:
        return _held["module"]
    try:
        return importlib.import_module("tabstop.sync.age")
    except ImportError as error:
        raise Unavailable("This install has no encryption module for bundles") from error
