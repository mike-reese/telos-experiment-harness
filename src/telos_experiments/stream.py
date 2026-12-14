"""The stdout of one container as it grows: the whole lines since the last read, in order.

A container writes its records to stdout, one JSON line each, and never learns where they go.
The harness reads that stdout through one `docker logs --follow` subprocess per container. A
read can land in the middle of a line, so the stream keeps the incomplete tail and returns a
line only once its newline has arrived. Each whole line is appended, as read, to the
container's file in the artifact root the moment it is returned: the raw record of the arm. The
stream ends when the container stops and the subprocess exits; `ended` is then True, and the
wait no longer watches it.
"""

import os
import select
import subprocess
import time
from pathlib import Path

# The file of one container's lines in the artifact root: `telemetry/<writer>/records.jsonl`.
RECORD_FILE = "records.jsonl"


class RecordStream:
    """One container's stdout. `lines()` returns the new whole lines; the arm feeds each to the
    store. `fileno()` is the read end, for the wait."""

    def __init__(self, pipe, path: str | Path, process: subprocess.Popen | None = None) -> None:
        self.pipe = pipe
        self.path = Path(path)
        self.process = process
        self.tail = b""
        self.ended = False
        os.set_blocking(self.pipe.fileno(), False)

    def fileno(self) -> int:
        return self.pipe.fileno()

    def lines(self) -> list[str]:
        """The whole lines that arrived since the last call, in order, each appended to the
        file. At the end of the stream an unterminated last line is a line too: the container
        died in the middle of it, and the store judges it."""
        if self.ended:
            return []
        data = b""
        while True:
            try:
                chunk = os.read(self.pipe.fileno(), 65536)
            except BlockingIOError:
                break
            if not chunk:
                self.ended = True
                break
            data += chunk
        *whole, self.tail = (self.tail + data).split(b"\n")
        if self.ended and self.tail:
            whole, self.tail = [*whole, self.tail], b""
        text = [line.decode("utf-8", "replace") for line in whole]
        if text:
            with self.path.open("a", encoding="utf-8") as file:
                file.write("".join(line + "\n" for line in text))
        return text

    def drain(self, timeout_s: float) -> list[str]:
        """Read to the end of the stream, or until `timeout_s` passes: the read after the
        container's stop, when `docker logs --follow` delivers the rest and exits."""
        deadline = time.monotonic() + timeout_s
        lines = self.lines()
        while not self.ended:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            select.select([self], [], [], remaining)
            lines += self.lines()
        return lines

    def close(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.pipe.close()
