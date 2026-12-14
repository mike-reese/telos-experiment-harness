"""Append-only staging and terminal publication. No lock: the runs are in git."""

import json
import os
from pathlib import Path

from .validation import sha256


def json_bytes(data: object) -> bytes:
    return (
        json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n"
    ).encode("utf-8")


class FileArtifactStore:
    def __init__(self, root: Path, experiment_id: str, run_id: str):
        parent = root.resolve() / experiment_id
        parent.mkdir(parents=True, exist_ok=True)
        self.final_path = parent / run_id
        self.path = parent / f".{run_id}.in-progress"
        if self.final_path.exists():
            raise FileExistsError(f"refusing to overwrite existing run: {self.final_path}")
        # Exclusive mkdir also reserves this ID against concurrent harness writers.
        self.path.mkdir()
        if self.final_path.exists():
            self.path.rmdir()
            raise FileExistsError(f"refusing to overwrite existing run: {self.final_path}")
        self.closed = False

    def _target(self, name: str) -> Path:
        if self.closed:
            raise RuntimeError("finalized artifact stores cannot be written")
        path = self.path / name
        if path.resolve() == self.path or not path.resolve().is_relative_to(self.path):
            raise ValueError("artifact paths must stay inside the run directory")
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def write_bytes(self, name: str, data: bytes) -> None:
        with self._target(name).open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())

    def write_json(self, name: str, data: object) -> None:
        self.write_bytes(name, json_bytes(data))

    def stream(self, name: str):
        """A new file that another process writes to, for example its stdout."""
        return self._target(name).open("xb")

    def directory(self, name: str) -> Path:
        """A new empty directory inside the run, for files that another process writes."""
        path = self._target(name)
        path.mkdir()
        return path

    def append_json(self, name: str, data: object) -> None:
        encoded = json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n"
        with self._target(name).open("a", encoding="utf-8") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())

    def finalize(self) -> Path:
        if self.closed:
            raise RuntimeError("artifact store already finalized")
        inventory = {
            str(p.relative_to(self.path)): sha256(p.read_bytes())
            for p in sorted(self.path.rglob("*"))
            if p.is_file()
        }
        self.write_json("checksums.json", inventory)
        if self.final_path.exists():
            raise FileExistsError(f"refusing to overwrite existing run: {self.final_path}")
        self.path.rename(self.final_path)
        # Make the directory entry durable on a local filesystem.
        descriptor = os.open(self.final_path.parent, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        self.closed = True
        self.path = self.final_path
        return self.path


def require_finalized(path: Path) -> None:
    """Refuse a run that is still in progress. It checks nothing else."""
    if path.name.startswith(".") or not (path / "checksums.json").is_file():
        raise ValueError(f"run is not finalized: {path}")
