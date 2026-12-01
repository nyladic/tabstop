"""Opening a transcript: never through a link, and only a regular file."""

import errno
import os
import stat


class LinkedFile(OSError):
    """The file is a symbolic link, which is refused on purpose. The text names no path."""

    def __str__(self) -> str:
        return "linked transcript skipped"


def _opener(path, flags):
    # Windows has neither flag, so there the lstat and fstat checks below are all that guard.
    try:
        fd = os.open(path, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError as error:
        if error.errno == errno.ELOOP:  # what O_NOFOLLOW says about a link
            raise LinkedFile(errno.ELOOP, "linked transcript skipped") from error
        raise
    try:
        if stat.S_ISLNK(os.lstat(path).st_mode):  # the only guard where O_NOFOLLOW is missing
            raise LinkedFile(errno.ELOOP, "linked transcript skipped")
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"{path} is not a regular file")
    except BaseException:
        os.close(fd)
        raise
    return fd


def open_regular(path):
    """Open a file for reading in binary. A symlink or anything that is not a regular file (a pipe,
    a device) raises OSError, and nothing waits on it."""
    return open(path, "rb", opener=_opener)
