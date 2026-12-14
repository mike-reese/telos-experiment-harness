"""Experiment mode: one claim, fixed arms, ordered stages, stage verdicts, and the series.

The harness runs arms concurrently, with stages serial within each arm and a fresh
container pair for each execution. Each arm gets only its own prior workspace. The store
records each execution under one run, and the decision rule applies to each stage. It
compares scores. It knows nothing about the slots. The containers write their files into the
artifact root; the harness writes its rows into the store, and exports them into the artifact
root at the end.

A run is one replicate. A series is the runs of one manifest under one identity (the two
commits, the seed, the configuration of each arm), `repeats` of them; `run_series` runs them
in sequence, and `series` judges the arms over their mean score, from the arm rows alone.

`run_experiment` is the runner of the control plane: it acts on the `start` row it was given,
reads the store for targeted `stop` rows at each wake of an arm and between stages, and writes the
outcome into each row. The client that wrote the row never touches a process.

The manifest names a repository and a commit for each side. Before the run row exists,
`resolve_versions` turns each pair into the latest version row that passed the judge and
checks that its image is in Docker; the identity of the run pins the version ids and the image
ids. A pair with no passed version is refused: the harness builds nothing on the launch. The
logins of this computer are read once per run, from the fixed table of `logins.py`, and handed
to both containers of every arm.
"""

import shutil
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from telos_contracts import CONTRACT_VERSION, configuration_hash, measurement_names

from . import control
from .arm import run_arm, utc_now
from .docker import DockerRuntime
from .experiment_manifest import ExperimentManifest, load_experiment_manifest
from .logins import present
from .provenance import git_info
from .tracking import (
    ArmRow,
    ControlRow,
    RunRow,
    TrackingStore,
    VersionRow,
    export_run,
    json_text,
)
from .validation import ExperimentValidationError

VERDICTS = ("supported", "not_supported", "inconclusive", "invalid")
SUMMARY_SCHEMA_VERSION = 3
EXPORT_FILE = "run.export.json"
DEFAULT_DB = "tracking.db"
TASK_REQUIREMENTS_LABEL = "org.telos.task-requirements"


@dataclass(frozen=True)
class ExperimentRun:
    """One run as the store holds it: the run row, execution rows, and artifact root."""

    run: RunRow
    arms: list[ArmRow]

    @property
    def path(self) -> Path:
        return Path(self.run.artifact_root)

    @property
    def summary(self) -> dict:
        return self.run.summary or {}


def _make_run_id() -> str:
    return f"run-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:8]}"


def plan_arms(manifest: ExperimentManifest, run_id: str) -> list[dict]:
    """One execution per stage and arm, in stage order and then manifest arm order."""
    return [
        {
            "stage": stage,
            "name": arm,
            "key": f"{run_id}-s{stage}-{arm}",
            "configuration": manifest.configuration(arm),
            "configuration_hash": configuration_hash(manifest.configuration(arm)),
        }
        for stage in range(1, len(manifest.stages) + 1)
        for arm in manifest.arm_names
    ]


def first_failed_check(row: VersionRow) -> str | None:
    """The name of the first check of the version that did not pass, or None."""
    for name, passed, _ in row.checks or []:
        if not passed:
            return name
    return None


def resolve_versions(
    store: TrackingStore, runtime: DockerRuntime, manifest: ExperimentManifest
) -> tuple[VersionRow, VersionRow]:
    """The two version rows a run mounts: for each pair, the latest row that passed, whose
    image is in Docker with the id the row recorded.

    Refused: a repository the store does not hold, or of the other kind; a pair with no passed
    row (the message names the latest row's first failed check, if any); a passed row whose
    catalog names another contract version than this harness runs (an image built for an older
    contract is retired); a passed row whose image id is not in Docker (the message says to
    build again).
    """
    rows = []
    for kind, spec in (("system", manifest.system), ("environment", manifest.environment)):
        pair = f"{spec.repository}:{spec.commit[:12]}"
        repository = store.inventory.repository(spec.repository)
        if repository is None:
            raise ExperimentValidationError(
                f"{kind}.repository: the store holds no repository {spec.repository!r}; "
                "register it first"
            )
        if repository.kind != kind:
            raise ExperimentValidationError(
                f"{kind}.repository: {spec.repository} is registered as a {repository.kind}"
            )
        passed = store.inventory.latest_passed(spec.repository, spec.commit)
        if passed is None:
            latest = store.inventory.latest(spec.repository, spec.commit)
            if latest is None:
                raise ExperimentValidationError(
                    f"{kind}: no version of {pair} is built; build it first"
                )
            check = first_failed_check(latest)
            why = f"failed the check {check}" if check else f"did not build: {latest.log[:200]}"
            raise ExperimentValidationError(
                f"{kind}: no version of {pair} passed; the latest, {latest.id}, {why}"
            )
        built_for = (passed.catalog or {}).get("contract_version")
        if built_for != CONTRACT_VERSION:
            raise ExperimentValidationError(
                f"{kind}: version {passed.id} of {pair} was built for contracts {built_for}; "
                f"this harness runs {CONTRACT_VERSION}. Build a commit made for {CONTRACT_VERSION}"
            )
        if runtime.image_id(passed.tag) != passed.image_id:
            raise ExperimentValidationError(
                f"{kind}: the image {passed.tag} of version {passed.id} is not in Docker with "
                f"the id {passed.image_id}; build again"
            )
        rows.append(passed)
    environment = rows[1]
    offered = {item["name"] for item in (environment.catalog or {}).get("variants", [])}
    for index, stage in enumerate(manifest.stages, 1):
        if stage.environment_variant is None:
            continue
        variant = manifest.environment_config(stage)["variant"]
        if variant not in offered:
            raise ExperimentValidationError(
                f"stage {index} ({stage.name}): environment variant {variant!r} "
                f"is not in version {environment.id}'s catalog"
            )
    return rows[0], environment


# The verdict


def verdict(rule: dict, difference: float | None, arms: list[dict]) -> str:
    """The verdict of one contrast. The thresholds are inclusive.

    `invalid` when either arm has a harness status other than `completed`, or when the
    difference cannot be computed. A system terminal with status `failed` and a score is a
    valid arm.
    """
    if any(a["status"] != "completed" for a in arms) or difference is None:
        return "invalid"
    if difference >= rule["supported_if_difference_at_least"]:
        return "supported"
    if difference <= rule["not_supported_if_difference_at_most"]:
        return "not_supported"
    return "inconclusive"


def contrast(rule: dict, control: dict, other: dict) -> dict:
    """One arm against the control: the difference of the metric and the verdict."""
    metric = rule["metric"]
    a, b = control.get(metric), other.get(metric)
    # Four decimals, as the score of the environment has. It keeps 0.6 - 0.5 at 0.1.
    difference = None if a is None or b is None else round(b - a, 4)
    return {
        "arm": other["arm"],
        "difference": difference,
        "verdict": verdict(rule, difference, [control, other]),
    }


def summarize(manifest: ExperimentManifest, arms: list[ArmRow]) -> dict:
    """The stage summary, with the highest-scoring completed non-control arm selected."""
    variable = manifest.independent_variable()
    rule = manifest.decision_rule.model_dump(mode="json")
    entries = {
        row.name: {"arm": row.name, "status": row.status, "score": row.score} for row in arms
    }
    control = entries[manifest.control]
    contrasts = [contrast(rule, control, entries[name]) for name in manifest.arm_names[1:]]
    candidates = [entries[name] for name in manifest.arm_names[1:]
                  if entries[name]["status"] == "completed" and entries[name]["score"] is not None]
    # max keeps manifest order for ties. A missing or unfinished arm cannot establish that
    # the selected candidate was the best of the planned arms.
    winner = max(candidates, key=lambda entry: entry[rule["metric"]]) if candidates else None
    selected = (
        next(item for item in contrasts if item["arm"] == winner["arm"])
        if winner else None
    )
    complete = all(entry["status"] == "completed" and entry[rule["metric"]] is not None
                   for entry in entries.values())
    return {
        "independent_variable": variable,
        "contrasts": contrasts,
        "winning_arm": winner["arm"] if winner else None,
        # One arm has no contrast and no verdict. Every planned arm must be scored before
        # the winner can determine a valid experiment verdict.
        "verdict": (selected["verdict"] if complete else "invalid") if contrasts else None,
        "decision_rule": rule,
    }


# The series


def identity_key(identity: dict) -> tuple:
    """What makes two runs replicates of one design: the two commits, the seed, and the
    configuration hash of each arm."""
    hashes = identity.get("configuration_hashes") or {}
    return (
        identity.get("system_commit"),
        identity.get("environment_commit"),
        identity.get("seed"),
        tuple(sorted(hashes.items())),
    )


def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 4) if values else None


def series(manifest: dict, runs: list[tuple[RunRow, list[ArmRow]]]) -> dict:
    """The judgment of one series from its arm rows. `manifest` is the manifest as a dict
    (the run row's, or the file's); `runs` are the replicates with their arm rows.

    Per stage, per arm: `n` (the completed arm rows with a score), `scores`, `mean`, `min`,
    `max`. Per non-control arm a contrast: the `difference` of means, this arm minus the
    first, and the `verdict`: `incomplete` while either arm has fewer than `repeats` scores;
    else the decision rule on the difference of means. A stage of one arm has no contrast.
    """
    names = list(manifest["arms"])
    control = names[0]
    rule = dict(manifest["decision_rule"])
    repeats = int(manifest.get("repeats") or 1)
    stages = []
    for number, stage in enumerate(manifest["stages"], 1):
        arms = []
        by_name = {}
        for _, rows in runs:
            for row in rows:
                if row.stage == number and row.status == "completed" and row.score is not None:
                    by_name.setdefault(row.name, []).append(row.score)
        for name in names:
            scores = by_name.get(name, [])
            arms.append({"arm": name, "n": len(scores), "scores": scores, "mean": _mean(scores),
                         "min": min(scores) if scores else None,
                         "max": max(scores) if scores else None})  # fmt: skip
        entries = {arm["arm"]: arm for arm in arms}
        contrasts = []
        for name in names[1:]:
            a, b = entries[control], entries[name]
            difference = (None if a["mean"] is None or b["mean"] is None
                          else round(b["mean"] - a["mean"], 4))  # fmt: skip
            if a["n"] < repeats or b["n"] < repeats or difference is None:
                verdict_ = "incomplete"
            elif difference >= rule["supported_if_difference_at_least"]:
                verdict_ = "supported"
            elif difference <= rule["not_supported_if_difference_at_most"]:
                verdict_ = "not_supported"
            else:
                verdict_ = "inconclusive"
            contrasts.append({"arm": name, "difference": difference, "verdict": verdict_})
        stages.append({"stage": number, "name": stage["name"], "arms": arms,
                       "contrasts": contrasts,
                       "verdict": contrasts[0]["verdict"] if contrasts else None})  # fmt: skip
    return {
        "repeats": repeats,
        "runs": len(runs),
        "run_ids": [run.id for run, _ in runs],
        "identity": identity_key(runs[0][0].identity) if runs else None,
        "decision_rule": rule,
        "stages": stages,
        "verdict": stages[0]["verdict"] if len(stages) == 1 else None,
    }


def series_of(store: TrackingStore, experiment_id: str, run_id: str) -> dict | None:
    """The series of the run's identity group: every run of the experiment whose identity
    equals this run's, oldest first, judged by this run's manifest. None when the store does
    not hold the run."""
    run = store.runs.run(run_id)
    if run is None or run.experiment_id != experiment_id:
        return None
    key = identity_key(run.identity)
    group = [row for row in reversed(store.runs.runs(experiment_id))
             if row.kind == "experiment" and identity_key(row.identity) == key]  # fmt: skip
    return series(run.manifest, [(row, store.runs.arms(row.id)) for row in group])


def stage_workspace(root: Path, stage: int, arm: str) -> Path:
    return root / "stages" / f"{stage:03d}" / "arms" / arm / "workspace"


def prepare_stage_workspace(root: Path, stage: int, arm: str) -> None:
    """Copy only this arm's prior workspace into the new, immutable stage position."""
    target = stage_workspace(root, stage, arm)
    if target.exists():
        raise FileExistsError(f"refusing to overwrite stage workspace: {target}")
    if stage == 1:
        seed = root / "initial_workspace"
        if seed.exists():
            shutil.copytree(seed, target, symlinks=True)
        else:
            target.mkdir(parents=True)
    else:
        shutil.copytree(stage_workspace(root, stage - 1, arm), target, symlinks=True)


# The run


def start_row(store: TrackingStore, control_id: str) -> ControlRow:
    """The unacted `start` row the runner acts on. Any other id is a `ValueError`."""
    row = store.controls.row(control_id)
    if row is None or row.command != "start":
        raise ValueError(f"the store holds no start row {control_id}")
    if row.acted_at is not None:
        raise ValueError(f"the start row {control_id} was acted on at {row.acted_at}")
    return row


def stop_before_stage(store: TrackingStore, run_id: str, arm: str) -> bool:
    """An experiment stop ends every chain; an arm stop ends only its named chain."""
    rows = store.controls.unacted(run_id, command="stop")
    if any(row.scope == "experiment" for row in rows):
        return True
    targeted = [row for row in rows if row.scope == "arm" and row.arm == arm]
    for row in targeted:
        store.controls.act(row.id, utc_now(), outcome={"arm": arm, "status": "stopped"})
    return bool(targeted)


def declared_names(system: VersionRow, environment: VersionRow) -> dict[str, frozenset[str]]:
    """The measurement names each of the two catalogs declares, by writer."""
    return {
        "system": frozenset(measurement_names(system.catalog or {"measurements": []})),
        "environment": frozenset(measurement_names(environment.catalog or {"measurements": []})),
    }


def run_arm_chain(
    db: Path, runtime: DockerRuntime, manifest: ExperimentManifest, run_id: str,
    root: Path, arm: str, system_tag: str, environment_tag: str, logins: tuple,
    declared: dict[str, frozenset[str]],
) -> tuple[list[dict], bool]:
    """One arm owns its stage sequence, workspace lineage, and store connection."""
    store = TrackingStore(db)
    failures: list[dict] = []
    stopped_by_experiment = False
    try:
        for stage_number, stage in enumerate(manifest.stages, 1):
            if stop_before_stage(store, run_id, arm):
                stopped_by_experiment = any(
                    row.scope == "experiment"
                    for row in store.controls.unacted(run_id, command="stop")
                )
                break
            try:
                prepare_stage_workspace(root, stage_number, arm)
                spec = manifest.arm_spec(
                    arm, stage, system_tag, environment_tag, logins, declared
                )
                status = run_arm(runtime, store, run_id, arm, spec, root, stage=stage_number)
            except Exception as error:
                message = f"{type(error).__name__}: {error}"
                failures.append({"step": "stage_arm", "stage": stage_number,
                                 "arm": arm, "message": message})  # fmt: skip
                store.runs.update_arm(run_id, arm, stage=stage_number, status="failed",
                                      failures=[{"step": "harness", "message": message}],
                                      finished_at=utc_now())  # fmt: skip
                break
            terminal = store.query.terminal(run_id, arm, "environment", stage_number)
            if status != "completed" or terminal is None or (
                terminal.status != "completed" or terminal.completed is not True
            ):
                if status == "stopped":
                    stopped_by_experiment = any(
                        row.scope == "experiment"
                        for row in store.controls.unacted(run_id, command="stop")
                    )
                break
        for row in store.runs.arms(run_id):
            if row.name == arm and row.status == "planned":
                store.runs.update_arm(run_id, arm, stage=row.stage, status="skipped",
                                      failures=[{"step": "prerequisite",
                                                 "message": "this arm's earlier stage did not "
                                                            "complete"}])  # fmt: skip
    finally:
        store.close()
    return failures, stopped_by_experiment


def run_status(arms: list[ArmRow], failures: list, stopped: bool) -> str:
    """`stopped` when a stop at experiment scope was acted on; else `failed` when any arm is
    `failed` or the harness itself had a failure; else `completed`."""
    if stopped:
        return "stopped"
    if failures or any(row.status == "failed" for row in arms):
        return "failed"
    return "completed"


def run_experiment(
    manifest_path: str | Path,
    output_root: str | Path = "runs",
    *,
    control_id: str,
    run_id: str | None = None,
    runtime: DockerRuntime | None = None,
    store: TrackingStore | None = None,
) -> ExperimentRun:
    """Run one experiment: one run row, one row per stage and arm, then export.

    `control_id` names the `start` row this runner acts on. A manifest that fails validation
    starts nothing and writes no run row; the `start` row is acted with `refused`. The images
    are checked one time, before the artifact root exists. Once the run row exists, the row
    is acted with the run id and `started`.
    """
    store = store or TrackingStore(DEFAULT_DB)
    start = start_row(store, control_id)
    try:
        runtime = runtime or DockerRuntime()
        manifest_path = Path(manifest_path).resolve()
        manifest, _ = load_experiment_manifest(manifest_path)
        if manifest.kind != "experiment":
            raise ExperimentValidationError(
                f"kind is {manifest.kind!r}; the runner takes a manifest of kind experiment"
            )
        system, environment = resolve_versions(store, runtime, manifest)
        if any(stage.task_requirements is not None for stage in manifest.stages):
            if runtime.image_label(environment.tag, TASK_REQUIREMENTS_LABEL) != "1":
                raise ExperimentValidationError(
                    "the environment image does not declare support for stage task "
                    f"requirements ({TASK_REQUIREMENTS_LABEL}=1)"
                )
        logins = present(Path.home())
        run_id = run_id or _make_run_id()
        root = Path(output_root).resolve() / "experiments" / manifest.experiment_id / run_id
        if root.exists():
            raise FileExistsError(f"refusing to overwrite existing run: {root}")
        if store.runs.run(run_id) is not None:
            raise FileExistsError(f"the store already holds a run {run_id}")
        seed_source = None
        if manifest.initial_workspace is not None:
            seed_source = (manifest_path.parent / manifest.initial_workspace).resolve()
            if not seed_source.is_relative_to(manifest_path.parent) or not seed_source.is_dir():
                raise ExperimentValidationError(
                    "initial_workspace must name a directory within the experiment definition"
                )
            if any(path.is_symlink() for path in seed_source.rglob("*")):
                raise ExperimentValidationError("initial_workspace cannot contain symlinks")
        root.mkdir(parents=True)
        if seed_source is not None:
            shutil.copytree(seed_source, root / "initial_workspace")
        harness = git_info(Path(__file__).resolve().parent)
        identity = {
            "system_repository": system.repository,
            "system_version": system.id,
            "system_commit": system.commit,
            "system_image": system.tag,
            "system_image_id": system.image_id,
            "environment_repository": environment.repository,
            "environment_version": environment.id,
            "environment_commit": environment.commit,
            "environment_image": environment.tag,
            "environment_image_id": environment.image_id,
            "contract_version": CONTRACT_VERSION,
            "harness_commit": harness["commit"],
            "harness_dirty": harness["dirty"],
            "model_id": manifest.model_id,
            "environment_controls": dict(manifest.environment.controls),
            "seed": manifest.seed,
            "configuration_hashes": {
                name: configuration_hash(manifest.configuration(name))
                for name in manifest.arm_names
            },
        }
        plan = plan_arms(manifest, run_id)
        store.runs.create(
            run_id,
            manifest.experiment_id,
            utc_now(),
            str(root),
            str(manifest_path),
            manifest.model_dump(mode="json"),
            identity,
            plan,
            kind="experiment",
        )
    except Exception as error:  # Refused before the run row. The row says why; the error goes on.
        store.controls.act(start.id, utc_now(), outcome={"refused": str(error)})
        raise
    store.controls.act(start.id, utc_now(), run_id=run_id, outcome={"status": "started"})
    failures = []
    stopped = False

    # Arms execute concurrently. Within an arm, each stage waits for only that arm's
    # completed grade and inherits only that arm's preceding workspace.
    with ThreadPoolExecutor(max_workers=len(manifest.arm_names)) as pool:
        chains = [
            (name, pool.submit(run_arm_chain, store.path, runtime, manifest, run_id, root,
                               name, system.tag, environment.tag, logins,
                               declared_names(system, environment)))
            for name in manifest.arm_names
        ]
        for name, chain in chains:
            try:
                arm_failures, arm_stopped = chain.result()
            except Exception as error:
                message = f"{type(error).__name__}: {error}"
                failures.append({"step": "arm_chain", "arm": name, "message": message})
                remaining = [row for row in store.runs.arms(run_id)
                             if row.name == name and row.status in ("planned", "running")]
                if remaining:
                    first, *later = remaining
                    store.runs.update_arm(run_id, name, stage=first.stage, status="failed",
                                          failures=[{"step": "harness", "message": message}],
                                          finished_at=utc_now())
                    for row in later:
                        reason = {"step": "prerequisite", "message": "earlier stage failed"}
                        store.runs.update_arm(run_id, name, stage=row.stage, status="skipped",
                                              failures=[reason])  # fmt: skip
                continue
            failures.extend(arm_failures)
            stopped = stopped or arm_stopped
    for row in store.controls.unacted(run_id, command="stop"):
        if row.scope == "experiment" and stopped:
            outcome = {"arm": None, "status": "stopped"}
        else:
            outcome = {"nothing": "the run had ended"}
        store.controls.act(row.id, utc_now(), outcome=outcome)

    arms = store.runs.arms(run_id)
    summary = None
    try:
        stages = []
        for number, stage in enumerate(manifest.stages, 1):
            part = [row for row in arms if row.stage == number]
            stages.append({"stage": number, "name": stage.name, **summarize(manifest, part)})
        summary = {"summary_schema_version": SUMMARY_SCHEMA_VERSION,
                   "stages": stages, "verdict": stages[0]["verdict"]
                   if len(stages) == 1 else None}  # fmt: skip
    except Exception as error:  # Keep the arms. Record what the harness could not do.
        failures.append({"step": "summary", "message": f"{type(error).__name__}: {error}"})
    status = run_status(arms, failures, stopped)
    if not stopped and any(row.status == "skipped" for row in arms):
        status = "failed"
    store.runs.finish(
        run_id, status, summary["verdict"] if summary else None, summary, failures, utc_now()
    )
    # Any row that arrived after the last check is acted: the run had ended.
    acted_at = utc_now()
    for row in store.controls.unacted(run_id, command="stop"):
        store.controls.act(row.id, acted_at, outcome={"nothing": "the run had ended"})
    (root / EXPORT_FILE).write_text(
        json_text(export_run(store, run_id), indent=2) + "\n", encoding="utf-8"
    )
    return load_experiment(store, run_id)


def run_series(
    manifest_path: str | Path,
    output_root: str | Path = "runs",
    *,
    control_id: str,
    runtime: DockerRuntime | None = None,
    store: TrackingStore | None = None,
) -> list[ExperimentRun]:
    """Run the manifest `repeats` times in sequence: the series.

    The first run acts on `control_id`. Each later run writes its own `start` row, as the
    runner, and acts on it. A run whose status is `stopped` ends the series: the person who
    pressed stop meant the whole of it. A refused manifest raises before any run, as
    `run_experiment` does. Return the runs, in order.
    """
    store = store or TrackingStore(DEFAULT_DB)
    manifest, _ = load_experiment_manifest(manifest_path)
    runs = []
    for number in range(manifest.repeats):
        if number:
            control_id = control.start(store, manifest_path, "runner").id
        run = run_experiment(manifest_path, output_root, control_id=control_id,
                             runtime=runtime, store=store)  # fmt: skip
        runs.append(run)
        if run.run.status == "stopped":
            break
    return runs


def load_experiment(store: TrackingStore, run_id: str) -> ExperimentRun:
    """One run from the store: its row and its arm rows."""
    run = store.runs.run(run_id)
    if run is None:
        raise ValueError(f"the store holds no run {run_id}")
    return ExperimentRun(run, store.runs.arms(run_id))
