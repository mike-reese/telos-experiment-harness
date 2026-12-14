"""One serial backend shared by the CLI and notebook."""

import copy
import math
import random
import re
import traceback
import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

import yaml

from .adapters.deterministic import DeterministicAdapter
from .artifacts import FileArtifactStore, json_bytes
from .evaluators.deterministic import DeterministicEvaluator
from .manifest import Condition, Manifest
from .protocols import ArtifactStore, Message, ModelRequest
from .provenance import capture_environment, implementation_files, require_official_provenance
from .results import RunResult, aggregate, load_run
from .validation import (
    Episode,
    ExperimentValidationError,
    resolved_manifest,
    sha256,
    validate_experiment,
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def construct_requests(manifest: Manifest, episodes: tuple[Episode, ...]) -> list[ModelRequest]:
    rng = random.Random(manifest.randomization.seed)
    requests = []
    for episode in episodes:
        for repetition in range(1, manifest.repetitions_per_episode + 1):
            conditions = list(manifest.conditions)
            if manifest.randomization.condition_order == "shuffle":
                rng.shuffle(conditions)
            for condition in conditions:
                requests.append(
                    ModelRequest(
                        trial_id=f"t{len(requests) + 1:08d}",
                        episode_id=episode.id,
                        condition_id=condition.id,
                        repetition=repetition,
                        messages=(
                            Message(
                                "user",
                                manifest.request_template.format(
                                    input=episode.input, condition_value=condition.value
                                ),
                            ),
                        ),
                    )
                )
    return requests


def _row(request: ModelRequest, status: str, **details) -> dict:
    return {
        "trial_id": request.trial_id,
        "episode_id": request.episode_id,
        "condition_id": request.condition_id,
        "repetition": request.repetition,
        "status": status,
        "scores": {},
        "observations": {},
        **details,
    }


def _failure(store: ArtifactStore, request: ModelRequest, stage: str, error: BaseException) -> dict:
    detail = {"stage": stage, "type": type(error).__name__, "message": str(error)}
    store.append_json(
        "logs/events.jsonl",
        {
            "time": utc_now(),
            "trial_id": request.trial_id,
            "error": detail,
            "traceback": "".join(traceback.format_exception(error)),
        },
    )
    return _row(request, "failed", error=detail)


def _execute(
    store: ArtifactStore, request: ModelRequest, episode: Episode, condition: Condition
) -> dict:
    try:
        # New adapter for EVERY arm/repetition/episode, with no shared conversation.
        adapter = DeterministicAdapter()
        response = adapter.generate(request)
    except Exception as error:
        return _failure(store, request, "adapter", error)
    # Preserve the response before evaluator code can see or mutate it.
    store.append_json(
        "responses.jsonl",
        {
            "trial_id": request.trial_id,
            "episode_id": request.episode_id,
            "condition_id": request.condition_id,
            "repetition": request.repetition,
            "response": asdict(response),
        },
    )
    try:
        evaluator = DeterministicEvaluator()
        evaluation = evaluator.evaluate(
            episode.model_copy(deep=True), condition.model_copy(deep=True), copy.deepcopy(response)
        )
        if set(evaluation.scores) != {"exact_match"} or any(
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or not 0 <= value <= 1
            for value in evaluation.scores.values()
        ):
            raise ValueError("evaluator must return finite exact_match score in [0, 1]")
        json_bytes(asdict(evaluation))  # Contract violations become explicit evaluator failures.
    except Exception as error:
        return _failure(store, request, "evaluator", error)
    return _row(request, "ok", scores=evaluation.scores, observations=evaluation.observations)


def run_experiment(
    manifest_path: str | Path, output_root: str | Path = "runs", *, run_id: str | None = None
) -> RunResult:
    experiment = validate_experiment(manifest_path)
    manifest = experiment.manifest
    if manifest.status == "retired":
        raise ExperimentValidationError("retired experiments cannot start new runs")
    files = implementation_files()
    environment = capture_environment(experiment, files)
    official = manifest.execution.evidence_mode == "official"
    if official:
        require_official_provenance(experiment, environment)
    run_id = run_id or f"{datetime.now(timezone.utc):%Y%m%dT%H%M%S%fZ}-{uuid.uuid4().hex[:12]}"
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,119}", run_id):
        raise ValueError("run_id must be a safe identifier of at most 120 characters")
    resolved = yaml.safe_dump(resolved_manifest(experiment), sort_keys=False).encode("utf-8")
    requests = construct_requests(manifest, experiment.episodes)
    store: ArtifactStore = FileArtifactStore(Path(output_root), manifest.experiment_id, run_id)
    metadata = {
        "artifact_schema_version": 1,
        "run_id": run_id,
        "experiment_id": manifest.experiment_id,
        "experiment_version": manifest.experiment_version,
        "experiment_type": manifest.experiment_type,
        "evidence_mode": manifest.execution.evidence_mode,
        "started_at": utc_now(),
        "status": "running",
        "planned_trials": len(requests),
        "manifest_sha256": sha256(resolved),
        "manifest_source_sha256": sha256(experiment.manifest_bytes),
        "fixture_sha256": sha256(experiment.fixture_bytes),
        "adapter_identity": DeterministicAdapter.identity,
        "evaluator_identity": DeterministicEvaluator.identity,
        "git_commit": environment["git"]["commit"],
        "git_dirty": environment["git"]["dirty"],
        "source_manifest_path": str(experiment.path),
        "stop_conditions_enforcement": "human-reviewed scope rules; on_error is machine-enforced",
    }
    store.write_json("run.started.json", metadata)
    store.write_bytes("manifest.source.yaml", experiment.manifest_bytes)
    store.write_bytes("manifest.resolved.yaml", resolved)
    store.write_bytes("episodes.jsonl", experiment.fixture_bytes)
    store.write_json("environment.json", environment)
    for name, data in files.items():
        store.write_bytes(name, data)
    for stream in ("requests", "responses", "scores", "logs/events"):
        store.write_bytes(f"{stream}.jsonl", b"")
    # Persist the full plan before executing even the first request. A request is
    # planned, not proof of dispatch; scores and events distinguish its outcome.
    for request in requests:
        store.append_json("requests.jsonl", asdict(request))
    episodes = {e.id: e for e in experiment.episodes}
    conditions = {c.id: c for c in manifest.conditions}
    rows = []
    stopped = False
    aborted = False
    for request in requests:
        if stopped:
            row = _row(request, "skipped", reason="execution stopped before dispatch")
        else:
            store.append_json(
                "logs/events.jsonl",
                {"time": utc_now(), "trial_id": request.trial_id, "event": "dispatch"},
            )
            try:
                row = _execute(
                    store, request, episodes[request.episode_id], conditions[request.condition_id]
                )
            except (KeyboardInterrupt, SystemExit) as error:
                row = _failure(store, request, "interrupted", error)
                stopped = aborted = True
            if row["status"] == "failed" and manifest.execution.on_error == "stop":
                stopped = True
        store.append_json("scores.jsonl", row)
        rows.append(row)
    summary = aggregate(manifest, rows)
    status = "aborted" if aborted else ("completed" if summary["complete"] else "failed")
    # An official run loses validity if its checked-out inputs/code change during execution.
    if official:
        try:
            after_files = implementation_files()
            after_environment = capture_environment(experiment, after_files)
            require_official_provenance(experiment, after_environment)
            if (
                after_environment["git"] != environment["git"]
                or after_files != files
                or experiment.path.read_bytes() != experiment.manifest_bytes
                or manifest.fixture_path(experiment.path).read_bytes() != experiment.fixture_bytes
            ):
                raise ExperimentValidationError(
                    "official inputs or implementation changed during run"
                )
        except (ExperimentValidationError, OSError) as error:
            status = "failed"
            metadata["provenance_error"] = str(error)
            summary["complete"] = False
            if summary["acceptance_passed"] is not None:
                summary["acceptance_passed"] = False
            for criterion in summary["acceptance_criteria"]:
                criterion.update(passed=False, reason="official provenance invalidated")
    summary["run_status"] = status
    metadata.update(status=status, finished_at=utc_now())
    store.write_json("summary.json", summary)
    store.write_json("run.json", metadata)
    path = store.finalize()
    return load_run(path)
