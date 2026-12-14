import json
import subprocess
from pathlib import Path

import pytest
import yaml
from telos_contracts import examples_dir

from telos_experiments import inventory as inventory_port
from telos_experiments.logins import LOGINS
from telos_experiments.tracking import TrackingStore

ROOT = Path(__file__).resolve().parents[1]
SMOKE = ROOT / "experiments/smoke/manifest.yaml"

# The experiment manifest of the tests: one claim, two arms that differ in one slot. The two
# pairs it names have one passed version row each in the `inventory` fixture; the stub
# runtime knows the two tags.
COMMIT = "a" * 40
ENV_COMMIT = "e" * 40
SYSTEM_TAG = f"telos-core:{COMMIT}"
ENVIRONMENT_TAG = f"telos-sim-puzzle:{ENV_COMMIT}"
IMAGES = {SYSTEM_TAG: {}, ENVIRONMENT_TAG: {}}
RULE = {
    "metric": "score",
    "supported_if_difference_at_least": 0.10,
    "not_supported_if_difference_at_most": 0.0,
}
CARD = {
    "title": "Truth derivation, full form against null form",
    "question": "Does the full form increase the score?",
    "hypothesis": "The full form gives the agent a better next step.",
    "prediction": "The score of the test arm is at least 0.10 higher.",
    "falsifier": "The score of the test arm is not higher.",
    "tags": [],
    "parent_question": "Q2",
    "depends_on": "none",
}


def example_configuration() -> dict:
    path = examples_dir() / "episode-001/configuration.json"
    return json.loads(path.read_text(encoding="utf-8"))


def example_catalog(kind: str) -> dict:
    path = examples_dir() / "catalogs" / f"{kind}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def passed_version(
    store: TrackingStore, name: str, commit: str, tag: str, catalog: dict, version_id: str,
    built_at: str = "2026-09-21T00:00:00+00:00",
):
    """A passed version row, as the build process leaves one. The image id is what the stub
    runtime answers for the tag."""
    return store.inventory.version(
        {"id": version_id, "repository": name, "commit": commit, "tag": tag,
         "image_id": f"sha256:{tag}-id", "catalog": catalog, "passed": True,
         "checks": [["catalog-json", True, ""]], "log": "built by the fixture",
         "contract_version": "0.9.0", "control_id": "ctl-fixture", "counterpart": None,
         "conformance_run_id": None, "built_at": built_at}
    )  # fmt: skip


def failed_version(store: TrackingStore, name: str, commit: str, tag: str, version_id: str):
    """A version row that did not pass: the image built, the catalog was read, and the episode
    ended with no terminal record. `terminal` is its first failed check."""
    return store.inventory.version(
        {"id": version_id, "repository": name, "commit": commit, "tag": tag,
         "image_id": f"sha256:{tag}-id", "catalog": None, "passed": False,
         "checks": [["catalog-json", True, ""], ["system-ready", True, ""],
                    ["terminal", False, "no terminal record"]],
         "log": "built by the fixture; the episode ended with no terminal",
         "contract_version": "0.9.0", "control_id": "ctl-fixture", "counterpart": None,
         "conformance_run_id": None, "built_at": "2026-09-21T00:00:01+00:00"}
    )  # fmt: skip


def with_slot(configuration: dict, slot: str, form: str, params: dict | None = None) -> dict:
    changed = json.loads(json.dumps(configuration))
    changed["slots"][slot] = {"form": form, "params": params or {}}
    return changed


def variable_of(arms: dict) -> str:
    """The variable the arms fit: `none` for one arm or identical arms, `slot` for one
    differing key, else `configuration`."""
    names = list(arms)
    first = arms[names[0]]["slots"]
    differing = set()
    for name in names[1:]:
        slots = arms[name]["slots"]
        differing |= {key for key in set(first) | set(slots) if first.get(key) != slots.get(key)}
    if not differing:
        return "none"
    return "slot" if len(differing) == 1 else "configuration"


def git(path: Path, *args: str) -> str:
    """One git command in a test repository, with a fixed identity."""
    done = subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
         "-c", "commit.gpgsign=false", "-C", str(path), *args],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return done.stdout.strip()


def make_repository(path: Path, files: dict[str, str], message: str = "first") -> str:
    """A git repository at `path` with one commit that holds `files`. Return the commit hash."""
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-q", "-b", "main")
    return commit_files(path, files, message)


def commit_files(path: Path, files: dict[str, str], message: str) -> str:
    """Write `files` into the repository at `path` and commit them. Return the commit hash."""
    for name, text in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text, encoding="utf-8")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", message)
    return git(path, "rev-parse", "HEAD")


# A Dockerfile that meets the standard: the contracts from the named context, no ARG, no LABEL.
DOCKERFILE = (
    "FROM python:3.12-slim\n"
    "COPY --from=contracts . /tmp/contracts\n"
    "RUN pip install /tmp/contracts\n"
    'ENTRYPOINT ["/start.sh"]\n'
)


@pytest.fixture
def repository_factory(tmp_path):
    """A tiny git repository under `<tmp>/repositories/<name>` with a Dockerfile at the root."""

    def make(name: str, files: dict[str, str] | None = None, message: str = "first") -> Path:
        path = tmp_path / "repositories" / name
        make_repository(path, {"Dockerfile": DOCKERFILE, **(files or {})}, message)
        return path

    return make


@pytest.fixture
def store(tmp_path) -> TrackingStore:
    return TrackingStore(tmp_path / "tracking.db")


@pytest.fixture
def inventory(store, repository_factory) -> dict:
    """`telos-core` and `telos-sim-puzzle` registered, one passed version row each, with the
    example catalogs. The tags are what the stub runtime knows."""
    inventory_port.register(store, "system", "telos-core", repository_factory("telos-core"), "test")
    inventory_port.register(
        store, "environment", "telos-sim-puzzle", repository_factory("telos-sim-puzzle"), "test"
    )
    system = passed_version(
        store, "telos-core", COMMIT, SYSTEM_TAG, example_catalog("system"), "ver-fixture-system"
    )
    environment = passed_version(
        store, "telos-sim-puzzle", ENV_COMMIT, ENVIRONMENT_TAG, example_catalog("environment"),
        "ver-fixture-environment",
    )  # fmt: skip
    return {"system": system, "environment": environment, "images": dict(IMAGES), "store": store}


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    """The home of the harness process for the test: the two login files of the table, each
    with a secret, next to files that are not logins. `HOME` points here, so the runner reads
    nothing of the real home of this computer."""
    home = tmp_path / "home"
    for login in LOGINS:
        (home / login.file).parent.mkdir(parents=True)
        (home / login.file).write_text(f'{{"token": "secret-{login.name}"}}')
    (home / ".codex/history.jsonl").write_text("a session\n")
    (home / ".claude/settings.json").write_text("{}")
    monkeypatch.setenv("HOME", str(home))
    return home


@pytest.fixture
def empty_home(home) -> Path:
    """The same home with no login file: this computer holds no login."""
    for login in LOGINS:
        (home / login.file).unlink()
    return home


@pytest.fixture
def experiment_factory(tmp_path, home, inventory):
    """A manifest in `<tmp>/experiments/<directory>/manifest.yaml`, naming the two pairs of
    the `inventory` fixture. `extra` adds fields the parser does not know."""

    def make(*, arms=None, seed=1, rule=None, card=None, directory="E001",
             experiment_id="E001", commit=COMMIT, system_repository="telos-core",
             environment_repository="telos-sim-puzzle", environment_commit=ENV_COMMIT,
             grade_limit_s=10, controls=None, variable=None, repeats=1,
             extra=None) -> Path:  # fmt: skip
        control = example_configuration()
        if arms is None:
            arms = {"control": control, "test": with_slot(control, "truth_derivation", "full")}
        data = {
            "kind": "experiment",
            "experiment_id": experiment_id,
            "card": card if card is not None else CARD,
            "initial_workspace": None,
            "stages": [{"name": "stage-1", "task": "Solve the puzzle.",
                        "task_requirements": None}],
            "seed": seed,
            "variable": variable or variable_of(arms),
            "repeats": repeats,
            "arms": arms,
            "environment": {
                "repository": environment_repository,
                "commit": environment_commit,
                "variant": "word-on-page",
                "difficulty": {},
                "controls": controls if controls is not None else {},
                "grade_limit_s": grade_limit_s,
            },  # fmt: skip
            "system": {"repository": system_repository, "commit": commit},
            "decision_rule": rule or RULE,
            **(extra or {}),
        }
        path = tmp_path / "experiments" / directory / "manifest.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(data, sort_keys=False))
        return path

    return make


@pytest.fixture
def smoke():
    return SMOKE


@pytest.fixture
def definition(tmp_path):
    """An editable fixture copy, never a mutation of the canonical smoke definition."""
    directory = tmp_path / "definition"
    directory.mkdir()
    (directory / "episodes.jsonl").write_bytes(SMOKE.with_name("episodes.jsonl").read_bytes())
    path = directory / "manifest.yaml"
    path.write_bytes(SMOKE.read_bytes())
    return path


def update_manifest(path, **changes):
    data = yaml.safe_load(path.read_text())
    data.update(changes)
    path.write_text(yaml.safe_dump(data, sort_keys=False))
