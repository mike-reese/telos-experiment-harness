import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from conftest import ROOT

from telos_experiments.validation import sha256


@pytest.fixture
def official_checkout(tmp_path):
    checkout = tmp_path / "checkout"
    shutil.copytree(ROOT / "src", checkout / "src", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(ROOT / "experiments", checkout / "experiments")
    (checkout / ".gitignore").write_text("runs/\n__pycache__/\n")
    manifest_path = checkout / "experiments/smoke/manifest.yaml"
    data = yaml.safe_load(manifest_path.read_text())
    data["status"] = "locked"
    data["episode_source"]["sha256"] = sha256(
        manifest_path.with_name("episodes.jsonl").read_bytes()
    )
    data["execution"]["evidence_mode"] = "official"
    manifest_path.write_text(yaml.safe_dump(data))
    for args in (
        ["init", "-b", "main"],
        ["add", "."],
        [
            "-c",
            "user.name=Harness Test",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-m",
            "Frozen test plan",
        ],
    ):
        subprocess.run(["git", *args], cwd=checkout, check=True, capture_output=True)
    return checkout


def execute(checkout, script=None):
    env = dict(os.environ, PYTHONPATH=str(checkout / "src"), PYTHONDONTWRITEBYTECODE="1")
    args = (
        [sys.executable, "-c", script]
        if script
        else [
            sys.executable,
            "-m",
            "telos_experiments.cli",
            "run",
            "experiments/smoke/manifest.yaml",
        ]
    )
    return subprocess.run(args, cwd=checkout, env=env, text=True, capture_output=True)


def test_official_clean_frozen_run(official_checkout):
    process = execute(official_checkout)
    assert process.returncode == 0, process.stderr
    metadata = json.loads((Path(process.stdout.strip()) / "run.json").read_text())
    assert metadata["evidence_mode"] == "official"
    assert metadata["git_dirty"] is False
    assert len(metadata["git_commit"]) == 40


def test_official_dirty_tree_rejected(official_checkout):
    (official_checkout / "unreviewed.txt").write_text("scope-changing discovery")
    process = execute(official_checkout)
    assert process.returncode == 2
    assert "clean committed checkout" in process.stderr
    assert not (official_checkout / "runs").exists()


def test_official_provenance_change_during_run_invalidates(official_checkout):
    process = execute(
        official_checkout,
        """
from pathlib import Path
from telos_experiments.adapters.deterministic import DeterministicAdapter
from telos_experiments.runner import run_experiment
original = DeterministicAdapter.generate
def changed(self, request):
    Path("unreviewed.txt").write_text("changed during collection")
    return original(self, request)
DeterministicAdapter.generate = changed
result = run_experiment("experiments/smoke/manifest.yaml")
print(result.path)
""",
    )
    assert process.returncode == 0, process.stderr
    path = Path(process.stdout.strip())
    metadata = json.loads((path / "run.json").read_text())
    summary = json.loads((path / "summary.json").read_text())
    assert metadata["status"] == "failed"
    assert "provenance_error" in metadata
    assert summary["acceptance_passed"] is False
    assert all(c["passed"] is False for c in summary["acceptance_criteria"])
