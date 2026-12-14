"""Experiment mode with a stub container runtime. No container starts. No model call.

Each run starts as the terminal does: a `start` row through `control.start`, then the runner
on that row. A stop arrives through the stub's `on_submit`, on the real path from the module
to the store to the runner."""

import json
import re
import subprocess
import time
from pathlib import Path

import pytest
import yaml
from conftest import (
    CARD,
    COMMIT,
    ENVIRONMENT_TAG,
    IMAGES,
    RULE,
    SYSTEM_TAG,
    example_catalog,
    example_configuration,
    passed_version,
    with_slot,
)
from docker_stub import StubRuntime
from telos_contracts import (
    CONTRACT_VERSION,
    CORE_MEASUREMENTS,
    configuration_hash,
    measurement_names,
)

from telos_experiments import control
from telos_experiments.arm import ArmSpec, Probe, run_arm
from telos_experiments.cli import main
from telos_experiments.experiment import contrast, load_experiment, run_experiment, verdict
from telos_experiments.tracking import TrackingStore
from telos_experiments.validation import ExperimentValidationError

ROOT = Path(__file__).resolve().parents[1]
RUN_ID = "run-20260918T000000Z-abcdef12"


def read_json(path: Path, name: str):
    return json.loads((path / name).read_text(encoding="utf-8"))


def run(manifest: Path, tmp_path: Path, store, runtime: StubRuntime | None = None, run_id=RUN_ID):
    """The terminal's path: the start row, then the runner on it."""
    runtime = runtime or StubRuntime(IMAGES)
    row = control.start(store, manifest, "test")
    result = run_experiment(
        manifest, tmp_path / "runs", control_id=row.id, run_id=run_id, runtime=runtime,
        store=store,
    )  # fmt: skip
    return result, runtime


def arm_row(result, name: str):
    return next(row for row in result.arms if row.name == name)


def names_of(store, arm: str, stage: int = 1, run_id: str = RUN_ID) -> dict:
    """The Docker names of one execution, as the store maps them: the system and the
    environment from the `containers` rows by writer, the holder and the network from
    `harness_log`."""
    containers = {c.writer: c.name for c in store.runs.containers(run_id, arm, stage)}
    log = store.runs.log_rows(run_id, arm, stage)
    return {
        "system": containers["system"],
        "environment": containers["environment"],
        "holder": next(r.details["container"] for r in log if r.event == "holder"),
        "network": next(r.details["name"] for r in log if r.event == "network"),
    }


def stop_rows(store, run_id=RUN_ID):
    return [row for row in store.controls.rows(run_id) if row.command == "stop"]


def request_stop(store, scope: str, arm: str | None = None):
    """A control client has its own connection, as the terminal or observer does."""
    client = TrackingStore(store.path)
    try:
        return control.stop(client, RUN_ID, scope, "test", arm)
    finally:
        client.close()


def assert_refused(experiment_factory, tmp_path, store, match: str, **changes) -> None:
    """The terminal's path refuses: either `control.start` writes nothing, or the runner acts
    the start row with `refused`. No run row, no directory, no container."""
    manifest = experiment_factory(**changes)
    runtime = StubRuntime(IMAGES)
    try:
        row = control.start(store, manifest, "test")
    except control.ControlError as error:
        assert re.search(match, str(error)), error
        assert store.controls.rows(experiment_id=manifest.parent.name) == []
    else:
        with pytest.raises(ExperimentValidationError, match=match):
            run_experiment(manifest, tmp_path / "runs", control_id=row.id, run_id=RUN_ID,
                           runtime=runtime, store=store)  # fmt: skip
        acted = store.controls.row(row.id)
        assert acted.acted_at and acted.run_id is None
        assert re.search(match, acted.outcome["refused"])
    assert not (tmp_path / "runs").exists()
    assert store.runs.runs() == []
    assert not any(c[0] != "image_id" for c in runtime.calls)


# The run


def test_two_arms_give_one_run_with_two_container_pairs(
    experiment_factory, tmp_path, home, store
):
    manifest = experiment_factory()
    result, runtime = run(manifest, tmp_path, store)
    run_row = result.run
    assert run_row.status == "completed", run_row.failures
    assert result.path == (tmp_path / "runs/experiments/E001" / RUN_ID).resolve()
    assert load_experiment(store, RUN_ID) == result

    # The sequence of one arm, in order: the exit stream before anything exists, network,
    # the holder of the namespace, then each container created, handed the two logins, and
    # started, and its stdout read; the one call; the stop of the system and the copy of its
    # data directory; the grade signal; the stop of the environment; the removal. Nothing
    # inspects a container.
    kinds = [c[0] for c in runtime.calls if c[0] != "image_id"]
    one_arm = ["exits", "network_create", "hold", "create", "cp", "cp", "start", "records",
               "create", "cp", "cp", "start", "records", "exec_http", "stop", "copy_out",
               "signal", "stop", "rm", "rm", "rm", "network_rm"]  # fmt: skip
    assert sorted(kinds) == sorted(one_arm * 2)
    for arm in ("control", "test"):
        names = names_of(store, arm)
        system, env = names["system"], names["environment"]
        key = f"{RUN_ID}-s1-{arm}"
        network, holder = names["network"], names["holder"]
        hold = next(c for c in runtime.calls if c[0] == "hold" and c[1] == holder)
        assert hold[2] == SYSTEM_TAG and hold[3] == network
        create = next(c for c in runtime.calls if c[0] == "create" and c[1] == system)
        assert create[2] == SYSTEM_TAG and create[3] == f"container:{holder}"
        # Nothing the harness owns enters the container: no run, arm, key, commit, directory.
        variables = create[4]
        assert set(variables) == {"SYSTEM_CONFIG", "ENVIRONMENT_URL"}
        assert variables["ENVIRONMENT_URL"] == "http://localhost:8000"
        config = json.loads(variables["SYSTEM_CONFIG"])
        form = "null_form" if arm == "control" else "full"
        assert config["slots"]["truth_derivation"]["form"] == form
        assert config["limits"]["time_limit_s"] == 600 and config["model"]["id"]
        arm_dir = result.path / "stages" / "001" / "arms" / arm
        # The one mount points into the artifact root, made under its final name.
        assert dict(create[5]) == {str(arm_dir / "workspace"): "/workspace"}
        # Each container gets the two logins of this computer, one staged directory each,
        # named as the target directory and holding the one file. The session history and
        # the settings stay on this computer.
        for container in (system, env):
            copies = [c for c in runtime.calls if c[0] == "cp" and c[3] == container]
            assert [(c[1], c[2], c[4]) for c in copies] == [
                (".codex", ["auth.json"], "/home/agent/.codex"),
                (".claude", [".credentials.json"], "/home/agent/.claude"),
            ]
        created = next(c for c in runtime.calls if c[0] == "create" and c[1] == env)
        assert created[2] == ENVIRONMENT_TAG and created[3] == f"container:{holder}"
        env_config = {"controls": {}, "difficulty": {}, "seed": 1, "variant": "word-on-page"}
        assert created[4] == {"ENV_CONFIG": json.dumps(env_config, sort_keys=True)}
        assert dict(created[5]) == {str(arm_dir / "workspace"): "/workspace"}
        # The one front call went by docker exec into the system container. Nothing after it.
        calls = [c for c in runtime.calls if c[0] == "exec_http" and c[1] == system]
        assert [(c[2], c[3].split("/interface")[1]) for c in calls] == [("POST", "/submissions")]
        assert calls[0][3].startswith("http://localhost:8090/")
        assert calls[0][4] == {"contract_version": CONTRACT_VERSION, "task": "Solve the puzzle."}
        # The system stopped first, then the environment after its grade; both removed, then
        # the holder; the network removed.
        stops = [c[1] for c in runtime.calls if c[0] == "stop" and c[1] in (system, env)]
        assert stops == [system, env]
        removed = [c[1] for c in runtime.calls if c[0] == "rm" and c[1] in (system, env, holder)]
        assert removed == [env, system, holder]
        assert network not in runtime.networks

        # The files of the arm: what the containers wrote on stdout and stderr, the system's
        # data directory, and the workspace. No harness file.
        files = {str(p.relative_to(arm_dir)) for p in arm_dir.rglob("*") if p.is_file()}
        assert files == {"system.log", "environment.log", "telemetry/system/records.jsonl",
                         "telemetry/environment/records.jsonl", "data/state.txt",
                         f"workspace/notes-{arm}-stage-1.txt"}  # fmt: skip

        # The rows of the arm.
        row = arm_row(result, arm)
        assert row.status == "completed" and row.failures == []
        assert row.key == key and row.score == 0.9302
        assert row.configuration == config
        containers = {c.writer: c for c in store.runs.containers(RUN_ID, arm)}
        assert containers["system"].variables == variables
        # Both rows name the logins handed, the same names on each, and hold no content.
        assert containers["system"].logins == ["codex", "claude"]
        assert containers["environment"].logins == ["codex", "claude"]
        assert containers["system"].stopped_by_harness is True
        assert containers["environment"].stopped_by_harness is True
        assert containers["system"].image_id == f"sha256:{SYSTEM_TAG}-id"
        assert "secret" not in json.dumps([c.model_dump() for c in containers.values()])
        assert {r.event for r in store.runs.log_rows(RUN_ID, arm)} >= {
            "network",
            "ready",
            "submitted",
            "terminal",
            "drained",
            "data_copied",
            "arm_end",
        }
        assert store.query.terminal(RUN_ID, arm, "environment").score == 0.9302
        assert store.query.terminal(RUN_ID, arm, "system").status == "completed"
        # Every record of both writers is a row; the exit codes of the stopped pair are 0.
        for writer in ("system", "environment"):
            lines = (arm_dir / "telemetry" / writer / "records.jsonl").read_text().splitlines()
            assert len(store.query.records(RUN_ID, arm, writer=writer)) == len(lines)
            assert containers[writer].exit_code == 0

    # The summary: one contrast, the verdict, from the arm rows.
    summary = result.summary
    assert [row.name for row in result.arms] == ["control", "test"]
    assert summary["stages"][0]["independent_variable"]["slot"] == "truth_derivation"
    assert summary["stages"][0]["contrasts"] == [
        {"arm": "test", "difference": 0.0, "verdict": "not_supported"}
    ]
    assert summary["verdict"] == "not_supported" and summary["stages"][0]["decision_rule"] == RULE
    assert run_row.verdict == "not_supported"

    # The start row: acted with the run id once the run row existed.
    start = store.controls.rows(RUN_ID)[0]
    assert start.command == "start" and start.requested_by == "test"
    assert start.run_id == RUN_ID and start.acted_at and start.outcome == {"status": "started"}
    assert store.controls.unacted(experiment_id="E001") == []

    # The run row: the identity, the manifest, no score.
    identity = run_row.identity
    data = yaml.safe_load(manifest.read_text())
    assert identity["configuration_hashes"] == {
        name: configuration_hash(arm) for name, arm in data["arms"].items()
    }
    assert identity["seed"] == 1 and identity["model_id"] == "example-model-2026-01-01"
    assert identity["environment_controls"] == {}
    assert identity["contract_version"] == CONTRACT_VERSION and identity["system_commit"] == COMMIT
    # The run pins the two version rows it used, their tags, and their image ids.
    assert identity["system_repository"] == "telos-core"
    assert identity["system_version"] == "ver-fixture-system"
    assert identity["system_image"] == SYSTEM_TAG
    assert identity["environment_repository"] == "telos-sim-puzzle"
    assert identity["environment_version"] == "ver-fixture-environment"
    assert identity["environment_image_id"] == f"sha256:{ENVIRONMENT_TAG}-id"
    assert run_row.kind == "experiment"
    assert identity["harness_commit"] and isinstance(identity["harness_dirty"], bool)
    assert run_row.manifest["experiment_id"] == "E001" and run_row.manifest["seed"] == 1
    assert run_row.source_manifest_path == str(manifest)
    assert run_row.failures == [] and run_row.finished_at
    assert "score" not in run_row.model_dump()

    # The export in the artifact root holds every table. The root holds nothing else of the harness.
    top = {p.name for p in result.path.iterdir()}
    assert top == {"stages", "run.export.json"}
    export = read_json(result.path, "run.export.json")
    assert export["runs"][0]["id"] == RUN_ID and len(export["arms"]) == 2
    assert {r["writer"] for r in export["records"]} == {"system", "environment"}
    assert {t["arm"] for t in export["terminals"]} == {"control", "test"}
    assert {m["name"] for m in export["measurements"]} == {
        *CORE_MEASUREMENTS, "stages_completed", "score",
    }  # fmt: skip
    assert [c["id"] for c in export["controls"]] == [start.id]
    assert [v["id"] for v in export["versions"]] == [
        "ver-fixture-system",
        "ver-fixture-environment",
    ]


def test_three_stages_carry_each_arms_own_workspace(
    experiment_factory, tmp_path, home, store
):
    stages = [
        {"name": f"step-{number}", "task": f"Do task {number}.", "task_requirements": None}
        for number in (1, 2, 3)
    ]
    manifest = experiment_factory(
        extra={"stages": stages, "initial_workspace": "seed"},
    )
    seed = manifest.parent / "seed"
    seed.mkdir()
    (seed / "poem.md").write_text("Roses are red,\n")
    result, _ = run(manifest, tmp_path, store)
    assert result.run.status == "completed"
    for number in (1, 2, 3):
        for arm in ("control", "test"):
            workspace = result.path / "stages" / f"{number:03d}" / "arms" / arm / "workspace"
            assert {path.name for path in workspace.iterdir()} == {"poem.md"} | {
                f"notes-{arm}-stage-{prior}.txt" for prior in range(1, number + 1)
            }


def test_stage_tasks_reach_each_arm(
    experiment_factory, tmp_path, home, store
):
    stages = [
        {"name": f"step-{number}", "task": f"Do task {number}.", "task_requirements": None}
        for number in (1, 2)
    ]
    _, runtime = run(experiment_factory(extra={"stages": stages}), tmp_path, store)
    # Each stage's task reaches the system of each arm; the body names no arm.
    execution = {c.name: (c.stage, c.arm) for c in store.runs.containers(RUN_ID)}
    submissions = [(call[1], call[4]) for call in runtime.calls if call[0] == "exec_http"]
    assert {(*execution[name], body["task"]) for name, body in submissions} == {
        (number, arm, f"Do task {number}.") for number in (1, 2) for arm in ("control", "test")
    }
    assert all(set(body) == {"contract_version", "task"} for _, body in submissions)


def test_stage_telemetry_is_scoped_in_export(experiment_factory, tmp_path, home, store):
    stages = [
        {"name": f"step-{number}", "task": f"Do task {number}.", "task_requirements": None}
        for number in (1, 2)
    ]
    result, _ = run(experiment_factory(extra={"stages": stages}), tmp_path, store)
    export = read_json(result.path, "run.export.json")
    assert {(row["stage"], row["arm"]) for row in export["records"]} == {
        (number, arm) for number in (1, 2) for arm in ("control", "test")
    }


def test_indeterminate_grade_blocks_only_its_own_next_stage(
    experiment_factory, tmp_path, home, store
):
    stages = [
        {"name": f"step-{number}", "task": f"Do task {number}.", "task_requirements": None}
        for number in (1, 2)
    ]
    runtime = StubRuntime(IMAGES, modes={"control": "indeterminate-grade"})
    result, _ = run(experiment_factory(extra={"stages": stages}), tmp_path, store,
                    runtime=runtime)  # fmt: skip
    assert result.run.status == "failed"
    assert {(row.stage, row.name, row.status) for row in result.arms} == {
        (1, "control", "completed"), (1, "test", "completed"),
        (2, "control", "skipped"), (2, "test", "completed"),
    }


def test_three_stage_chains_overlap_without_a_stage_barrier(
    experiment_factory, tmp_path, store
):
    stages = [
        {"name": f"step-{number}", "task": f"Do task {number}.", "task_requirements": None}
        for number in (1, 2, 3)
    ]
    runtime = StubRuntime(IMAGES, modes={"control": "late-terminal"})
    result, _ = run(experiment_factory(extra={"stages": stages}), tmp_path, store,
                    runtime=runtime)  # fmt: skip
    assert result.run.status == "completed", result.run.failures
    rows = {(row.name, row.stage): row for row in result.arms}
    assert rows["test", 2].started_at < rows["control", 1].finished_at
    for arm in ("control", "test"):
        assert rows[arm, 1].finished_at <= rows[arm, 2].started_at
        assert rows[arm, 2].finished_at <= rows[arm, 3].started_at


def test_targeted_stop_skips_only_that_arms_later_stages(
    experiment_factory, tmp_path, store
):
    stages = [
        {"name": f"step-{number}", "task": f"Do task {number}.", "task_requirements": None}
        for number in (1, 2, 3)
    ]
    runtime = StubRuntime(IMAGES, modes={"control": "late-terminal"},
                          on_submit=lambda: request_stop(store, "arm", "control"))
    result, _ = run(experiment_factory(extra={"stages": stages}), tmp_path, store,
                    runtime=runtime)  # fmt: skip
    assert [row.status for row in result.arms if row.name == "test"] == [
        "completed", "completed", "completed"
    ]
    assert all(row.status in ("stopped", "skipped") for row in result.arms
               if row.name == "control")


def test_task_requirements_needs_environment_capability(
    experiment_factory, tmp_path, home, store
):
    manifest = experiment_factory(
        extra={"stages": [{"name": "step-1", "task": "Do task 1.",
                            "task_requirements": "Check task 1."}]}
    )
    assert_refused(
        experiment_factory, tmp_path, store, "stage task requirements",
        extra={"stages": [{"name": "step-1", "task": "Do task 1.",
                           "task_requirements": "Check task 1."}]},
    )
    runtime = StubRuntime({**IMAGES, ENVIRONMENT_TAG: {
        "labels": {"org.telos.task-requirements": "1"}
    }})
    result, runtime = run(manifest, tmp_path, store, runtime=runtime)
    assert result.run.status == "completed"
    environment = next(call for call in runtime.calls if call[0] == "create"
                       and "ENV_CONFIG" in call[4])
    assert environment[4]["STAGE_TASK_REQUIREMENTS"] == "Check task 1."
    submission = next(call[4] for call in runtime.calls if call[0] == "exec_http")
    assert "Check task 1." in submission["task"]


def test_one_arm_gives_no_contrast_and_no_verdict(experiment_factory, tmp_path, store):
    control = example_configuration()
    result, _ = run(experiment_factory(arms={"control": control}), tmp_path, store)
    assert result.run.status == "completed"
    assert result.summary["stages"][0]["contrasts"] == [] and result.summary["verdict"] is None
    assert result.summary["stages"][0]["independent_variable"] == {
        "kind": "none", "slot": None, "by_arm": {}
    }
    assert result.run.verdict is None


def test_a_failed_arm_makes_the_contrast_invalid_the_run_goes_on_and_is_failed(
    experiment_factory, tmp_path, store
):
    runtime = StubRuntime(IMAGES, modes={"control": "exit-after-receipt"})
    result, runtime = run(experiment_factory(), tmp_path, store, runtime)
    # The harness itself had no failure; the arm did, so the run is `failed`.
    assert result.run.status == "failed" and result.run.failures == []
    assert [(r.name, r.status) for r in result.arms] == [
        ("control", "failed"),
        ("test", "completed"),
    ]
    control = arm_row(result, "control")
    # The exit stream ended the arm at once: step `exit`, the name and the code.
    [exit_failure] = [f for f in control.failures if f["step"] == "exit"]
    system = names_of(store, "control")["system"]
    assert f"{system} exited with code 3" in exit_failure["message"]
    events = [r.event for r in store.runs.log_rows(RUN_ID, "control")]
    assert events.index("exit") < events.index("failure")
    containers = {c.writer: c for c in store.runs.containers(RUN_ID, "control")}
    assert containers["system"].exit_code == 3
    assert containers["system"].stopped_by_harness is False
    assert containers["environment"].stopped_by_harness is True
    # The environment still left its score; the system left no terminal.
    assert control.score == 0.9302
    assert store.query.terminal(RUN_ID, "control", "system") is None
    assert result.summary["stages"][0]["contrasts"][0]["verdict"] == "invalid"
    assert result.summary["verdict"] == "invalid" == result.run.verdict


def test_an_arm_that_never_ends_fails_at_the_time_limit_plus_the_grace(
    experiment_factory, tmp_path, store, monkeypatch
):
    import telos_experiments.arm as arm_module

    monkeypatch.setattr(arm_module, "TERMINAL_GRACE_S", 0.2)
    control = example_configuration()
    control["limits"]["time_limit_s"] = 1.0
    runtime = StubRuntime(IMAGES, modes={"control": "never-end"})
    started = time.monotonic()
    result, _ = run(experiment_factory(arms={"control": control}), tmp_path, store, runtime)
    elapsed = time.monotonic() - started
    row = arm_row(result, "control")
    assert row.status == "failed" and elapsed >= 1.2
    assert any("time_limit_s (1.0) and the grace (0.2 s) passed" in f["message"]
               for f in row.failures)
    assert store.runs.containers(RUN_ID, "control")[1].stopped_by_harness is True
    # The system's records before the missing terminal are rows; no `terminal` was logged.
    assert store.query.terminal(RUN_ID, "control", "system") is None
    assert len(store.query.records(RUN_ID, "control", writer="system")) == 15
    assert not any(r.event == "terminal" for r in store.runs.log_rows(RUN_ID, "control"))


def test_an_arm_completes_through_a_real_wake_when_the_terminal_comes_late(
    experiment_factory, tmp_path, store
):
    # The stub's system writes its terminal from a shell subprocess 0.3 s after the receipt.
    # The arm sleeps in its wait and wakes on the write, well inside a ten-second limit.
    control = example_configuration()
    control["limits"]["time_limit_s"] = 10
    runtime = StubRuntime(IMAGES, modes={"control": "late-terminal"})
    started = time.monotonic()
    result, _ = run(experiment_factory(arms={"control": control}), tmp_path, store, runtime)
    elapsed = time.monotonic() - started
    row = arm_row(result, "control")
    assert row.status == "completed" and row.failures == [] and elapsed < 10
    terminal = store.query.terminal(RUN_ID, "control", "system")
    assert terminal is not None and terminal.status == "completed"
    log = store.runs.log_rows(RUN_ID, "control")
    events = [r.event for r in log]
    assert events.index("submitted") < events.index("terminal") < events.index("stopped")
    logged = next(r for r in log if r.event == "terminal")
    assert logged.details == {"writer": "system", "seq": terminal.seq}


def test_a_terminal_after_the_budget_but_inside_the_grace_completes_the_arm(
    experiment_factory, tmp_path, store
):
    # The stub's system writes its terminal 0.3 s after the receipt: after a budget of 0.1 s
    # and inside the harness's grace. The arm is the system's own ending, `completed`.
    control = example_configuration()
    control["limits"]["time_limit_s"] = 0.1
    runtime = StubRuntime(IMAGES, modes={"control": "late-terminal"})
    result, _ = run(experiment_factory(arms={"control": control}), tmp_path, store, runtime)
    row = arm_row(result, "control")
    assert row.status == "completed" and row.failures == []
    assert store.query.terminal(RUN_ID, "control", "system").status == "completed"
    assert not any(f["step"] == "deadline" for f in row.failures)


def test_no_docker_name_carries_the_run_the_stage_or_the_arm(experiment_factory, tmp_path, store):
    result, runtime = run(experiment_factory(), tmp_path, store)
    assert result.run.status == "completed"
    seen = set()
    for arm in ("control", "test"):
        names = names_of(store, arm)
        for name in names.values():
            assert RUN_ID not in name and "s1" not in name and arm not in name, name
            assert "control" not in name and "test" not in name, name
        seen |= set(names.values())
        # The containers table maps each writer's name to this execution.
        rows = {c.writer: c for c in store.runs.containers(RUN_ID, arm)}
        assert rows["system"].name == names["system"] and rows["system"].arm == arm
        assert rows["environment"].name == names["environment"] and rows["environment"].arm == arm
        assert rows["system"].network == names["network"]
    # The eight names of the two executions are distinct, and Docker saw exactly them.
    assert len(seen) == 8
    created = {c[1] for c in runtime.calls if c[0] in ("create", "hold")}
    networks = {c[1] for c in runtime.calls if c[0] == "network_create"}
    assert created | networks == seen


def test_a_record_file_with_one_invalid_line_fails_the_arm(experiment_factory, tmp_path, store):
    runtime = StubRuntime(IMAGES, modes={"test": "invalid-line"})
    result, _ = run(experiment_factory(), tmp_path, store, runtime)
    row = arm_row(result, "test")
    assert row.status == "failed"
    assert any(f["step"] == "records" and "seq 3 does not" in f["message"] for f in row.failures)
    # The other lines are in the store.
    assert len(store.query.records(RUN_ID, "test", writer="system")) == 15


def test_a_system_terminal_with_status_failed_is_a_completed_arm(
    experiment_factory, tmp_path, store
):
    runtime = StubRuntime(IMAGES, modes={"control": "failed-report", "test": "failed-report"})
    result, _ = run(experiment_factory(), tmp_path, store, runtime)
    for row in result.arms:
        assert row.status == "completed" and row.score == 0.9302
        assert store.query.terminal(RUN_ID, row.name, "system").status == "failed"
    assert result.summary["verdict"] == "not_supported"


def test_a_measurement_the_catalog_does_not_declare_fails_the_arm(
    experiment_factory, tmp_path, store
):
    runtime = StubRuntime(IMAGES, modes={"test": "unknown-measurement"})
    result, _ = run(experiment_factory(), tmp_path, store, runtime)
    row = arm_row(result, "test")
    assert row.status == "failed"
    assert [f["step"] for f in row.failures] == ["records"]
    assert "'tokens_by_moon', which its catalog does not declare" in row.failures[0]["message"]
    # The line is still a row: the store holds what the container wrote.
    assert len(store.query.records(RUN_ID, "test", writer="system")) == 16


def test_a_system_with_no_data_directory_completes_and_the_log_says_so(
    experiment_factory, tmp_path, store
):
    runtime = StubRuntime(IMAGES, modes={"test": "no-data"})
    result, _ = run(experiment_factory(), tmp_path, store, runtime)
    row = arm_row(result, "test")
    assert row.status == "completed" and row.failures == []
    assert "no_data" in events_of(store, "test")
    assert not (result.path / "stages/001/arms/test/data").exists()


def test_an_environment_with_no_terminal_leaves_no_score(experiment_factory, tmp_path, store):
    # No terminal on the signal either: the grade does not come, then there is no score.
    runtime = StubRuntime(IMAGES, modes={"test": "no-outcome"})
    result, _ = run(experiment_factory(grade_limit_s=0.5), tmp_path, store, runtime)
    row = arm_row(result, "test")
    assert row.status == "failed" and row.score is None
    assert [f["step"] for f in row.failures] == ["grade", "terminal"]
    assert result.summary["stages"][0]["contrasts"][0] == {"arm": "test", "difference": None,
                                               "verdict": "invalid"}  # fmt: skip


def test_an_environment_grade_with_status_failed_fails_the_arm(
    experiment_factory, tmp_path, store
):
    # The judge of the environment gave no report: the grade is `failed`, with no score.
    runtime = StubRuntime(IMAGES, modes={"test": "failed-grade"})
    result, _ = run(experiment_factory(), tmp_path, store, runtime)
    row = arm_row(result, "test")
    assert row.status == "failed" and row.score is None
    assert [f["step"] for f in row.failures] == ["grade"]


# The grade phase


def events_of(store, arm: str) -> list[str]:
    return [r.event for r in store.runs.log_rows(RUN_ID, arm)]


def stops_of(store, arm: str) -> list[str]:
    """The containers of the `stopped` rows, in order."""
    rows = store.runs.log_rows(RUN_ID, arm)
    stopped = [r for r in rows if r.event == "stopped" and "container" in r.details]
    return [r.details["container"] for r in stopped]


def test_the_end_of_an_arm_is_two_events_in_the_order_of_the_log(
    experiment_factory, tmp_path, store
):
    manifest = experiment_factory(arms={"control": example_configuration()})
    result, runtime = run(manifest, tmp_path, store)
    names = names_of(store, "control")
    system, env = names["system"], names["environment"]
    events = events_of(store, "control")
    # The system's terminal, the stop of the system, the signal, the grade, the stop of the
    # environment, in that order.
    order = ["terminal", "stopped", "grade_requested", "graded", "stopped"]
    positions = [events.index(e) if e != "stopped" else None for e in order]
    stopped = [i for i, e in enumerate(events) if e == "stopped"]
    positions[1], positions[4] = stopped
    assert positions == sorted(positions) and len(stopped) == 2
    assert stops_of(store, "control") == [system, env]
    # The signal went to the environment, once, after the system's stop.
    assert [c for c in runtime.calls if c[0] == "signal"] == [("signal", env, "USR1")]
    # The score is the environment's last terminal, the stop's, at seq 6.
    assert store.query.terminal(RUN_ID, "control", "environment").seq == 6
    kinds = [c[0] for c in runtime.calls if c[0] in ("stop", "signal")]
    assert kinds == ["stop", "signal", "stop"]
    log = store.runs.log_rows(RUN_ID, "control")
    requested = next(r for r in log if r.event == "grade_requested")
    # The environment wrote no terminal before the signal (the agent's request left the
    # measurement `score` at seq 4); the grade is its first terminal, the one the signal made
    # it write.
    assert requested.details == {"container": env, "terminal_seq_before": None}
    graded = next(r for r in log if r.event == "graded")
    assert graded.details == {"writer": "environment", "seq": 5}
    row = arm_row(result, "control")
    assert row.status == "completed" and row.failures == [] and row.score == 0.9302


def test_an_environment_that_never_grades_fails_the_arm_at_the_grade_limit_with_a_score(
    experiment_factory, tmp_path, store
):
    runtime = StubRuntime(IMAGES, modes={"control": "never-grade"})
    manifest = experiment_factory(arms={"control": example_configuration()}, grade_limit_s=0.5)
    started = time.monotonic()
    result, _ = run(manifest, tmp_path, store, runtime)
    elapsed = time.monotonic() - started
    row = arm_row(result, "control")
    assert row.status == "failed" and elapsed < 5
    assert [f["step"] for f in row.failures] == ["grade"]
    assert "grade_limit_s (0.5) passed before the grade" in row.failures[0]["message"]
    # The stop's terminal still gives the score; it is not the grade: no `graded` row.
    assert row.score == 0.9302
    assert store.query.terminal(RUN_ID, "control", "environment").seq == 5
    events = events_of(store, "control")
    assert "grade_requested" in events and "graded" not in events
    assert events.index("grade_requested") < events.index("failure")


def test_an_environment_that_exits_on_the_signal_fails_the_arm_with_step_exit(
    experiment_factory, tmp_path, store
):
    runtime = StubRuntime(IMAGES, modes={"control": "exit-on-grade"})
    manifest = experiment_factory(arms={"control": example_configuration()})
    result, _ = run(manifest, tmp_path, store, runtime)
    row = arm_row(result, "control")
    assert row.status == "failed"
    [failure] = [f for f in row.failures if f["step"] == "exit"]
    env = names_of(store, "control")["environment"]
    assert f"{env} exited with code 5 before the grade" in failure["message"]
    containers = {c.writer: c for c in store.runs.containers(RUN_ID, "control")}
    assert containers["environment"].exit_code == 5
    assert containers["environment"].stopped_by_harness is False
    assert containers["system"].stopped_by_harness is True


def test_a_system_that_overruns_its_limit_is_still_graded_and_the_arm_is_failed_with_a_score(
    experiment_factory, tmp_path, store, monkeypatch
):
    import telos_experiments.arm as arm_module

    monkeypatch.setattr(arm_module, "TERMINAL_GRACE_S", 0.2)
    control = example_configuration()
    control["limits"]["time_limit_s"] = 0.3
    runtime = StubRuntime(IMAGES, modes={"control": "never-end"})
    result, _ = run(experiment_factory(arms={"control": control}), tmp_path, store, runtime)
    row = arm_row(result, "control")
    assert row.status == "failed" and row.score == 0.9302
    assert [f["step"] for f in row.failures] == ["deadline"]
    events = events_of(store, "control")
    assert events.index("failure") < events.index("grade_requested") < events.index("graded")


def test_a_stop_during_the_system_phase_still_grades_and_the_arm_is_stopped_with_the_score(
    experiment_factory, tmp_path, store
):
    runtime = StubRuntime(IMAGES, on_submit=lambda: request_stop(store, "arm", "control"))
    manifest = experiment_factory(arms={"control": example_configuration()})
    result, _ = run(manifest, tmp_path, store, runtime)
    row = arm_row(result, "control")
    assert row.status == "stopped" and row.failures == [] and row.score == 0.9302
    events = events_of(store, "control")
    # One stop request, before the grade; the grade ran to its end after it.
    assert events.count("stop_requested") == 1
    assert events.index("stop_requested") < events.index("grade_requested") < events.index("graded")
    [stop] = stop_rows(store)
    assert stop.acted_at and stop.outcome == {"arm": "control", "stage": 1, "status": "stopped"}


def test_a_stop_during_the_grade_ends_the_grade_at_once_and_the_arm_is_stopped(
    experiment_factory, tmp_path, store
):
    runtime = StubRuntime(IMAGES, on_signal=lambda: request_stop(store, "arm", "control"))
    manifest = experiment_factory(arms={"control": example_configuration()})
    result, _ = run(manifest, tmp_path, store, runtime)
    row = arm_row(result, "control")
    assert row.status == "stopped" and row.failures == []
    events = events_of(store, "control")
    # The row landed inside the signal; the first check of the grade wait found it.
    assert events.index("grade_requested") < events.index("stop_requested")
    # The terminal the stub wrote on the signal is still fed at the drain: the score holds.
    assert row.score == 0.9302
    [stop] = stop_rows(store)
    assert stop.acted_at and stop.outcome == {"arm": "control", "stage": 1, "status": "stopped"}
    # The stop request came after the system's stop and before the environment's.
    log = store.runs.log_rows(RUN_ID, "control")
    first_stop, last_stop = [
        i for i, r in enumerate(log) if r.event == "stopped" and "container" in r.details
    ]
    assert first_stop < events.index("stop_requested") < last_stop
    assert "graded" not in events


def test_a_manifest_without_the_grade_limit_is_refused_before_any_container(
    experiment_factory, tmp_path, store
):
    manifest = experiment_factory()
    data = yaml.safe_load(manifest.read_text())
    del data["environment"]["grade_limit_s"]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False))
    runtime = StubRuntime(IMAGES)
    with pytest.raises(control.ControlError, match="grade_limit_s"):
        control.start(store, manifest, "test")
    assert runtime.containers == {} and store.runs.runs() == []


def test_the_environment_controls_reach_env_config_and_not_system_config(
    experiment_factory, tmp_path, home, store
):
    manifest = experiment_factory(arms={"control": example_configuration()},
                                  controls={"judge": "second"})  # fmt: skip
    result, runtime = run(manifest, tmp_path, store)
    assert result.run.status == "completed", result.run.failures
    creates = {c[1]: c[4] for c in runtime.calls if c[0] == "create"}
    names = names_of(store, "control")
    env_config = json.loads(creates[names["environment"]]["ENV_CONFIG"])
    assert env_config["controls"] == {"judge": "second"}
    system_config = json.loads(creates[names["system"]]["SYSTEM_CONFIG"])
    assert system_config["controls"] == example_configuration()["controls"]
    assert "judge" not in json.dumps(system_config)
    assert result.run.identity["environment_controls"] == {"judge": "second"}


def test_a_manifest_without_the_environment_controls_is_refused_before_any_container(
    experiment_factory, tmp_path, store
):
    manifest = experiment_factory()
    data = yaml.safe_load(manifest.read_text())
    del data["environment"]["controls"]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False))
    runtime = StubRuntime(IMAGES)
    with pytest.raises(control.ControlError, match="controls"):
        control.start(store, manifest, "test")
    assert runtime.containers == {} and store.runs.runs() == []


def test_a_grade_limit_that_is_not_positive_is_refused(experiment_factory, tmp_path, store):
    assert_refused(experiment_factory, tmp_path, store, "grade_limit_s", grade_limit_s=0)


def test_the_late_exit_of_a_stopped_system_during_the_grade_is_not_a_failure(
    experiment_factory, tmp_path, store
):
    # The system's `die` event lands on the stream after the harness stopped it, during the
    # grade wait. The harness caused that exit: it is recorded and does not fail the grade.
    runtime = StubRuntime(IMAGES, modes={"control": "late-exit"})
    manifest = experiment_factory(arms={"control": example_configuration()})
    result, _ = run(manifest, tmp_path, store, runtime)
    row = arm_row(result, "control")
    assert row.status == "completed" and row.failures == []
    events = events_of(store, "control")
    assert events.index("grade_requested") < events.index("exit") < events.index("graded")
    system = names_of(store, "control")["system"]
    exit_row = next(r for r in store.runs.log_rows(RUN_ID, "control") if r.event == "exit")
    assert exit_row.details == {"container": system, "writer": "system", "code": 0}


def test_ready_is_the_first_record_row_of_each_writer(experiment_factory, tmp_path, store):
    run(experiment_factory(arms={"control": example_configuration()}), tmp_path, store)
    for writer in ("system", "environment"):
        rows = store.query.records(RUN_ID, "control", writer=writer)
        assert (rows[0].seq, rows[0].event, rows[0].payload) == (0, "ready", {})
        assert [row.event for row in rows].count("ready") == 1


def test_the_harness_log_holds_one_ready_row_for_each_container(
    experiment_factory, tmp_path, store
):
    run(experiment_factory(arms={"control": example_configuration()}), tmp_path, store)
    rows = [r for r in store.runs.log_rows(RUN_ID, "control") if r.event == "ready"]
    names = names_of(store, "control")
    assert [r.details["container"] for r in rows] == [names["environment"], names["system"]]
    # The prompt went in after both were ready.
    events = [r.event for r in store.runs.log_rows(RUN_ID, "control")]
    assert events.index("submitted") > max(i for i, e in enumerate(events) if e == "ready")


def test_a_container_that_never_says_ready_fails_the_arm_at_the_timeout(
    experiment_factory, tmp_path, store, monkeypatch
):
    import telos_experiments.arm as arm_module

    monkeypatch.setattr(arm_module, "READY_TIMEOUT_S", 0.6)
    runtime = StubRuntime(IMAGES, modes={"control": "never-ready"})
    result, runtime = run(
        experiment_factory(arms={"control": example_configuration()}), tmp_path, store, runtime
    )
    row = arm_row(result, "control")
    assert row.status == "failed"
    assert any(
        f["step"] == "start_system" and "no ready record in 0.6 s" in f["message"]
        for f in row.failures
    )
    # Both containers and the network are still removed.
    assert all(c["status"] == "removed" for c in runtime.containers.values())
    assert runtime.networks == []


def test_a_container_that_says_ready_twice_fails_the_arm(experiment_factory, tmp_path, store):
    runtime = StubRuntime(IMAGES, modes={"control": "ready-twice"})
    result, _ = run(
        experiment_factory(arms={"control": example_configuration()}), tmp_path, store, runtime
    )
    row = arm_row(result, "control")
    assert row.status == "failed"
    assert [f["step"] for f in row.failures] == ["records"]
    assert "second ready" in row.failures[0]["message"]


def test_a_run_id_that_exists_is_refused(experiment_factory, tmp_path, store):
    manifest = experiment_factory()
    run(manifest, tmp_path, store)
    with pytest.raises(FileExistsError):
        run(manifest, tmp_path, store)
    refused = store.controls.rows(experiment_id="E001")[-1]
    assert refused.run_id is None and "existing run" in refused.outcome["refused"]


# The stop: a row a person writes while an arm is in progress


def test_a_stop_at_arm_scope_ends_the_arm_as_stopped_and_the_next_arm_runs(
    experiment_factory, tmp_path, store
):
    runtime = StubRuntime(IMAGES, on_submit=lambda: request_stop(store, "arm", "control"))
    result, runtime = run(experiment_factory(), tmp_path, store, runtime)
    control_arm = arm_row(result, "control")
    # The arm is `stopped`, not failed, with the score the environment left at its stop.
    assert control_arm.status == "stopped" and control_arm.failures == []
    assert control_arm.score == 0.9302
    # The targeted stop reached control without stopping the other arm.
    names = names_of(store, "control")
    events = [r.event for r in store.runs.log_rows(RUN_ID, "control")]
    assert "stop_requested" in events
    # The system was stopped first, then the environment after the grade; both removed.
    stops = [c[1] for c in runtime.calls
             if c[0] == "stop" and c[1] in (names["system"], names["environment"])]
    assert stops == [names["system"], names["environment"]]
    assert all(c["status"] == "removed" for c in runtime.containers.values())
    # The row is acted with the arm it stopped.
    [row] = stop_rows(store)
    assert row.scope == "arm" and row.requested_by == "test"
    assert row.acted_at and row.arm == "control"
    assert row.outcome == {"arm": "control", "stage": 1, "status": "stopped"}
    # The test arm ran to its end; the run is `completed`; the contrast is invalid.
    assert arm_row(result, "test").status == "completed"
    assert result.run.status == "completed"
    assert result.summary["stages"][0]["contrasts"][0]["verdict"] == "invalid" == result.run.verdict


def test_a_stop_at_experiment_scope_ends_the_run_and_the_next_arm_stays_planned(
    experiment_factory, tmp_path, store
):
    on_submit = lambda: request_stop(store, "experiment")  # noqa: E731
    runtime = StubRuntime(IMAGES, on_submit=on_submit)
    result, runtime = run(experiment_factory(), tmp_path, store, runtime)
    statuses = [(r.name, r.status) for r in result.arms]
    assert all(status in ("stopped", "skipped") for _, status in statuses)
    assert any(status == "stopped" for _, status in statuses)
    assert arm_row(result, "control").score == 0.9302
    assert result.run.status == "stopped" and result.run.failures == []
    assert result.run.verdict == "invalid"
    # An arm already active when the request lands stops too.
    # The harness log says the stop was requested, then done, in that order.
    events = [r.event for r in store.runs.log_rows(RUN_ID)]
    assert "stop_requested" in events
    requested = next(r for r in store.runs.log_rows(RUN_ID) if r.event == "stop_requested")
    [row] = stop_rows(store)
    assert requested.details == {"controls": [row.id], "scope": "experiment"}
    assert row.acted_at and row.arm is None
    assert row.outcome == {"arm": None, "status": "stopped"}
    assert store.controls.unacted(RUN_ID) == []
    export = read_json(result.path, "run.export.json")
    assert [c["scope"] for c in export["controls"] if c["command"] == "stop"] == ["experiment"]


def test_two_stop_rows_at_once_are_both_acted_and_the_widest_scope_wins(
    experiment_factory, tmp_path, store
):
    def two_stops():
        request_stop(store, "arm", "control")
        request_stop(store, "experiment")

    runtime = StubRuntime(IMAGES, on_submit=two_stops)
    result, _ = run(experiment_factory(), tmp_path, store, runtime)
    rows = stop_rows(store)
    assert [r.scope for r in rows] == ["arm", "experiment"]
    assert all(r.acted_at for r in rows)
    assert rows[0].arm == "control" and rows[0].outcome["status"] == "stopped"
    assert rows[1].arm is None and rows[1].outcome == {"arm": None, "status": "stopped"}
    requests = [r for r in store.runs.log_rows(RUN_ID) if r.event == "stop_requested"]
    assert any(r.details["scope"] == "experiment" and rows[1].id in r.details["controls"]
               for r in requests)
    # The experiment row ended the run: no further arm.
    statuses = [(r.name, r.status) for r in result.arms]
    assert all(status in ("stopped", "skipped") for _, status in statuses)
    assert result.run.status == "stopped"


def test_arm_stop_during_cleanup_does_not_stop_the_other_arm(
    experiment_factory, tmp_path, store
):
    # Cleanup can stop the system or the environment; the target stays control.
    runtime = StubRuntime(IMAGES, on_stop=lambda: request_stop(store, "arm", "control"))
    result, _ = run(experiment_factory(), tmp_path, store, runtime)
    [row] = stop_rows(store)
    assert row.acted_at and row.arm == "control"
    assert row.outcome in ({"nothing": "the run had ended"},
                           {"arm": "control", "stage": 1, "status": "stopped"})
    statuses = [(r.name, r.status) for r in result.arms]
    assert statuses[1] == ("test", "completed")
    assert result.run.status == "completed"


def test_an_experiment_stop_during_cleanup_prevents_later_stages(
    experiment_factory, tmp_path, store
):
    on_stop = lambda: request_stop(store, "experiment")  # noqa: E731
    runtime = StubRuntime(IMAGES, on_stop=on_stop)
    stages = [
        {"name": f"step-{number}", "task": f"Do task {number}.", "task_requirements": None}
        for number in (1, 2)
    ]
    result, runtime = run(experiment_factory(extra={"stages": stages}), tmp_path, store,
                          runtime)  # fmt: skip
    [row] = stop_rows(store)
    assert row.acted_at and row.arm is None
    assert row.outcome == {"arm": None, "status": "stopped"}
    statuses = [(r.name, r.stage, r.status) for r in result.arms]
    assert all(status == "skipped" for _, stage, status in statuses if stage == 2)
    assert result.run.status == "stopped" and result.summary["stages"][1]["verdict"] == "invalid"


def test_a_stop_that_arrives_after_the_last_arm_ended_does_not_stop_the_run(
    experiment_factory, tmp_path, store
):
    # One arm. The system wrote its terminal; the row is written during the docker stop, the
    # logs, and the drain. The run had ended: the arm and the run are `completed`.
    on_stop = lambda: request_stop(store, "experiment")  # noqa: E731
    manifest = experiment_factory(arms={"control": example_configuration()})
    result, _ = run(manifest, tmp_path, store, StubRuntime(IMAGES, on_stop=on_stop))
    [row] = stop_rows(store)
    assert row.acted_at and row.outcome == {"nothing": "the run had ended"}
    assert arm_row(result, "control").status == "completed"
    assert result.run.status == "completed"


def test_a_commit_with_no_version_row_is_refused_and_the_start_row_says_so(
    experiment_factory, tmp_path, store
):
    manifest = experiment_factory(commit="b" * 40)  # no version of this commit is built
    row = control.start(store, manifest, "test")
    assert row.acted_at is None
    with pytest.raises(ExperimentValidationError, match="build it first"):
        run_experiment(manifest, tmp_path / "runs", control_id=row.id, run_id=RUN_ID,
                       runtime=StubRuntime(IMAGES), store=store)  # fmt: skip
    acted = store.controls.row(row.id)
    assert acted.acted_at and acted.run_id is None
    assert "no version of telos-core:bbbbbbbbbbbb is built" in acted.outcome["refused"]
    assert store.runs.runs() == [] and store.controls.unacted(experiment_id="E001") == []
    assert not (tmp_path / "runs").exists()


def test_a_pair_whose_latest_row_did_not_pass_is_refused_with_the_failed_check(
    experiment_factory, tmp_path, store
):
    failed = passed_version(
        store, "telos-core", "c" * 40, "telos-core:" + "c" * 40, example_catalog("system"), "ver-c"
    )
    store.update("versions", {"id": "ver-c"}, {"passed": False,
                 "checks": [["catalog-json", True, ""], ["no-control", False, "200"]]})  # fmt: skip
    assert failed.id == "ver-c"
    assert_refused(experiment_factory, tmp_path, store, "ver-c, failed the check no-control",
                   commit="c" * 40)  # fmt: skip


def test_a_passed_row_whose_image_docker_does_not_hold_is_refused_with_build_again(
    experiment_factory, tmp_path, store
):
    passed_version(
        store, "telos-core", "d" * 40, "telos-core:" + "d" * 40, example_catalog("system"), "ver-d"
    )
    # The stub knows the two fixture tags and not this one.
    assert_refused(experiment_factory, tmp_path, store, "build again", commit="d" * 40)


def test_a_passed_row_built_for_an_older_contract_is_refused(experiment_factory, tmp_path, store):
    older = {**example_catalog("system"), "contract_version": "0.13.0"}
    passed_version(store, "telos-core", "d" * 40, "telos-core:" + "d" * 40, older, "ver-d")
    assert_refused(experiment_factory, tmp_path, store, "was built for contracts 0.13.0",
                   commit="d" * 40)  # fmt: skip


def test_a_pair_built_twice_runs_on_the_newer_passed_row(experiment_factory, tmp_path, store):
    newer = passed_version(
        store, "telos-core", COMMIT, "telos-core:newer", example_catalog("system"), "ver-newer"
    )
    store.update("versions", {"id": "ver-newer"}, {"built_at": "2026-09-22T00:00:00+00:00"})
    runtime = StubRuntime({**IMAGES, "telos-core:newer": {}})
    result, runtime = run(experiment_factory(arms={"control": example_configuration()}),
                          tmp_path, store, runtime)  # fmt: skip
    assert result.run.status == "completed"
    assert result.run.identity["system_version"] == newer.id
    assert result.run.identity["system_image"] == "telos-core:newer"
    create = next(c for c in runtime.calls if c[0] == "create")
    assert create[2] == "telos-core:newer"


def test_a_repository_of_the_other_kind_is_refused(experiment_factory, tmp_path, store):
    assert_refused(experiment_factory, tmp_path, store, "registered as a system",
                   environment_repository="telos-core", environment_commit=COMMIT)  # fmt: skip
    assert_refused(experiment_factory, tmp_path, store, "no repository 'nothing'",
                   system_repository="nothing")  # fmt: skip


# The arm on a specification


def arm_spec(logins=(), probes=()) -> ArmSpec:
    configuration = example_configuration()
    configuration["limits"]["time_limit_s"] = 10
    return ArmSpec(
        system_image=SYSTEM_TAG, environment_image=ENVIRONMENT_TAG,
        configuration=configuration,
        environment_config={"variant": "word-on-page", "seed": 1, "difficulty": {}},
        task="The conformance episode.", time_limit_s=10.0, grade_limit_s=10.0,
        logins=tuple(logins),
        declared={kind: frozenset(measurement_names(example_catalog(kind)))
                  for kind in ("system", "environment")},
        probes=probes,
    )  # fmt: skip


PROBES = (
    Probe("config_file", "system", ("stat", "-c", "%U %a", "/etc/system/config.json")),
    Probe("control_route", "system", ("GET", "http://localhost:8000/control/"), kind="http"),
    Probe("agent_home", "system", ("stat", "-c", "%U", "/home/agent")),
    Probe("agent_home", "environment", ("stat", "-c", "%U", "/home/agent")),
)


def one_arm_run(store, tmp_path, spec: ArmSpec, runtime: StubRuntime) -> str:
    """One arm through `run_arm` on a run row the test made, as the build process does."""
    root = tmp_path / "runs" / "conformance" / "ver-x" / RUN_ID
    root.mkdir(parents=True)
    store.runs.create(
        RUN_ID, "ver-x", "2026-09-21T00:00:00+00:00", str(root), str(root / "manifest.yaml"),
        {"kind": "conformance"}, {}, [{"name": "conformance", "key": f"{RUN_ID}-s1-conformance",
                                      "configuration": spec.configuration,
                                      "configuration_hash": "h"}],
        kind="conformance",
    )  # fmt: skip
    return run_arm(runtime, store, RUN_ID, "conformance", spec, root)


def test_the_environment_keeps_its_network_for_the_grade_after_the_system_stops(
    tmp_path, store
):
    # The system is stopped before the grade signal. A grader that calls its model provider
    # needs the network then; without it the stub's grade is 0, with the judge's error.
    runtime = StubRuntime(IMAGES)
    assert one_arm_run(store, tmp_path, arm_spec(), runtime) == "completed"
    graded = next(r for r in store.runs.log_rows(RUN_ID, "conformance") if r.event == "graded")
    grade = next(r for r in store.query.records(RUN_ID, "conformance", "environment", "terminal")
                 if r.seq == graded.details["seq"])  # fmt: skip
    assert grade.payload["score"] == 0.9302


def test_an_arm_with_the_probes_writes_one_probe_row_each_with_the_stubs_outputs(
    tmp_path, store
):
    runtime = StubRuntime(IMAGES)
    assert one_arm_run(store, tmp_path, arm_spec(probes=PROBES), runtime) == "completed"
    rows = [r for r in store.runs.log_rows(RUN_ID, "conformance") if r.event == "probe"]
    names = names_of(store, "conformance")
    system, env = names["system"], names["environment"]
    assert [
        (r.details["name"], r.details["writer"], r.details["container"], r.details["output"])
        for r in rows
    ] == [
        ("config_file", "system", system, "root 444"),
        ("control_route", "system", system, 404),
        ("agent_home", "system", system, "agent"),
        ("agent_home", "environment", env, "agent"),
    ]
    # After both are ready, before the submission.
    events = [r.event for r in store.runs.log_rows(RUN_ID, "conformance")]
    assert max(i for i, e in enumerate(events) if e == "ready") < events.index("probe")
    assert events.index("probe") < events.index("submit") < events.index("submitted")
    submit = next(r for r in store.runs.log_rows(RUN_ID, "conformance") if r.event == "submit")
    assert submit.details["status"] == 201
    assert submit.details["receipt"]["submission_id"] == "submission-001"
    exec_calls = [c for c in runtime.calls if c[0] == "exec_run"]
    assert exec_calls == [
        ("exec_run", system, ["stat", "-c", "%U %a", "/etc/system/config.json"]),
        ("exec_run", system, ["stat", "-c", "%U", "/home/agent"]),
        ("exec_run", env, ["stat", "-c", "%U", "/home/agent"]),
    ]


def test_a_probe_whose_command_fails_leaves_an_empty_output_and_the_error(tmp_path, store):
    runtime = StubRuntime(IMAGES, modes={"conformance": "no-agent-home"})
    assert one_arm_run(store, tmp_path, arm_spec(probes=PROBES), runtime) == "completed"
    rows = [r for r in store.runs.log_rows(RUN_ID, "conformance") if r.event == "probe"]
    [home] = [r for r in rows if r.details["name"] == "agent_home"
              and r.details["writer"] == "system"]  # fmt: skip
    assert home.details["output"] == "" and "No such file" in home.details["error"]


def test_the_probe_modes_play_an_open_file_and_an_open_route(tmp_path, store):
    probes = PROBES[:2]
    runtime = StubRuntime(IMAGES, modes={"conformance": "config-open"})
    one_arm_run(store, tmp_path, arm_spec(probes=probes), runtime)
    rows = [r for r in store.runs.log_rows(RUN_ID, "conformance") if r.event == "probe"]
    assert [r.details["output"] for r in rows] == ["agent 644", 404]
    other = "run-20260918T000001Z-00000000"
    root = tmp_path / "runs" / other
    root.mkdir(parents=True)
    store.runs.create(other, "ver-y", "t", str(root), "m", {}, {}, [
        {"name": "conformance", "key": f"{other}-conformance", "configuration": {},
         "configuration_hash": "h"}], kind="conformance")  # fmt: skip
    runtime = StubRuntime(IMAGES, modes={"conformance": "control-open"})
    run_arm(runtime, store, other, "conformance", arm_spec(probes=probes), root)
    rows = [r for r in store.runs.log_rows(other, "conformance") if r.event == "probe"]
    assert [r.details["output"] for r in rows] == ["root 444", 200]


# The logins


def test_the_logins_are_handed_between_create_and_start_and_logged_by_name(
    experiment_factory, tmp_path, store
):
    run(experiment_factory(arms={"control": example_configuration()}), tmp_path, store)
    log = store.runs.log_rows(RUN_ID, "control")
    names = names_of(store, "control")
    system, env = names["system"], names["environment"]
    steps = [(r.event, r.details.get("container"), r.details.get("name")) for r in log
             if r.event in ("created", "login_handed", "started")]  # fmt: skip
    assert steps == [
        ("created", system, None),
        ("login_handed", system, "codex"),
        ("login_handed", system, "claude"),
        ("started", system, None),
        ("created", env, None),
        ("login_handed", env, "codex"),
        ("login_handed", env, "claude"),
        ("started", env, None),
    ]
    handed = [r for r in log if r.event == "login_handed"]
    assert handed[0].details == {"container": system, "name": "codex",
                                 "target": "/home/agent/.codex"}  # fmt: skip
    assert handed[1].details["target"] == "/home/agent/.claude"
    assert "secret" not in json.dumps([r.details for r in log])


def test_a_computer_with_no_login_hands_none_and_the_run_still_starts(
    experiment_factory, empty_home, tmp_path, store
):
    manifest = experiment_factory(arms={"control": example_configuration()})
    result, runtime = run(manifest, tmp_path, store)
    assert result.run.status == "completed"
    assert not any(c[0] == "cp" for c in runtime.calls)
    containers = {c.writer: c for c in store.runs.containers(RUN_ID, "control")}
    assert containers["system"].logins == [] and containers["environment"].logins == []
    assert not any(r.event == "login_handed" for r in store.runs.log_rows(RUN_ID))


def test_a_computer_with_one_login_hands_that_one(experiment_factory, home, tmp_path, store):
    (home / ".codex/auth.json").unlink()
    manifest = experiment_factory(arms={"control": example_configuration()})
    result, runtime = run(manifest, tmp_path, store)
    assert result.run.status == "completed"
    assert [c[1] for c in runtime.calls if c[0] == "cp"] == [".claude", ".claude"]
    [row] = [c for c in store.runs.containers(RUN_ID, "control") if c.writer == "system"]
    assert row.logins == ["claude"]


def test_an_arm_with_no_login_makes_no_cp_call(tmp_path, store):
    runtime = StubRuntime(IMAGES)
    assert one_arm_run(store, tmp_path, arm_spec(logins=()), runtime) == "completed"
    assert not any(c[0] == "cp" for c in runtime.calls)
    assert [c.logins for c in store.runs.containers(RUN_ID)] == [[], []]
    assert not any(r.event == "login_handed" for r in store.runs.log_rows(RUN_ID))


def test_a_copy_that_fails_is_the_failure_of_the_step_logins(
    experiment_factory, home, tmp_path, store
):
    from telos_experiments.docker import DockerError

    class RefusingRuntime(StubRuntime):
        def cp(self, source, name, target):
            raise DockerError("docker cp: the stub refused the copy")

    manifest = experiment_factory(arms={"control": example_configuration()})
    result, _ = run(manifest, tmp_path, store, RefusingRuntime(IMAGES))
    row = arm_row(result, "control")
    assert row.status == "failed"
    assert [f["step"] for f in row.failures][0] == "logins"
    system = names_of(store, "control")["system"]
    assert f"codex into {system}" in row.failures[0]["message"]


def test_a_start_row_the_store_does_not_hold_is_refused_before_anything(
    experiment_factory, tmp_path, store
):
    manifest = experiment_factory()
    runtime = StubRuntime(IMAGES)
    with pytest.raises(ValueError, match="no start row ctl-none"):
        run_experiment(manifest, tmp_path / "runs", control_id="ctl-none", run_id=RUN_ID,
                       runtime=runtime, store=store)  # fmt: skip
    assert runtime.calls == [] and store.runs.runs() == []
    # A row that was acted on is not acted twice.
    row = control.start(store, manifest, "test")
    run_experiment(manifest, tmp_path / "runs", control_id=row.id, run_id=RUN_ID,
                   runtime=runtime, store=store)  # fmt: skip
    with pytest.raises(ValueError, match="was acted on"):
        run_experiment(manifest, tmp_path / "runs", control_id=row.id, runtime=runtime,
                       store=store)  # fmt: skip


# The verdict function


def entry(arm: str, score: float | None, status: str = "completed") -> dict:
    return {"arm": arm, "status": status, "score": score}


def test_verdict_supported_at_the_first_threshold():
    result = contrast(RULE, entry("control", 0.5), entry("test", 0.6))
    assert result == {"arm": "test", "difference": pytest.approx(0.10), "verdict": "supported"}
    assert verdict(RULE, 0.25, []) == "supported"


def test_verdict_not_supported_at_the_second_threshold():
    assert contrast(RULE, entry("control", 0.5), entry("test", 0.5))["verdict"] == "not_supported"
    assert verdict(RULE, -0.3, []) == "not_supported"


def test_verdict_inconclusive_between_the_thresholds():
    result = contrast(RULE, entry("control", 0.50), entry("test", 0.55))
    assert result["difference"] == pytest.approx(0.05) and result["verdict"] == "inconclusive"
    assert verdict(RULE, 0.0999, []) == "inconclusive"


def test_verdict_invalid_when_an_arm_failed():
    result = contrast(RULE, entry("control", None, status="failed"), entry("test", 0.9))
    assert result["difference"] is None and result["verdict"] == "invalid"
    assert verdict(RULE, 0.4, [entry("control", 0.5, "failed"), entry("test", 0.9)]) == "invalid"


# The manifest


def test_two_arms_that_differ_in_two_slots_are_refused_under_a_slot_variable(
    experiment_factory, tmp_path, store
):
    control = example_configuration()
    test = with_slot(with_slot(control, "truth_derivation", "full"), "selection", "wide")
    assert_refused(experiment_factory, tmp_path, store, "2 slots, not 1",
                   arms={"control": control, "test": test}, variable="slot")  # fmt: skip


def test_two_arms_with_the_same_slots_are_refused_under_a_slot_variable(
    experiment_factory, tmp_path, store
):
    control = example_configuration()
    assert_refused(experiment_factory, tmp_path, store, "0 slots, not 1",
                   arms={"a": control, "b": control}, variable="slot")  # fmt: skip


def test_arms_that_differ_outside_the_slots_are_refused(experiment_factory, tmp_path, store):
    control = example_configuration()
    for field, change in (
        ("controls", lambda a: a["controls"].update(reasoning_effort="high")),
        ("limits", lambda a: a["limits"].update(time_limit_s=1)),
        ("start_state", lambda a: a.update(start_state="snapshot-1")),
        ("model", lambda a: a["model"].update(endpoint="http://other.invalid")),
    ):
        test = with_slot(control, "truth_derivation", "full")
        change(test)
        arms = {"control": control, "test": test}
        assert_refused(experiment_factory, tmp_path, store, f"test.{field} differs", arms=arms)


def test_a_model_id_that_differs_from_the_control_is_refused(experiment_factory, tmp_path, store):
    control = example_configuration()
    control["model"]["id"] = "another-model"
    assert_refused(experiment_factory, tmp_path, store, "model.id", arms={"control": control})


def test_three_arms_that_differ_in_the_same_slot_are_accepted(experiment_factory, tmp_path, store):
    control = example_configuration()
    arms = {
        "control": control,
        "b": with_slot(control, "selection", "null_form", {"token_budget": 4000}),
        "c": with_slot(control, "selection", "wide", {"token_budget": 2000}),
    }
    result, _ = run(experiment_factory(arms=arms, seed=7), tmp_path, store)
    assert result.run.status == "completed"
    assert [(r.name, r.position) for r in result.arms] == [("control", 0), ("b", 1), ("c", 2)]
    assert result.summary["stages"][0]["independent_variable"]["slot"] == "selection"
    assert [c["arm"] for c in result.summary["stages"][0]["contrasts"]] == ["b", "c"]
    assert result.summary["stages"][0]["winning_arm"] == "b"  # equal scores keep arm order
    assert result.run.identity["seed"] == 7


def test_highest_scoring_arm_sets_the_saved_verdict(experiment_factory, tmp_path, store):
    control = example_configuration()
    arms = {
        "control": control,
        "b": with_slot(control, "selection", "null_form", {"token_budget": 4000}),
        "c": with_slot(control, "selection", "wide", {"token_budget": 2000}),
    }
    runtime = StubRuntime(IMAGES, scores={"control": 0.52, "b": 0.52, "c": 0.59})
    result, _ = run(experiment_factory(arms=arms), tmp_path, store, runtime)
    stage = result.summary["stages"][0]
    assert result.summary["summary_schema_version"] == 3
    assert stage["winning_arm"] == "c"
    assert stage["contrasts"] == [
        {"arm": "b", "difference": 0.0, "verdict": "not_supported"},
        {"arm": "c", "difference": 0.07, "verdict": "inconclusive"},
    ]
    assert result.run.verdict == "inconclusive"


def test_an_experiment_id_that_differs_from_the_directory_is_refused(
    experiment_factory, tmp_path, store
):
    assert_refused(experiment_factory, tmp_path, store, "directory name", directory="E002")
    assert_refused(experiment_factory, tmp_path, store, "experiment_id", experiment_id="-bad",
                   directory="-bad")  # fmt: skip


def test_a_card_with_a_missing_field_is_refused(experiment_factory, tmp_path, store):
    card = {key: value for key, value in CARD.items() if key != "falsifier"}
    assert_refused(experiment_factory, tmp_path, store, "falsifier", card=card)


def test_the_thresholds_are_checked(experiment_factory, tmp_path, store):
    rule = {**RULE, "supported_if_difference_at_least": 0.0}
    assert_refused(experiment_factory, tmp_path, store, "greater than", rule=rule)
    assert_refused(
        experiment_factory, tmp_path, store, "metric", rule={**RULE, "metric": "elapsed_s"}
    )


def test_a_manifest_with_a_login_directory_is_refused_as_an_unknown_field(
    experiment_factory, tmp_path, store
):
    assert_refused(experiment_factory, tmp_path, store, "codex_home",
                   extra={"codex_home": "~/.codex"})  # fmt: skip


def test_the_runtime_double_has_no_method_the_real_runtime_lacks():
    # The tests inject the double for `docker`. A call the double answers and the real
    # runtime cannot is a live failure the tests would not see.
    from telos_experiments.docker import DockerRuntime

    def methods(cls) -> set[str]:
        return {
            name for name in dir(cls) if not name.startswith("_") and callable(getattr(cls, name))
        }

    assert methods(StubRuntime) - methods(DockerRuntime) == set()


def test_the_environment_container_mounts_the_workspace_read_only_at_the_system_host_path(
    experiment_factory, tmp_path, home, store
):
    manifest = experiment_factory(arms={"control": example_configuration()})
    result, runtime = run(manifest, tmp_path, store)
    assert result.run.status == "completed"
    names = names_of(store, "control")
    system = runtime.containers[names["system"]]
    environment = runtime.containers[names["environment"]]
    # One directory, two mounts: the system's read-write, the environment's read-only.
    host = result.path / "stages" / "001" / "arms" / "control" / "workspace"
    assert system["mounts"][host] == "/workspace" and system["read_only"] == []
    assert environment["mounts"][host] == "/workspace"
    assert environment["read_only"] == ["/workspace"]
    assert set(environment["mounts"].values()) == {"/workspace"}


def test_the_container_rows_name_the_one_workspace_mount_and_no_telemetry_mount(
    experiment_factory, tmp_path, home, store
):
    manifest = experiment_factory(arms={"control": example_configuration()})
    result, _ = run(manifest, tmp_path, store)
    rows = {c.writer: c for c in store.runs.containers(RUN_ID, "control")}
    host = str(result.path / "stages" / "001" / "arms" / "control" / "workspace")
    assert rows["environment"].mounts == {host: "/workspace"}
    assert rows["system"].mounts == {host: "/workspace"}


def test_the_harness_knows_no_slot_and_mounts_no_socket():
    found = subprocess.run(
        ["git", "grep", "--untracked", "-l", "-E",
         "truth_derivation|decide_next_work|context_shape|null_form|word-on-page", "--", "src"],
        cwd=ROOT, capture_output=True, text=True,
    )  # fmt: skip
    assert found.stdout == ""
    found = subprocess.run(
        ["git", "grep", "--untracked", "-n", "-E", "docker.sock|--privileged", "--", "src"],
        cwd=ROOT, capture_output=True, text=True,
    )  # fmt: skip
    assert found.stdout == ""


# The command


def test_cli_experiment_command_writes_the_start_row_as_terminal(
    experiment_factory, tmp_path, capsys, monkeypatch
):
    import telos_experiments.experiment as experiment_module

    monkeypatch.setattr(experiment_module, "DockerRuntime", lambda: StubRuntime(IMAGES))
    manifest = experiment_factory()
    db = tmp_path / "tracking.db"
    argv = ["experiment", str(manifest), "--output-root", str(tmp_path / "runs"), "--db", str(db)]
    assert main(argv) == 0
    run_id, path = capsys.readouterr().out.splitlines()[0].split()
    assert Path(path).parent == (tmp_path / "runs/experiments/E001").resolve()
    assert run_id.startswith("run-") and Path(path).name == run_id
    store = TrackingStore(db)
    assert load_experiment(store, run_id).run.status == "completed"
    [row] = store.controls.rows(run_id)
    assert row.command == "start" and row.requested_by == "terminal"
    assert row.outcome == {"status": "started"}


def test_cli_experiment_command_acts_on_the_start_row_it_is_given(
    experiment_factory, tmp_path, capsys, monkeypatch
):
    import telos_experiments.experiment as experiment_module

    monkeypatch.setattr(experiment_module, "DockerRuntime", lambda: StubRuntime(IMAGES))
    manifest = experiment_factory()
    db = tmp_path / "tracking.db"
    row = control.start(TrackingStore(db), manifest, "observer")
    argv = ["experiment", str(manifest), "--output-root", str(tmp_path / "runs"), "--db", str(db),
            "--control", row.id]  # fmt: skip
    assert main(argv) == 0
    run_id, _ = capsys.readouterr().out.splitlines()[0].split()
    store = TrackingStore(db)
    acted = store.controls.row(row.id)
    assert acted.run_id == run_id and acted.requested_by == "observer"
    assert [r.id for r in store.controls.rows(run_id)] == [row.id]
    # An id the store does not hold is an error, exit 2, before anything.
    assert main([*argv[:-1], "ctl-none"]) == 2
    assert "no start row ctl-none" in capsys.readouterr().err


def test_cli_rejects_an_invalid_experiment_manifest(experiment_factory, tmp_path, capsys):
    manifest = experiment_factory(directory="E009")
    db = tmp_path / "tracking.db"
    argv = ["experiment", str(manifest), "--output-root", str(tmp_path / "runs"), "--db", str(db)]
    assert main(argv) == 2
    assert "directory name" in capsys.readouterr().err
    assert not (tmp_path / "runs").exists()
    assert TrackingStore(db).controls.rows(experiment_id="E009") == []


# The series: `repeats` runs of one manifest, judged over the means


def test_a_series_runs_the_manifest_repeats_times_and_judges_the_means(
    experiment_factory, tmp_path, store, monkeypatch
):
    from telos_experiments.experiment import run_series, series, series_of

    manifest = experiment_factory(repeats=2)
    runtime = StubRuntime(IMAGES, scores={"control": 0.5, "test": 0.7})
    row = control.start(store, manifest, "test")
    runs = run_series(manifest, tmp_path / "runs", control_id=row.id, runtime=runtime,
                      store=store)  # fmt: skip
    assert [run.run.status for run in runs] == ["completed", "completed"]
    assert len({run.run.id for run in runs}) == 2
    # The first run acted on the terminal's row; the second wrote its own, as the runner.
    starts = [r for r in store.controls.rows(experiment_id="E001") if r.command == "start"]
    assert [(r.requested_by, r.run_id) for r in starts] == [
        ("test", runs[0].run.id), ("runner", runs[1].run.id)
    ]
    judged = series(runs[0].run.manifest, [(run.run, run.arms) for run in runs])
    [stage] = judged["stages"]
    assert judged["repeats"] == 2 and judged["run_ids"] == [run.run.id for run in runs]
    assert [(arm["arm"], arm["n"], arm["mean"]) for arm in stage["arms"]] == [
        ("control", 2, 0.5), ("test", 2, 0.7)
    ]
    assert stage["contrasts"] == [{"arm": "test", "difference": 0.2, "verdict": "supported"}]
    assert judged["verdict"] == "supported"
    # The store gives the same series for either run of the identity group.
    assert series_of(store, "E001", runs[1].run.id) == judged


def test_a_series_is_incomplete_until_each_arm_has_repeats_scores(
    experiment_factory, tmp_path, store
):
    from telos_experiments.experiment import series_of

    manifest = experiment_factory(repeats=3)
    result, _ = run(manifest, tmp_path, store)
    judged = series_of(store, "E001", RUN_ID)
    [stage] = judged["stages"]
    assert [arm["n"] for arm in stage["arms"]] == [1, 1]
    assert stage["contrasts"][0]["verdict"] == "incomplete" == judged["verdict"]


def test_a_run_of_another_identity_is_not_in_the_series(experiment_factory, tmp_path, store):
    from telos_experiments.experiment import series_of

    first = experiment_factory(repeats=1)
    run(first, tmp_path, store)
    second = experiment_factory(repeats=1, seed=2)
    run(second, tmp_path, store, run_id="run-20260918T000001Z-abcdef13")
    judged = series_of(store, "E001", RUN_ID)
    assert judged["run_ids"] == [RUN_ID] and judged["runs"] == 1


def test_a_stopped_run_ends_the_series(experiment_factory, tmp_path, store):
    from telos_experiments.experiment import run_series

    manifest = experiment_factory(repeats=3)

    def stop_the_running_run():
        client = TrackingStore(store.path)
        try:
            [running] = [r for r in client.runs.runs("E001") if r.status == "running"]
            control.stop(client, running.id, "experiment", "test")
        finally:
            client.close()

    runtime = StubRuntime(IMAGES, on_submit=stop_the_running_run)
    row = control.start(store, manifest, "test")
    runs = run_series(manifest, tmp_path / "runs", control_id=row.id, runtime=runtime,
                      store=store)  # fmt: skip
    assert [run.run.status for run in runs] == ["stopped"]
    assert len(store.runs.runs("E001")) == 1


def test_the_experiment_command_runs_the_series_and_prints_its_judgment(
    experiment_factory, tmp_path, store, monkeypatch, capsys
):
    import telos_experiments.experiment as experiment_module

    runtime = StubRuntime(IMAGES, scores={"control": 0.5, "test": 0.55})
    monkeypatch.setattr(experiment_module, "DockerRuntime", lambda: runtime)
    manifest = experiment_factory(repeats=2)
    argv = ["experiment", str(manifest), "--output-root", str(tmp_path / "runs"),
            "--db", str(store.path)]  # fmt: skip
    assert main(argv) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 3 and all(line.startswith("run-") for line in lines[:2])
    assert lines[2] == ("stage 1 stage-1: control 0.5 (n=2), test 0.55 (n=2); "
                        "test minus control = 0.05 inconclusive")


# The variable: what the manifest says differs, checked against the arms


def test_a_configuration_variable_takes_arms_that_differ_in_many_slots(
    experiment_factory, tmp_path, store
):
    control_arm = example_configuration()
    standard = with_slot(with_slot(control_arm, "truth_derivation", "full"), "interpret", "full")
    manifest = experiment_factory(arms={"control": control_arm, "standard": standard},
                                  variable="configuration")  # fmt: skip
    result, _ = run(manifest, tmp_path, store)
    assert result.run.status == "completed"
    variable = result.summary["stages"][0]["independent_variable"]
    assert variable["kind"] == "configuration" and variable["slot"] is None
    assert set(variable["by_arm"]) == {"control", "standard"}
    assert variable["by_arm"]["control"] != variable["by_arm"]["standard"]
    assert result.summary["verdict"] == "not_supported"


def test_a_none_variable_takes_identical_arms(experiment_factory, tmp_path, store):
    control_arm = example_configuration()
    manifest = experiment_factory(arms={"a": control_arm, "b": control_arm}, variable="none")
    result, _ = run(manifest, tmp_path, store)
    assert result.run.status == "completed"
    assert result.summary["stages"][0]["independent_variable"] == {
        "kind": "none", "slot": None, "by_arm": {}
    }
    assert result.summary["stages"][0]["contrasts"] == [
        {"arm": "b", "difference": 0.0, "verdict": "not_supported"}
    ]


def test_arms_that_do_not_fit_their_variable_are_refused(experiment_factory, tmp_path, store):
    control_arm = example_configuration()
    two = with_slot(with_slot(control_arm, "truth_derivation", "full"), "interpret", "full")
    assert_refused(experiment_factory, tmp_path, store, "variable is slot, but arm 'test' "
                   "differs from arm 'control' in 2 slots, not 1",
                   arms={"control": control_arm, "test": two}, variable="slot")  # fmt: skip
    assert_refused(experiment_factory, tmp_path, store, "variable is configuration, but arm "
                   "'test' has the same slots as arm 'control'",
                   arms={"control": control_arm, "test": control_arm},
                   variable="configuration")  # fmt: skip
    assert_refused(experiment_factory, tmp_path, store, "variable is none, but arm 'test' "
                   "differs from arm 'control' in",
                   arms={"control": control_arm,
                         "test": with_slot(control_arm, "truth_derivation", "full")},
                   variable="none")  # fmt: skip
    assert_refused(experiment_factory, tmp_path, store, "repeats", repeats=0)
