import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from conftest import example_catalog, git, passed_version, update_manifest
from docker_stub import StubRuntime

from telos_experiments import control
from telos_experiments.cli import main
from telos_experiments.tracking import TrackingStore


def test_installed_cli_lifecycle(smoke, tmp_path):
    binary = str(Path(sys.executable).with_name("telos-experiment"))

    def command(*args):
        return subprocess.run([binary, *map(str, args)], text=True, capture_output=True, check=True)

    assert "3 episodes" in command("validate", smoke).stdout
    described = yaml.safe_load(command("describe", smoke).stdout)
    assert len(described["episode_source"]["sha256"]) == 64
    path = command("run", smoke, "--output-root", tmp_path).stdout.strip()
    summary = json.loads(command("summarize", path).stdout)
    assert summary["acceptance_passed"] is True
    assert summary["planned_trials"] == 12


def test_cli_invalid_manifest_has_useful_exit(definition, capsys):
    update_manifest(definition, claim="")
    assert main(["validate", str(definition)]) == 2
    assert "claim" in capsys.readouterr().err


def test_cli_acceptance_failure_returns_one(definition, tmp_path, capsys):
    fixture = definition.with_name("episodes.jsonl")
    rows = [json.loads(line) for line in fixture.read_text().splitlines()]
    rows[0]["expected"]["plain"] = "wrong"
    fixture.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    assert main(["run", str(definition), "--output-root", str(tmp_path / "runs")]) == 1
    assert "infrastructure-smoke" in capsys.readouterr().out


# The inventory commands


def test_register_then_build_from_the_command_line_prints_the_version_and_exits_0(
    tmp_path, repository_factory, capsys, monkeypatch
):
    import telos_experiments.build as build_module

    db = tmp_path / "tracking.db"
    stub = repository_factory("stub-environment")
    stub_commit = git(stub, "rev-parse", "HEAD")
    system = repository_factory("sys")
    system_tag = f"sys:{git(system, 'rev-parse', 'HEAD')}"
    runtime = StubRuntime({f"stub-environment:{stub_commit}": {}})
    runtime.catalogs[system_tag] = example_catalog("system")
    monkeypatch.setattr(build_module, "DockerRuntime", lambda: runtime)
    assert main(["register", "environment", "stub-environment", str(stub), "--db", str(db)]) == 0
    assert main(["register", "system", "sys", str(system), "--db", str(db)]) == 0
    assert capsys.readouterr().out.split() == ["stub-environment", "sys"]
    passed_version(
        TrackingStore(db), "stub-environment", stub_commit, f"stub-environment:{stub_commit}",
        example_catalog("environment"), "ver-stub",
    )  # fmt: skip
    argv = ["build", "sys", "HEAD", "--db", str(db), "--output-root", str(tmp_path / "runs")]
    assert main(argv) == 0
    version_id, verdict = capsys.readouterr().out.split()
    assert version_id.startswith("ver-") and verdict == "passed"
    store = TrackingStore(db)
    row = store.controls.row(store.inventory.version_row(version_id).control_id)
    assert row.requested_by == "terminal" and row.outcome["version"] == version_id
    assert store.controls.unacted(command="build") == []
    assert main(["inventory", "--db", str(db)]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0].startswith("stub-environment  environment  ")
    assert f"  {version_id}  " in out and "  passed  " in out
    assert main(["build", "nothing", "HEAD", "--db", str(db)]) == 2
    assert "no repository 'nothing'" in capsys.readouterr().err
    # A row written by a client is acted on with `--control` alone: no name, no ref.
    row = control.build(store, "sys", "HEAD", "observer")
    assert main(["build", "--control", row.id, "--db", str(db),
                 "--output-root", str(tmp_path / "runs")]) == 0  # fmt: skip
    assert capsys.readouterr().out.split()[1] == "passed"
    assert store.controls.row(row.id).acted_at is not None
    with pytest.raises(SystemExit) as raised:
        main(["build", "--db", str(db)])
    assert raised.value.code == 2
    assert main(["register", "system", "Bad", str(system), "--db", str(db)]) == 2
