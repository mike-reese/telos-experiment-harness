"""The one wait of an arm: the kernel wakes the runner when something it waits for changes.

Why the kernel. An arm has four endings: the system's terminal record, the death of a
container, a stop row, the time limit. Each is a change the kernel can report the instant it
happens: a line on the stdout of a container's `docker logs --follow` subprocess, a line on the
stdout of one `docker events` subprocess, a write to the store's WAL, and a deadline. One
`select` over those descriptors with the deadline as its timeout sleeps until the first of
them, so the harness does nothing between endings and sees each one at once. A timer that
asked every half second was blind in between and asked four questions each time. A stream
that ended (its container stopped) is left out of the wait: its end-of-file is always
readable and would wake the wait at once, again and again.

Why Linux. The file watch is `inotify`, a Linux system call, reached here by `ctypes` and
about forty lines; the harness runs on Linux and says so. `select` and pipes are everywhere.

The register-then-check order. The arm registers each watch first, then runs its checks,
then waits. A change that lands between registering and checking is seen by the check; one
that lands after the check is seen by the wake. So the checks, not the wake, decide: a wake
that fires late, twice, or for nothing costs one round of cheap checks and cannot make the
runner wrong, only slow.
"""

import ctypes
import ctypes.util
import os
import select
import time
from pathlib import Path

# The `inotify` masks the harness uses, from `<sys/inotify.h>`.
IN_MODIFY = 0x00000002  # the file was written
IN_ATTRIB = 0x00000004  # its metadata changed, the modification time included
IN_CREATE = 0x00000100  # a file was made in the watched directory
IN_NONBLOCK = os.O_NONBLOCK
IN_CLOEXEC = os.O_CLOEXEC

# What a watch can ask for. A directory, for a file that does not exist yet. The WAL file,
# because a control row is a write to it, and the ring after the row is a touch of its
# modification time.
DIRECTORY_MASK = IN_CREATE | IN_MODIFY
WAL_MASK = IN_MODIFY | IN_ATTRIB


class Inotify:
    """One `inotify` descriptor. `add` a path with a mask; `drain` the events; `close`."""

    def __init__(self) -> None:
        self.libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
        self.libc.inotify_init1.argtypes = [ctypes.c_int]
        self.libc.inotify_init1.restype = ctypes.c_int
        self.libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        self.libc.inotify_add_watch.restype = ctypes.c_int
        self.fd = self.libc.inotify_init1(IN_NONBLOCK | IN_CLOEXEC)
        if self.fd < 0:
            errno = ctypes.get_errno()
            raise OSError(errno, f"inotify_init1: {os.strerror(errno)}")

    def add(self, path: str | Path, mask: int) -> int:
        """Watch the path for the events of the mask. Return the watch descriptor."""
        wd = self.libc.inotify_add_watch(self.fd, os.fsencode(str(path)), mask)
        if wd < 0:
            errno = ctypes.get_errno()
            raise OSError(errno, f"inotify_add_watch {path}: {os.strerror(errno)}")
        return wd

    def drain(self) -> None:
        """Read and discard the pending events. Which one fired does not matter; the checks do."""
        while True:
            try:
                if not os.read(self.fd, 65536):
                    return
            except BlockingIOError:
                return

    def fileno(self) -> int:
        return self.fd

    def close(self) -> None:
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1


class Wake:
    """One `select` over the `inotify` descriptor and the given descriptors, with a deadline."""

    def __init__(self, inotify: Inotify, *fds: object) -> None:
        self.inotify = inotify
        self.fds = [inotify, *fds]  # each has `fileno()`

    def add(self, fd: object) -> None:
        """Watch one more descriptor: a container's stream, once the container started."""
        self.fds.append(fd)

    def wait(self, until: float) -> bool:
        """Sleep until a descriptor is readable or `until` (`time.monotonic()`) passes.

        Return True when something fired and False on the timeout. The inotify events are
        drained here, so that the next wait sleeps again. A descriptor whose `ended` is True
        is not watched.
        """
        timeout = max(0.0, until - time.monotonic())
        live = [fd for fd in self.fds if not getattr(fd, "ended", False)]
        ready, _, _ = select.select(live, [], [], timeout)
        self.inotify.drain()
        return bool(ready)

    def close(self) -> None:
        self.inotify.close()
