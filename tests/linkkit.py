"""One place that makes a symbolic link for a test. Windows lets only some accounts make one, so a
test that cannot is skipped with the reason rather than failed."""

import os
import unittest


def make_link(path, target, target_is_directory=False):
    """Make `path` a link to `target`, or skip the test when the account may not make links."""
    try:
        os.symlink(target, path, target_is_directory=target_is_directory)
    except (OSError, NotImplementedError) as error:
        raise unittest.SkipTest(f"this account cannot make symbolic links ({error})") from error
