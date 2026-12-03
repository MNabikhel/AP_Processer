"""What a command says on the console, said so that a reader who has gone never stops the work it reports on.

``write_line``: a line printed and flushed, let go when its reader is gone (B-3465), used by ``jde import``,
``backup``, ``chart import``, ``journal import`` and ``jde sync``.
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
