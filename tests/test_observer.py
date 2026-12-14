"""The observer over the store. The runs come from `run_experiment` with the runtime double on
a store in `tmp_path`, from the repository's own manifests. The inventory is two tiny git
repositories, `stub-system` and `stub-environment`, registered on the site. The observer itself
has no runtime double: it reads rows and checkouts. No model call, no container."""

import html as html_text
import json
import os
import re
import subprocess
import sys
import threading
import time
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
from urllib.parse import quote

import pytest
import yaml
from catalog_stub import ENVIRONMENT, SYSTEM, with_extra_form
from conftest import (
    DOCKERFILE,
    commit_files,
    failed_version,
    git,
    make_repository,
    passed_version,
)
from docker_stub import StubRuntime, example_records
from telos_contracts import examples_dir

from telos_experiments import control
from telos_experiments import inventory as inventory_port
from telos_experiments.build import build_version
from telos_experiments.experiment import run_experiment
from telos_experiments.experiment_group import ExperimentGroup, write_group
from telos_experiments.experiment_manifest import parse_experiment_manifest
from telos_experiments.stream import RECORD_FILE, RecordStream
from telos_experiments.tracking import TrackingStore
from telos_experiments.validation import ExperimentValidationError
from telos_experiments.wake import DIRECTORY_MASK, Inotify, Wake
from telos_observer.app import Observer
from telos_observer.config import ConfigError, load_config
from telos_observer.launch import manifest_bytes

ROOT = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
RUN_ID = "run-20260918T000000Z-abcdef12"
ENVOY_RUN_ID = "run-20260918T003000Z-0e0e0e0e"
LIVE_RUN_ID = "run-20260918T010000Z-12345678"
CARD = {
    "title": "The first section, beta form against the null form",
    "question": "Does beta_form increase the score?",
    "hypothesis": "beta_form gives the agent a better next step.",
    "prediction": "The score of the test arm is at least 0.10 higher.",
    "falsifier": "The score of the test arm is not higher.",
    "tags": ["section-alpha", "pilot"],
    "parent_question": "Q2",
    "depends_on": "none",
}
RULE = {
    "metric": "score",
    "supported_if_difference_at_least": 0.10,
    "not_supported_if_difference_at_most": 0.0,
}
# The two stub repositories of the site, by kind, and the catalog each version row holds.
STUBS = {"system": "stub-system", "environment": "stub-environment"}
CATALOGS = {"stub-system": SYSTEM, "stub-environment": ENVIRONMENT}


# The fixtures


def example_configuration() -> dict:
    path = examples_dir() / "episode-001/configuration.json"
    return json.loads(path.read_text(encoding="utf-8"))


def example_catalog(name: str) -> dict:
    return json.loads((examples_dir() / "catalogs" / f"{name}.json").read_text(encoding="utf-8"))


def with_section(configuration: dict, section: str, form: str) -> dict:
    changed = json.loads(json.dumps(configuration))
    changed["slots"][section] = {"form": form, "params": {}}
    return changed


def stub_checkout(site: Path, name: str) -> Path:
    return site / "repositories" / name


def make_stub_checkout(site: Path, name: str) -> None:
    """Three commits: the first gets a passed version row, the second none, the third (the
    head) a failed one. The Dockerfile meets the standard."""
    path = stub_checkout(site, name)
    make_repository(path, {"Dockerfile": DOCKERFILE}, "the first commit")
    commit_files(path, {"README.md": "second\n"}, "the second commit")
    commit_files(path, {"README.md": "third\n"}, "the third commit")


def stub_commits(site: Path, name: str) -> dict[str, str]:
    """The three commits of a stub checkout by the state of their version: read from git."""
    newest_first = git(stub_checkout(site, name), "log", "--format=%H").splitlines()
    failed, bare, passed = newest_first
    return {"passed": passed, "bare": bare, "failed": failed}


def stub_pairs(site: Path) -> dict[str, tuple[str, str]]:
    """The two passed pairs of the site, by kind."""
    return {kind: (name, stub_commits(site, name)["passed"]) for kind, name in STUBS.items()}


def manifest_data(experiment_id: str, card: dict, pairs: dict, tags=None, controls=None) -> dict:
    control = example_configuration()
    return {
        "kind": "experiment",
        "experiment_id": experiment_id,
        "card": {**card, "tags": list(card["tags"] if tags is None else tags)},
        "initial_workspace": None,
            "stages": [{"name": "stage-1", "task": "Solve the puzzle.",
                    "task_requirements": None}],
        "seed": 1,
        "variable": "slot",
        "repeats": 1,
        "arms": {"control": control, "test": with_section(control, "truth_derivation", "full")},
        "environment": {
            "repository": pairs["environment"][0],
            "commit": pairs["environment"][1],
            "variant": "word-on-page",
            "difficulty": {},
            "controls": dict(controls or {}),
            "grade_limit_s": 10,
        },  # fmt: skip
        "system": {"repository": pairs["system"][0], "commit": pairs["system"][1]},
        "decision_rule": RULE,
    }


def pairs_of(manifest_path: Path) -> list[tuple[str, str, str]]:
    """(kind, repository, commit) of the two pairs a manifest names."""
    data = yaml.safe_load(manifest_path.read_text())
    return [(kind, data[kind]["repository"], data[kind]["commit"])
            for kind in ("system", "environment")]  # fmt: skip


def catalog_for(kind: str, repository: str) -> dict:
    return CATALOGS.get(repository) or example_catalog(kind)


def runtime_for(manifest_path: Path, **kwargs) -> StubRuntime:
    """A runtime double that knows the tags and the catalogs of the manifest's pairs."""
    images = {}
    catalogs = {}
    for kind, repository, commit in pairs_of(manifest_path):
        tag = f"{repository}:{commit}"
        images[tag] = {}
        catalogs[tag] = catalog_for(kind, repository)
    return StubRuntime(images, catalogs=catalogs, **kwargs)


def register_pairs(store: TrackingStore, site: Path, manifest_path: Path) -> None:
    """The inventory of the site: each pair of the manifest registered (a tiny git repository
    under the site) with one passed version row whose tag the runtime double knows."""
    for kind, repository, commit in pairs_of(manifest_path):
        if store.inventory.repository(repository) is None:
            checkout = stub_checkout(site, repository)
            if not checkout.is_dir():
                make_repository(checkout, {"Dockerfile": DOCKERFILE})
            inventory_port.register(store, kind, repository, checkout, "test")
        if store.inventory.latest_passed(repository, commit) is None:
            passed_version(store, repository, commit, f"{repository}:{commit}",
                           catalog_for(kind, repository),
                           f"ver-{repository}-{commit[:8]}")  # fmt: skip


def write_live_run(
    store: TrackingStore, site: Path, experiment_id: str, run_id: str = LIVE_RUN_ID
) -> None:
    """A run in progress: the run row, the control arm running with half of its records."""
    path = site / "experiments" / experiment_id / "manifest.yaml"
    manifest = parse_experiment_manifest(path.read_bytes(), experiment_id)
    root = site / "runs/experiments" / experiment_id / run_id
    plan = [
        {"name": arm, "key": f"{run_id}-s1-{arm}",
         "configuration": manifest.configuration(arm), "configuration_hash": "b" * 64}
        for arm in manifest.arm_names
    ]  # fmt: skip
    store.runs.create(
        run_id, experiment_id, "2026-09-18T01:00:00+00:00", str(root), str(path),
        manifest.model_dump(mode="json"), {"seed": 1}, plan,
    )  # fmt: skip
    store.runs.update_arm(run_id, "control", status="running",
                          started_at="2026-09-18T01:00:01+00:00")  # fmt: skip
    store.runs.log(run_id, "control", "2026-09-18T01:00:01+00:00", "arm_start", {})
    for line in example_records("system")[:6]:
        assert store.ingest.record(run_id, "control", "system", line) is None
    # The system's phase ended in 12 s; the grade was requested and has not come.
    for when, event, details in (
        ("2026-09-18T01:00:02+00:00", "submitted", {"submission_id": "s-1"}),
        ("2026-09-18T01:00:14+00:00", "terminal", {"writer": "system", "seq": 12}),
        ("2026-09-18T01:00:15+00:00", "stopped", {"container": "system-0123456789ab"}),
        ("2026-09-18T01:00:16+00:00", "grade_requested",
         {"container": "environment-0123456789ab", "terminal_seq_before": None}),
    ):
        store.runs.log(run_id, "control", when, event, details)


@pytest.fixture
def site(tmp_path, home) -> Path:
    """A root with observer.yaml, a store, the two stub checkouts registered with their
    version rows, three experiments with runs (each handed the two logins of the fixture
    home), an archived one, and the repository's own `envoy` and `smoke` manifests."""
    (tmp_path / "notes").mkdir()
    (tmp_path / "notes/plan.txt").write_text("not a repository\n")
    (tmp_path / "logs").mkdir()
    config = {
        "harness_command": [sys.executable, str(TESTS / "launch_stub.py"), "--log",
                            str(tmp_path / "logs/launch.log")],
        "output_root": "runs",
        "tracking_db": "tracking.db",
    }  # fmt: skip
    (tmp_path / "observer.yaml").write_text(yaml.safe_dump(config, sort_keys=False))
    for name in STUBS.values():
        make_stub_checkout(tmp_path, name)
    pairs = stub_pairs(tmp_path)
    for experiment_id, tags in (("E001", ["section-alpha"]), ("E002", ["pilot"])):
        path = tmp_path / "experiments" / experiment_id / "manifest.yaml"
        path.parent.mkdir(parents=True)
        controls = {"judge": "second"} if experiment_id == "E001" else {}
        data = manifest_data(experiment_id, CARD, pairs, tags, controls)
        path.write_bytes(manifest_bytes(data))
    path = tmp_path / "experiments/archive/E003/manifest.yaml"
    path.parent.mkdir(parents=True)
    path.write_bytes(manifest_bytes(manifest_data("E003", CARD, pairs, ["old"])))
    # The repository's manifests: `envoy` is an experiment; `smoke` is another kind.
    for name in ("envoy", "smoke"):
        data = yaml.safe_load((ROOT / "experiments" / name / "manifest.yaml").read_text())
        path = tmp_path / "experiments" / name / "manifest.yaml"
        path.parent.mkdir(parents=True)
        path.write_text(yaml.safe_dump(data, sort_keys=False))
    store = TrackingStore(tmp_path / "tracking.db")
    for experiment_id in ("E001", "E002", "envoy"):
        register_pairs(store, tmp_path, tmp_path / "experiments" / experiment_id / "manifest.yaml")
    for name in STUBS.values():
        failed = stub_commits(tmp_path, name)["failed"]
        failed_version(store, name, failed, f"{name}:{failed}", f"ver-{name}-failed")
    for experiment_id, run_id in (("E001", RUN_ID), ("envoy", ENVOY_RUN_ID)):
        manifest = tmp_path / "experiments" / experiment_id / "manifest.yaml"
        start = control.start(store, manifest, "test")
        run = run_experiment(manifest, tmp_path / "runs", control_id=start.id, run_id=run_id,
                             runtime=runtime_for(manifest), store=store)  # fmt: skip
        assert run.run.status == "completed", run.run.failures
    write_live_run(store, tmp_path, "E002")
    store.close()
    return tmp_path


class Client:
    """A WSGI client. It calls the application; no socket."""

    def __init__(self, app: Observer) -> None:
        self.app = app

    def stream(self, method: str, path: str, form: dict | None = None, last_event_id=None):
        """The status, the headers, and the body as the application returns it: an iterable
        of chunks, which an event stream yields as they come."""
        query = ""
        if "?" in path:
            path, query = path.split("?", 1)
        body = b""
        if form is not None:
            from urllib.parse import urlencode

            body = urlencode(form).encode()
        environ = {
            "REQUEST_METHOD": method,
            "PATH_INFO": path,
            "QUERY_STRING": query,
            "CONTENT_LENGTH": str(len(body)),
            "CONTENT_TYPE": "application/x-www-form-urlencoded",
            "wsgi.input": BytesIO(body),
        }
        if last_event_id is not None:
            environ["HTTP_LAST_EVENT_ID"] = last_event_id
        result = {}

        def start_response(status, headers):
            result["status"] = status
            result["headers"] = dict(headers)

        chunks = self.app(environ, start_response)
        return result["status"], result["headers"], chunks

    def request(self, method: str, path: str, form: dict | None = None):
        status, headers, chunks = self.stream(method, path, form)
        return status, headers, b"".join(chunks).decode("utf-8")

    def get(self, path: str):
        return self.request("GET", path)

    def post(self, path: str, form: dict):
        return self.request("POST", path, form)


def observer(site: Path) -> Observer:
    return Observer(load_config(site / "observer.yaml"))


@pytest.fixture
def client(site) -> Client:
    return Client(observer(site))


def launches(site: Path, count: int = 0) -> list[list[str]]:
    """The arguments the launch stub got: `count` lines of its log, waited for up to 30 s on
    the kernel's watch of the log directory, as the harness waits on a record file."""
    path = site / "logs/launch.log"
    path.parent.mkdir(exist_ok=True)
    inotify = Inotify()
    inotify.add(path.parent, DIRECTORY_MASK)
    wake = Wake(inotify)
    deadline = time.monotonic() + 30
    try:
        while True:
            lines = path.read_text().splitlines() if path.is_file() else []
            if len(lines) >= count or time.monotonic() > deadline:
                return [json.loads(line) for line in lines]
            wake.wait(deadline)
    finally:
        wake.close()


def store_args(site: Path) -> list[str]:
    return ["--output-root", str(site / "runs"), "--db", str(site / "tracking.db")]


def launch_args(site: Path, manifest: Path, control_id: str) -> list[str]:
    return ["experiment", str(manifest), *store_args(site), "--control", control_id]


def build_args(site: Path, control_id: str) -> list[str]:
    return ["build", *store_args(site), "--control", control_id]


def start_rows(site: Path, experiment_id: str):
    store = TrackingStore(site / "tracking.db")
    return [r for r in store.controls.rows(experiment_id=experiment_id) if r.command == "start"]


def build_rows(site: Path):
    store = TrackingStore(site / "tracking.db")
    return [r for r in store.controls.rows() if r.command == "build"]


def rows(html: str) -> list[dict]:
    pattern = (
        r'<tr class="experiment" data-experiment="([^"]+)" data-href="[^"]*"\s+'
        r'data-verdict="([^"]*)" data-status="([^"]*)"'
    )
    return [{"id": i, "verdict": v, "status": s} for i, v, s in re.findall(pattern, html)]


def form_address(site: Path) -> str:
    """The address of the form: the two passed pairs of the site."""
    pairs = stub_pairs(site)
    return (f"/new?system={pairs['system'][0]}&system_commit={pairs['system'][1]}"
            f"&environment={pairs['environment'][0]}&environment_commit={pairs['environment'][1]}")


def complete_form(**changes) -> dict:
    form = {
        "card.title": "A title",
        "card.question": "Is it so?",
        "card.hypothesis": "It is so because.",
        "card.prediction": "The score rises by 0.1.",
        "card.falsifier": "The score does not rise.",
        "card.tags": "pilot, alpha",
        "card.parent_question": "Q1",
        "card.depends_on": "none",
        "stages": "stage-1",
        "stage.stage-1.task": "Solve the puzzle.",
        "stage.stage-1.task_requirements": "",
        "arms": "control,test",
        "arm.control.section.alpha": "null_form",
        "arm.control.section.gamma": "null_form",
        "arm.control.control.agent_harness": "stub-agent",
        "arm.control.control.model_id": "stub-model",
        "arm.control.control.reasoning_effort": "medium",
        "arm.test.section.alpha": "beta_form",
        "arm.test.param.alpha.beta_form.width": "4",
        "arm.test.section.gamma": "null_form",
        "arm.test.control.agent_harness": "stub-agent",
        "arm.test.control.model_id": "stub-model",
        "arm.test.control.reasoning_effort": "medium",
        "seed": "2",
        "variant": "one-page",
        "difficulty.stages": "2",
        "environment.control.judge": "second",
        "grade_limit_s": "45",
        "start_state": "empty",
        "limits.confidence_threshold": "0.9",
        "limits.time_limit_s": "600",
        "limits.spending_limit_usd": "1.0",
        "rule.metric": "score",
        "rule.supported_if_difference_at_least": "0.1",
        "rule.not_supported_if_difference_at_most": "0",
        "variable": "slot",
        "repeats": "1",
    }
    form.update(changes)
    return form


class LaunchFields(HTMLParser):
    """Read the controls a browser would submit from the rendered launch form."""

    def __init__(self) -> None:
        super().__init__()
        self.fields = {}
        self.action = ""
        self.inside = False
        self.textarea = None
        self.select = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form" and attrs.get("id") == "launch":
            self.inside = True
            self.action = attrs["action"]
        if not self.inside:
            return
        if tag == "input" and attrs.get("name"):
            if attrs.get("type") not in ("radio", "checkbox") or "checked" in attrs:
                self.fields[attrs["name"]] = attrs.get("value", "")
        elif tag == "textarea":
            self.textarea = attrs.get("name")
            if self.textarea:
                self.fields[self.textarea] = ""
        elif tag == "select":
            self.select = attrs.get("name")
        elif tag == "option" and self.select and "selected" in attrs:
            self.fields[self.select] = attrs.get("value", "")

    def handle_data(self, data):
        if self.textarea:
            self.fields[self.textarea] += data

    def handle_endtag(self, tag):
        if tag == "textarea":
            self.textarea = None
        elif tag == "select":
            self.select = None
        elif tag == "form" and self.inside:
            self.inside = False


# The ledger


def test_the_ledger_joins_the_manifests_with_the_runs_of_the_store(client):
    status, _, html = client.get("/")
    assert status == "200 OK"
    assert rows(html) == [
        {"id": "E001", "verdict": "not_supported", "status": "completed"},
        {"id": "E002", "verdict": "running", "status": "running"},
        {"id": "envoy", "verdict": "not_supported", "status": "completed"},
    ]
    assert "E003" not in html and "smoke" not in html
    # The key that differs, its two forms, and the difference of the metric.
    assert re.search(r'<span class="key-name">truth_derivation</span>', html)
    assert "control = null_form" in html and "test = full" in html
    e001 = html.split('data-experiment="E001"')[1].split("</tr>")[0]
    assert '<td class="n">0</td>' in e001  # 0.9302 - 0.9302
    # The envoy row shows the score of each of its two arms.
    envoy = html.split('data-experiment="envoy"')[1].split("</tr>")[0]
    assert 'data-scores="0.9302 / 0.9302"' in envoy


def test_the_tag_filter_shows_one_experiment(client):
    status, _, html = client.get("/?tag=pilot")
    assert status == "200 OK"
    assert [r["id"] for r in rows(html)] == ["E002"]
    assert 'href="/?tag=section-alpha"' in html and 'href="/?tag=pilot"' in html
    _, _, html = client.get("/?tag=nothing")
    assert rows(html) == []


def test_archive_moves_the_manifest_and_the_artifact_root(client, site):
    status, headers, _ = client.post("/experiments/E001/archive", {"archive": "E001"})
    assert status == "303 See Other" and headers["Location"] == "/"
    assert not (site / "experiments/E001").exists()
    assert (site / "experiments/archive/E001/manifest.yaml").is_file()
    assert not (site / "runs/experiments/E001").exists()
    assert (site / "runs/experiments/archive/E001" / RUN_ID / "run.export.json").is_file()
    _, _, html = client.get("/")
    assert [r["id"] for r in rows(html)] == ["E002", "envoy"]
    _, _, html = client.get("/archive")
    assert [r["id"] for r in rows(html)] == ["E001", "E003"]
    assert 'name="archive"' not in html and "/new" not in html.split("<main")[1]
    # The archived experiment page still shows its run: the rows stayed in the store.
    status, _, html = client.get("/experiments/E001")
    assert status == "200 OK" and 'data-verdict="not_supported"' in html


def test_archive_refuses_an_experiment_with_a_run_in_progress(client, site):
    status, _, _ = client.post("/experiments/E002/archive", {"archive": "E002"})
    assert status == "409 Conflict"
    assert (site / "experiments/E002").is_dir()


def test_archive_refuses_an_experiment_whose_start_row_is_unacted(client, site):
    control.start(TrackingStore(site / "tracking.db"),
                  site / "experiments/E001/manifest.yaml", "observer")  # fmt: skip
    status, _, html = client.post("/experiments/E001/archive", {"archive": "E001"})
    assert status == "409 Conflict" and "in progress" in html
    assert (site / "experiments/E001").is_dir()


# The stop


def test_a_stop_from_the_page_writes_one_stop_row_and_the_page_shows_it_pending(client, site):
    _, _, html = client.get("/experiments/E002")
    assert "Stop experiment" in html and "Stop control" in html and "Run again" not in html
    status, headers, _ = client.post("/experiments/E002/stop", {"scope": "experiment"})
    assert status == "303 See Other" and headers["Location"] == "/experiments/E002"
    store = TrackingStore(site / "tracking.db")
    [row] = [r for r in store.controls.rows(LIVE_RUN_ID) if r.command == "stop"]
    assert row.scope == "experiment" and row.requested_by == "observer"
    assert row.acted_at is None
    _, _, html = client.get("/experiments/E002")
    pending = html.split('data-part="pending-stop"')[1].split("</p>")[0]
    assert 'data-scope="experiment"' in pending and row.requested_at in pending
    assert "waiting for the runner" in pending


def test_arm_stop_button_targets_its_named_arm(client, site):
    status, _, _ = client.post("/experiments/E002/stop", {"scope": "arm", "arm": "control"})
    assert status == "303 See Other"
    [row] = [r for r in TrackingStore(site / "tracking.db").controls.rows(LIVE_RUN_ID)
             if r.command == "stop"]
    assert row.arm == "control" and row.scope == "arm"


def test_a_stop_on_an_experiment_with_no_run_in_progress_is_refused(client, site):
    status, _, html = client.post("/experiments/E001/stop", {"scope": "arm"})
    assert status == "409 Conflict" and "nothing to stop" in html
    assert TrackingStore(site / "tracking.db").controls.rows(RUN_ID)[1:] == []
    status, _, html = client.post("/experiments/E002/stop", {"scope": "run"})
    assert status == "409 Conflict" and "scope" in html


def test_a_stopped_run_shows_stopped_in_the_ledger_and_on_the_page(client, site):
    manifest = site / "experiments/E001/manifest.yaml"
    store = TrackingStore(site / "tracking.db")
    stopped_run_id = "run-20260918T020000Z-5109ed00"
    start = control.start(store, manifest, "test")
    def stop():
        control.stop(TrackingStore(store.path), stopped_run_id, "experiment", "test")
    run = run_experiment(manifest, site / "runs", control_id=start.id, run_id=stopped_run_id,
                         runtime=runtime_for(manifest, on_submit=stop), store=store)  # fmt: skip
    assert run.run.status == "stopped"
    _, _, html = client.get("/")
    assert rows(html)[0] == {"id": "E001", "verdict": "invalid", "status": "stopped"}
    _, _, html = client.get("/experiments/E001")
    assert 'data-part="run-status">stopped' in html
    assert html.count('class="status stopped"') >= 2  # the run list and the arms table
    assert 'class="status skipped"' in html or html.count('class="status stopped"') >= 3
    assert "Run again" in html and "Stop experiment" not in html


# The launch form


def sections(html: str, arm: str) -> list[str]:
    part = html.split(f'<div class="arm" data-arm="{arm}">')[1].split('</fieldset>')[0]
    return re.findall(r'<section class="section" data-section="([^"]+)"', part)


def test_the_form_has_one_section_for_each_catalog_section_and_one_option_for_each_form(
    client, site
):
    status, _, html = client.get(form_address(site))
    assert status == "200 OK"
    # One arm at first, the control; its editor has one section per catalog section.
    assert 'name="arms" id="arms" value="control"' in html
    assert re.findall(r'<div class="arm" data-arm="([^"]+)">', html) == ["control"]
    assert sections(html, "control") == ["alpha", "gamma", "controls"]
    assert 'name="arm.control.section.alpha" value="null_form"' in html
    assert 'name="arm.control.section.alpha" value="beta_form"' in html
    assert html.count('name="arm.control.section.gamma"') == 1
    assert 'name="arm.control.param.alpha.beta_form.width"' in html
    assert 'placeholder="3"' in html
    # The standard form is preselected.
    assert re.search(r'name="arm.control.section.alpha" value="null_form"\s+checked', html)
    assert not re.search(r'name="arm.control.section.alpha" value="beta_form"\s+checked', html)
    assert 'id="add-arm"' in html and 'name="action" value="check"' in html
    # The variants and the difficulty param of the environment catalog.
    assert 'name="variant" value="one-page" checked' in html
    assert 'name="variant" value="two-pages"' in html
    assert 'name="difficulty.stages" value="1"' in html
    assert 'name="seed" value="1"' in html
    assert "Write E004 and start it" in html


def test_a_new_form_in_the_catalog_appears_with_no_change_to_the_observer(client, site):
    # A newer passed version of the same commit, whose catalog declares one more form.
    name, commit = stub_pairs(site)["system"]
    passed_version(TrackingStore(site / "tracking.db"), name, commit, f"{name}:{commit}",
                   with_extra_form("delta_form"), "ver-stub-system-newer")  # fmt: skip
    _, _, html = client.get(form_address(site))
    assert 'name="arm.control.section.alpha" value="delta_form"' in html
    assert html.count('value="delta_form"') == 1


def test_a_complete_submit_writes_the_manifest_and_starts_the_run(client, site):
    pairs = stub_pairs(site)
    status, headers, _ = client.post(form_address(site), complete_form())
    assert status == "303 See Other", status
    assert headers["Location"] == "/experiments/E004"
    path = site / "experiments/E004/manifest.yaml"
    assert path.is_file()
    manifest = parse_experiment_manifest(path.read_bytes(), "E004")
    assert manifest.experiment_id == "E004"
    common = {
        "model": {"id": "stub-model"},
        "start_state": "empty",
        "limits": {"confidence_threshold": 0.9, "time_limit_s": 600, "spending_limit_usd": 1.0},
    }
    controls = {"agent_harness": "stub-agent", "model_id": "stub-model",
                "reasoning_effort": "medium"}  # fmt: skip
    expected = {
        "kind": "experiment",
        "experiment_id": "E004",
        "card": {
            "title": "A title",
            "question": "Is it so?",
            "hypothesis": "It is so because.",
            "prediction": "The score rises by 0.1.",
            "falsifier": "The score does not rise.",
            "tags": ["pilot", "alpha"],
            "parent_question": "Q1",
            "depends_on": "none",
        },  # fmt: skip
        "initial_workspace": None,
            "stages": [{"name": "stage-1", "task": "Solve the puzzle.",
                    "task_requirements": None}],
        "seed": 2,
        "variable": "slot",
        "repeats": 1,
        "arms": {
            "control": {
                "slots": {
                    "alpha": {"form": "null_form", "params": {}},
                    "gamma": {"form": "null_form", "params": {}},
                },
                "controls": dict(controls),
                **json.loads(json.dumps(common)),
            },  # fmt: skip
            "test": {
                "slots": {
                    "alpha": {"form": "beta_form", "params": {"width": 4}},
                    "gamma": {"form": "null_form", "params": {}},
                },
                "controls": dict(controls),
                **json.loads(json.dumps(common)),
            },  # fmt: skip
        },
        "environment": {
            "repository": "stub-environment",
            "commit": pairs["environment"][1],
            "variant": "one-page",
            "difficulty": {"stages": 2},
            "controls": {"judge": "second"},
            "grade_limit_s": 45.0,
        },  # fmt: skip
        "system": {"repository": "stub-system", "commit": pairs["system"][1]},
        "decision_rule": {
            "metric": "score",
            "supported_if_difference_at_least": 0.1,
            "not_supported_if_difference_at_most": 0.0,
        },  # fmt: skip
    }
    assert yaml.safe_load(path.read_text()) == expected
    assert yaml.safe_load(path.read_text(encoding="utf-8")) == expected
    assert "image" not in path.read_text() and "login" not in path.read_text()
    # The request is a start row as `observer`; the launch stub got its id, the store, the root.
    [row] = start_rows(site, "E004")
    assert row.requested_by == "observer" and row.acted_at is None
    assert launches(site, 1) == [launch_args(site, path, row.id)]
    # The new experiment is on the ledger, with no run yet.
    _, _, html = client.get("/")
    assert [r["id"] for r in rows(html)] == ["E001", "E002", "E004", "envoy"]
    assert rows(html)[2]["status"] == "no run"


def test_stage_mode_selection_is_saved_with_one_environment_pair(client, site):
    form = complete_form()
    form["stages"] = "stage-1,stage-2"
    form["stage.stage-2.task"] = "Convert the application"
    form["stage.stage-2.environment_variant"] = "two-pages"
    status, _, _ = client.post(form_address(site), form)
    assert status == "303 See Other"
    manifest = parse_experiment_manifest(
        (site / "experiments/E004/manifest.yaml").read_bytes(), "E004"
    )
    assert manifest.schema_version == 3
    assert [manifest.environment_config(stage)["variant"] for stage in manifest.stages] == [
        "one-page", "two-pages"
    ]


def test_unavailable_stage_mode_is_refused_before_manifest_write(client, site):
    form = complete_form()
    form["stage.stage-1.environment_variant"] = "workspace_rust"
    status, _, html = client.post(form_address(site), form)
    assert status == "400 Bad Request"
    assert "workspace_rust" in html
    assert not (site / "experiments/E004/manifest.yaml").exists()


def test_new_group_is_created_with_the_experiment(client, site):
    status, headers, _ = client.post(
        form_address(site), complete_form(group_choice="__new__", group_name="E005 study")
    )
    assert status == "303 See Other" and headers["Location"] == "/experiments/E004"
    group = yaml.safe_load((site / "experiments/groups/G001.yaml").read_text())
    manifest = yaml.safe_load((site / "experiments/E004/manifest.yaml").read_text())
    assert group["name"] == "E005 study" and group["schema_version"] == 1
    assert manifest["group_id"] == "G001" and manifest["schema_version"] == 2


def test_existing_group_can_be_reused_and_filtered(client, site):
    write_group(site / "experiments/groups", ExperimentGroup(
        schema_version=1, group_id="G001", name="E005 study"))
    status, _, _ = client.post(form_address(site), complete_form(group_choice="G001"))
    assert status == "303 See Other"
    status, _, _ = client.post(form_address(site), complete_form(group_choice="G001"))
    assert status == "303 See Other"
    _, _, html = client.get("/?group=G001")
    assert [row["id"] for row in rows(html)] == ["E004", "E005"]


def test_check_of_new_group_writes_no_definition(client, site):
    status, _, _ = client.post(form_address(site), complete_form(
        action="check", group_choice="__new__", group_name="E005 study"))
    assert status == "200 OK"
    assert not (site / "experiments/groups/G001.yaml").exists()
    assert not (site / "experiments/E004").exists()


def test_group_membership_is_recorded_with_the_run(client, site):
    client.post(form_address(site), complete_form(
        group_choice="__new__", group_name="E005 study"))
    path = site / "experiments/E004/manifest.yaml"
    [start] = start_rows(site, "E004")
    store = TrackingStore(site / "tracking.db")
    run = run_experiment(path, site / "runs", control_id=start.id, run_id="group-run",
                         runtime=runtime_for(path), store=store)
    assert run.run.manifest["group_id"] == "G001"
    exported = json.loads((site / "runs/experiments/E004/group-run/run.export.json").read_text())
    assert exported["runs"][0]["manifest"]["group_id"] == "G001"


def test_a_submit_with_an_empty_card_field_writes_nothing(client, site):
    for name in ("title", "question", "hypothesis", "prediction", "falsifier",
                 "parent_question", "depends_on"):  # fmt: skip
        status, _, html = client.post(form_address(site), complete_form(**{f"card.{name}": " "}))
        assert status == "400 Bad Request", name
        assert f"the card field {name} is empty" in html
    assert not (site / "experiments/E004").exists()
    assert launches(site) == []
    # The values typed so far stay in the form.
    assert 'value="A title"' in html


def test_a_submit_that_breaks_the_one_variable_rule_shows_the_harness_message_and_writes_nothing(
    client, site
):
    # The controls differ: the harness's parser says only the slots may differ.
    form = complete_form(**{"arm.test.control.reasoning_effort": "low"})
    status, _, html = client.post(form_address(site), form)
    assert status == "400 Bad Request"
    assert "arms.test.controls differs from arms.control.controls" in html
    assert not (site / "experiments/E004").exists()
    assert launches(site) == []
    # Zero differing slots is refused too, in the harness's words.
    form = complete_form(**{"arm.test.section.alpha": "null_form"})
    status, _, html = client.post(form_address(site), form)
    assert status == "400 Bad Request" and "in 0 slots, not 1" in html
    assert not (site / "experiments/E004").exists()


def test_a_param_of_the_wrong_type_is_refused(client, site):
    form = complete_form(**{"arm.test.param.alpha.beta_form.width": "wide"})
    status, _, html = client.post(form_address(site), form)
    assert status == "400 Bad Request"
    assert "param &#39;width&#39; needs a integer, not &#39;wide&#39;" in html
    assert not (site / "experiments/E004").exists()


def test_run_again_writes_a_start_row_and_starts_the_same_manifest(client, site):
    status, headers, _ = client.post("/experiments/E001/run", {"run": "E001"})
    assert status == "303 See Other" and headers["Location"] == "/experiments/E001"
    path = site / "experiments/E001/manifest.yaml"
    rows_ = start_rows(site, "E001")
    assert [r.requested_by for r in rows_] == ["test", "observer"]
    assert launches(site, 1) == [launch_args(site, path, rows_[-1].id)]
    # A second click while the row waits is refused.
    status, _, _ = client.post("/experiments/E001/run", {"run": "E001"})
    assert status == "409 Conflict"


def test_the_page_says_starting_while_the_start_row_is_unacted_and_not_when_it_is_acted(
    client, site
):
    client.post("/experiments/E001/run", {"run": "E001"})
    _, _, html = client.get("/experiments/E001")
    assert 'data-part="starting"' in html and 'data-verdict="running"' in html
    # The runner acts on the row: the run row exists, the page shows the run.
    [row] = [r for r in start_rows(site, "E001") if r.acted_at is None]
    manifest = site / "experiments/E001/manifest.yaml"
    store = TrackingStore(site / "tracking.db")
    run = run_experiment(manifest, site / "runs", control_id=row.id,
                         runtime=runtime_for(manifest), store=store)  # fmt: skip
    _, _, html = client.get("/experiments/E001")
    assert 'data-part="starting"' not in html
    assert f"?run={run.run.id}" in html and 'data-verdict="not_supported"' in html


def test_a_refused_start_shows_its_message_on_the_page(client, site):
    client.post("/experiments/E001/run", {"run": "E001"})
    [row] = [r for r in start_rows(site, "E001") if r.acted_at is None]
    manifest = site / "experiments/E001/manifest.yaml"
    store = TrackingStore(site / "tracking.db")
    with pytest.raises(ExperimentValidationError):  # the runtime holds no image of the version
        run_experiment(manifest, site / "runs", control_id=row.id, runtime=StubRuntime(),
                       store=store)  # fmt: skip
    _, _, html = client.get("/experiments/E001")
    assert 'data-part="starting"' not in html
    refused = html.split('data-part="refused"')[1].split("</p>")[0]
    assert "is not in Docker" in refused and "build again" in refused


# The experiment page


def selected_arm(html: str) -> list[str]:
    return re.findall(r'data-arm="([^"]+)" data-selected="true"', html)


def test_the_experiment_page_shows_the_card_the_verdict_and_the_arms(client):
    status, _, html = client.get("/experiments/E001")
    assert status == "200 OK"
    assert CARD["question"] in html and CARD["falsifier"] in html
    assert 'data-verdict="not_supported"' in html
    assert "<strong data-difference>0</strong>" in html
    assert "supported if the difference is at least 0.1" in html
    # The arms table: one column for each arm, the key that differs, the scores, the seed.
    assert "<th>control <small>first arm, the control</small></th><th>test</th>" in html
    assert "<th>truth_derivation</th>" in html
    assert '<th>score</th><td class="n">0.9302</td><td class="n">0.9302</td>' in html
    assert "<small>seed 1</small>" in html
    assert html.count('class="episode') == 2
    # The control arm is selected and shown.
    assert selected_arm(html) == ["control"]
    assert 'data-part="run-view" data-arm="control"' in html


def test_the_experiment_page_names_the_winner_when_inconclusive(client, site):
    path = site / "experiments/E004/manifest.yaml"
    data = manifest_data("E004", CARD, stub_pairs(site))
    control_arm = data["arms"]["control"]
    data["arms"] = {
        "control": control_arm,
        "semantic": with_section(control_arm, "truth_derivation", "full"),
        "algebraic": with_section(control_arm, "truth_derivation", "wide"),
    }
    path.parent.mkdir(parents=True)
    path.write_bytes(manifest_bytes(data))
    store = TrackingStore(site / "tracking.db")
    start = control.start(store, path, "test")
    runtime = runtime_for(path, scores={"control": 0.52, "semantic": 0.52,
                                        "algebraic": 0.59})  # fmt: skip
    run = run_experiment(
        path, site / "runs", control_id=start.id, run_id="run-20260918T020000Z-44444444",
        runtime=runtime, store=store,
    )
    _, _, html = client.get(f"/experiments/E004?run={run.run.id}")
    assert 'data-verdict="inconclusive"' in html
    assert 'data-winning-arm="algebraic"' in html
    assert "Winning arm: <strong>algebraic</strong>" in html
    assert "algebraic minus control" in html
    assert "<strong data-difference>0.07</strong>" in html


def test_selected_run_has_configure_link_beside_the_card_actions(client):
    _, _, html = client.get("/experiments/E001")
    actions = html.split('<p class="actions">', 1)[1].split("</p>", 1)[0]
    assert (actions.index("Run again") < actions.index("Configure new experiment from this run")
            < actions.index("Ledger"))
    assert f'action="/new/from/E001/{RUN_ID}"' in actions


def test_a_running_run_prefills_a_new_experiment_from_beside_its_stop_button(client, site):
    status, _, _ = client.post(form_address(site), complete_form())
    assert status == "303 See Other"
    run_id = "run-20260918T030000Z-55555555"
    write_live_run(TrackingStore(site / "tracking.db"), site, "E004", run_id)
    _, _, html = client.get(f"/experiments/E004?run={run_id}")
    actions = html.split('<p class="actions">', 1)[1].split("</p>", 1)[0]
    assert actions.index("Stop experiment") < actions.index(
        "Configure new experiment from this run")
    status, headers, _ = client.get(f"/new/from/E004/{run_id}")
    assert status == "303 See Other"
    status, _, html = client.get(headers["Location"])
    assert status == "200 OK", html
    assert f"Prefilled from run <code>{run_id}</code>" in html


def test_a_click_on_another_arm_changes_the_run_view(client):
    _, _, html = client.get("/experiments/E001?arm=test")
    assert selected_arm(html) == ["test"]
    assert 'data-part="run-view" data-arm="test"' in html
    row = html.split("<summary>the arm row</summary>")[1].split("</details>")[0]
    assert "&#34;name&#34;: &#34;test&#34;" in row
    assert "&#34;form&#34;: &#34;full&#34;" in row


def test_the_experiment_card_shows_the_selected_arms_environment_score(client):
    _, _, html = client.get(f"/experiments/E001?run={RUN_ID}&arm=control")
    summary = html.split('data-part="score-summary" data-arm="control"')[1]
    summary = summary.split("</section>")[0]
    assert 'data-score="0.9302"' in summary
    assert "Environment terminal: completed, completed yes" in summary


def test_the_experiment_card_groups_all_reported_measures_by_writer(client):
    _, _, html = client.get(f"/experiments/E001?run={RUN_ID}&arm=control")
    summary = html.split('data-part="measures-summary" data-arm="control"')[1]
    summary = summary.split("</section>")[0]
    environment = summary.split('data-writer="environment"')[1].split('data-writer="system"')[0]
    system = summary.split('data-writer="system"')[1]
    assert 'data-name="stages_completed"' in environment and "1 / 1" in environment
    assert 'data-name="total_tokens"' in system and "1019" in system
    assert 'data-name="total_tokens"' not in environment


def test_the_experiment_card_distinguishes_a_missing_score_from_zero(client):
    _, _, html = client.get(f"/experiments/E002?run={LIVE_RUN_ID}&arm=control")
    summary = html.split('data-part="score-summary" data-arm="control"')[1]
    summary = summary.split("</section>")[0]
    assert "Not reported" in summary
    assert 'data-score="–"' in summary


# The run view


def test_the_run_view_shows_the_environment_score_and_the_progress_strip(client, site):
    status, _, html = client.get(f"/runs/envoy/{ENVOY_RUN_ID}/control")
    assert status == "200 OK"
    environment = html.split('<table class="terminal" data-writer="environment">')[1]
    environment = environment.split("</table>")[0]
    assert 'data-score="0.9302"' in environment and '<span class="status completed">' in environment
    detail = environment.split('<pre data-part="detail">')[1].split("</pre>")[0]
    assert json.loads(html_text.unescape(detail))["answer_key"] == {
        "stages": [{"stage": 1, "answer": "lantern"}]
    }
    system = html.split('<table class="terminal" data-writer="system">')[1].split("</table>")[0]
    assert 'data-score="–"' in system and '<span class="status completed">' in system
    # The progress strip of the environment, drawn from the role, at 1 of 1.
    strip = html.split('data-name="stages_completed" data-role="progress"')[1].split("</div>")[0]
    assert 'data-progress="1 of 1"' in strip
    assert strip.count('<span class="step done">') == 1 and strip.count('<span class="step">') == 0
    # The cost measurement of the system, as a table of value by seq.
    cost = html.split('data-name="total_tokens" data-role="cost"')[1].split("</table>")[0]
    assert '<td class="n">1019</td>' in cost
    # The identity, the containers, the harness log, and no failure. The commit is the one
    # the repository's manifest names, read through the harness's own parser.
    envoy = ROOT / "experiments" / "envoy" / "manifest.yaml"
    commit = parse_experiment_manifest(envoy.read_bytes(), "envoy").system.commit
    assert commit in html
    containers = TrackingStore(site / "tracking.db").runs.containers(ENVOY_RUN_ID, "control")
    container = next(c for c in containers if c.writer == "system")
    assert container.network in html and ENVOY_RUN_ID not in container.network
    assert 'data-writer="system" open' in html and "SYSTEM_CONFIG" in html
    assert "ARM_KEY" not in html
    assert 'data-event="submitted"' in html and 'data-event="drained"' in html
    assert "No failure." in html


def test_the_run_view_shows_the_two_durations_of_a_finished_arm(client):
    _, _, html = client.get(f"/runs/envoy/{ENVOY_RUN_ID}/control")
    table = html.split('<table class="durations">')[1].split("</table>")[0]
    system = table.split('data-phase="system"')[1].split("</tr>")[0]
    grade = table.split('data-phase="grade"')[1].split("</tr>")[0]
    assert 'data-state="ended"' in system and 'data-state="ended"' in grade
    # The system's work from the submission to its terminal; the grade from the request to
    # the environment's terminal after it. Each is a number of seconds, small on the stub.
    assert "<code>submitted</code>" in system and "<code>terminal</code>" in system
    assert "<code>grade_requested</code>" in grade and "<code>graded</code>" in grade
    for phase in (system, grade):
        seconds = float(phase.split('data-seconds="')[1].split('"')[0])
        assert 0 <= seconds < 5


def test_the_dashboard_selects_stage_specific_telemetry(client, site):
    pairs = stub_pairs(site)
    data = manifest_data("E004", CARD, pairs)
    data["stages"] = [
        {"name": f"step-{number}", "task": f"Do task {number}.",
         "task_requirements": None}
        for number in (1, 2, 3)
    ]
    path = site / "experiments/E004/manifest.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    store = TrackingStore(site / "tracking.db")
    start = control.start(store, path, "test")
    result = run_experiment(
        path, site / "runs", control_id=start.id,
        run_id="run-20260922T000000Z-stage004", runtime=runtime_for(path), store=store,
    )
    assert result.run.status == "completed"
    status, _, html = client.get(f"/experiments/E004?run={result.run.id}&stage=2&arm=control")
    assert status == "200 OK" and "step-2" in html and "Do task 2." in html
    assert f"/runs/E004/{result.run.id}/control?stage=2" in html
    assert 'data-score="0.9302"' in html
    status, _, own = client.get(f"/runs/E004/{result.run.id}/control?stage=3")
    assert status == "200 OK" and 'data-score="0.9302"' in own


def test_the_experiment_page_lists_numbered_stages_for_navigation(client, site):
    data = manifest_data("E004", CARD, stub_pairs(site))
    data["stages"] = [
        {"name": "initial-build", "task": "Build the application.", "task_requirements": None},
        {"name": "telemetry-add", "task": "Add telemetry.", "task_requirements": None},
    ]
    path = site / "experiments/E004/manifest.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    store = TrackingStore(site / "tracking.db")
    start = control.start(store, path, "test")
    result = run_experiment(
        path, site / "runs", control_id=start.id,
        run_id="run-20260922T000000Z-stages04", runtime=runtime_for(path), store=store,
    )

    status, _, html = client.get(f"/experiments/E004?run={result.run.id}&stage=2")
    assert status == "200 OK"
    table = html.split('data-part="stages"')[1].split("</table>")[0]
    assert re.search(
        r'data-stage="1"[^>]*>\s*<td>1</td>\s*<td><a href="[^"]*stage=1">initial-build</a>',
        table,
    )
    assert re.search(
        r'data-stage="2"[^>]*class="current"[^>]*>\s*<td>2</td>\s*'
        r'<td><a href="[^"]*stage=2">telemetry-add</a>',
        table,
    )


def two_stage_run(site: Path, totals: dict, **runtime) -> tuple[Client, str]:
    """E004, two stages, run to its end on the stub; `totals` goes into observer.yaml."""
    data = manifest_data("E004", CARD, stub_pairs(site))
    data["stages"] = [
        {"name": "initial-build", "task": "Build the application.", "task_requirements": None},
        {"name": "telemetry-add", "task": "Add telemetry.", "task_requirements": None},
    ]
    path = site / "experiments/E004/manifest.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    store = TrackingStore(site / "tracking.db")
    start = control.start(store, path, "test")
    result = run_experiment(
        path, site / "runs", control_id=start.id, run_id="run-20260924T000000Z-totals04",
        runtime=runtime_for(path, **runtime), store=store,
    )
    config_path = site / "observer.yaml"
    config = yaml.safe_load(config_path.read_text())
    config["totals"] = totals
    config_path.write_text(yaml.safe_dump(config))
    return Client(observer(site)), result.run.id


def totals_cell(html: str, row: str, arm: str) -> str:
    """The text of one cell of the totals card: the row by name, the column by arm."""
    card = html.split('data-part="totals"')[1].split("</section>")[0]
    arms = re.findall(r'<th data-arm="([^"]+)">', card)
    line = card.split(f'data-row="{row}"')[1].split("</tr>")[0]
    cells = re.findall(r'<td class="n">(.*?)</td>', line)
    return re.sub(r"<[^>]+>", "", cells[arms.index(arm)]).strip()


def test_the_totals_card_sums_the_build_tokens_of_each_stage_of_an_arm(site):
    # The stub system reports 1019 tokens in each stage: two stages give 2038.
    client, run_id = two_stage_run(site, {"build_tokens": ["system.total_tokens"]})
    _, _, html = client.get(f"/experiments/E004?run={run_id}")
    assert totals_cell(html, "build_tokens", "control") == "2,038"


def test_the_totals_card_leaves_an_unscored_stage_out_of_the_average(site):
    client, run_id = two_stage_run(site, {}, modes={"s2-test": "failed-grade"})
    _, _, html = client.get(f"/experiments/E004?run={run_id}")
    assert "(mean of 1 of 2 stages)" in totals_cell(html, "mean_score", "test")


def test_the_totals_card_says_not_measured_for_a_measurement_no_final_stage_recorded(site):
    client, run_id = two_stage_run(site, {"final_complexity": ["environment.complexity_mean"]})
    _, _, html = client.get(f"/experiments/E004?run={run_id}")
    assert totals_cell(html, "final_complexity", "control") == "not measured"


def test_the_totals_card_is_absent_while_the_run_is_in_progress(client):
    _, _, html = client.get("/experiments/E002")
    assert 'data-part="totals"' not in html


def test_a_totals_name_without_a_known_writer_is_refused(site):
    path = site / "observer.yaml"
    config = yaml.safe_load(path.read_text())
    config["totals"] = {"build_tokens": ["builder.tokens"]}
    path.write_text(yaml.safe_dump(config))
    with pytest.raises(ConfigError):
        load_config(path)


def test_the_run_view_of_an_arm_in_its_grade_phase_shows_the_first_and_in_progress(client):
    _, _, html = client.get(f"/runs/E002/{LIVE_RUN_ID}/control")
    table = html.split('<table class="durations">')[1].split("</table>")[0]
    system = table.split('data-phase="system"')[1].split("</tr>")[0]
    grade = table.split('data-phase="grade"')[1].split("</tr>")[0]
    assert 'data-state="ended"' in system and 'data-seconds="12"' in system
    assert 'data-state="in progress"' in grade and "in progress" in grade
    assert 'data-seconds="–"' in grade


def test_the_run_view_shows_the_names_of_the_logins_handed_and_no_content(client):
    _, _, html = client.get(f"/runs/envoy/{ENVOY_RUN_ID}/control")
    for writer in ("system", "environment"):
        container = html.split(f'<details class="container" data-writer="{writer}"')[1]
        container = container.split("</details>")[0]
        logins = container.split('data-part="logins">')[1].split("</td>")[0]
        assert logins == "<code>codex</code>, <code>claude</code>"
    assert "secret" not in html
    assert 'data-event="login_handed"' in html


def test_the_record_filter_shows_one_event_name(client):
    _, _, html = client.get(f"/runs/envoy/{ENVOY_RUN_ID}/control")
    environment = html.split('<table class="records" data-writer="environment"')[1]
    # The stub environment's lines: two at its start, four on the grade signal, one at stop.
    every = 7
    assert f'data-shown="{every}"' in environment.split(">")[0]
    _, _, html = client.get(f"/runs/envoy/{ENVOY_RUN_ID}/control?event=request")
    environment = html.split('<table class="records" data-writer="environment"')[1]
    environment = environment.split("</table>")[0]
    assert 'data-shown="2"' in environment.split(">")[0]
    assert set(re.findall(r'data-event="([^"]+)"', environment)) == {"request"}
    assert '<a href="/runs/envoy/' in html and 'event=request" class="current"' in html
    # The same filter on the experiment page.
    _, _, html = client.get(f"/experiments/envoy?run={ENVOY_RUN_ID}&arm=control&event=request")
    environment = html.split('<table class="records" data-writer="environment"')[1]
    assert 'data-shown="2"' in environment.split(">")[0]


def test_the_in_progress_experiment_shows_running_and_the_records_so_far(client):
    _, _, html = client.get("/experiments/E002")
    assert 'data-verdict="running"' in html
    assert 'data-running="2"' in html
    assert selected_arm(html) == ["control"]
    # The planned arm that has not started is in the table.
    assert 'data-arm="test"' in html
    assert html.count('class="status planned"') == 1
    system = html.split('<table class="records" data-writer="system"')[1]
    assert 'data-shown="6"' in system.split(">")[0]
    assert "no terminal record" in html
    # The own page of the arm in progress, and of the planned arm.
    status, _, html = client.get(f"/runs/E002/{LIVE_RUN_ID}/control")
    assert status == "200 OK" and 'data-running="2"' in html
    status, _, html = client.get(f"/runs/E002/{LIVE_RUN_ID}/test")
    assert status == "200 OK" and "planned and has not started" in html


def test_the_run_page_shows_new_workspace_files(client, site):
    workspace = (site / "runs/experiments/E002" / LIVE_RUN_ID / "stages/001/arms/control"
                 / "workspace")
    (workspace / "ontology_app").mkdir(parents=True)
    (workspace / "ontology_app/server.py").write_text("print('running')\n")
    _, _, page = client.get(f"/runs/E002/{LIVE_RUN_ID}/control")
    assert 'data-part="workspace-tree"' in page
    assert 'title="ontology_app"' in page
    assert 'title="ontology_app/server.py"' in page


def test_a_run_of_another_experiment_is_not_found(client):
    status, _, _ = client.get(f"/runs/E002/{ENVOY_RUN_ID}/control")
    assert status == "404 Not Found"


def test_the_harness_does_not_import_the_observer():
    result = subprocess.run(
        ["git", "grep", "-n", "telos_observer", "--", "src/telos_experiments"],
        cwd=ROOT, capture_output=True, text=True,
    )  # fmt: skip
    assert result.stdout == "", result.stdout
    code = "import sys, telos_experiments.cli; print('telos_observer' in sys.modules)"
    fresh = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT)
    assert fresh.stdout.strip() == "False", fresh


def test_the_observe_command_is_reached_through_the_harness_command():
    result = subprocess.run(
        [sys.executable, "-m", "telos_experiments.cli", "observe", "--help"],
        capture_output=True, text=True, cwd=ROOT,
    )  # fmt: skip
    assert result.returncode == 0 and "--port" in result.stdout and "--config" in result.stdout


def test_the_pages_load_with_no_network(client, site):
    """Each page links only to its own static files. No URL points outside the host."""
    for path in ("/", "/inventory", form_address(site), "/experiments/E001",
                 f"/runs/E001/{RUN_ID}/control"):  # fmt: skip
        _, _, html = client.get(path)
        for url in re.findall(r'(?:src|href)="([^"]+)"', html):
            assert not url.startswith(("http:", "https:", "//")), (path, url)
    for name in ("observer.css", "observer.js"):
        status, headers, _ = client.get(f"/static/{name}")
        assert status == "200 OK", name
        assert headers["Content-Type"].startswith("text/")


# The inventory


def versions_of(html: str, repository: str) -> list[tuple[str, str]]:
    """(version id, state) of each version row listed under one repository."""
    part = html.split(f'<div class="repository" data-repository="{repository}">')[1]
    part = part.split('<div class="repository"')[0].split("</section>")[0]
    return re.findall(r'<tr class="version" data-version="([^"]+)" data-state="([^"]+)"', part)


def test_the_inventory_page_lists_the_repositories_with_their_versions_and_marks_the_failed(
    client, site
):
    status, _, html = client.get("/inventory")
    assert status == "200 OK"
    system = html.split('data-part="system"')[1].split("</section>")[0]
    environment = html.split('data-part="environment"')[1].split("</section>")[0]
    assert 'data-repository="stub-system"' in system and 'data-repository="telos-core"' in system
    assert 'data-repository="stub-environment"' in environment
    assert 'data-repository="stub-system"' not in environment
    # Newest first: the failed head, then the passed first commit, each with its subject.
    commits = stub_commits(site, "stub-system")
    assert versions_of(html, "stub-system") == [
        ("ver-stub-system-failed", "failed"),
        (f"ver-stub-system-{commits['passed'][:8]}", "passed"),
    ]
    failed = html.split('data-version="ver-stub-system-failed"')[1].split("</details>")[0]
    assert '<code class="failed-check">terminal</code>' in failed
    assert f"<code>{commits['failed'][:12]}</code> the third commit" in failed
    assert 'data-check="terminal"' in failed and "no terminal record" in failed
    assert "the episode ended with no terminal" in failed
    assert 'data-part="building"' not in html and "data-running" not in html


def test_a_register_through_the_page_writes_a_repository_row_with_the_absolute_path(
    client, site
):
    make_repository(site / "other", {"Dockerfile": DOCKERFILE})
    form = {"kind": "environment", "name": "other-env", "checkout": str(site / "other")}
    status, headers, _ = client.post("/inventory/register", form)
    assert status == "303 See Other" and headers["Location"] == "/inventory"
    row = TrackingStore(site / "tracking.db").inventory.repository("other-env")
    assert row.kind == "environment" and row.registered_by == "observer"
    assert row.checkout == str((site / "other").resolve())
    _, _, html = client.get("/inventory")
    environment = html.split('data-part="environment"')[1].split("</section>")[0]
    assert 'data-repository="other-env"' in environment
    assert versions_of(html, "other-env") == []


def test_a_register_of_a_path_that_is_not_a_repository_re_renders_with_the_message(
    client, site
):
    before = TrackingStore(site / "tracking.db").inventory.repositories()
    form = {"kind": "system", "name": "not-a-repo", "checkout": str(site / "notes")}
    status, _, html = client.post("/inventory/register", form)
    assert status == "400 Bad Request"
    message = html.split('data-part="message"')[1].split("</p>")[0]
    assert "is not the root of a git repository" in message
    assert 'data-repository="stub-system"' in html  # the page, with the message
    assert TrackingStore(site / "tracking.db").inventory.repositories() == before


def test_a_build_through_the_page_writes_a_build_row_and_starts_the_build_process(
    client, site
):
    status, headers, _ = client.post("/inventory/build", {"name": "stub-system", "ref": "HEAD"})
    assert status == "303 See Other" and headers["Location"] == "/inventory"
    [row] = build_rows(site)
    commits = stub_commits(site, "stub-system")
    assert row.repository == "stub-system" and row.commit == commits["failed"]
    assert row.requested_by == "observer" and row.acted_at is None
    # The counterpart the port chose: the passed stub of the other kind.
    assert row.counterpart_repository == "stub-environment"
    assert row.counterpart_commit == stub_commits(site, "stub-environment")["passed"]
    assert launches(site, 1) == [build_args(site, row.id)]


def test_the_page_says_building_while_the_build_row_is_unacted_and_not_after_it_is_acted(
    client, site
):
    client.post("/inventory/build", {"name": "stub-system", "ref": "HEAD"})
    [row] = build_rows(site)
    _, _, html = client.get("/inventory")
    assert 'data-running="2"' in html
    building = html.split('data-part="building"')[1].split("</section>")[0]
    assert f'data-repository="stub-system" data-commit="{row.commit}"' in building
    assert f"since <code>{row.requested_at}</code>" in building
    # The build process acts on the row, with the runtime double: a new version row.
    store = TrackingStore(site / "tracking.db")
    tag = f"stub-system:{row.commit}"
    counterpart = f"stub-environment:{row.counterpart_commit}"
    runtime = StubRuntime({counterpart: {}}, catalogs={tag: SYSTEM})
    version = build_version(store, row.id, runtime, output_root=site / "runs")
    assert version.passed
    _, _, html = client.get("/inventory")
    assert 'data-part="building"' not in html and "data-running" not in html
    assert versions_of(html, "stub-system")[0] == (version.id, "passed")
    # The version links its conformance run, which the run view draws.
    link = f"/runs/{version.id}/{version.conformance_run_id}/conformance"
    assert f'href="{link}"' in html
    status, _, html = client.get(link)
    assert status == "200 OK" and 'data-part="run-view" data-arm="conformance"' in html
    assert "Back to the inventory" in html


def test_a_build_of_a_pair_already_building_is_refused(client, site):
    client.post("/inventory/build", {"name": "stub-system", "ref": "HEAD"})
    status, _, html = client.post("/inventory/build", {"name": "stub-system", "ref": "HEAD"})
    assert status == "409 Conflict" and "is in progress" in html
    assert len(build_rows(site)) == 1
    assert len(launches(site, 1)) == 1


def test_browse_lists_the_directories_and_offers_to_register_a_git_repository(client, site):
    (site / ".hidden").mkdir()
    status, _, html = client.get(f"/inventory?browse={site}")
    assert status == "200 OK"
    listing = html.split('data-part="browse"')[1].split("</div>")[0]
    names = re.findall(r">([^<]+)/</a>", listing)
    assert names == ["experiments", "home", "logs", "notes", "repositories", "runs"]
    assert f'href="/inventory?browse={quote(str(site / "repositories"), safe="")}"' in listing
    assert 'data-part="register-this"' not in listing
    checkout = site / "repositories/stub-system"
    _, _, html = client.get(f"/inventory?browse={checkout}")
    listing = html.split('data-part="browse"')[1]
    register = listing.split('data-part="register-this"')[1].split("</form>")[0]
    assert f'name="checkout" value="{checkout}"' in register
    assert 'name="name" value="stub-system"' in register
    # Registering from that form writes the row and lists it.
    form = {"kind": "system", "name": "stub-copy", "checkout": str(checkout)}
    status, _, _ = client.post("/inventory/register", form)
    assert status == "303 See Other"
    assert TrackingStore(site / "tracking.db").inventory.repository("stub-copy").kind == "system"


# The run view and the version rows


def test_the_run_view_draws_the_measurements_by_the_role_of_the_version_row(client, site):
    _, _, html = client.get(f"/runs/E001/{RUN_ID}/control")
    system = html.split("<h4>system</h4>")[1].split("<h4>environment</h4>")[0]
    commit = stub_pairs(site)["system"][1]
    assert f'data-version="ver-stub-system-{commit[:8]}"' in system
    cost = system.split('data-name="total_tokens" data-role="cost"')[1].split("</div>")[0]
    assert '<table class="values">' in cost
    environment = html.split("<h4>environment</h4>")[1].split('data-part="records"')[0]
    strip = environment.split('data-name="stages_completed" data-role="progress"')[1]
    assert 'data-progress="1 of 1"' in strip.split("</div>")[0]


def test_a_container_whose_image_has_no_version_row_draws_its_measurements_as_tables(
    client, site
):
    # A run from before the inventory: its container row names an image no version row holds.
    store = TrackingStore(site / "tracking.db")
    store.runs.update_container(RUN_ID, "control", "environment", image_id="sha256:before-b20")
    _, _, html = client.get(f"/runs/E001/{RUN_ID}/control")
    environment = html.split("<h4>environment</h4>")[1].split('data-part="records"')[0]
    assert 'data-version=""' in environment and "no version row names this image" in environment
    measurement = environment.split('data-name="stages_completed" data-role=""')[1]
    assert '<table class="values">' in measurement.split("</div>")[0]
    assert 'data-role="progress"' not in environment


# The flow: select, commit, version


def test_new_with_no_query_lists_the_system_repositories_and_no_form(client):
    status, _, html = client.get("/new")
    assert status == "200 OK"
    select = html.split('data-part="select" data-kind="system"')[1].split("</section>")[0]
    assert 'href="/new?system=stub-system"' in select and 'href="/new?system=telos-core"' in select
    assert 'data-repository="stub-environment"' not in select
    assert 'id="launch"' not in html
    # The register form of the page fixes the kind, returns here, and chooses what it registers.
    register = html.split('data-part="register"')[1].split("</form>")[0]
    assert 'name="kind" value="system"' in register and 'name="next" value="/new"' in register
    assert 'name="choose" value="system"' in register
    assert "nothing chosen yet" in html


def test_the_commit_page_lists_the_commits_newest_first_marked_by_their_version(client, site):
    status, _, html = client.get("/new?system=stub-system")
    assert status == "200 OK"
    commits = stub_commits(site, "stub-system")
    found = re.findall(r'<tr class="commit" data-commit="([^"]+)" data-state="([^"]+)"', html)
    assert found == [(commits["failed"], "failed"), (commits["bare"], "none"),
                     (commits["passed"], "passed")]  # fmt: skip
    for commit in commits.values():
        assert f'href="/new?system=stub-system&amp;system_commit={commit}"' in html
    assert "the third commit" in html and "the first commit" in html
    branches = html.split('data-part="branches"')[1].split("</p>")[0]
    assert "<code>main</code>" in branches and f"system_commit={commits['failed']}" in branches
    # A ref typed in the field is resolved and the address then holds the hash.
    status, headers, _ = client.get("/new?system=stub-system&system_commit=main")
    assert status == "303 See Other"
    assert headers["Location"] == f"/new?system=stub-system&system_commit={commits['failed']}"


def test_the_branch_list_narrows_the_commit_table_to_one_branch_or_all(client, site):
    commits = stub_commits(site, "stub-system")
    git(stub_checkout(site, "stub-system"), "branch", "work", commits["bare"])
    _, _, html = client.get("/new?system=stub-system")
    select = html.split('<select name="branch"')[1].split("</select>")[0]
    assert set(re.findall(r'<option value="([^"]*)"', select)) == {"", "main", "work"}
    row = r'<tr class="commit" data-commit="([^"]+)"'
    assert re.findall(row, html) == [commits["failed"], commits["bare"], commits["passed"]]
    _, _, html = client.get("/new?system=stub-system&branch=work")
    assert re.findall(row, html) == [commits["bare"], commits["passed"]]
    assert f'href="/new?system=stub-system&amp;system_commit={commits["bare"]}"' in html


def test_a_bare_commit_shows_no_image_and_a_build_button_that_returns_here(client, site):
    commit = stub_commits(site, "stub-system")["bare"]
    address = f"/new?system=stub-system&system_commit={commit}"
    status, _, html = client.get(address)
    assert status == "200 OK"
    assert 'data-part="version" data-kind="system" data-state="none"' in html
    assert "no image of this commit" in html
    build = html.split('data-part="build"')[1].split("</form>")[0]
    assert f'name="ref" value="{commit}"' in build and 'name="name" value="stub-system"' in build
    assert f'name="next" value="{address.replace("&", "&amp;")}"' in build
    assert ">Build</button>" in build
    choices = html.split('data-part="choices"')[1].split("</p>")[0]
    assert f"<code>{commit[:12]}</code>" in choices and ">none</span>" in choices


def test_a_failed_commit_shows_the_failed_check_and_build_again(client, site):
    commit = stub_commits(site, "stub-system")["failed"]
    status, _, html = client.get(f"/new?system=stub-system&system_commit={commit}")
    assert status == "200 OK"
    assert 'data-state="failed"' in html
    assert '<code class="failed-check">terminal</code>' in html
    assert 'data-check="terminal"' in html and "no terminal record" in html
    assert "the episode ended with no terminal" in html.split('data-part="log"')[1]
    assert ">Build again</button>" in html


def test_a_build_from_the_version_page_writes_the_row_and_the_page_then_says_building(
    client, site
):
    commit = stub_commits(site, "stub-system")["bare"]
    address = f"/new?system=stub-system&system_commit={commit}"
    form = {"name": "stub-system", "ref": commit, "next": address}
    status, headers, _ = client.post("/inventory/build", form)
    assert status == "303 See Other" and headers["Location"] == address
    [row] = build_rows(site)
    assert row.repository == "stub-system" and row.commit == commit
    assert launches(site, 1) == [build_args(site, row.id)]
    _, _, html = client.get(address)
    assert 'data-state="building"' in html and 'data-running="2"' in html
    assert f"building since <code>{row.requested_at}</code>" in html
    assert 'data-part="build"' not in html


def test_a_passed_commit_goes_on_to_the_environment_select_page_with_the_choices_line(
    client, site
):
    name, commit = stub_pairs(site)["system"]
    status, _, html = client.get(f"/new?system={name}&system_commit={commit}")
    assert status == "200 OK"
    assert 'data-part="select" data-kind="environment"' in html
    select = html.split('data-part="select"')[1].split("</section>")[0]
    assert (f'href="/new?system={name}&amp;system_commit={commit}&amp;environment=stub-environment"'
            in select)  # fmt: skip
    choices = html.split('data-part="choices"')[1].split("</p>")[0]
    assert 'data-kind="system"' in choices and f"<code>{commit[:12]}</code>" in choices
    assert ">passed</span>" in choices
    assert 'href="/new"' in choices and f'href="/new?system={name}"' in choices


def test_the_form_renders_from_the_two_passed_versions_with_the_choices_line(client, site):
    status, _, html = client.get(form_address(site))
    assert status == "200 OK" and 'id="launch"' in html
    choices = html.split('data-part="choices"')[1].split("</p>")[0]
    assert choices.count(">passed</span>") == 2
    assert 'data-kind="environment"' in choices
    pairs = html.split('data-part="pairs"')[1].split("</span>")[0]
    assert "stub-system" in pairs and "stub-environment" in pairs


def test_the_form_offers_registered_builder_prompt_text(client, site):
    drafts = site / "experiments/drafts/checks/prompts"
    drafts.mkdir(parents=True)
    (drafts / "inspect-database.md").write_text("Inspect the database before proposing an entry.\n")
    status, _, page = client.get(form_address(site))
    assert status == "200 OK"
    option = '<option value="checks/inspect-database">checks / inspect-database</option>'
    assert option in page
    prompt_data = page.split('<script type="application/json" id="builder-prompts">')[1]
    prompts = json.loads(prompt_data.split("</script>")[0])
    assert any("Inspect the database before proposing an entry." in item["text"]
               for item in prompts if item["id"] == "checks/inspect-database")


def test_the_form_offers_registered_task_requirements_text(client, site):
    drafts = site / "experiments/drafts/checks/task_requirements"
    drafts.mkdir(parents=True)
    (drafts / "database-checks.md").write_text("Record all three checks before approval.\n")
    status, _, page = client.get(form_address(site))
    assert status == "200 OK"
    option = '<option value="checks/database-checks">checks / database-checks</option>'
    assert option in page
    draft_data = page.split('<script type="application/json" id="requirement-drafts">')[1]
    requirements = json.loads(draft_data.split("</script>")[0])
    assert any("Record all three checks before approval." in item["text"]
               for item in requirements if item["id"] == "checks/database-checks")


def test_the_form_names_the_logins_of_this_computer(client, site):
    _, _, html = client.get(form_address(site))
    line = html.split('data-part="logins">')[1].split("</p>")[0]
    assert "<code>codex</code>, <code>claude</code>" in line
    assert "secret" not in html


def test_the_form_says_none_when_this_computer_holds_no_login(client, site, empty_home):
    status, _, html = client.get(form_address(site))
    assert status == "200 OK"
    line = html.split('data-part="logins">')[1].split("</p>")[0]
    assert line.rstrip().endswith("none.") and "<code>" not in line


def test_a_repository_the_store_does_not_hold_is_not_found(client, site):
    status, _, html = client.get("/new?system=nothing")
    assert status == "404 Not Found" and "no system repository &#39;nothing&#39;" in html
    status, _, _ = client.get("/new?system=stub-environment")  # the wrong kind
    assert status == "404 Not Found"
    commit = stub_pairs(site)["system"][1]
    status, _, html = client.get(f"/new?system=stub-system&system_commit={commit}&environment=x")
    assert status == "404 Not Found"
    status, _, html = client.get("/new?system=stub-system&system_commit=nothing")
    assert status == "404 Not Found" and "holds no commit" in html


def test_a_register_from_the_select_page_chooses_the_repository(client, site):
    make_repository(site / "third", {"Dockerfile": DOCKERFILE})
    form = {"kind": "system", "name": "third", "checkout": str(site / "third"), "next": "/new",
            "choose": "system"}  # fmt: skip
    status, headers, _ = client.post("/inventory/register", form)
    assert status == "303 See Other" and headers["Location"] == "/new?system=third"
    status, _, html = client.get("/new?system=third")
    assert status == "200 OK" and 'data-part="commits" data-kind="system"' in html
    # A refusal from the select page renders the select page again with the message.
    form = {"kind": "system", "name": "third", "checkout": str(site / "third"), "next": "/new",
            "choose": "system"}  # fmt: skip
    status, _, html = client.post("/inventory/register", form)
    assert status == "400 Bad Request" and 'data-part="select" data-kind="system"' in html
    assert "already registered" in html.split('data-part="message"')[1].split("</p>")[0]


def test_browse_on_the_select_page_lists_directories_and_keeps_the_address(client, site):
    name, commit = stub_pairs(site)["system"]
    address = f"/new?system={name}&system_commit={commit}"
    status, _, html = client.get(f"{address}&browse={site / 'repositories'}")
    assert status == "200 OK" and 'data-part="select" data-kind="environment"' in html
    listing = html.split('data-part="browse"')[1]
    names = re.findall(r">([^<]+)/</a>", listing.split("</ul>")[0])
    assert names == ["stub-environment", "stub-system", "telos-core", "telos-sim-puzzle"]
    into = listing.split(">stub-environment/</a>")[0].rsplit('href="', 1)[1].split('"')[0]
    assert into.startswith(address.replace("&", "&amp;")) and "browse=" in into


# The form: arms by name, the rule in one place


def test_new_experiment_from_run_prefills_and_preserves_its_setup(client, site):
    status, _, _ = client.post(form_address(site), complete_form())
    assert status == "303 See Other"
    old_path = site / "experiments/E004/manifest.yaml"
    seed = old_path.parent / "seed"
    seed.mkdir()
    (seed / "starting-note.txt").write_text("Starting context\n")
    prepared = yaml.safe_load(old_path.read_text())
    prepared["arms"] = {"z_control": prepared["arms"]["control"],
                        "a_test": prepared["arms"]["test"]}  # fmt: skip
    prepared["initial_workspace"] = "seed"
    prepared["stages"].append({"name": "stage-2", "task": "Explain the result.",
                                "task_requirements": None})
    write_group(site / "experiments/groups", ExperimentGroup(
        schema_version=1, group_id="G001", name="Related experiments"))
    prepared["schema_version"] = 2
    prepared["group_id"] = "G001"
    old_path.write_text(yaml.safe_dump(prepared, sort_keys=False))
    source_id = "copy-source"
    store = TrackingStore(site / "tracking.db")
    start = control.start(store, old_path, "test")
    run_experiment(old_path, site / "runs", control_id=start.id, run_id=source_id,
                   runtime=runtime_for(old_path), store=store)
    # A later edit to the definition must not replace the selected run's setup.
    changed = yaml.safe_load(old_path.read_text())
    changed["card"]["title"] = "A later definition"
    old_path.write_text(yaml.safe_dump(changed, sort_keys=False))

    status, headers, _ = client.get(f"/new/from/E004/{source_id}")
    assert status == "303 See Other"
    status, _, html = client.get(headers["Location"])
    assert status == "200 OK", html
    assert f"Prefilled from run <code>{source_id}</code>" in html
    rendered = LaunchFields()
    rendered.feed(html)
    assert rendered.fields["arms"] == "z_control,a_test"
    assert rendered.fields["card.title"] == "A title"
    rendered.fields["card.title"] = "A revised title"
    status, headers, _ = client.post(rendered.action, rendered.fields)
    assert status == "303 See Other" and headers["Location"] == "/experiments/E005"

    source = store.runs.run(source_id).manifest
    copied = parse_experiment_manifest(
        (site / "experiments/E005/manifest.yaml").read_bytes(), "E005"
    ).model_dump(mode="json")
    source["experiment_id"] = "E005"
    source["card"]["title"] = "A revised title"
    assert copied == source
    assert list(copied["arms"]) == ["z_control", "a_test"]
    assert (site / "experiments/E005/seed/starting-note.txt").read_text() == "Starting context\n"


def test_a_submit_with_three_arms_that_differ_in_the_same_slot_writes_three_arms(client, site):
    form = complete_form(**{
        "arms": "control,test,wide",
        "arm.wide.section.alpha": "beta_form",
        "arm.wide.param.alpha.beta_form.width": "8",
        "arm.wide.section.gamma": "null_form",
        "arm.wide.control.agent_harness": "stub-agent",
        "arm.wide.control.model_id": "stub-model",
        "arm.wide.control.reasoning_effort": "medium",
    })  # fmt: skip
    status, headers, _ = client.post(form_address(site), form)
    assert status == "303 See Other" and headers["Location"] == "/experiments/E004"
    manifest = yaml.safe_load((site / "experiments/E004/manifest.yaml").read_text())
    assert list(manifest["arms"]) == ["control", "test", "wide"]
    alpha = {name: arm["slots"]["alpha"] for name, arm in manifest["arms"].items()}
    assert alpha["wide"] == {"form": "beta_form", "params": {"width": 8}}
    assert alpha["test"] == {"form": "beta_form", "params": {"width": 4}}
    [row] = start_rows(site, "E004")
    assert row.requested_by == "observer"
    assert launches(site, 1) == [launch_args(site, site / "experiments/E004/manifest.yaml", row.id)]


def test_the_stage_requirements_field_is_saved_once_for_all_arms(client, site):
    form = complete_form(**{
        "stage.stage-1.task_requirements": "Return the discovered word and explain the check."
    })
    status, _, _ = client.post(form_address(site), form)
    assert status == "303 See Other"
    manifest = yaml.safe_load((site / "experiments/E004/manifest.yaml").read_text())
    assert manifest["stages"][0]["task_requirements"] == (
        "Return the discovered word and explain the check."
    )
    assert all("task_requirements" not in arm for arm in manifest["arms"].values())


def test_a_submit_without_the_grade_limit_writes_nothing_and_shows_the_message(client, site):
    status, _, html = client.post(form_address(site), complete_form(grade_limit_s=""))
    assert status == "400 Bad Request" and "grade_limit_s is not a number" in html
    assert not (site / "experiments/E004").exists() and launches(site) == []
    status, _, html = client.post(form_address(site), complete_form(grade_limit_s="0"))
    assert status == "400 Bad Request" and "grade_limit_s is not positive" in html
    assert not (site / "experiments/E004").exists()


def test_the_form_shows_the_two_control_blocks_with_the_environment_standard_chosen(
    client, site
):
    _, _, html = client.get(form_address(site))
    # The system's controls, inside the arm's editor, under their own title and hint.
    editor = html.split('<div class="arm" data-arm="control">')[1].split("</fieldset>")[0]
    assert "<h4>controls of the system</h4>" in editor
    assert "Chosen per arm and equal in every arm" in editor
    assert 'name="arm.control.control.model_id" value="stub-model"' in editor
    # The environment's controls, once, in the environment fieldset, the first value chosen.
    block = html.split('data-part="environment-controls"')[1].split('<label class="field">')[0]
    assert "controls of the environment" in block
    assert "Chosen once for the experiment" in block
    assert re.search(r'name="environment.control.judge" value="stub"\s+checked', block)
    assert 'name="environment.control.judge" value="second"' in block
    assert not re.search(r'name="environment.control.judge" value="second"\s+checked', block)
    assert "declares no control" not in block
    assert "environment.control" not in editor


def test_the_environment_form_prefers_configured_judge_controls_from_its_catalog(site):
    name, commit = stub_pairs(site)["environment"]
    catalog = {**ENVIRONMENT, "controls": {
        "agent_harness": [{"name": "none", "description": "Mechanical."},
                          {"name": "claude-code", "description": "Claude."}],
        "model_id": [{"name": "claude-fable-5-1", "description": "Fable."}],
        "reasoning_effort": [{"name": "high", "description": "High."}],
    }}
    passed_version(TrackingStore(site / "tracking.db"), name, commit, f"{name}:{commit}",
                   catalog, "ver-stub-environment-controls",
                   built_at="2026-09-21T00:00:02+00:00")  # fmt: skip
    path = site / "observer.yaml"
    config = yaml.safe_load(path.read_text())
    config["environment_control_defaults"] = {
        "agent_harness": "claude-code", "model_id": "claude-fable-5-1",
        "reasoning_effort": "high",
    }
    path.write_text(yaml.safe_dump(config))
    _, _, html = Client(observer(site)).get(form_address(site))
    block = html.split('data-part="environment-controls"')[1].split("</section>")[0]
    assert re.search(
        r'name="environment.control.agent_harness" value="claude-code"\s+checked', block
    )
    assert re.search(
        r'name="environment.control.model_id" value="claude-fable-5-1"\s+checked', block
    )
    assert re.search(
        r'name="environment.control.reasoning_effort" value="high"\s+checked', block
    )


def test_a_submit_with_an_unpermitted_environment_control_value_writes_nothing(client, site):
    status, _, html = client.post(form_address(site),
                                  complete_form(**{"environment.control.judge": "third"}))
    assert status == "400 Bad Request"
    assert "environment: no value is chosen for the control judge" in html
    assert not (site / "experiments" / "E004").exists()


def test_an_environment_that_declares_no_control_shows_the_line_and_writes_an_empty_dict(
    client, site
):
    # A newer passed version of the same commit, whose catalog declares no control.
    name, commit = stub_pairs(site)["environment"]
    catalog = {**ENVIRONMENT, "controls": {}}
    passed_version(TrackingStore(site / "tracking.db"), name, commit, f"{name}:{commit}",
                   catalog, "ver-stub-environment-newer")  # fmt: skip
    _, _, html = client.get(form_address(site))
    block = html.split('data-part="environment-controls"')[1].split('<label class="field">')[0]
    assert "this environment declares no control" in block
    assert "environment.control" not in html
    form = complete_form()
    del form["environment.control.judge"]
    status, _, _ = client.post(form_address(site), form)
    assert status == "303 See Other"
    data = yaml.safe_load((site / "experiments" / "E004" / "manifest.yaml").read_text())
    assert data["environment"]["controls"] == {}


def test_the_run_view_shows_the_environment_controls_of_the_identity(client):
    _, _, html = client.get(f"/runs/E001/{RUN_ID}/control")
    cell = html.split('data-part="environment-controls">')[1].split("</td>")[0]
    assert cell == "<code>judge: second</code>"
    _, _, html = client.get(f"/runs/envoy/{ENVOY_RUN_ID}/control")
    cell = html.split('data-part="environment-controls">')[1].split("</td>")[0]
    assert cell == "none"


def test_the_form_has_the_grade_limit_field_with_no_default(client, site):
    _, _, html = client.get(form_address(site))
    field = html.split('name="grade_limit_s"')[1].split(">")[0]
    assert 'value=""' in field
    assert "The bound of the grade, not of the system" in html


def test_a_submit_whose_arm_names_repeat_writes_nothing_and_shows_the_message(client, site):
    status, _, html = client.post(form_address(site), complete_form(arms="control,test,test"))
    assert status == "400 Bad Request" and "the arm names repeat: test" in html
    assert not (site / "experiments/E004").exists() and launches(site) == []
    status, _, html = client.post(form_address(site), complete_form(arms="control,Test"))
    assert status == "400 Bad Request" and "&#39;Test&#39; is not of the form" in html
    assert not (site / "experiments/E004").exists()


def test_a_check_with_two_differing_sections_shows_the_harness_message_and_writes_nothing(
    client, site
):
    form = complete_form(action="check", **{"arm.test.control.reasoning_effort": "low"})
    status, _, html = client.post(form_address(site), form)
    assert status == "400 Bad Request"
    assert "arms.test.controls differs from arms.control.controls" in html
    assert 'data-part="variable"' not in html
    assert not (site / "experiments/E004").exists() and launches(site) == []
    # The values typed so far stay in the form, with both arms.
    assert re.findall(r'<div class="arm" data-arm="([^"]+)">', html) == ["control", "test"]
    assert re.search(r'name="arm.test.control.reasoning_effort" value="low"\s+checked', html)


def test_a_check_that_passes_shows_the_slot_name_and_writes_nothing(client, site):
    status, _, html = client.post(form_address(site), complete_form(action="check"))
    assert status == "200 OK"
    variable = html.split('data-part="variable"')[1].split("</p>")[0]
    assert "The variable: <code>slot alpha</code>" in variable
    assert not (site / "experiments/E004").exists() and launches(site) == []
    assert 'value="A title"' in html and "Write E004 and start it" in html


# The interface section

# The view the environment of `E004` declares, and the two its system declares.
ENVIRONMENT_VIEWS = [
    {"name": "puzzle", "title": "The puzzle of the stub", "description": "Where each stage is."},
]
VIEWS = [
    {"name": "loop", "title": "The loop of the stub", "description": "The station that runs now."},
    {"name": "graph", "title": "The graph of the stub", "description": "The items and links."},
]
POLICY = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:"


def view_document(title: str) -> str:
    """A view as an image prints it: one page with its script inline."""
    return (f"<!doctype html><title>{title}</title>"
            "<script>addEventListener('message', function () {});</script>\n")  # fmt: skip


@pytest.fixture
def view_run(site) -> str:
    """`E004`: one run on an environment whose version declares one view and a system whose
    version declares two. The build process builds each version with the runtime double, which
    prints each view, against the site's stub of the other kind; the run is on the same
    double. Return the run id."""
    store = TrackingStore(site / "tracking.db")
    runtime = StubRuntime({f"{name}:{commit}": {} for name, commit in stub_pairs(site).values()})
    pairs = {}
    for kind, catalog, documents in (
        ("environment", {**ENVIRONMENT, "views": ENVIRONMENT_VIEWS},
         {"puzzle": view_document("The puzzle page")}),
        ("system", {**SYSTEM, "views": VIEWS},
         {"loop": view_document("The loop page"), "graph": view_document("The graph page")}),
    ):  # fmt: skip
        name = f"view-{kind}"
        checkout = stub_checkout(site, name)
        make_repository(checkout, {"Dockerfile": DOCKERFILE}, "the first commit")
        inventory_port.register(store, kind, name, checkout, "test")
        commit = git(checkout, "rev-parse", "HEAD")
        runtime.catalogs[f"{name}:{commit}"] = catalog
        runtime.views[f"{name}:{commit}"] = documents
        request = control.build(store, name, commit, "test")
        assert build_version(store, request.id, runtime, output_root=site / "runs").passed
        pairs[kind] = (name, commit)
    path = site / "experiments/E004/manifest.yaml"
    path.parent.mkdir(parents=True)
    path.write_bytes(manifest_bytes(manifest_data("E004", CARD, pairs)))
    start = control.start(store, path, "test")
    run = run_experiment(path, site / "runs", control_id=start.id, runtime=runtime, store=store)
    assert run.run.status == "completed", run.run.failures
    store.close()
    return run.run.id


def events(text: str) -> list[dict]:
    """The events of an event stream, each as its fields. A comment is no event."""
    found = []
    for block in text.split("\n\n"):
        fields = {}
        for line in block.splitlines():
            name, _, value = line.partition(": ")
            if name:
                fields[name] = value
        if fields:
            found.append(fields)
    return found


def test_the_run_page_of_an_arm_whose_environment_and_system_declare_views_shows_the_environments_frames_first(  # noqa: E501
    client, view_run
):
    _, _, page = client.get(f"/runs/E004/{view_run}/control")
    titles = re.findall(r'<iframe sandbox="allow-scripts" title="([^"]+)"', page)
    assert titles == ["The puzzle of the stub", "The loop of the stub", "The graph of the stub"]


def test_the_run_page_of_an_arm_whose_version_declares_no_view_shows_no_interface(client):
    status, _, page = client.get(f"/runs/E001/{RUN_ID}/control")
    assert status == "200 OK" and 'data-part="run-view"' in page
    assert 'data-part="interface"' not in page and "<iframe" not in page


def test_the_view_route_serves_the_stored_document_with_the_policy_header(client, view_run):
    status, headers, body = client.get(
        f"/runs/E004/{view_run}/control/views/system/graph?stage=1"
    )
    assert status == "200 OK" and "<title>The graph page</title>" in body
    assert headers["Content-Security-Policy"] == POLICY


def test_a_finished_runs_stream_sends_every_line_of_the_file_in_order_and_ends(client):
    status, headers, text = client.get(f"/runs/E001/{RUN_ID}/control/lines/system?stage=1")
    assert status == "200 OK" and headers["Content-Type"].startswith("text/event-stream")
    sent = events(text)
    assert [event["data"] for event in sent[:-1]] == example_records("system")
    assert sent[-1] == {"event": "end", "data": "end"}


def test_the_environments_lines_route_streams_the_environments_record_file(client):
    # The environment's file begins with its `ready` record and its record of the stub
    # system's `GET /`; the system's file begins otherwise.
    status, _, text = client.get(f"/runs/E001/{RUN_ID}/control/lines/environment?stage=1")
    sent = events(text)
    assert status == "200 OK"
    assert [event["data"] for event in sent[:2]] == example_records("environment")[:2]
    assert sent[-1] == {"event": "end", "data": "end"}


def test_a_reconnect_resumes_after_the_last_event_the_page_got(client):
    _, _, chunks = client.stream(
        "GET", f"/runs/E001/{RUN_ID}/control/lines/system?stage=1", last_event_id="10"
    )
    sent = events(b"".join(chunks).decode())
    assert [event["data"] for event in sent[:-1]] == example_records("system")[10:]


def test_a_line_appended_while_the_stream_waits_arrives_as_the_next_event(client, site):
    # The arm's record file is written as the harness writes it: its reader of a container's
    # stdout, from a pipe. A second thread writes the later line while the stream waits.
    telemetry = (site / "runs/experiments/E002" / LIVE_RUN_ID / "stages/001/arms/control"
                 / "telemetry/system")  # fmt: skip
    telemetry.mkdir(parents=True)
    read_end, write_end = os.pipe()
    reader = RecordStream(os.fdopen(read_end, "rb", buffering=0), telemetry / RECORD_FILE)
    first, later = example_records("system")[:2]
    os.write(write_end, f"{first}\n".encode())
    reader.lines()
    _, _, chunks = client.stream(
        "GET", f"/runs/E002/{LIVE_RUN_ID}/control/lines/system?stage=1"
    )
    try:
        assert [event["data"] for event in events(next(chunks).decode())] == [first]

        def write_later():
            os.write(write_end, f"{later}\n".encode())
            reader.lines()

        threading.Timer(0.3, write_later).start()
        assert events(next(chunks).decode()) == [{"id": "2", "data": later}]
    finally:
        chunks.close()
        os.close(write_end)
        reader.close()
