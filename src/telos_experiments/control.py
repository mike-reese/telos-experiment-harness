"""The control plane: the commands a person gives, as rows of the store.

Three commands: start a run from a manifest, stop a run at experiment or arm scope, and build
one version of one repository. A client, the terminal command or the observer, calls `start`,
`stop`, or `build`. Each writes one row in `controls` and returns it. None touches a process or
Docker. A process acts on the row and fills `acted_at` and `outcome` in it: the runner
(`telos-experiment experiment`) for `start` and `stop`, the build process (`telos-experiment
build --control <id>`) for `build`. An unacted row next to a run still `running`, or an unacted
`build` row, is what a dead process looks like: a record a reader can see.

`start` refuses a manifest that does not validate, before any row exists. `stop` refuses a run
the store does not hold, or one whose status is not `running`. `build` refuses an unknown
repository, a ref the checkout does not hold, a build of the same pair still unacted, or no
counterpart. None knows whether a process is alive; `acted_at` says that later.
"""

import uuid
from datetime import datetime, timezone
from pathlib import Path

from telos_contracts import CONTRACT_VERSION

from . import checkout, inventory
from .experiment_manifest import load_experiment_manifest
from .tracking import ControlRow, TrackingStore
from .validation import ExperimentValidationError

COMMANDS = ("start", "stop", "build")
SCOPES = ("experiment", "arm")
DEFAULT_TIME_LIMIT_S = 120.0
# The columns of a `build` row. Null in a `start` or `stop` row.
BUILD_COLUMNS = {
    "repository": None,
    "commit": None,
    "counterpart_repository": None,
    "counterpart_commit": None,
    "time_limit_s": None,
}


class ControlError(ValueError):
    """The command is refused. No row is written."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def make_control_id() -> str:
    return f"ctl-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:8]}"


def start(store: TrackingStore, manifest_path: str | Path, requested_by: str) -> ControlRow:
    """Ask for a run of the manifest. Write the `start` row and return it.

    The row has the manifest's `experiment_id` and no `run_id`: the runner fills `run_id` when
    the run row exists. A manifest that does not validate is a `ControlError`; nothing is
    written.
    """
    path = Path(manifest_path).resolve()
    try:
        manifest, _ = load_experiment_manifest(path)
    except ExperimentValidationError as error:
        raise ControlError(str(error)) from error
    return store.controls.request(
        {
            "id": make_control_id(),
            "command": "start",
            "scope": None,
            "experiment_id": manifest.experiment_id,
            "manifest_path": str(path),
            "run_id": None,
            "arm": None,
            **BUILD_COLUMNS,
            "requested_by": requested_by,
            "requested_at": utc_now(),
            "acted_at": None,
            "outcome": None,
        }
    )


def stop(
    store: TrackingStore, run_id: str, scope: str, requested_by: str,
    arm: str | None = None,
) -> ControlRow:
    """Ask the runner of the run to stop, at `experiment` or `arm` scope. Write the row.

    Experiment scope stops every active arm and starts no further stages. Arm scope stops
    the named arm's stage chain. A run the store does not hold, or one not `running`, is a
    `ControlError`; nothing is written.
    """
    if scope not in SCOPES:
        raise ControlError(f"scope must be one of {', '.join(SCOPES)}, not {scope!r}")
    run = store.runs.run(run_id)
    if run is None:
        raise ControlError(f"the store holds no run {run_id}")
    if run.status != "running":
        raise ControlError(f"run {run_id} is {run.status}, not running; nothing to stop")
    if scope == "arm":
        arms = store.runs.arms(run_id)
        names = {row.name for row in arms}
        if arm not in names:
            raise ControlError(f"arm scope needs one arm of the run: {', '.join(sorted(names))}")
        if not any(row.name == arm and row.status in ("planned", "running") for row in arms):
            raise ControlError(f"arm {arm} has no stage in progress or waiting to start")
    elif arm is not None:
        raise ControlError("experiment scope takes no arm")
    return store.controls.request(
        {
            "id": make_control_id(),
            "command": "stop",
            "scope": scope,
            "experiment_id": run.experiment_id,
            "manifest_path": None,
            "run_id": run_id,
            "arm": arm,
            **BUILD_COLUMNS,
            "requested_by": requested_by,
            "requested_at": utc_now(),
            "acted_at": None,
            "outcome": None,
        }
    )


def build(
    store: TrackingStore,
    name: str,
    ref: str,
    requested_by: str,
    counterpart: str | None = None,
    time_limit_s: float | None = None,
) -> ControlRow:
    """Ask for a build of one commit of a registered repository. Write the `build` row.

    The ref is resolved to a full hash in the repository's checkout now, so the row holds the
    commit. The counterpart of the conformance episode is `"<name>:<ref>"`, a registered
    repository of the other kind; when none is given, it is the latest passed version of the
    contracts' stub of the other kind built for this harness's contract version, and none is a
    refusal that says to build the stubs first. A counterpart given by name need not have a
    passed version: the build process then builds it in the same request. A second build of
    the same pair while the first is unacted is refused. `time_limit_s` is the bound of the
    episode, 120 s when not given.
    """
    try:
        repository = inventory.repository(store, name)
        commit = checkout.resolve(repository.checkout, ref)
    except (inventory.InventoryError, checkout.CheckoutError) as error:
        raise ControlError(str(error)) from error
    unacted = store.controls.unacted(command="build", repository=name, commit=commit)
    if unacted:
        raise ControlError(
            f"a build of {name}:{commit[:12]} is in progress ({unacted[0].id}); wait for it"
        )
    other = inventory.counterpart_kind(repository.kind)
    if counterpart is None:
        stub = inventory.STUB_NAMES[other]
        passed = next(
            (row for row in store.inventory.versions(stub)
             if row.passed and (row.catalog or {}).get("contract_version") == CONTRACT_VERSION),
            None,
        )  # fmt: skip
        if passed is None:
            raise ControlError(
                f"no passed version of {stub} for contracts {CONTRACT_VERSION} to mount with "
                f"{name}; build the stubs first: "
                "register both stub checkouts, then `telos-experiment build stub-system HEAD "
                "--counterpart stub-environment:HEAD`"
            )
        counterpart_name, counterpart_commit = stub, passed.commit
    else:
        counterpart_name, _, counterpart_ref = counterpart.partition(":")
        if not counterpart_ref:
            raise ControlError(f"the counterpart must be <name>:<ref>, not {counterpart!r}")
        try:
            partner = inventory.repository(store, counterpart_name)
            counterpart_commit = checkout.resolve(partner.checkout, counterpart_ref)
        except (inventory.InventoryError, checkout.CheckoutError) as error:
            raise ControlError(str(error)) from error
        if partner.kind != other:
            raise ControlError(
                f"the counterpart of a {repository.kind} must be an {other}; "
                f"{counterpart_name} is a {partner.kind}"
            )
    return store.controls.request(
        {
            "id": make_control_id(),
            "command": "build",
            "scope": None,
            "experiment_id": None,
            "manifest_path": None,
            "run_id": None,
            "arm": None,
            "repository": name,
            "commit": commit,
            "counterpart_repository": counterpart_name,
            "counterpart_commit": counterpart_commit,
            "time_limit_s": DEFAULT_TIME_LIMIT_S if time_limit_s is None else float(time_limit_s),
            "requested_by": requested_by,
            "requested_at": utc_now(),
            "acted_at": None,
            "outcome": None,
        }
    )
