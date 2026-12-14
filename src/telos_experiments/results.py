"""Analyze saved records without calling any adapter or evaluator."""

import json
from dataclasses import dataclass
from pathlib import Path
from statistics import mean

from .artifacts import require_finalized
from .manifest import Manifest


def _condition_summary(rows: list[dict]) -> dict:
    ok = [row for row in rows if row["status"] == "ok"]
    return {
        "planned": len(rows),
        "succeeded": len(ok),
        "failed": sum(row["status"] == "failed" for row in rows),
        "skipped": sum(row["status"] == "skipped" for row in rows),
        "mean_exact_match": mean(row["scores"]["exact_match"] for row in ok) if ok else None,
    }


def aggregate(manifest: Manifest, rows: list[dict]) -> dict:
    conditions = {
        c.id: _condition_summary([r for r in rows if r["condition_id"] == c.id])
        for c in manifest.conditions
    }
    per_episode = {
        episode: {
            c.id: _condition_summary(
                [r for r in rows if r["episode_id"] == episode and r["condition_id"] == c.id]
            )
            for c in manifest.conditions
        }
        for episode in dict.fromkeys(r["episode_id"] for r in rows)
    }
    baseline = manifest.conditions[0].id
    pairs = {}
    for condition in manifest.conditions[1:]:
        groups = {}
        for row in rows:
            groups.setdefault((row["episode_id"], row["repetition"]), {})[row["condition_id"]] = row
        deltas = [
            g[condition.id]["scores"]["exact_match"] - g[baseline]["scores"]["exact_match"]
            for g in groups.values()
            if all(c in g and g[c]["status"] == "ok" for c in (baseline, condition.id))
        ]
        pairs[condition.id] = {
            "baseline": baseline,
            "complete_pairs": len(deltas),
            "incomplete_pairs": len(groups) - len(deltas),
            "mean_paired_difference": mean(deltas) if deltas else None,
        }
    complete = bool(rows) and all(r["status"] == "ok" for r in rows)
    acceptance = []
    for criterion in manifest.acceptance_criteria:
        observed = conditions[criterion.condition]["mean_exact_match"]
        acceptance.append(
            {
                "id": criterion.id,
                "condition": criterion.condition,
                "metric": criterion.metric,
                "minimum_mean": criterion.minimum_mean,
                "observed_mean": observed,
                "passed": complete and observed is not None and observed >= criterion.minimum_mean,
                "reason": "threshold evaluated" if complete else "incomplete run cannot pass",
            }
        )
    return {
        "planned_trials": len(rows),
        "complete": complete,
        "conditions": conditions,
        "per_episode": per_episode,
        "paired_comparisons": pairs,
        "acceptance_criteria": acceptance,
        "acceptance_passed": all(c["passed"] for c in acceptance) if acceptance else None,
        "interpretation": (
            "Infrastructure smoke/mechanical evidence only; no scientific inference."
            if manifest.experiment_type == "mechanical_test"
            else "Descriptive results within the declared scope; no automatic causal inference."
        ),
    }


@dataclass(frozen=True)
class RunResult:
    path: Path
    metadata: dict
    summary: dict

    def records(self, name: str) -> list[dict]:
        if name not in {"episodes", "requests", "responses", "scores"}:
            raise ValueError("unknown record stream")
        return [
            json.loads(line)
            for line in (self.path / f"{name}.jsonl").read_text(encoding="utf-8").splitlines()
        ]

    def inspect_episode(self, episode_id: str) -> dict:
        return {
            name: [r for r in self.records(name) if r.get("episode_id", r.get("id")) == episode_id]
            for name in ("episodes", "requests", "responses", "scores")
        }


def load_run(path: str | Path) -> RunResult:
    path = Path(path).resolve()
    require_finalized(path)
    metadata = json.loads((path / "run.json").read_text(encoding="utf-8"))
    if metadata["status"] not in {"completed", "failed", "aborted"}:
        raise ValueError("run does not have a terminal status")
    return RunResult(
        path, metadata, json.loads((path / "summary.json").read_text(encoding="utf-8"))
    )
