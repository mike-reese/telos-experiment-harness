"""The tracking store: rows in, rows out. Each test opens a real store on `tmp_path`."""

import json
import os
import sqlite3

import pytest
from telos_contracts import examples_dir

from telos_experiments.tracking import (
    TRACKING_SCHEMA_VERSION,
    TrackingStore,
    UnknownSchemaVersion,
    export_run,
)
from telos_experiments.tracking.store import MIGRATIONS

RUN_ID = "run-20260920T000000Z-abcdef12"
KEY = f"{RUN_ID}-s1-control"
TABLES = {"runs", "arms", "containers", "harness_log", "records", "measurements", "terminals",
          "controls", "repositories", "versions"}  # fmt: skip
VERSION_ID = "ver-20260921T000000Z-00000001"


def control_row(control_id: str, run_id: str | None, command: str = "start") -> dict:
    return {
        "id": control_id,
        "command": command,
        "scope": None if command == "start" else "experiment",
        "experiment_id": "E001",
        "manifest_path": "manifest.yaml" if command == "start" else None,
        "run_id": run_id,
        "arm": None,
        "requested_by": "test",
        "requested_at": "2026-09-20T00:00:00+00:00",
        "acted_at": None,
        "outcome": None,
    }


def build_row(control_id: str, repository: str, commit: str) -> dict:
    return {
        "id": control_id,
        "command": "build",
        "scope": None,
        "experiment_id": None,
        "manifest_path": None,
        "run_id": None,
        "arm": None,
        "repository": repository,
        "commit": commit,
        "counterpart_repository": "stub-environment",
        "counterpart_commit": "b" * 40,
        "time_limit_s": 120.0,
        "requested_by": "test",
        "requested_at": "2026-09-21T00:00:00+00:00",
        "acted_at": None,
        "outcome": None,
    }


def version_row(version_id: str, commit: str, passed: bool, built_at: str, **fields) -> dict:
    return {
        "id": version_id,
        "repository": "telos-core",
        "commit": commit,
        "tag": f"telos-core:{commit}",
        "image_id": f"sha256:{version_id[-8:]}",
        "catalog": {"system_name": "example"},
        "passed": passed,
        "checks": [["catalog-json", True, ""], ["system-ready", passed, "" if passed else "no"]],
        "log": "built",
        "contract_version": "0.9.0",
        "control_id": "ctl-build",
        "counterpart": None,
        "conformance_run_id": None,
        "built_at": built_at,
        **fields,
    }


def register(store: TrackingStore, name: str = "telos-core", kind: str = "system") -> None:
    store.inventory.register(
        {"name": name, "kind": kind, "checkout": f"/repos/{name}", "registered_by": "test",
         "registered_at": "t0"}
    )  # fmt: skip


def tables_of(store: TrackingStore) -> set[str]:
    query = "SELECT name FROM sqlite_master WHERE type='table'"
    return {row[0] for row in store.connection.execute(query)}


def columns_of(store: TrackingStore, table: str) -> list[str]:
    return [row[1] for row in store.connection.execute(f"PRAGMA table_info({table})")]


def feed(store: TrackingStore, writer: str, lines: list[str], arm: str = "control") -> list[str]:
    """Feed the lines one at a time, as the arm does at each wake. Return the problems."""
    problems = []
    for line in lines:
        problem = store.ingest.record(RUN_ID, arm, writer, line)
        if problem is not None:
            problems.append(problem)
    return problems


def example_lines(writer: str) -> list[str]:
    path = examples_dir() / "episode-001" / "telemetry" / writer / "records.jsonl"
    return path.read_text(encoding="utf-8").splitlines()


@pytest.fixture
def store(tmp_path) -> TrackingStore:
    store = TrackingStore(tmp_path / "tracking.db")
    store.runs.create(
        RUN_ID, "E001", "2026-09-20T00:00:00+00:00", str(tmp_path / "root"), "manifest.yaml",
        {"kind": "experiment"}, {"seed": 1},
        [{"name": "control", "key": KEY, "configuration": {"slots": {}},
          "configuration_hash": "h"}],
    )  # fmt: skip
    return store


def test_a_new_store_is_at_the_schema_version_with_the_ten_tables(tmp_path):
    store = TrackingStore(tmp_path / "tracking.db")
    assert store.version == TRACKING_SCHEMA_VERSION == 6
    assert tables_of(store) == TABLES
    assert "last_state" not in columns_of(store, "arms")
    assert "kind" in columns_of(store, "runs")
    assert "logins" in columns_of(store, "containers")
    assert "codex_home_path" not in columns_of(store, "containers")
    assert store.connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_stage_cutover_discards_old_run_rows_and_keeps_inventory(tmp_path):
    path = tmp_path / "tracking.db"
    connection = sqlite3.connect(path)
    for number in range(1, 6):
        connection.executescript((MIGRATIONS / f"{number:04d}.sql").read_text(encoding="utf-8"))
    connection.execute(
        "INSERT INTO repositories VALUES (?, ?, ?, ?, ?)",
        ("sys", "system", "/repos/sys", "test", "t0"),
    )
    connection.execute(
        "INSERT INTO runs (id, experiment_id, kind, status, started_at, artifact_root, "
        "source_manifest_path, manifest, identity, failures, schema_version) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (RUN_ID, "E001", "experiment", "completed", "t0", "root", "m", "{}", "{}", "[]", 5),
    )
    connection.execute("PRAGMA user_version=5")
    connection.commit()
    connection.close()
    store = TrackingStore(path)
    assert store.version == 6 and store.runs.runs() == []
    assert store.inventory.repository("sys").kind == "system"
    assert "stage" in columns_of(store, "arms")


def test_a_store_at_a_higher_version_is_refused(tmp_path):
    path = tmp_path / "tracking.db"
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA user_version=9")
    connection.close()
    with pytest.raises(UnknownSchemaVersion, match="version 9"):
        TrackingStore(path)


def test_the_records_of_a_writer_are_all_in_records_and_the_measurement_is_indexed(store):
    assert feed(store, "environment", example_lines("environment")) == []
    records = store.query.records(RUN_ID, "control", writer="environment")
    assert [r.event for r in records] == ["ready", "request", "request", "measurement",
                                          "measurement", "terminal"]  # fmt: skip
    assert records[1].payload == {"method": "GET", "path": "/", "status": 200}
    measurements = store.query.measurements(RUN_ID, "control", name="stages_completed")
    assert [(m.value, m.of, m.seq) for m in measurements] == [(1.0, 1.0, 3)]
    assert store.query.records(RUN_ID, "control", event="request")[1].payload["path"] == "/submit"


def test_a_record_is_a_row_the_moment_it_is_fed(store):
    # The stream of a container that is still running: the rows exist before its terminal.
    lines = example_lines("environment")
    assert feed(store, "environment", lines[:5]) == []
    assert len(store.query.records(RUN_ID, "control", writer="environment")) == 5
    assert store.query.terminal(RUN_ID, "control", "environment") is None
    assert store.ingest.record(RUN_ID, "control", "environment", lines[5]) is None
    assert store.query.terminal(RUN_ID, "control", "environment").score == 0.9302


def test_the_last_terminal_wins(store):
    lines = example_lines("environment")
    terminal = json.loads(lines[-1])
    terminal["seq"] = len(lines)
    terminal["payload"].update(status="truncated", score=0.5)
    lines.append(json.dumps(terminal))
    assert feed(store, "environment", lines) == []
    final = store.query.terminal(RUN_ID, "control", "environment")
    assert (final.status, final.score, final.seq) == ("truncated", 0.5, len(lines) - 1)
    assert store.query.terminal(RUN_ID, "control", "system") is None


def test_an_invalid_line_is_one_problem_and_the_other_lines_are_stored(store):
    lines = example_lines("system")
    lines[3] = json.dumps({k: v for k, v in json.loads(lines[3]).items() if k != "time"})
    problems = feed(store, "system", lines)
    assert len(problems) == 2  # the line, and the gap it leaves before the next
    assert "seq 3 does not validate" in problems[0] and "seq 4 follows seq 2" in problems[1]
    stored = store.query.records(RUN_ID, "control", writer="system")
    assert len(stored) == len(lines) - 1


def test_a_line_that_is_not_json_is_a_problem_that_names_the_last_seq(store):
    lines = example_lines("system")
    assert feed(store, "system", lines[:2]) == []
    problem = store.ingest.record(RUN_ID, "control", "system", "{not json")
    assert "after seq 1" in problem and "not JSON" in problem


def test_a_seq_that_is_not_the_next_is_a_problem_and_the_line_is_stored(store):
    lines = example_lines("environment")
    assert feed(store, "environment", lines[:2]) == []
    [problem] = feed(store, "environment", lines[3:4])
    assert "seq 3 follows seq 1, not 2" in problem
    stored = store.query.records(RUN_ID, "control", writer="environment")
    assert [r.seq for r in stored] == [0, 1, 3]


def test_a_stream_whose_first_record_is_not_ready_is_one_problem(store):
    lines = example_lines("environment")
    request = json.dumps({**json.loads(lines[1]), "seq": 0})
    [problem] = feed(store, "environment", [request])
    assert "first record seq 0" in problem and "'request'" in problem and "not ready" in problem


def test_a_second_ready_is_a_problem_at_the_line_that_carries_it(store):
    # A writer that says ready again at seq 2, then goes on in order.
    lines = example_lines("system")
    second = json.dumps({**json.loads(lines[0]), "seq": 2})
    rest = [json.dumps({**json.loads(line), "seq": seq}) for seq, line in enumerate(lines[2:5], 3)]
    assert feed(store, "system", lines[:2]) == []
    [problem] = feed(store, "system", [second, *rest])
    assert "seq 2 is a second ready" in problem
    stored = store.query.records(RUN_ID, "control", writer="system")
    assert [r.event for r in stored].count("ready") == 2  # stored in full, as written


def test_a_line_that_carries_a_key_does_not_validate_and_is_not_stored(store):
    # A container built for 0.13.0 keys its records; 0.14.0 has no key in the envelope.
    line = json.dumps({**json.loads(example_lines("environment")[0]), "key": KEY})
    [problem] = feed(store, "environment", [line])
    assert "does not validate" in problem
    assert store.query.records(RUN_ID, "control", writer="environment") == []


def test_a_measurement_the_catalog_does_not_declare_is_a_problem_and_is_stored(store):
    lines = example_lines("environment")
    problems = []
    for line in lines:
        problem = store.ingest.record(
            RUN_ID, "control", "environment", line, declared=frozenset({"attempts_used"})
        )
        if problem is not None:
            problems.append(problem)
    assert problems == [
        "environment record seq 3 names the measurement 'stages_completed', which its catalog "
        "does not declare",
        "environment record seq 4 names the measurement 'score', which its catalog does not "
        "declare",
    ]
    assert len(store.query.records(RUN_ID, "control", writer="environment")) == len(lines)


def test_an_unknown_writer_is_refused(store):
    with pytest.raises(ValueError, match="unknown writer"):
        store.ingest.record(RUN_ID, "control", "agent", example_lines("system")[0])


def test_the_harness_log_numbers_per_run(store):
    store.runs.log(RUN_ID, "control", "t0", "network", {"name": "n"})
    store.runs.log(RUN_ID, None, "t1", "summary", {})
    rows = store.runs.log_rows(RUN_ID)
    assert [(r.seq, r.arm, r.event) for r in rows] == [
        (0, "control", "network"),
        (1, None, "summary"),
    ]
    assert [r.event for r in store.runs.log_rows(RUN_ID, arm="control")] == ["network"]


def test_the_export_names_every_table(store):
    feed(store, "environment", example_lines("environment"))
    store.runs.log(RUN_ID, "control", "t", "x", {})
    store.controls.request(control_row("ctl-1", RUN_ID, "stop"))
    store.controls.request(control_row("ctl-0", None))  # a start row no runner acted on
    document = export_run(store, RUN_ID)
    assert set(document) == {"run_id", "tracking_schema_version"} | (TABLES - {"repositories"})
    assert document["tracking_schema_version"] == 6
    assert document["runs"][0]["id"] == RUN_ID and document["arms"][0]["status"] == "planned"
    assert len(document["records"]) == len(example_lines("environment"))
    assert document["terminals"][0]["score"] == 0.9302
    # The controls of the run, and not the start row that names no run.
    assert [c["id"] for c in document["controls"]] == ["ctl-1"]
    json.dumps(document)  # JSON-ready


# The controls


def test_a_request_rings_the_wal(store):
    # The doorbell: after the client's row is in, the WAL's modification time moves, so a
    # runner that waits on that file wakes once the row is visible.
    wal = store.wal_path
    assert wal.is_file()
    os.utime(wal, (0, 0))
    before = wal.stat().st_mtime
    store.controls.request(control_row("ctl-ring", RUN_ID, "stop"))
    assert wal.stat().st_mtime > before


def test_a_start_row_is_unacted_until_act_and_then_carries_its_outcome(store):
    row = store.controls.request(control_row("ctl-0", None))
    assert row.run_id is None and row.acted_at is None and row.outcome is None
    unacted = store.controls.unacted(experiment_id="E001", command="start")
    assert [r.id for r in unacted] == ["ctl-0"]
    acted = store.controls.act("ctl-0", "t1", run_id=RUN_ID, outcome={"status": "started"})
    assert (acted.acted_at, acted.run_id, acted.outcome) == ("t1", RUN_ID, {"status": "started"})
    assert store.controls.unacted(experiment_id="E001") == []
    assert store.controls.row("ctl-0") == acted
    assert store.controls.rows(RUN_ID) == [acted]


def test_unacted_lists_the_rows_of_one_run_and_not_of_another(store):
    other = "run-20260920T000001Z-00000000"
    store.controls.request(control_row("ctl-a", RUN_ID, "stop"))
    store.controls.request(control_row("ctl-b", other, "stop"))
    store.controls.request(control_row("ctl-c", RUN_ID, "stop"))
    outcome = {"arm": "control", "status": "stopped"}
    store.controls.act("ctl-c", "t2", arm="control", outcome=outcome)
    assert [r.id for r in store.controls.unacted(RUN_ID)] == ["ctl-a"]
    assert [r.id for r in store.controls.unacted(other)] == ["ctl-b"]
    assert [r.id for r in store.controls.unacted(RUN_ID, command="start")] == []
    assert [r.id for r in store.controls.rows(RUN_ID)] == ["ctl-a", "ctl-c"]


def test_the_run_row_reads_back_as_it_was_written(store):
    run = store.runs.run(RUN_ID)
    assert run.status == "running" and run.manifest == {"kind": "experiment"}
    store.runs.finish(RUN_ID, "completed", "supported", {"contrasts": []}, [], "t9")
    run = store.runs.run(RUN_ID)
    assert (run.status, run.verdict, run.finished_at) == ("completed", "supported", "t9")
    assert [r.id for r in store.runs.runs("E001")] == [RUN_ID]
    assert store.runs.runs("E999") == [] and store.runs.run("run-none") is None


# The inventory


def test_a_version_row_reads_back_with_its_catalog_and_checks(tmp_path):
    store = TrackingStore(tmp_path / "tracking.db")
    register(store)
    row = store.inventory.version(version_row(VERSION_ID, "a" * 40, True, "t1"))
    assert row == store.inventory.version_row(VERSION_ID)
    assert row.catalog == {"system_name": "example"} and row.passed is True
    assert row.checks == [["catalog-json", True, ""], ["system-ready", True, ""]]
    assert row.tag == "telos-core:" + "a" * 40 and row.counterpart is None
    assert store.inventory.repository("telos-core").checkout == "/repos/telos-core"
    assert [r.name for r in store.inventory.repositories(kind="system")] == ["telos-core"]
    assert store.inventory.repositories(kind="environment") == []


def test_latest_passed_is_the_newest_passed_row_of_the_pair_and_not_a_newer_failed_one(tmp_path):
    store = TrackingStore(tmp_path / "tracking.db")
    register(store)
    commit, other = "a" * 40, "c" * 40
    store.inventory.version(version_row("ver-1", commit, False, "t1"))
    store.inventory.version(version_row("ver-2", commit, True, "t2"))
    store.inventory.version(version_row("ver-3", commit, False, "t3"))
    store.inventory.version(version_row("ver-4", other, True, "t4"))
    assert store.inventory.latest_passed("telos-core", commit).id == "ver-2"
    assert store.inventory.latest("telos-core", commit).id == "ver-3"
    assert store.inventory.latest_passed("telos-core").id == "ver-4"
    assert store.inventory.latest_passed("telos-core", "d" * 40) is None
    assert [r.id for r in store.inventory.versions("telos-core", commit)] == [
        "ver-3",
        "ver-2",
        "ver-1",
    ]
    assert [r.id for r in store.inventory.versions()] == ["ver-4", "ver-3", "ver-2", "ver-1"]


def test_by_image_id_finds_the_row(tmp_path):
    store = TrackingStore(tmp_path / "tracking.db")
    register(store)
    store.inventory.version(version_row("ver-1", "a" * 40, True, "t1", image_id="sha256:one"))
    store.inventory.version(version_row("ver-2", "a" * 40, True, "t2", image_id="sha256:two"))
    assert [r.id for r in store.inventory.by_image_id("sha256:two")] == ["ver-2"]
    assert store.inventory.by_image_id("sha256:none") == []


def test_unacted_lists_the_build_rows_of_one_pair_and_not_of_another(tmp_path):
    store = TrackingStore(tmp_path / "tracking.db")
    commit, other = "a" * 40, "c" * 40
    store.controls.request(build_row("ctl-a", "telos-core", commit))
    store.controls.request(build_row("ctl-b", "telos-core", other))
    store.controls.request(build_row("ctl-c", "telos-sim-puzzle", commit))
    assert [r.id for r in store.controls.unacted(repository="telos-core", commit=commit)] == [
        "ctl-a"
    ]
    assert [r.id for r in store.controls.unacted(command="build")] == ["ctl-a", "ctl-b", "ctl-c"]
    store.controls.act("ctl-a", "t2", outcome={"version": "ver-1", "passed": True})
    assert store.controls.unacted(repository="telos-core", commit=commit) == []
    row = store.controls.row("ctl-a")
    assert (row.experiment_id, row.counterpart_repository, row.time_limit_s) == (
        None, "stub-environment", 120.0,
    )  # fmt: skip


def test_runs_of_the_conformance_kind_are_listed_apart(store):
    conformance = "run-20260921T000000Z-c0000000"
    store.runs.create(
        conformance, VERSION_ID, "2026-09-21T00:00:00+00:00", "root", "manifest.yaml",
        {"kind": "conformance"}, {}, [{"name": "conformance", "key": f"{conformance}-conformance",
                                      "configuration": {}, "configuration_hash": "h"}],
        kind="conformance",
    )  # fmt: skip
    assert [r.id for r in store.runs.runs(kind="conformance")] == [conformance]
    assert [r.id for r in store.runs.runs(kind="experiment")] == [RUN_ID]
    assert store.runs.run(conformance).kind == "conformance"
    assert store.runs.run(RUN_ID).kind == "experiment"
    assert store.runs.runs(experiment_id=VERSION_ID)[0].id == conformance


def test_the_export_names_the_versions_of_the_identity(tmp_path):
    store = TrackingStore(tmp_path / "tracking.db")
    register(store)
    register(store, "telos-sim-puzzle", "environment")
    store.inventory.version(version_row("ver-sys", "a" * 40, True, "t1"))
    store.inventory.version(
        version_row("ver-env", "e" * 40, True, "t2", repository="telos-sim-puzzle",
                    tag="telos-sim-puzzle:" + "e" * 40)
    )  # fmt: skip
    store.inventory.version(version_row("ver-other", "a" * 40, False, "t3"))
    store.runs.create(
        RUN_ID, "E001", "t4", "root", "manifest.yaml", {"kind": "experiment"},
        {"system_version": "ver-sys", "environment_version": "ver-env"}, [],
    )  # fmt: skip
    document = export_run(store, RUN_ID)
    assert [v["id"] for v in document["versions"]] == ["ver-sys", "ver-env"]
    assert document["versions"][1]["repository"] == "telos-sim-puzzle"
    assert "repositories" not in document
    json.dumps(document)


def test_the_export_of_a_conformance_run_names_the_version_that_names_it(tmp_path):
    store = TrackingStore(tmp_path / "tracking.db")
    register(store)
    conformance = "run-20260921T000000Z-c0000000"
    store.runs.create(conformance, "ver-1", "t0", "root", "m", {"kind": "conformance"}, {}, [],
                      kind="conformance")  # fmt: skip
    store.inventory.version(
        version_row("ver-1", "a" * 40, True, "t1", conformance_run_id=conformance)
    )
    store.inventory.version(version_row("ver-2", "a" * 40, True, "t2"))
    assert [v["id"] for v in export_run(store, conformance)["versions"]] == ["ver-1"]
