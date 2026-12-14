"""The tracking store: one SQLite file that holds what the harness knows.

`TrackingStore(path)` owns the connection and the migrations. Its calls are in five small
groups: `store.runs` (the harness's own rows), `store.ingest` (one record line of a container into
the three generic tables, the moment it is read), `store.query` (the reads of the observer),
`store.controls` (the commands a person gives: the request and its record), and
`store.inventory` (the registered repositories and the built versions). Each read returns the
typed rows of `records.py`. The journal mode is WAL, so the observer reads
while the harness writes. No ORM.

The doorbell: a runner waits on the store's WAL file with `inotify`. A control row's insert
raises an event when the client's write returns, a moment before other connections can see
the row. So `Controls.request` calls `ring()` after the insert: it touches the WAL's
modification time, which raises a second event once the row is visible. The ring carries no
information; the row is the message.
"""

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from jsonschema import ValidationError as SchemaError
from telos_contracts import validate

from .records import (
    BOOL_COLUMNS,
    JSON_COLUMNS,
    MODELS,
    ArmRow,
    ContainerRow,
    ControlRow,
    HarnessLogRow,
    MeasurementRow,
    RecordRow,
    RepositoryRow,
    Row,
    RunRow,
    TerminalRow,
    VersionRow,
)

TRACKING_SCHEMA_VERSION = 6
MIGRATIONS = Path(__file__).parent / "migrations"
WRITERS = ("system", "environment")


class UnknownSchemaVersion(RuntimeError):
    """The store was made by a newer harness. This one cannot read it."""


def json_text(data: Any, indent: int | None = None) -> str:
    """The JSON text of the store: sorted keys, no NaN."""
    return json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=indent)


def _json(data: Any) -> str:
    return json_text(data)


def _encode(table: str, row: dict) -> dict:
    """The JSON columns as text. The others as they are."""
    return {
        k: _json(v) if k in JSON_COLUMNS[table] and v is not None else v for k, v in row.items()
    }


def _decode(table: str, row: sqlite3.Row) -> dict:
    data = dict(row)
    for column in JSON_COLUMNS[table]:
        if data[column] is not None:
            data[column] = json.loads(data[column])
    for column in BOOL_COLUMNS.get(table, ()):
        if data[column] is not None:
            data[column] = bool(data[column])
    return data


class TrackingStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.connection = sqlite3.connect(self.path, isolation_level=None)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA foreign_keys=ON")
        self._migrate()
        self.runs = Runs(self)
        self.ingest = Ingest(self)
        self.query = Query(self)
        self.controls = Controls(self)
        self.inventory = Inventory(self)

    def _migrate(self) -> None:
        version = self.connection.execute("PRAGMA user_version").fetchone()[0]
        if version > TRACKING_SCHEMA_VERSION:
            raise UnknownSchemaVersion(
                f"{self.path} is at tracking schema version {version}; this harness knows "
                f"version {TRACKING_SCHEMA_VERSION}"
            )
        for number in range(version + 1, TRACKING_SCHEMA_VERSION + 1):
            script = (MIGRATIONS / f"{number:04d}.sql").read_text(encoding="utf-8")
            with self.connection:
                self.connection.execute("BEGIN")
                self.connection.executescript(script)
                self.connection.execute(f"PRAGMA user_version={number}")

    @property
    def version(self) -> int:
        return self.connection.execute("PRAGMA user_version").fetchone()[0]

    @property
    def wal_path(self) -> Path:
        """The write-ahead log next to the store. It exists while a connection is open."""
        return self.path.with_name(self.path.name + "-wal")

    def ring(self) -> None:
        """Touch the WAL's modification time, so that a runner waiting on it wakes."""
        os.utime(self.wal_path)

    def close(self) -> None:
        self.connection.close()

    # The one write and the one read of a table. The groups below use them.

    def insert(self, table: str, row: dict, replace: bool = False) -> None:
        data = _encode(table, row)
        columns = ", ".join(f'"{k}"' for k in data)
        marks = ", ".join("?" for _ in data)
        verb = "INSERT OR REPLACE" if replace else "INSERT"
        sql = f"{verb} INTO {table} ({columns}) VALUES ({marks})"
        self.connection.execute(sql, list(data.values()))

    def update(self, table: str, where: dict, fields: dict) -> None:
        data = _encode(table, fields)
        assignments = ", ".join(f'"{k}" = ?' for k in data)
        condition = " AND ".join(f'"{k}" = ?' for k in where)
        self.connection.execute(
            f"UPDATE {table} SET {assignments} WHERE {condition}",
            [*data.values(), *where.values()],
        )

    def select(self, table: str, where: dict, order: str) -> list[Row]:
        clauses = [f'"{k}" = ?' for k, v in where.items() if v is not None]
        condition = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        values = [v for v in where.values() if v is not None]
        rows = self.connection.execute(f"SELECT * FROM {table}{condition} ORDER BY {order}", values)
        return [MODELS[table](**_decode(table, row)) for row in rows]


class Runs:
    """The harness's own rows: the run, its arms, its containers, and its log."""

    def __init__(self, store: TrackingStore) -> None:
        self.store = store

    def create(
        self,
        run_id: str,
        experiment_id: str,
        started_at: str,
        artifact_root: str,
        source_manifest_path: str,
        manifest: dict,
        identity: dict,
        arms: list[dict],
        kind: str = "experiment",
    ) -> None:
        """The run row and one planned execution row per stage and arm, in order.

        `kind` is `experiment` or `conformance`; a conformance run's `experiment_id` is the
        version id its build process made.
        """
        with self.store.connection:
            self.store.connection.execute("BEGIN")
            self.store.insert(
                "runs",
                {
                    "id": run_id,
                    "experiment_id": experiment_id,
                    "kind": kind,
                    "status": "running",
                    "verdict": None,
                    "started_at": started_at,
                    "finished_at": None,
                    "artifact_root": artifact_root,
                    "source_manifest_path": source_manifest_path,
                    "manifest": manifest,
                    "identity": identity,
                    "summary": None,
                    "failures": [],
                    "schema_version": TRACKING_SCHEMA_VERSION,
                },
            )
            for position, arm in enumerate(arms):
                self.store.insert(
                    "arms",
                    {
                        "run_id": run_id,
                        "stage": arm.get("stage", 1),
                        "name": arm["name"],
                        "position": position,
                        "key": arm["key"],
                        "status": "planned",
                        "score": None,
                        "configuration": arm["configuration"],
                        "configuration_hash": arm["configuration_hash"],
                        "started_at": None,
                        "finished_at": None,
                        "failures": [],
                    },
                )

    def finish(
        self,
        run_id: str,
        status: str,
        verdict: str | None,
        summary: dict | None,
        failures: list,
        finished_at: str,
    ) -> None:
        fields = {"status": status, "verdict": verdict, "summary": summary,
                  "failures": failures, "finished_at": finished_at}  # fmt: skip
        self.store.update("runs", {"id": run_id}, fields)

    def update_arm(self, run_id: str, name: str, stage: int = 1, **fields: Any) -> None:
        self.store.update("arms", {"run_id": run_id, "stage": stage, "name": name}, fields)

    def container(self, row: dict) -> None:
        """Write or replace one container row. `logins` is the list of the names of the
        logins the harness handed the container, never their content."""
        self.store.insert("containers", row, replace=True)

    def update_container(
        self, run_id: str, arm: str, writer: str, stage: int = 1, **fields: Any
    ) -> None:
        self.store.update(
            "containers", {"run_id": run_id, "stage": stage, "arm": arm, "writer": writer}, fields
        )

    def log(
        self, run_id: str, arm: str | None, time: str, event: str, details: dict,
        stage: int | None = None,
    ) -> None:
        """One line of the harness log. The sequence is per run."""
        if arm is not None and stage is None:
            stage = 1
        with self.store.connection:
            # Reserve the writer before reading the run-wide sequence. Arm chains write
            # through separate connections when they run in parallel.
            self.store.connection.execute("BEGIN IMMEDIATE")
            seq = self.store.connection.execute(
                "SELECT COALESCE(MAX(seq), -1) + 1 FROM harness_log WHERE run_id = ?", [run_id]
            ).fetchone()[0]
            row = {"run_id": run_id, "stage": stage, "arm": arm, "seq": seq, "time": time,
                   "event": event, "details": details}  # fmt: skip
            self.store.insert("harness_log", row)

    def run(self, run_id: str) -> RunRow | None:
        rows = self.store.select("runs", {"id": run_id}, "id")
        return rows[0] if rows else None

    def runs(self, experiment_id: str | None = None, kind: str | None = None) -> list[RunRow]:
        """The runs, newest first, narrowed by what is given. All of them when nothing is."""
        where = {"experiment_id": experiment_id, "kind": kind}
        return self.store.select("runs", where, "started_at DESC, id")

    def arms(self, run_id: str, stage: int | None = None) -> list[ArmRow]:
        return self.store.select("arms", {"run_id": run_id, "stage": stage}, "stage, position")

    def containers(
        self, run_id: str, arm: str | None = None, stage: int | None = None
    ) -> list[ContainerRow]:
        return self.store.select(
            "containers", {"run_id": run_id, "arm": arm, "stage": stage}, "stage, arm, writer"
        )

    def log_rows(
        self, run_id: str, arm: str | None = None, stage: int | None = None
    ) -> list[HarnessLogRow]:
        return self.store.select(
            "harness_log", {"run_id": run_id, "arm": arm, "stage": stage}, "seq"
        )


class Ingest:
    """One record line of one container into the three generic tables."""

    def __init__(self, store: TrackingStore) -> None:
        self.store = store

    def record(
        self, run_id: str, arm: str, writer: str, line: str, stage: int = 1,
        declared: frozenset[str] | None = None,
    ) -> str | None:
        """Validate, route, and write one line of a container's stdout. Return the problem, or
        None.

        The line names no run, arm, or stage; the caller files it under them. A line that does
        not validate is a problem and is not stored. A line that validates is stored, and is
        also a problem when its `seq` is not one more than the last stored `seq` of the writer
        (0 for the first: a gap is a line taken from the stream, a repeat one added), when it
        is a first record that is not `ready`, when it is a second `ready`, or when it is a
        measurement whose name is not in `declared`, the names the writer's catalog declares.
        The store holds every well-formed line the writer wrote; the problem is the arm's
        failure.
        """
        if writer not in WRITERS:
            raise ValueError(f"unknown writer {writer!r}; the writers are {', '.join(WRITERS)}")
        last, ready_count = self.store.connection.execute(
            "SELECT MAX(seq), SUM(event = 'ready') FROM records "
            "WHERE run_id = ? AND stage = ? AND arm = ? AND writer = ?",
            [run_id, stage, arm, writer],
        ).fetchone()
        expected = 0 if last is None else last + 1
        try:
            record = json.loads(line)
        except ValueError as error:
            return f"{writer} record after seq {last} is not JSON: {error}"
        try:
            validate("record", record)
        except SchemaError as error:
            where = record.get("seq", f"after seq {last}") if isinstance(record, dict) else ""
            return f"{writer} record seq {where} does not validate: {error.message}"
        seq, event, payload = record["seq"], record["event"], record["payload"]
        problem = None
        if seq != expected:
            problem = f"{writer} record seq {seq} follows seq {last}, not {expected}"
        elif last is None and event != "ready":
            problem = f"{writer} first record seq {seq} is {event!r}, not ready"
        elif event == "ready" and ready_count:
            problem = f"{writer} record seq {seq} is a second ready record"
        elif event == "measurement" and declared is not None and payload["name"] not in declared:
            problem = (
                f"{writer} record seq {seq} names the measurement {payload['name']!r}, "
                "which its catalog does not declare"
            )
        head = {"run_id": run_id, "stage": stage, "arm": arm, "writer": writer, "seq": seq,
                "time": record["time"]}  # fmt: skip
        with self.store.connection:
            self.store.connection.execute("BEGIN")
            self.store.insert("records", {**head, "event": event, "payload": payload})
            if event == "measurement":
                self.store.insert("measurements", {**head, "name": payload["name"],
                                                   "value": payload["value"],
                                                   "of": payload["of"]})  # fmt: skip
            elif event == "terminal":
                completed = payload["completed"]
                self.store.insert(
                    "terminals",
                    {**head, "status": payload["status"],
                     "completed": None if completed is None else int(completed),
                     "score": payload.get("score"), "detail": payload["detail"]},
                )  # fmt: skip
        return problem


class Query:
    """The reads of the observer and the verdict."""

    def __init__(self, store: TrackingStore) -> None:
        self.store = store

    def measurements(
        self, run_id: str, arm: str, name: str | None = None, writer: str | None = None,
        stage: int = 1,
    ) -> list[MeasurementRow]:
        where = {"run_id": run_id, "stage": stage, "arm": arm, "name": name, "writer": writer}
        return self.store.select("measurements", where, "writer, seq")

    def terminal(
        self, run_id: str, arm: str, writer: str, stage: int = 1
    ) -> TerminalRow | None:
        """The last terminal of one writer: its final word. None when it wrote none."""
        where = {"run_id": run_id, "stage": stage, "arm": arm, "writer": writer}
        rows = self.store.select("terminals", where, "seq DESC")
        return rows[0] if rows else None

    def records(
        self, run_id: str, arm: str, writer: str | None = None, event: str | None = None,
        stage: int = 1,
    ) -> list[RecordRow]:
        where = {"run_id": run_id, "stage": stage, "arm": arm, "writer": writer,
                 "event": event}  # fmt: skip
        return self.store.select("records", where, "writer, seq")


class Controls:
    """The commands a person gives a run, one row each: the request and its record.

    A client writes a row through `control.py` with `request`. The runner, the process that
    owns the run, writes the outcome into the same row with `act`. `unacted` is the runner's
    check at each wake and the observer's "starting": the rows whose `acted_at` is null. It is
    the one `IS NULL` query of the store.
    """

    ORDER = "requested_at, id"

    def __init__(self, store: TrackingStore) -> None:
        self.store = store

    def request(self, row: dict) -> ControlRow:
        """Write one control row as the client made it, then ring. Return it as stored."""
        self.store.insert("controls", row)
        self.store.ring()
        return self.row(row["id"])

    def act(self, control_id: str, acted_at: str, **fields: Any) -> ControlRow:
        """The runner's one update: `acted_at`, and the fields it fills (`run_id`, `arm`,
        `outcome`). Return the row as stored."""
        self.store.update("controls", {"id": control_id}, {"acted_at": acted_at, **fields})
        return self.row(control_id)

    def row(self, control_id: str) -> ControlRow | None:
        rows = self.store.select("controls", {"id": control_id}, self.ORDER)
        return rows[0] if rows else None

    def rows(self, run_id: str | None = None, experiment_id: str | None = None) -> list[ControlRow]:
        """The rows of one run, or of one experiment, oldest first."""
        where = {"run_id": run_id, "experiment_id": experiment_id}
        return self.store.select("controls", where, self.ORDER)

    def unacted(
        self,
        run_id: str | None = None,
        experiment_id: str | None = None,
        command: str | None = None,
        repository: str | None = None,
        commit: str | None = None,
    ) -> list[ControlRow]:
        """The rows no process has acted on, oldest first, narrowed by what is given."""
        where = {"run_id": run_id, "experiment_id": experiment_id, "command": command,
                 "repository": repository, "commit": commit}  # fmt: skip
        clauses = ["acted_at IS NULL"] + [f'"{k}" = ?' for k, v in where.items() if v is not None]
        values = [v for v in where.values() if v is not None]
        rows = self.store.connection.execute(
            f"SELECT * FROM controls WHERE {' AND '.join(clauses)} ORDER BY {self.ORDER}", values
        )
        return [ControlRow(**_decode("controls", row)) for row in rows]


class Inventory:
    """The registered repositories and the built versions.

    `register` writes one repository row; `version` writes one version row, one per build
    attempt, never updated. The reads serve the ports, the runner's resolution at the start of
    a run, and the observer. Versions come newest first.
    """

    VERSION_ORDER = "built_at DESC, id DESC"

    def __init__(self, store: TrackingStore) -> None:
        self.store = store

    def register(self, row: dict) -> RepositoryRow:
        self.store.insert("repositories", row)
        return self.repository(row["name"])

    def repository(self, name: str) -> RepositoryRow | None:
        rows = self.store.select("repositories", {"name": name}, "name")
        return rows[0] if rows else None

    def repositories(self, kind: str | None = None) -> list[RepositoryRow]:
        return self.store.select("repositories", {"kind": kind}, "kind, name")

    def version(self, row: dict) -> VersionRow:
        """Write one version row as the build process made it. Return it as stored."""
        self.store.insert("versions", row)
        return self.version_row(row["id"])

    def version_row(self, version_id: str) -> VersionRow | None:
        rows = self.store.select("versions", {"id": version_id}, "id")
        return rows[0] if rows else None

    def versions(
        self, repository: str | None = None, commit: str | None = None
    ) -> list[VersionRow]:
        """The version rows, newest first, narrowed by what is given."""
        where = {"repository": repository, "commit": commit}
        return self.store.select("versions", where, self.VERSION_ORDER)

    def latest(self, repository: str, commit: str | None = None) -> VersionRow | None:
        """The newest build attempt of the pair, or of the repository when no commit is given."""
        rows = self.versions(repository, commit)
        return rows[0] if rows else None

    def latest_passed(self, repository: str, commit: str | None = None) -> VersionRow | None:
        """The newest attempt of the pair that passed. What a run uses."""
        for row in self.versions(repository, commit):
            if row.passed:
                return row
        return None

    def by_image_id(self, image_id: str) -> list[VersionRow]:
        return self.store.select("versions", {"image_id": image_id}, self.VERSION_ORDER)
