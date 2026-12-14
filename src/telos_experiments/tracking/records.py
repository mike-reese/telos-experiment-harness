"""The typed rows of the tracking store, one model per table. Each row reads as it was stored."""

from typing import Any

from pydantic import BaseModel, ConfigDict


class Row(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RunRow(Row):
    id: str
    experiment_id: str
    kind: str  # experiment, conformance
    status: str
    verdict: str | None
    started_at: str
    finished_at: str | None
    artifact_root: str
    source_manifest_path: str
    manifest: dict
    identity: dict
    summary: dict | None
    failures: list
    schema_version: int


class ArmRow(Row):
    run_id: str
    stage: int
    name: str
    position: int
    key: str
    status: str
    score: float | None
    configuration: dict
    configuration_hash: str
    started_at: str | None
    finished_at: str | None
    failures: list


class ContainerRow(Row):
    run_id: str
    stage: int
    arm: str
    writer: str
    name: str
    image: str
    image_id: str | None
    network: str
    variables: dict
    mounts: dict
    exit_code: int | None
    stopped_by_harness: bool
    logins: list[str]  # the names of the logins handed, never their content


class HarnessLogRow(Row):
    run_id: str
    stage: int | None
    arm: str | None
    seq: int
    time: str
    event: str
    details: dict


class RecordRow(Row):
    run_id: str
    stage: int
    arm: str
    writer: str
    seq: int
    time: str
    event: str
    payload: Any


class MeasurementRow(Row):
    run_id: str
    stage: int
    arm: str
    writer: str
    name: str
    value: float
    of: float | None
    seq: int
    time: str


class TerminalRow(Row):
    run_id: str
    stage: int
    arm: str
    writer: str
    seq: int
    time: str
    status: str
    completed: bool | None
    score: float | None
    detail: Any


class ControlRow(Row):
    """One command a person gave: the request, and the record of the process that acted on it.

    `start` and `stop` name an experiment or a run; `build` names a repository, a commit, and
    the counterpart of its conformance episode.
    """

    id: str
    command: str
    scope: str | None
    experiment_id: str | None
    manifest_path: str | None
    run_id: str | None
    arm: str | None
    stage: int | None
    repository: str | None
    commit: str | None
    counterpart_repository: str | None
    counterpart_commit: str | None
    time_limit_s: float | None
    requested_by: str
    requested_at: str
    acted_at: str | None
    outcome: dict | None


class RepositoryRow(Row):
    """One registered checkout: the name is the key and the image name."""

    name: str
    kind: str
    checkout: str
    registered_by: str
    registered_at: str


class VersionRow(Row):
    """One build attempt of one commit of one repository. Append-only."""

    id: str
    repository: str
    commit: str
    tag: str
    image_id: str | None
    catalog: dict | None
    passed: bool
    checks: list | None
    log: str
    contract_version: str
    control_id: str
    counterpart: str | None
    conformance_run_id: str | None
    built_at: str


# The columns of each table that hold JSON text.
JSON_COLUMNS = {
    "runs": ("manifest", "identity", "summary", "failures"),
    "arms": ("configuration", "failures"),
    "containers": ("variables", "mounts", "logins"),
    "harness_log": ("details",),
    "records": ("payload",),
    "measurements": (),
    "terminals": ("detail",),
    "controls": ("outcome",),
    "repositories": (),
    "versions": ("catalog", "checks"),
}
BOOL_COLUMNS = {
    "containers": ("stopped_by_harness",),
    "terminals": ("completed",),
    "versions": ("passed",),
}
MODELS = {
    "runs": RunRow,
    "arms": ArmRow,
    "containers": ContainerRow,
    "harness_log": HarnessLogRow,
    "records": RecordRow,
    "measurements": MeasurementRow,
    "terminals": TerminalRow,
    "controls": ControlRow,
    "repositories": RepositoryRow,
    "versions": VersionRow,
}
