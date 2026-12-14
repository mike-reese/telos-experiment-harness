"""The wake: a second process changes what the runner waits on, and the runner wakes.

The stub writes its files inside the harness's own calls, so no stub test passes through a
real wake. These tests do: a shell, a pipe from a subprocess, and `telos-experiment stop` as a
subprocess. Each asserts that the wait ended before its limit, not when.
"""

import os
import subprocess
import sys
import time

from telos_experiments.stream import RecordStream
from telos_experiments.tracking import TrackingStore
from telos_experiments.wake import DIRECTORY_MASK, WAL_MASK, Inotify, Wake

RUN_ID = "run-20260920T000000Z-0000wake"


def test_a_write_by_another_process_into_a_watched_directory_wakes_the_wait(tmp_path):
    directory = tmp_path / "telemetry"
    directory.mkdir()
    inotify = Inotify()
    inotify.add(directory, DIRECTORY_MASK)
    wake = Wake(inotify)
    writer = subprocess.Popen(
        ["sh", "-c", f"sleep 0.2; echo '{{}}' >> '{directory / 'records.jsonl'}'"]
    )
    try:
        started = time.monotonic()
        fired = wake.wait(started + 5)
        elapsed = time.monotonic() - started
    finally:
        writer.wait()
        wake.close()
    assert fired and elapsed < 5


def test_a_byte_on_a_watched_pipe_wakes_the_wait(tmp_path):
    process = subprocess.Popen(["sh", "-c", "sleep 0.2; printf x"], stdout=subprocess.PIPE)
    wake = Wake(Inotify(), process.stdout)
    try:
        started = time.monotonic()
        fired = wake.wait(started + 5)
        elapsed = time.monotonic() - started
    finally:
        process.wait()
        wake.close()
    assert fired and elapsed < 5


def test_a_stream_that_ended_does_not_wake_the_wait(tmp_path):
    # The container stopped: its stream is at its end, which a pipe reports as readable forever.
    read_end, write_end = os.pipe()
    os.close(write_end)
    stream = RecordStream(os.fdopen(read_end, "rb", buffering=0), tmp_path / "records.jsonl")
    stream.lines()
    wake = Wake(Inotify(), stream)
    try:
        started = time.monotonic()
        fired = wake.wait(started + 0.3)
    finally:
        wake.close()
    assert stream.ended and not fired


def test_nothing_written_returns_false_at_the_timeout(tmp_path):
    directory = tmp_path / "telemetry"
    directory.mkdir()
    inotify = Inotify()
    inotify.add(directory, DIRECTORY_MASK)
    wake = Wake(inotify)
    try:
        started = time.monotonic()
        fired = wake.wait(started + 0.3)
        elapsed = time.monotonic() - started
    finally:
        wake.close()
    assert not fired and elapsed >= 0.3


def test_a_stop_from_the_terminal_wakes_a_wait_on_the_wal(tmp_path):
    # The doorbell: the runner holds the store open and waits on its WAL; the client is
    # another process, `telos-experiment stop`, on the real path from the command to the row.
    db = tmp_path / "tracking.db"
    store = TrackingStore(db)
    store.runs.create(
        RUN_ID, "E001", "2026-09-20T00:00:00+00:00", str(tmp_path / "root"), "manifest.yaml",
        {"kind": "experiment"}, {"seed": 1},
        [{"name": "control", "key": f"{RUN_ID}-control", "configuration": {},
          "configuration_hash": "h"}],
    )  # fmt: skip
    inotify = Inotify()
    inotify.add(store.wal_path, WAL_MASK)
    wake = Wake(inotify)
    client = subprocess.Popen(
        [sys.executable, "-m", "telos_experiments.cli", "stop", RUN_ID, "--db", str(db)],
        stdout=subprocess.PIPE, text=True,
    )  # fmt: skip
    try:
        started = time.monotonic()
        fired = wake.wait(started + 5)
        elapsed = time.monotonic() - started
    finally:
        out, _ = client.communicate(timeout=30)
        wake.close()
    assert fired and elapsed < 5
    assert client.returncode == 0
    [row] = store.controls.unacted(RUN_ID, command="stop")
    assert row.id == out.strip() and row.requested_by == "terminal"
