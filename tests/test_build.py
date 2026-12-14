"""The build process on a real tiny repository, through the real store, port, process, arm
code, evidence writer, and judge, with the runtime double. No container, no model."""

import json
from pathlib import Path

import pytest
from conftest import commit_files, example_catalog, git, make_repository, passed_version
from docker_stub import StubRuntime, built_image_id
from telos_contracts import CONTRACT_VERSION, validate

from telos_experiments import build as build_module
from telos_experiments import control, inventory
from telos_experiments.build import BuildRefused, build_version, evidence_of

SYSTEM_CHECKS = [
    "catalog-json", "catalog-valid", "catalog-kind", "views",
    "system-ready", "environment-ready", "config-file", "agent-home", "submit-call",
    "receipt-valid", "terminal", "alive", "within-limit", "records-lines", "records-seq",
    "measurement-declared", "ready-once", "core-measurements", "terminal-status",
    "terminal-no-score",
]  # fmt: skip
ENVIRONMENT_CHECKS = [
    "catalog-json", "catalog-valid", "catalog-kind", "views",
    "environment-ready", "system-ready", "environment-url", "no-control",
    "workspace-read-only", "agent-home", "records-lines", "records-seq",
    "measurement-declared", "ready-once",
    "graded", "graded-within-limit", "terminal-valid", "terminal-score", "terminal-detail",
]  # fmt: skip


@pytest.fixture
def stub_environment(store, repository_factory) -> dict:
    """`stub-environment` registered with one passed version, as after the bootstrap."""
    path = repository_factory("stub-environment")
    inventory.register(store, "environment", "stub-environment", path, "test")
    commit = git(path, "rev-parse", "HEAD")
    row = passed_version(
        store, "stub-environment", commit, f"stub-environment:{commit}",
        example_catalog("environment"), "ver-stub-environment",
    )  # fmt: skip
    return {"path": path, "commit": commit, "row": row, "tag": row.tag}


@pytest.fixture
def system(store, repository_factory) -> dict:
    """A registered system repository whose commit holds a Dockerfile."""
    path = repository_factory("sys")
    inventory.register(store, "system", "sys", path, "test")
    commit = git(path, "rev-parse", "HEAD")
    return {"path": path, "commit": commit, "tag": f"sys:{commit}"}


def runtime_for(*tags_and_catalogs, images=(), modes=None) -> StubRuntime:
    """A runtime double that knows the images given and plays each catalog for its tag."""
    runtime = StubRuntime({tag: {} for tag in images}, modes=modes)
    for tag, catalog in tags_and_catalogs:
        runtime.catalogs[tag] = catalog
    return runtime


def build(store, tmp_path, name, ref, runtime, **request):
    row = control.build(store, name, ref, "test", **request)
    version = build_version(store, row.id, runtime, output_root=tmp_path / "runs")
    return version, store.controls.row(row.id)


def names(checks) -> list[str]:
    return [name for name, _, _ in checks]


def check(version, name: str) -> tuple[bool, str]:
    """The outcome and the detail of one check of a version."""
    return next((passed, detail) for found, passed, detail in version.checks if found == name)


def with_views(catalog: dict, *names: str) -> dict:
    """The catalog with one declared view for each name."""
    views = [{"name": n, "title": f"The {n}", "description": f"The {n} view."} for n in names]
    return {**catalog, "views": views}


def view_document(title: str) -> str:
    """A view as an image prints it: one page with its script inline."""
    return (f"<!doctype html><title>{title}</title>"
            "<script>addEventListener('message', function () {});</script>\n")  # fmt: skip


def codex_layout(root: Path) -> Path:
    """An install directory of codex as mise and the npm package lay it out."""
    (root / "bin").mkdir(parents=True)
    (root / "bin" / "codex").write_bytes(b"#!/bin/sh\nexit 0\n")
    (root / "bin" / "codex").chmod(0o755)
    (root / "codex-package.json").write_text('{"layoutVersion": 1, "entrypoint": "bin/codex"}')
    (root / "codex-path").mkdir()
    return root


def test_the_codex_context_is_the_install_directory_of_the_codex_on_the_path(tmp_path, monkeypatch):
    # A mise-style install: `latest/bin/codex` links to `<version>/bin/codex`.
    install = codex_layout(tmp_path / "mise" / "0.159.0")
    (tmp_path / "mise" / "latest").symlink_to(install)
    monkeypatch.setenv("PATH", str(tmp_path / "mise" / "latest" / "bin"))
    assert build_module.codex_context() == install
    # An npm global install: `codex` is the package's `bin/codex.js`; the layout is under
    # the platform package's `vendor/<target>`.
    package = tmp_path / "npm" / "lib" / "node_modules" / "@openai" / "codex"
    (package / "bin").mkdir(parents=True)
    (package / "bin" / "codex.js").write_bytes(b"#!/usr/bin/env node\n")
    (package / "bin" / "codex.js").chmod(0o755)
    vendor = codex_layout(
        package / "node_modules" / "@openai" / "codex-linux-x64" / "vendor" / "x86_64-linux"
    )
    (tmp_path / "npm" / "bin").mkdir()
    (tmp_path / "npm" / "bin" / "codex").symlink_to(package / "bin" / "codex.js")
    monkeypatch.setenv("PATH", str(tmp_path / "npm" / "bin"))
    assert build_module.codex_context() == vendor
    # No codex on the PATH, or one of an unknown layout: no context.
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))
    assert build_module.codex_context() is None
    (tmp_path / "bare").mkdir()
    (tmp_path / "bare" / "codex").write_bytes(b"#!/bin/sh\n")
    (tmp_path / "bare" / "codex").chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path / "bare"))
    assert build_module.codex_context() is None


def test_a_system_builds_passes_and_the_episode_is_a_run_of_its_own_kind(
    store, tmp_path, stub_environment, system, monkeypatch
):
    codex = codex_layout(tmp_path / "codex")
    monkeypatch.setattr(build_module, "codex_context", lambda: codex)
    runtime = runtime_for(
        (system["tag"], example_catalog("system")), images=[stub_environment["tag"]]
    )
    version, request = build(store, tmp_path, "sys", "HEAD", runtime)
    assert version.passed is True and version.tag == system["tag"]
    assert version.image_id == built_image_id(system["tag"])
    assert version.contract_version == CONTRACT_VERSION
    assert version.catalog == example_catalog("system")
    assert names(version.checks) == SYSTEM_CHECKS
    assert all(passed for _, passed, _ in version.checks)
    assert version.counterpart == "ver-stub-environment"
    assert version.control_id == request.id and request.outcome == {
        "version": version.id, "passed": True,
    }  # fmt: skip
    # The stub recorded the build: the tree, the tag, the context `contracts` with pyproject,
    # and the context `codex`, the host's install directory of codex.
    [recorded] = runtime.builds
    assert recorded["tag"] == system["tag"] and "Dockerfile" in recorded["files"]
    assert set(recorded["contexts"]) == {"contracts", "codex"}
    assert {"pyproject.toml", "telos_contracts"} <= set(recorded["contexts"]["contracts"])
    assert {"bin", "codex-package.json", "codex-path"} <= set(recorded["contexts"]["codex"])
    # The conformance run: one arm, completed, the evidence file and the manifest in its root.
    run = store.runs.run(version.conformance_run_id)
    assert run.kind == "conformance" and run.experiment_id == version.id
    assert run.status == "completed" and run.identity["version_under_test"] == version.id
    [arm] = store.runs.arms(run.id)
    assert arm.name == "conformance" and arm.status == "completed" and arm.score == 0.9302
    root = Path(run.artifact_root)
    assert root == (tmp_path / "runs" / "conformance" / version.id / run.id).resolve()
    assert {p.name for p in root.iterdir()} == {
        "stages", "conformance.evidence.json", "manifest.yaml", "run.export.json",
    }  # fmt: skip
    evidence = json.loads((root / "conformance.evidence.json").read_text())
    validate("conformance_evidence", evidence)
    assert evidence["kind"] == "system" and evidence["time_limit_s"] == 120.0
    assert evidence["probes"] == {
        "config_file": "root 444", "control_route": 404, "agent_home": "agent",
        "workspace_mount": "ro,relatime",
    }  # fmt: skip
    assert evidence["submit"]["status"] == 201
    # The manifest of the episode: the example configuration, the two pairs, no login.
    manifest = run.manifest
    assert manifest["kind"] == "conformance" and "codex" not in json.dumps(manifest)
    assert manifest["arms"]["conformance"]["limits"]["time_limit_s"] == 120.0
    assert manifest["system"] == {"repository": "sys", "commit": system["commit"]}
    assert manifest["environment"]["repository"] == "stub-environment"
    # The arm mounted the two tags with no login handed: no cp, no `login_handed` row, both
    # container rows with no login. The export names the two version rows.
    create = next(c for c in runtime.calls if c[0] == "create")
    assert create[2] == system["tag"] and not any(c[0] == "cp" for c in runtime.calls)
    [system_row] = [c for c in store.runs.containers(run.id) if c.writer == "system"]
    assert create[1] == system_row.name and run.id not in system_row.name
    assert [c.logins for c in store.runs.containers(run.id)] == [[], []]
    assert not any(r.event == "login_handed" for r in store.runs.log_rows(run.id))
    export = json.loads((root / "run.export.json").read_text())
    assert [v["id"] for v in export["versions"]] == [version.id, "ver-stub-environment"]
    assert store.runs.runs(kind="experiment") == []


def test_evidence_of_yields_a_document_that_validates_with_the_stubs_outputs(
    store, tmp_path, stub_environment, system
):
    runtime = runtime_for(
        (system["tag"], example_catalog("system")), images=[stub_environment["tag"]]
    )
    version, _ = build(store, tmp_path, "sys", "HEAD", runtime)
    evidence = evidence_of(store, version.conformance_run_id, "system", version.catalog, 120)
    validate("conformance_evidence", evidence)
    assert evidence["arm"] == {"status": "completed", "failures": [], "ended_within_limit": True,
                               "graded_within_limit": True}  # fmt: skip
    # The grade request of the episode: sent, with no terminal of the stub environment before
    # it (a terminal is a final word); the same bound for both phases.
    assert evidence["grade"] == {"requested": True, "terminal_seq_before": None}
    assert evidence["grade_limit_s"] == 120
    assert evidence["submit"]["receipt"]["submission_id"] == "submission-001"
    # The environment's lines: two at its start, four on the grade signal, one at its stop.
    assert len(evidence["records"]["system"]) == 16 and len(evidence["records"]["environment"]) == 7
    assert evidence["probes"] == {
        "config_file": "root 444", "control_route": 404, "agent_home": "agent",
        "workspace_mount": "ro,relatime",
    }  # fmt: skip
    # The same run read as the evidence of the other kind carries that kind's agent home.
    other = evidence_of(store, version.conformance_run_id, "environment", version.catalog, 120)
    assert other["probes"]["agent_home"] == "agent" and other["kind"] == "environment"


def test_the_episode_hands_the_environment_the_first_value_of_each_control(
    store, tmp_path, stub_environment, system
):
    runtime = runtime_for(
        (system["tag"], example_catalog("system")), images=[stub_environment["tag"]]
    )
    version, _ = build(store, tmp_path, "sys", "HEAD", runtime)
    run_id = version.conformance_run_id
    [name] = [c.name for c in store.runs.containers(run_id) if c.writer == "environment"]
    create = next(c for c in runtime.calls if c[0] == "create" and c[1] == name)
    env_config = json.loads(create[4]["ENV_CONFIG"])
    # The example environment catalog declares one control, `judge`, whose first value is `stub`.
    assert env_config["controls"] == {"judge": "stub"}
    assert store.runs.run(run_id).manifest["environment"]["controls"] == {"judge": "stub"}


def test_the_episode_probes_the_workspace_mount_in_the_environment_container(
    store, tmp_path, stub_environment, system
):
    runtime = runtime_for(
        (system["tag"], example_catalog("system")), images=[stub_environment["tag"]]
    )
    version, _ = build(store, tmp_path, "sys", "HEAD", runtime)
    run_id = version.conformance_run_id
    # The fourth probe: `awk` over /proc/mounts, by `docker exec` in the environment
    # container, and its output in the evidence of either kind.
    [environment] = [c.name for c in store.runs.containers(run_id) if c.writer == "environment"]
    probes = [c for c in runtime.calls if c[0] == "exec_run" and c[2][:1] == ["awk"]]
    assert probes == [
        ("exec_run", environment, ["awk", '$2=="/workspace"{print $4}', "/proc/mounts"]),
    ]  # fmt: skip
    for kind in ("system", "environment"):
        evidence = evidence_of(store, run_id, kind, version.catalog, 120)
        assert evidence["probes"]["workspace_mount"] == "ro,relatime"


def test_an_environment_whose_workspace_mount_is_not_read_only_fails_workspace_read_only(
    store, tmp_path, repository_factory
):
    stub = repository_factory("stub-system")
    inventory.register(store, "system", "stub-system", stub, "test")
    stub_commit = git(stub, "rev-parse", "HEAD")
    passed_version(store, "stub-system", stub_commit, f"stub-system:{stub_commit}",
                   example_catalog("system"), "ver-stub-system")  # fmt: skip
    path = repository_factory("env")
    inventory.register(store, "environment", "env", path, "test")
    tag = f"env:{git(path, 'rev-parse', 'HEAD')}"
    runtime = runtime_for(
        (tag, example_catalog("environment")), images=[f"stub-system:{stub_commit}"],
        modes={"conformance": "workspace-open"},
    )  # fmt: skip
    version, _ = build(store, tmp_path, "env", "HEAD", runtime)
    assert version.passed is False and names(version.checks) == ENVIRONMENT_CHECKS
    failed = {name: detail for name, passed, detail in version.checks if not passed}
    assert failed == {
        "workspace-read-only": "the mount at /workspace in the environment container is not "
        "read-only: rw,relatime"
    }
    evidence = json.loads(
        (Path(store.runs.run(version.conformance_run_id).artifact_root)
         / "conformance.evidence.json").read_text()
    )  # fmt: skip
    assert evidence["probes"]["workspace_mount"] == "rw,relatime"


def test_an_image_with_no_agent_home_fails_agent_home_and_every_other_check_passes(
    store, tmp_path, stub_environment, system
):
    runtime = runtime_for(
        (system["tag"], example_catalog("system")), images=[stub_environment["tag"]],
        modes={"conformance": "no-agent-home"},
    )  # fmt: skip
    version, request = build(store, tmp_path, "sys", "HEAD", runtime)
    assert version.passed is False and names(version.checks) == SYSTEM_CHECKS
    assert {name for name, passed, _ in version.checks if not passed} == {"agent-home"}
    evidence = json.loads(
        (Path(store.runs.run(version.conformance_run_id).artifact_root)
         / "conformance.evidence.json").read_text()
    )  # fmt: skip
    assert evidence["probes"]["agent_home"] is None


def test_a_commit_with_no_dockerfile_is_refused_with_no_version_row_and_no_build(
    store, tmp_path, stub_environment
):
    path = tmp_path / "repositories" / "bare"
    make_repository(path, {"README.md": "no recipe\n"})
    inventory.register(store, "system", "bare", path, "test")
    runtime = runtime_for(images=[stub_environment["tag"]])
    row = control.build(store, "bare", "HEAD", "test")
    with pytest.raises(BuildRefused, match="no Dockerfile at the root"):
        build_version(store, row.id, runtime, output_root=tmp_path / "runs")
    acted = store.controls.row(row.id)
    assert acted.acted_at and "item 1 of the standard" in acted.outcome["refused"]
    assert inventory.versions(store, "bare") == [] and runtime.builds == []
    assert not (tmp_path / "runs").exists()


def test_a_build_that_fails_writes_a_row_with_no_image_id_the_log_and_no_run(
    store, tmp_path, stub_environment, system
):
    runtime = runtime_for(images=[stub_environment["tag"]], modes={"build": "build-fails"})
    version, request = build(store, tmp_path, "sys", "HEAD", runtime)
    assert version.passed is False and version.image_id is None
    assert "step 3/4 failed" in version.log and version.checks == []
    assert version.conformance_run_id is None and version.counterpart is None
    assert request.outcome == {"version": version.id, "passed": False}
    assert store.runs.runs() == [] and not (tmp_path / "runs").exists()


def test_a_catalog_of_the_wrong_kind_writes_a_row_that_names_catalog_kind(
    store, tmp_path, stub_environment, system
):
    runtime = runtime_for(
        (system["tag"], example_catalog("environment")), images=[stub_environment["tag"]]
    )
    version, _ = build(store, tmp_path, "sys", "HEAD", runtime)
    assert version.passed is False and version.image_id == built_image_id(system["tag"])
    assert names(version.checks) == ["catalog-json", "catalog-valid", "catalog-kind"]
    assert [passed for _, passed, _ in version.checks] == [True, True, False]
    assert "catalog-kind" in version.log and version.catalog is None
    assert version.conformance_run_id is None


def test_an_open_control_route_fails_no_control_and_every_other_check_passes(
    store, tmp_path, repository_factory
):
    stub = repository_factory("stub-system")
    inventory.register(store, "system", "stub-system", stub, "test")
    stub_commit = git(stub, "rev-parse", "HEAD")
    passed_version(store, "stub-system", stub_commit, f"stub-system:{stub_commit}",
                   example_catalog("system"), "ver-stub-system")  # fmt: skip
    path = repository_factory("env")
    inventory.register(store, "environment", "env", path, "test")
    tag = f"env:{git(path, 'rev-parse', 'HEAD')}"
    runtime = runtime_for(
        (tag, example_catalog("environment")), images=[f"stub-system:{stub_commit}"],
        modes={"conformance": "control-open"},
    )  # fmt: skip
    version, request = build(store, tmp_path, "env", "HEAD", runtime)
    assert version.passed is False and names(version.checks) == ENVIRONMENT_CHECKS
    assert {name for name, passed, _ in version.checks if not passed} == {"no-control"}
    assert version.counterpart == "ver-stub-system" and request.outcome["passed"] is False
    evidence = json.loads(
        (Path(store.runs.run(version.conformance_run_id).artifact_root)
         / "conformance.evidence.json").read_text()
    )  # fmt: skip
    assert evidence["kind"] == "environment" and evidence["probes"]["control_route"] == 200


def test_a_system_that_never_ends_fails_terminal_and_within_limit(
    store, tmp_path, stub_environment, system
):
    runtime = runtime_for(
        (system["tag"], example_catalog("system")), images=[stub_environment["tag"]],
        modes={"conformance": "never-end"},
    )  # fmt: skip
    version, _ = build(store, tmp_path, "sys", "HEAD", runtime, time_limit_s=1.0)
    assert version.passed is False
    failed = {name: detail for name, passed, detail in version.checks if not passed}
    assert set(failed) == {"terminal", "within-limit", "terminal-status", "terminal-no-score"}
    assert failed["within-limit"] == "the arm did not end within 1.0 s"
    run = store.runs.run(version.conformance_run_id)
    assert run.status == "failed" and store.runs.arms(run.id)[0].status == "failed"


def test_an_environment_that_never_grades_fails_graded_within_limit_and_holds_its_reason(
    store, tmp_path, repository_factory
):
    stub = repository_factory("stub-system")
    inventory.register(store, "system", "stub-system", stub, "test")
    stub_commit = git(stub, "rev-parse", "HEAD")
    passed_version(store, "stub-system", stub_commit, f"stub-system:{stub_commit}",
                   example_catalog("system"), "ver-stub-system")  # fmt: skip
    path = repository_factory("env")
    inventory.register(store, "environment", "env", path, "test")
    tag = f"env:{git(path, 'rev-parse', 'HEAD')}"
    runtime = runtime_for(
        (tag, example_catalog("environment")), images=[f"stub-system:{stub_commit}"],
        modes={"conformance": "never-grade"},
    )  # fmt: skip
    version, _ = build(store, tmp_path, "env", "HEAD", runtime, time_limit_s=1.0)
    assert version.passed is False
    failed = {name: detail for name, passed, detail in version.checks if not passed}
    assert set(failed) == {"graded-within-limit"}
    evidence = json.loads(
        (tmp_path / "runs" / "conformance" / version.id / version.conformance_run_id
         / "conformance.evidence.json").read_text("utf-8")
    )  # fmt: skip
    assert evidence["grade"] == {"requested": True, "terminal_seq_before": None}
    assert evidence["arm"]["graded_within_limit"] is False
    assert [f["step"] for f in evidence["arm"]["failures"]] == ["grade"]


def test_a_counterpart_with_no_version_is_built_in_the_same_request(
    store, tmp_path, repository_factory
):
    system = repository_factory("stub-system")
    environment = repository_factory("stub-environment")
    inventory.register(store, "system", "stub-system", system, "test")
    inventory.register(store, "environment", "stub-environment", environment, "test")
    tags = {
        "system": f"stub-system:{git(system, 'rev-parse', 'HEAD')}",
        "environment": f"stub-environment:{git(environment, 'rev-parse', 'HEAD')}",
    }
    runtime = runtime_for(
        (tags["system"], example_catalog("system")),
        (tags["environment"], example_catalog("environment")),
    )
    version, request = build(
        store, tmp_path, "stub-system", "HEAD", runtime, counterpart="stub-environment:HEAD"
    )
    partner = store.inventory.version_row(request.outcome["counterpart_version"])
    assert version.passed and partner.passed
    assert request.outcome == {
        "version": version.id, "passed": True,
        "counterpart_version": partner.id, "counterpart_passed": True,
    }  # fmt: skip
    assert version.conformance_run_id == partner.conformance_run_id
    assert version.counterpart == partner.id and partner.counterpart == version.id
    assert names(version.checks) == SYSTEM_CHECKS
    assert names(partner.checks) == ENVIRONMENT_CHECKS
    assert [b["tag"] for b in runtime.builds] == [tags["system"], tags["environment"]]
    assert [v.id for v in inventory.versions(store)] == [partner.id, version.id]
    # The bootstrap done: the next build of a system takes the stub as its counterpart.
    other = repository_factory("sys")
    inventory.register(store, "system", "sys", other, "test")
    runtime.catalogs[f"sys:{git(other, 'rev-parse', 'HEAD')}"] = example_catalog("system")
    row = control.build(store, "sys", "HEAD", "test")
    assert (row.counterpart_repository, row.counterpart_commit) == (
        "stub-environment", partner.commit,
    )  # fmt: skip


def test_a_second_build_of_the_same_commit_is_a_new_row_and_the_first_is_unchanged(
    store, tmp_path, stub_environment, system
):
    failing = runtime_for(images=[stub_environment["tag"]], modes={"build": "build-fails"})
    first, _ = build(store, tmp_path, "sys", "HEAD", failing)
    passing = runtime_for(
        (system["tag"], example_catalog("system")), images=[stub_environment["tag"]]
    )
    second, _ = build(store, tmp_path, "sys", "HEAD", passing)
    assert first.id != second.id and first.commit == second.commit
    assert store.inventory.version_row(first.id) == first
    assert store.inventory.latest_passed("sys", system["commit"]).id == second.id
    assert [v.id for v in inventory.versions(store, "sys")] == [second.id, first.id]
    # A newer commit of the same repository is its own pair.
    newer = commit_files(system["path"], {"x": "x\n"}, "second")
    assert store.inventory.latest_passed("sys", newer) is None


def test_a_build_of_an_image_that_declares_a_view_stores_its_document(
    store, tmp_path, stub_environment, system
):
    runtime = runtime_for(
        (system["tag"], with_views(example_catalog("system"), "loop")),
        images=[stub_environment["tag"]],
    )
    runtime.views[system["tag"]] = {"loop": view_document("The loop page")}
    version, _ = build(store, tmp_path, "sys", "HEAD", runtime)
    assert version.passed is True and check(version, "views") == (True, "")
    stored = tmp_path / "runs" / "conformance" / version.id / "views" / "loop.html"
    assert "<title>The loop page</title>" in stored.read_text(encoding="utf-8")


def test_a_declared_view_that_prints_nothing_fails_the_check_views(
    store, tmp_path, stub_environment, system
):
    runtime = runtime_for(
        (system["tag"], with_views(example_catalog("system"), "loop")),
        images=[stub_environment["tag"]],
    )
    runtime.views[system["tag"]] = {"loop": ""}
    version, _ = build(store, tmp_path, "sys", "HEAD", runtime)
    passed, detail = check(version, "views")
    assert version.passed is False and passed is False
    assert "'loop'" in detail and "printed nothing" in detail


def test_a_build_of_an_environment_image_that_declares_a_view_stores_its_document(
    store, tmp_path, repository_factory
):
    stub = repository_factory("stub-system")
    inventory.register(store, "system", "stub-system", stub, "test")
    stub_commit = git(stub, "rev-parse", "HEAD")
    passed_version(store, "stub-system", stub_commit, f"stub-system:{stub_commit}",
                   example_catalog("system"), "ver-stub-system")  # fmt: skip
    path = repository_factory("env")
    inventory.register(store, "environment", "env", path, "test")
    tag = f"env:{git(path, 'rev-parse', 'HEAD')}"
    runtime = runtime_for(
        (tag, with_views(example_catalog("environment"), "puzzle")),
        images=[f"stub-system:{stub_commit}"],
    )  # fmt: skip
    runtime.views[tag] = {"puzzle": view_document("The puzzle page")}
    version, _ = build(store, tmp_path, "env", "HEAD", runtime)
    assert version.passed is True and check(version, "views") == (True, "")
    stored = tmp_path / "runs" / "conformance" / version.id / "views" / "puzzle.html"
    assert "<title>The puzzle page</title>" in stored.read_text(encoding="utf-8")
