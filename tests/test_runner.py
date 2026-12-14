import json
from pathlib import Path

import pytest
from conftest import update_manifest

from telos_experiments import runner
from telos_experiments.adapters.deterministic import DeterministicAdapter
from telos_experiments.artifacts import FileArtifactStore
from telos_experiments.evaluators.deterministic import DeterministicEvaluator
from telos_experiments.protocols import Evaluation
from telos_experiments.results import load_run
from telos_experiments.runner import run_experiment


def test_smoke_artifacts_determinism_and_loading(smoke, tmp_path):
    first = run_experiment(smoke, tmp_path, run_id="first")
    second = run_experiment(smoke, tmp_path, run_id="second")
    assert first.metadata["status"] == "completed"
    assert first.summary == second.summary
    assert first.records("responses") == second.records("responses")
    assert first.summary["planned_trials"] == 12
    assert first.summary["acceptance_passed"] is True
    assert first.summary["conditions"]["plain"] == {
        "planned": 6,
        "succeeded": 6,
        "failed": 0,
        "skipped": 0,
        "mean_exact_match": 1.0,
    }
    assert first.summary["paired_comparisons"]["marked"] == {
        "baseline": "plain",
        "complete_pairs": 6,
        "incomplete_pairs": 0,
        "mean_paired_difference": 0.0,
    }
    required = {
        "run.json",
        "run.started.json",
        "manifest.source.yaml",
        "manifest.resolved.yaml",
        "environment.json",
        "episodes.jsonl",
        "requests.jsonl",
        "responses.jsonl",
        "scores.jsonl",
        "summary.json",
        "checksums.json",
        "logs",
        "implementation",
    }
    assert required <= {p.name for p in first.path.iterdir()}
    assert (first.path / "episodes.jsonl").read_bytes() == smoke.with_name(
        "episodes.jsonl"
    ).read_bytes()
    assert (first.path / "manifest.source.yaml").read_bytes() == smoke.read_bytes()
    assert (first.path / "implementation/telos_experiments/runner.py").read_bytes() == Path(
        runner.__file__
    ).read_bytes()
    assert load_run(first.path).summary == first.summary
    assert len(first.inspect_episode("spacing")["responses"]) == 4
    assert not list(first.path.parent.glob("*.in-progress"))


def test_fresh_adapter_state_and_preexecution_requests(smoke, tmp_path, monkeypatch):
    instances = []

    class StatefulAdapter(DeterministicAdapter):
        def __init__(self):
            self.calls = 0
            instances.append(self)

        def generate(self, request):
            self.calls += 1
            assert self.calls == 1
            staged = tmp_path / "infrastructure-smoke/.state.in-progress/requests.jsonl"
            plan = [json.loads(line) for line in staged.read_text().splitlines()]
            assert len(plan) == 12
            assert any(row["trial_id"] == request.trial_id for row in plan)
            return super().generate(request)

    monkeypatch.setattr(runner, "DeterministicAdapter", StatefulAdapter)
    result = run_experiment(smoke, tmp_path, run_id="state")
    assert result.summary["complete"]
    assert len(instances) == 12


def test_existing_run_and_in_progress_id_cannot_be_overwritten(smoke, tmp_path):
    result = run_experiment(smoke, tmp_path, run_id="fixed")
    original = (result.path / "checksums.json").read_bytes()
    with pytest.raises(FileExistsError, match="overwrite"):
        run_experiment(smoke, tmp_path, run_id="fixed")
    assert (result.path / "checksums.json").read_bytes() == original
    FileArtifactStore(tmp_path, "infrastructure-smoke", "reserved")
    with pytest.raises(FileExistsError):
        run_experiment(smoke, tmp_path, run_id="reserved")


@pytest.mark.parametrize("policy", ["continue", "stop"])
def test_adapter_failures_are_preserved(definition, tmp_path, monkeypatch, policy):
    update_manifest(definition, execution={"on_error": policy})
    original = DeterministicAdapter.generate

    def fail_one(self, request):
        if request.episode_id == "alpha" and request.condition_id == "marked":
            raise RuntimeError("deliberate fixture failure")
        return original(self, request)

    monkeypatch.setattr(DeterministicAdapter, "generate", fail_one)
    result = run_experiment(definition, tmp_path / "runs")
    assert result.metadata["status"] == "failed"
    assert result.summary["acceptance_passed"] is False
    rows = result.records("scores")
    assert len(rows) == 12
    failures = [r for r in rows if r["status"] == "failed"]
    assert len(failures) == (2 if policy == "continue" else 1)
    assert failures[0]["error"]["stage"] == "adapter"
    assert failures[0]["error"]["message"] == "deliberate fixture failure"
    assert any(r["status"] == "skipped" for r in rows) == (policy == "stop")
    assert result.summary["paired_comparisons"]["marked"]["incomplete_pairs"] >= 2


def test_evaluator_failure_preserves_unmodified_response(smoke, tmp_path, monkeypatch):
    def fail(self, episode, condition, response):
        response.raw["text"] = "mutated"
        raise ValueError("broken evaluator")

    monkeypatch.setattr(DeterministicEvaluator, "evaluate", fail)
    result = run_experiment(smoke, tmp_path)
    assert len(result.records("responses")) == 12
    assert all(r["error"]["stage"] == "evaluator" for r in result.records("scores"))
    assert all(
        r["response"]["raw"]["text"] == r["response"]["text"] for r in result.records("responses")
    )
    assert result.summary["conditions"]["plain"]["mean_exact_match"] is None


def test_nonfinite_evaluation_is_a_failure(smoke, tmp_path, monkeypatch):
    monkeypatch.setattr(
        DeterministicEvaluator,
        "evaluate",
        lambda *args: Evaluation({"exact_match": float("nan")}, {}),
    )
    result = run_experiment(smoke, tmp_path)
    assert result.metadata["status"] == "failed"
    assert all(r["status"] == "failed" for r in result.records("scores"))


def test_interruption_finalizes_partial_failure(smoke, tmp_path, monkeypatch):
    def interrupted(*args):
        raise KeyboardInterrupt()

    monkeypatch.setattr(DeterministicAdapter, "generate", interrupted)
    result = run_experiment(smoke, tmp_path)
    assert result.metadata["status"] == "aborted"
    assert sum(r["status"] == "failed" for r in result.records("scores")) == 1
    assert sum(r["status"] == "skipped" for r in result.records("scores")) == 11


def test_unfinished_runs_rejected(tmp_path):
    store = FileArtifactStore(tmp_path, "infrastructure-smoke", "unfinished")
    with pytest.raises(ValueError, match="not finalized"):
        load_run(store.path)


def test_nontrivial_summary_and_unmet_acceptance(definition, tmp_path):
    fixture = definition.with_name("episodes.jsonl")
    episodes = [json.loads(line) for line in fixture.read_text().splitlines()]
    episodes[0]["expected"]["marked"] = "intentionally wrong expected output"
    fixture.write_text("\n".join(json.dumps(e) for e in episodes) + "\n")
    result = run_experiment(definition, tmp_path / "runs")
    assert result.metadata["status"] == "completed"
    assert result.summary["acceptance_passed"] is False
    assert result.summary["conditions"]["marked"]["mean_exact_match"] == pytest.approx(2 / 3)
    assert result.summary["paired_comparisons"]["marked"][
        "mean_paired_difference"
    ] == pytest.approx(-1 / 3)
    assert result.summary["per_episode"]["alpha"]["marked"]["mean_exact_match"] == 0.0
