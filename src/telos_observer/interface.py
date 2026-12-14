"""The interface section of an arm's run page: the views its system version declares, and the
stream of its system lines that feeds them.

A view is a page the system ships and the build keeps with the version. The observer serves the
kept file and understands nothing in it. It sends the view the arm's system lines, whole, in the
order the container wrote them, and nothing else.

The source of the lines is the arm's record file in the artifact root, not the store: the file
is the evidence, and a line is in it before the store's insert. The stream reads it from its
first line and then sleeps in one kernel wait (`Wake`) on the file's directory and on the
artifact root, so a line appended to the file wakes it at once. No timer asks. While it waits,
it sends a comment each `KEEPALIVE_S`: a closed tab makes that write fail, and the thread ends.
It ends with `event: end` once the run's export exists and the file is drained.
"""

import time
from collections.abc import Iterator
from pathlib import Path

from telos_experiments.wake import DIRECTORY_MASK, Inotify, Wake

KEEPALIVE_S = 15
# The one policy of a view's page: its own inline scripts and styles, and images from data
# addresses. Nothing else loads; the frame's sandbox gives it no origin.
VIEW_POLICY = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:"
)


def _watch_toward(inotify: Inotify, directory: Path, watched: set[Path]) -> None:
    """Watch the directory or, while it does not exist, the nearest directory above it that
    does. The creation of the next level wakes the wait, and the next round watches it. The
    walk is repeated after each new watch, so a level made before the watch is not missed."""
    while True:
        path = directory
        while not path.is_dir() and path != path.parent:
            path = path.parent
        if path in watched:
            return
        inotify.add(path, DIRECTORY_MASK)
        watched.add(path)


def _read_from(path: Path, offset: int) -> bytes:
    """The bytes of the file from `offset` to its end; none while the file does not exist."""
    try:
        with path.open("rb") as file:
            file.seek(offset)
            return file.read()
    except FileNotFoundError:
        return b""


def _event(number: int, line: bytes) -> bytes:
    """One line as one event. Its id is its line number, so a reconnect resumes after it."""
    return b"id: %d\ndata: %s\n\n" % (number, line)


def line_events(
    record_file: Path, export_file: Path, after: int = 0, keepalive_s: float = KEEPALIVE_S
) -> Iterator[bytes]:
    """The lines of `record_file` as Server-Sent Events, the first line first.

    `after` is the count of lines the page already has: the `Last-Event-ID` of a reconnect.
    The export is looked for before the file is read, so every line written before it is read
    before the end.
    """
    inotify = Inotify()
    wake = Wake(inotify)
    watched: set[Path] = set()
    offset = 0
    number = 0
    tail = b""
    sent = time.monotonic()
    try:
        _watch_toward(inotify, export_file.parent, watched)
        while True:
            _watch_toward(inotify, record_file.parent, watched)
            ended = export_file.is_file()
            data = _read_from(record_file, offset)
            offset += len(data)
            *whole, tail = (tail + data).split(b"\n")
            if ended and tail:
                whole, tail = [*whole, tail], b""
            events = []
            for line in whole:
                number += 1
                if number > after:
                    events.append(_event(number, line))
            if events:
                yield b"".join(events)
                sent = time.monotonic()
            if ended:
                yield b"event: end\ndata: end\n\n"
                return
            wake.wait(sent + keepalive_s)
            if time.monotonic() >= sent + keepalive_s:
                yield b": waiting\n\n"
                sent = time.monotonic()
    finally:
        wake.close()
