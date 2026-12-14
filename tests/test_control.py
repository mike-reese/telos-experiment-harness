"""The control module: a command is a row in the store. Each test opens a real store on
`tmp_path`; the manifest comes from `experiment_factory` of `conftest.py`. The running run
comes from the store's own `runs.create`; no runner acts here."""

import pytest
from conftest import commit_files, git
from telos_contracts import CONTRACT_VERSION

from telos_experiments import control, inventory
from telos_experiments.tracking import TrackingStore

RUN_ID = "run-20260920T000000Z-abcdef12"


@pytest.fixture
def store(tmp_path) -> TrackingStore:
    return TrackingStore(tmp_path / "tracking.db")


def running_run(store: TrackingStore, run_id: str = RUN_ID) -> None:
    """A run row in progress, as the runner writes it before its first arm."""
    store.runs.create(
        run_id, "E001", "2026-09-20T00:00:00+00:00", "root", "manifest.yaml",
        {"kind": "experiment", "arms": {"control": {}}}, {"seed": 1},
        [{"name": "control", "key": f"{run_id}-control", "configuration": {},
          "configuration_hash": "h"}],
    )  # fmt: skip


def test_start_writes_a_row_with_the_experiment_id_and_no_run_id(experiment_factory, store):
    manifest = experiment_factory()
    row = control.start(store, manifest, "test")
    assert row.id.startswith("ctl-") and row.command == "start" and row.scope is None
    assert row.experiment_id == "E001"
    assert row.manifest_path == str(manifest.resolve())
    assert row.run_id is None and row.arm is None
    assert row.requested_by == "test" and row.requested_at
    assert row.acted_at is None and row.outcome is None
    assert store.controls.unacted(experiment_id="E001", command="start") == [row]


def test_start_on_a_manifest_that_does_not_validate_writes_nothing(experiment_factory, store):
    manifest = experiment_factory(directory="E009")  # the id E001 is not the directory name
    with pytest.raises(control.ControlError, match="directory name"):
        control.start(store, manifest, "test")
    assert store.controls.rows(experiment_id="E001") == []
    assert store.controls.rows(experiment_id="E009") == []


def test_stop_on_a_running_run_writes_a_row_with_the_scope(store):
    running_run(store)
    row = control.stop(store, RUN_ID, "arm", "test", "control")
    assert row.command == "stop" and row.scope == "arm" and row.run_id == RUN_ID
    assert row.experiment_id == "E001" and row.manifest_path is None and row.arm == "control"
    assert row.requested_by == "test" and row.acted_at is None
    assert store.controls.unacted(RUN_ID, command="stop") == [row]
    experiment = control.stop(store, RUN_ID, "experiment", "test")
    assert experiment.scope == "experiment"
    assert [r.id for r in store.controls.unacted(RUN_ID)] == [row.id, experiment.id]


def test_stop_on_a_run_that_is_not_running_is_refused_and_writes_nothing(store):
    running_run(store)
    store.runs.finish(RUN_ID, "completed", None, None, [], "t9")
    with pytest.raises(control.ControlError, match="completed, not running"):
        control.stop(store, RUN_ID, "experiment", "test")
    assert store.controls.rows(RUN_ID) == []


def test_stop_on_an_unknown_run_is_refused(store):
    with pytest.raises(control.ControlError, match="no run run-none"):
        control.stop(store, "run-none", "experiment", "test")
    assert store.controls.rows(experiment_id="E001") == []


def test_stop_with_a_scope_that_is_not_one_of_the_two_is_refused(store):
    running_run(store)
    with pytest.raises(control.ControlError, match="scope"):
        control.stop(store, RUN_ID, "run", "test")
    assert store.controls.rows(RUN_ID) == []


# The build command


def passed_version(
    store: TrackingStore, name: str, commit: str, version_id: str,
    contract_version: str = CONTRACT_VERSION,
) -> None:
    """A passed version row of the pair, as the build process leaves one; its catalog names the
    contract version it was built for."""
    store.inventory.version(
        {"id": version_id, "repository": name, "commit": commit, "tag": f"{name}:{commit}",
         "image_id": "sha256:1", "catalog": {"contract_version": contract_version},
         "passed": True, "checks": [], "log": "",
         "contract_version": "0.9.0", "control_id": "ctl-x", "counterpart": None,
         "conformance_run_id": None, "built_at": "t1"}
    )  # fmt: skip


@pytest.fixture
def registered(store, repository_factory) -> dict:
    """`telos-core` (a system) and `stub-environment` (an environment, one passed version)."""
    core = repository_factory("telos-core")
    stub = repository_factory("stub-environment")
    inventory.register(store, "system", "telos-core", core, "test")
    inventory.register(store, "environment", "stub-environment", stub, "test")
    stub_commit = git(stub, "rev-parse", "HEAD")
    passed_version(store, "stub-environment", stub_commit, "ver-stub")
    return {"core": core, "stub": stub, "stub_commit": stub_commit}


def test_build_writes_a_row_with_the_resolved_hash_and_the_stub_as_the_counterpart(
    store, registered
):
    head = git(registered["core"], "rev-parse", "HEAD")
    row = control.build(store, "telos-core", "HEAD", "test")
    assert row.command == "build" and row.scope is None and row.experiment_id is None
    assert (row.repository, row.commit) == ("telos-core", head)
    assert (row.counterpart_repository, row.counterpart_commit) == (
        "stub-environment", registered["stub_commit"],
    )  # fmt: skip
    assert row.time_limit_s == 120.0 and row.run_id is None and row.manifest_path is None
    assert row.acted_at is None and row.outcome is None
    assert store.controls.unacted(command="build") == [row]


def test_build_with_no_passed_stub_and_no_counterpart_is_refused_and_names_the_stubs(
    store, repository_factory
):
    inventory.register(store, "system", "telos-core", repository_factory("telos-core"), "test")
    with pytest.raises(control.ControlError, match="build the stubs first") as error:
        control.build(store, "telos-core", "HEAD", "test")
    assert "stub-system HEAD --counterpart stub-environment:HEAD" in str(error.value)
    assert store.controls.unacted(command="build") == []


def test_a_stub_built_for_an_older_contract_is_no_counterpart(store, repository_factory):
    inventory.register(store, "system", "telos-core", repository_factory("telos-core"), "test")
    stub = repository_factory("stub-environment")
    inventory.register(store, "environment", "stub-environment", stub, "test")
    passed_version(store, "stub-environment", git(stub, "rev-parse", "HEAD"), "ver-old", "0.13.0")
    with pytest.raises(control.ControlError, match="build the stubs first"):
        control.build(store, "telos-core", "HEAD", "test")


def test_build_with_a_counterpart_that_has_no_version_writes_a_row_with_that_pair(
    store, registered, repository_factory
):
    puzzle = repository_factory("telos-sim-puzzle")
    inventory.register(store, "environment", "telos-sim-puzzle", puzzle, "test")
    row = control.build(
        store, "telos-core", "HEAD", "test", counterpart="telos-sim-puzzle:main", time_limit_s=300
    )
    assert row.counterpart_repository == "telos-sim-puzzle"
    assert row.counterpart_commit == git(puzzle, "rev-parse", "main")
    assert row.time_limit_s == 300.0


def test_build_with_a_counterpart_of_the_same_kind_is_refused(
    store, registered, repository_factory
):
    inventory.register(store, "system", "other", repository_factory("other"), "test")
    with pytest.raises(control.ControlError, match="must be an environment"):
        control.build(store, "telos-core", "HEAD", "test", counterpart="other:HEAD")
    with pytest.raises(control.ControlError, match="<name>:<ref>"):
        control.build(store, "telos-core", "HEAD", "test", counterpart="other")
    assert store.controls.unacted(command="build") == []


def test_build_on_an_unknown_name_or_an_unknown_ref_is_refused(store, registered):
    with pytest.raises(control.ControlError, match="no repository 'nothing'"):
        control.build(store, "nothing", "HEAD", "test")
    with pytest.raises(control.ControlError, match="no commit 'v9'"):
        control.build(store, "telos-core", "v9", "test")
    with pytest.raises(control.ControlError, match="no repository 'nothing'"):
        control.build(store, "telos-core", "HEAD", "test", counterpart="nothing:HEAD")
    assert store.controls.unacted(command="build") == []


def test_a_second_build_of_the_same_pair_is_refused_while_the_first_is_unacted(store, registered):
    first = control.build(store, "telos-core", "HEAD", "test")
    with pytest.raises(control.ControlError, match="in progress"):
        control.build(store, "telos-core", "main", "test")
    other = commit_files(registered["core"], {"x": "x\n"}, "second")
    assert control.build(store, "telos-core", other, "test").commit == other
    store.controls.act(first.id, "t2", outcome={"version": "ver-1", "passed": False})
    second = control.build(store, "telos-core", first.commit, "test")
    assert second.id != first.id and second.commit == first.commit
