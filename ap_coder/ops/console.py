"""What a command says on the console, said so that a reader who has gone never stops the work it reports on.

``write_line``: a line printed and flushed, let go when its reader is gone (B-3465), used by ``jde import``,
``backup``, ``chart import``, ``journal import`` and ``jde sync``. ``reader_gone``: every other command's, at the
command line's entry (``cli.main``), which ends it there with exit code 1 and no traceback.
"""

from __future__ import annotations

import contextlib
import errno
import os
import sys
from typing import Any


def write_line(text: str, stream: Any = None) -> bool:
    """Print a line (on ``stream``, else standard output) and flush it: False when its reader is gone (a pipe whose
    reader stopped reading, ``| head -1``: EPIPE, on Windows EINVAL too), the stream then pointed at the null device,
    so that what is said after and Python's own flush at exit go nowhere instead of raising (B-3465). The work goes on
    to its end; any other error is raised. A console window closed is no write error: it ends the process (SIGHUP;
    on Windows CTRL_CLOSE_EVENT), as a kill does (B-3524)."""
    out = stream or sys.stdout
    try:
        print(text, file=out, flush=True)
    except OSError as exc:
        if not isinstance(exc, BrokenPipeError) and exc.errno not in (errno.EPIPE, errno.EINVAL):
            raise
        with contextlib.suppress(OSError, ValueError):  # (a stream with no file of its own: nothing to point)
            os.dup2(os.open(os.devnull, os.O_WRONLY), out.fileno())
        return False
    return True


def reader_gone(exc: BaseException) -> bool:
    """Whether ``exc``, an error no command caught, came of writing to standard output after its reader went: an
    EPIPE (on Windows EINVAL too) and a line written now fails the same way (``write_line``, which then points the
    stream at the null device). Any other error, a socket's broken pipe included, is not: standard output takes the
    line then, an empty one, and the error is the caller's to raise."""
    broken = isinstance(exc, BrokenPipeError) or isinstance(exc, OSError) and exc.errno in (errno.EPIPE, errno.EINVAL)
    if not broken:
        return False
    return not write_line("")
