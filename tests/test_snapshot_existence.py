"""existence answers outside a snapshot are built fresh per operation; a leftover TEMP table is
never authorization."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import unittest

from readlib import Case, new


class StaleTables(Case):
    pass


if __name__ == "__main__":
    unittest.main()
