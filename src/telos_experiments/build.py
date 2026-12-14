"""The build process: one `build` row becomes one version row, with the evidence.

`telos-experiment build --control <id>` hosts `build_version`. In this order: read the request
row and the repository row; make the version id; take the tree of the commit with `git
archive`, never the working tree; refuse a tree with no `Dockerfile` at its root, before any
build; `docker build` the tree with the named contexts `contracts`, a copy of the contracts
package this harness has installed, and `codex`, the install directory of the codex on this
host's PATH when it has one; read and judge the catalog; fetch each view the catalog
declares, of either kind, into `<output root>/conformance/<version>/views/`; resolve the
counterpart (a passed version of the other kind, or a second tree built in the same request);
run one conformance episode as a run of its own kind with the code that runs an arm, with no
login handed; write the evidence document the contracts define; judge it; write the version
row(s); act the request.

Three outcomes of a request: refused before any build (no `Dockerfile`, the archive failed),
no version row, the row acted `{"refused": "<message>"}`; a version row with `passed` false
when the build, the catalog, the episode, or a check failed; a version row with `passed` true.
A version row is one attempt, never rewritten; a retry is a new row. The harness reads the
Dockerfile for nothing and understands neither it nor the catalog.
"""

from __future__ import annotations

import shutil
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from telos_contracts import CONTRACT_VERSION, configuration_hash, measurement_names, validate
from telos_contracts.judge import (
    AGENT_HOME,
    CONFIG_PATH,
    Check,
    build_context,
    example_configuration,
    judge_episode,
)

from . import checkout
from .arm import ENVIRONMENT_URL, Probe, run_arm, utc_now
from .catalog import CatalogFailure, read_catalog
from .docker import DockerError, DockerRuntime
from .experiment import EXPORT_FILE, _make_run_id, run_status
from .experiment_manifest import parse_experiment_manifest
from .inventory import counterpart_kind
from .stream import RECORD_FILE
from .tracking import ControlRow, RepositoryRow, TrackingStore, VersionRow, export_run, json_text

# The four probes of the standard, run by `docker exec` after both containers are ready and
# before the submission: the three isolation rules (the read-only configuration file, no
# control route, the environment's read-only mount of the workspace), and the agent home the
# harness copies the login files into, in each container. The judge reads their outputs from
# the evidence; the evidence of a kind carries the `agent_home` probe of the container of that
# kind.
STANDARD_PROBES = (
    Probe("config_file", "system", ("stat", "-c", "%U %a", CONFIG_PATH)),
    Probe("control_route", "system", ("GET", f"{ENVIRONMENT_URL}/control/"), kind="http"),
    Probe("agent_home", "system", ("stat", "-c", "%U", AGENT_HOME)),
    Probe("agent_home", "environment", ("stat", "-c", "%U", AGENT_HOME)),
    Probe("workspace_mount", "environment", ("awk", '$2=="/workspace"{print $4}', "/proc/mounts")),
)
CONFORMANCE_ARM = "conformance"
CONFORMANCE_TASK = "The conformance episode."
CONFORMANCE_CARD = {
    "title": "The conformance episode",
    "question": "Can the harness mount this version?",
    "hypothesis": "The image meets the runtime contract.",
    "prediction": "Every check of the judge passes.",
    "falsifier": "A check of the judge fails.",
    "tags": ["conformance"],
    "parent_question": "none",
    "depends_on": "none",
}
CONFORMANCE_RULE = {
    "metric": "score",
    "supported_if_difference_at_least": 0.1,
    "not_supported_if_difference_at_most": 0.0,
}
EVIDENCE_FILE = "conformance.evidence.json"
MANIFEST_FILE = "manifest.yaml"
VIEWS_DIR = "views"


class BuildRefused(ValueError):
    """The request is refused before any build. No version row is written."""


def make_version_id() -> str:
    return f"ver-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:8]}"


def build_row(store: TrackingStore, control_id: str) -> ControlRow:
    """The unacted `build` row the process acts on. Any other id is a `ValueError`."""
    row = store.controls.row(control_id)
    if row is None or row.command != "build":
        raise ValueError(f"the store holds no build row {control_id}")
    if row.acted_at is not None:
        raise ValueError(f"the build row {control_id} was acted on at {row.acted_at}")
    return row


@dataclass
class Attempt:
    """One build of one commit, as far as it got. Becomes one version row."""

    repository: RepositoryRow
    commit: str
    version_id: str
    tree: Path
    image_id: str | None = None
    catalog: dict | None = None
    checks: list[Check] = field(default_factory=list)
    log: str = ""
    built: bool = False  # the image exists and its catalog passed the judge

    @property
    def tag(self) -> str:
        return f"{self.repository.name}:{self.commit}"

    @property
    def kind(self) -> str:
        return self.repository.kind


def take_tree(store: TrackingStore, name: str, commit: str, work: Path) -> Attempt:
    """The tree of the commit into `work`, and the refusals of item 1 and item 4 of the
    standard: the archive failed, or no `Dockerfile` at the root."""
    repository = store.inventory.repository(name)
    if repository is None:
        raise BuildRefused(f"the store holds no repository {name!r}")
    version_id = make_version_id()
    tree = work / version_id / "tree"
    try:
        checkout.archive(repository.checkout, commit, tree)
    except checkout.CheckoutError as error:
        raise BuildRefused(f"{name}:{commit[:12]}: {error}") from error
    if not (tree / "Dockerfile").is_file():
        raise BuildRefused(
            f"{name}:{commit[:12]} has no Dockerfile at the root of its tree (item 1 of the "
            "standard, docs/mountable_repository.md)"
        )
    return Attempt(repository, commit, version_id, tree)


def codex_context() -> Path | None:
    """The install directory of the `codex` on this host's PATH, resolved through its links:
    the directory that holds `bin/codex` and `codex-package.json`, as mise lays it out and as
    the npm package's `vendor/<target>` lays it out. None when the host has no `codex` or its
    layout is unknown. The harness hands it to every build as the named context `codex`, so a
    system image copies the codex the host runs and pins no version of its own."""
    found = shutil.which("codex")
    if found is None:
        return None
    binary = Path(found).resolve()
    package = binary.parent.parent  # the npm package's root when `codex` is its `bin/codex.js`
    candidates = [package, *sorted(package.glob("node_modules/@openai/codex-*/vendor/*"))]
    for root in candidates:
        if (root / "bin" / "codex").is_file() and (root / "codex-package.json").is_file():
            return root
    return None


def views_dir(output_root: str | Path, version_id: str) -> Path:
    """The directory of the views of one version: `<output root>/conformance/<version>/views/`,
    in git beside the version's conformance run. An old run opens with its own version's."""
    return Path(output_root) / "conformance" / version_id / VIEWS_DIR


def fetch_views(runtime: DockerRuntime, attempt: Attempt, output_root: Path) -> Check:
    """The check `views`: each view the catalog declares, printed by `<image> view
    <name>` and written whole to `<name>.html` in the version's views directory. A view that
    prints nothing, or whose command exits non-zero, fails the check, and the check names it.
    The harness reads nothing in a document."""
    failed = []
    for view in attempt.catalog["views"]:
        name = view["name"]
        try:
            document = runtime.run_once(attempt.tag, ["view", name])
        except DockerError as error:
            failed.append(f"the view {name!r} failed: {error}")
            continue
        if not document.strip():
            failed.append(f"the view {name!r} printed nothing")
            continue
        target = views_dir(output_root, attempt.version_id)
        target.mkdir(parents=True, exist_ok=True)
        (target / f"{name}.html").write_text(document, encoding="utf-8")
    return ("views", not failed, "; ".join(failed))


def build_image(runtime: DockerRuntime, attempt: Attempt, output_root: Path) -> Attempt:
    """`docker build` the tree with the `contracts` context and, when the host has a codex,
    the `codex` context, then read and judge the catalog, then fetch the views it declares.
    A failure is recorded on the attempt; nothing raises. A failed view fails its check and
    leaves the attempt built: the episode still runs."""
    context = build_context()
    contexts = {"contracts": context}
    codex = codex_context()
    if codex is not None:
        contexts["codex"] = codex
    try:
        attempt.image_id, attempt.log = runtime.build(attempt.tree, attempt.tag, contexts)
    except DockerError as error:
        attempt.log = str(error)
        return attempt
    finally:
        shutil.rmtree(context, ignore_errors=True)
    try:
        attempt.catalog, attempt.checks = read_catalog(runtime, attempt.tag, attempt.kind)
    except CatalogFailure as error:
        attempt.checks = error.checks
        attempt.log += f"\n{error}"
        return attempt
    attempt.checks.append(fetch_views(runtime, attempt, output_root))
    attempt.built = True
    return attempt


def environment_config(catalog: dict) -> dict:
    """The `ENV_CONFIG` of the episode: the first variant, seed 1, the difficulty examples,
    and the first value of each control the catalog declares."""
    return {
        "variant": catalog["variants"][0]["name"],
        "seed": 1,
        "difficulty": {param["name"]: param["example"] for param in catalog["difficulty"]},
        "controls": {name: values[0]["name"] for name, values in catalog["controls"].items()},
    }


def conformance_manifest(
    version_id: str,
    system: tuple[str, str, dict],
    environment: tuple[str, str, dict],
    time_limit_s: float,
) -> dict:
    """The manifest of the episode: `kind: conformance`, one arm with the example
    configuration, the two pairs, a fixed card. `system` and `environment` are each
    (repository, commit, catalog)."""
    configuration = example_configuration(system[2])
    configuration["limits"]["time_limit_s"] = time_limit_s
    config = environment_config(environment[2])
    manifest = {
        "kind": "conformance",
        "experiment_id": version_id,
        "card": CONFORMANCE_CARD,
        "stages": [{"name": "conformance", "task": CONFORMANCE_TASK,
                    "task_requirements": None}],
        "initial_workspace": None,
        "seed": config["seed"],
        "variable": "none",
        "repeats": 1,
        "arms": {CONFORMANCE_ARM: configuration},
        "environment": {
            "repository": environment[0],
            "commit": environment[1],
            "variant": config["variant"],
            "difficulty": config["difficulty"],
            "controls": config["controls"],
            # The same bound for both phases of an episode.
            "grade_limit_s": time_limit_s,
        },
        "system": {"repository": system[0], "commit": system[1]},
        "decision_rule": CONFORMANCE_RULE,
    }
    return manifest


def evidence_of(
    store: TrackingStore, run_id: str, kind: str, catalog: dict, time_limit_s: float
) -> dict:
    """The `conformance_evidence` document of one conformance run, from its rows and files.

    The arm row gives the status, the failures, `ended_within_limit` (no `deadline` step),
    and `graded_within_limit` (no `grade` step); the `harness_log` row `grade_requested`
    gives the grade request; the rows `submit` and `probe` give the submission and the
    probes, `agent_home` from the container of `kind` and `workspace_mount` from the
    environment container; the two `records.jsonl` files in the artifact root give every
    stdout line as the harness read it. The episode's `grade_limit_s` is its
    `time_limit_s`.
    """
    run = store.runs.run(run_id)
    if run is None:
        raise ValueError(f"the store holds no run {run_id}")
    [arm] = store.runs.arms(run_id)
    log = store.runs.log_rows(run_id, arm.name)
    submit = next((row.details for row in log if row.event == "submit"), None)
    probes = {
        (row.details["name"], row.details["writer"]): row.details["output"]
        for row in log
        if row.event == "probe"
    }
    receipt = submit["receipt"] if submit else None
    grade = next((row.details for row in log if row.event == "grade_requested"), None)
    records = {}
    for writer in ("system", "environment"):
        path = (Path(run.artifact_root) / "stages" / "001" / "arms" / arm.name /
                "telemetry" / writer / RECORD_FILE)  # fmt: skip
        records[writer] = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    control_route = probes.get(("control_route", "system"))
    agent_home = probes.get(("agent_home", kind))
    workspace_mount = probes.get(("workspace_mount", "environment"))
    return {
        "contract_version": CONTRACT_VERSION,
        "kind": kind,
        "catalog": catalog,
        "time_limit_s": time_limit_s,
        "grade_limit_s": time_limit_s,
        "arm": {
            "status": arm.status,
            "failures": [{"step": f["step"], "message": f["message"]} for f in arm.failures],
            "ended_within_limit": not any(f["step"] == "deadline" for f in arm.failures),
            "graded_within_limit": not any(f["step"] == "grade" for f in arm.failures),
        },
        "grade": {
            "requested": grade is not None,
            "terminal_seq_before": grade["terminal_seq_before"] if grade else None,
        },
        "submit": {
            "status": submit["status"] if submit else 0,
            "receipt": receipt if isinstance(receipt, dict) else None,
        },
        "records": records,
        "probes": {
            "config_file": probes.get(("config_file", "system")),
            "control_route": control_route if isinstance(control_route, int) else None,
            "agent_home": agent_home if isinstance(agent_home, str) and agent_home else None,
            "workspace_mount": (
                workspace_mount if isinstance(workspace_mount, str) and workspace_mount else None
            ),
        },
    }


def run_episode(
    store: TrackingStore,
    runtime: DockerRuntime,
    system: Attempt | VersionRow,
    environment: Attempt | VersionRow,
    under_test: Attempt,
    time_limit_s: float,
    output_root: Path,
) -> tuple[str, dict]:
    """One conformance episode: a run of kind `conformance` under the version under test,
    the arm on the same code as an experiment arm with no login handed, the evidence written
    and validated. Return the run id and the evidence document (of the kind under test)."""
    version_id = under_test.version_id
    run_id = _make_run_id()
    root = output_root / "conformance" / version_id / run_id
    root.mkdir(parents=True)
    manifest_data = conformance_manifest(
        version_id,
        (system.repository if isinstance(system, VersionRow) else system.repository.name,
         system.commit, system.catalog),
        (environment.repository if isinstance(environment, VersionRow)
         else environment.repository.name, environment.commit, environment.catalog),
        time_limit_s,
    )  # fmt: skip
    text = json_text(manifest_data, indent=2) + "\n"
    manifest = parse_experiment_manifest(text.encode("utf-8"), version_id)
    manifest_path = root / MANIFEST_FILE
    manifest_path.write_text(text, encoding="utf-8")
    configuration = manifest.configuration(CONFORMANCE_ARM)
    identity = {
        "kind": "conformance",
        "version_under_test": version_id,
        "system_repository": manifest.system.repository,
        "system_version": system.version_id if isinstance(system, Attempt) else system.id,
        "system_commit": system.commit,
        "system_image": system.tag,
        "system_image_id": system.image_id,
        "environment_repository": manifest.environment.repository,
        "environment_version": (
            environment.version_id if isinstance(environment, Attempt) else environment.id
        ),
        "environment_commit": environment.commit,
        "environment_image": environment.tag,
        "environment_image_id": environment.image_id,
        "contract_version": CONTRACT_VERSION,
        "seed": manifest.seed,
        "configuration_hashes": {CONFORMANCE_ARM: configuration_hash(configuration)},
    }
    plan = [
        {
            "name": CONFORMANCE_ARM,
            "key": f"{run_id}-s1-{CONFORMANCE_ARM}",
            "configuration": configuration,
            "configuration_hash": configuration_hash(configuration),
        }
    ]
    store.runs.create(
        run_id, version_id, utc_now(), str(root), str(manifest_path),
        manifest.model_dump(mode="json"), identity, plan, kind="conformance",
    )  # fmt: skip
    declared = {
        "system": frozenset(measurement_names(system.catalog)),
        "environment": frozenset(measurement_names(environment.catalog)),
    }
    spec = manifest.arm_spec(
        CONFORMANCE_ARM, manifest.stages[0], system.tag, environment.tag,
        logins=(), declared=declared, probes=STANDARD_PROBES,
    )  # fmt: skip
    failures = []
    try:
        run_arm(runtime, store, run_id, CONFORMANCE_ARM, spec, root)
    except Exception as error:  # An error of the harness itself. The run is kept in full.
        failures.append(
            {"step": "arm", "arm": CONFORMANCE_ARM, "message": f"{type(error).__name__}: {error}"}
        )
    arms = store.runs.arms(run_id)
    store.runs.finish(run_id, run_status(arms, failures, False), None, None, failures, utc_now())
    evidence = evidence_of(store, run_id, under_test.kind, under_test.catalog, time_limit_s)
    (root / EVIDENCE_FILE).write_text(json_text(evidence, indent=2) + "\n", encoding="utf-8")
    validate("conformance_evidence", evidence)
    return run_id, evidence


def version_row(
    attempt: Attempt,
    control_id: str,
    passed: bool,
    checks: list[Check],
    counterpart: str | None,
    run_id: str | None,
) -> dict:
    return {
        "id": attempt.version_id,
        "repository": attempt.repository.name,
        "commit": attempt.commit,
        "tag": attempt.tag,
        "image_id": attempt.image_id,
        "catalog": attempt.catalog,
        "passed": passed,
        "checks": [list(check) for check in checks],
        "log": attempt.log,
        "contract_version": CONTRACT_VERSION,
        "control_id": control_id,
        "counterpart": counterpart,
        "conformance_run_id": run_id,
        "built_at": utc_now(),
    }


def build_version(
    store: TrackingStore,
    control_id: str,
    runtime: DockerRuntime | None = None,
    output_root: str | Path = "runs",
) -> VersionRow:
    """Act on one `build` row: build, judge, and record one version. Return its row.

    A refusal before any build acts the row with `refused` and raises `BuildRefused`. Every
    temporary directory is removed in every case.
    """
    request = build_row(store, control_id)
    runtime = runtime or DockerRuntime()
    work = Path(tempfile.mkdtemp(prefix="telos-build-"))
    try:
        try:
            under_test = take_tree(store, request.repository, request.commit, work)
            partner_row = store.inventory.latest_passed(
                request.counterpart_repository, request.counterpart_commit
            )
            partner = None
            if partner_row is None:
                partner = take_tree(
                    store, request.counterpart_repository, request.counterpart_commit, work
                )
                if partner.kind != counterpart_kind(under_test.kind):
                    raise BuildRefused(
                        f"the counterpart {partner.repository.name} is a {partner.kind}, not "
                        f"an {counterpart_kind(under_test.kind)}"
                    )
        except BuildRefused as refusal:
            store.controls.act(control_id, utc_now(), outcome={"refused": str(refusal)})
            raise
        root = Path(output_root).resolve()
        build_image(runtime, under_test, root)
        if partner is not None:
            build_image(runtime, partner, root)
        other = partner_row if partner is None else partner
        run_id = None
        checks = list(under_test.checks)
        partner_checks = list(partner.checks) if partner is not None else []
        if under_test.built and (partner is None or partner.built):
            system, environment = (
                (under_test, other) if under_test.kind == "system" else (other, under_test)
            )
            run_id, evidence = run_episode(
                store, runtime, system, environment, under_test, request.time_limit_s, root,
            )  # fmt: skip
            checks += judge_episode(under_test.kind, evidence)
            if partner is not None:
                # The same run, read as the evidence of the partner's kind: its own catalog
                # and its own container's `agent_home` probe.
                partner_evidence = evidence_of(
                    store, run_id, partner.kind, partner.catalog, request.time_limit_s
                )
                partner_checks += judge_episode(partner.kind, partner_evidence)
        passed = run_id is not None and all(ok for _, ok, _ in checks)
        counterpart_id = (
            None
            if run_id is None
            else (partner.version_id if partner is not None else partner_row.id)
        )
        row = store.inventory.version(
            version_row(under_test, control_id, passed, checks, counterpart_id, run_id)
        )
        outcome = {"version": row.id, "passed": passed}
        if partner is not None:
            partner_passed = run_id is not None and all(ok for _, ok, _ in partner_checks)
            partner_version = store.inventory.version(
                version_row(partner, control_id, partner_passed, partner_checks,
                            None if run_id is None else row.id, run_id)
            )  # fmt: skip
            outcome["counterpart_version"] = partner_version.id
            outcome["counterpart_passed"] = partner_passed
        if run_id is not None:
            root = Path(store.runs.run(run_id).artifact_root)
            (root / EXPORT_FILE).write_text(
                json_text(export_run(store, run_id), indent=2) + "\n", encoding="utf-8"
            )
        store.controls.act(control_id, utc_now(), outcome=outcome)
        return row
    finally:
        shutil.rmtree(work, ignore_errors=True)


def first_failed(row: VersionRow) -> str | None:
    """The name of the first failed check of a version, or None when every check passed."""
    for name, passed, _ in row.checks or []:
        if not passed:
            return name
    return None


def format_version(row: VersionRow) -> str:
    """One line of `telos-experiment inventory`."""
    failed = first_failed(row)
    if row.passed:
        state = "passed"
    elif failed:
        state = f"failed {failed}"
    elif row.image_id is None:
        state = "did not build"
    else:
        state = "failed"
    return f"  {row.id}  {row.commit[:12]}  {state}  {row.built_at}"
