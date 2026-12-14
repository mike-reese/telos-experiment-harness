"""The WSGI application: the ledger, the inventory, the launch form, the experiment page, and
the run view.

Each page is derived from the store, the manifests, and the registered checkouts at request
time. The observer holds nothing in memory between requests and runs no Docker: a catalog is
the JSON of a version row, the same document the runner's arm mounted. A start, a stop, and a
build are rows of the store, written through `control.py`; a repository is a row written
through `inventory.py`. "Starting" is an unacted `start` row, "building" an unacted `build`
row, and the observer keeps no handle on any process. The interface section of an arm's run
page shows the views its environment version and its system version declare: the files the
build kept, each fed with its own container's lines by one event stream for each writer.
"""

import json
import mimetypes
import shutil
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode

from jinja2 import Environment, FileSystemLoader, select_autoescape

from telos_experiments import checkout, control, inventory
from telos_experiments.build import first_failed, views_dir
from telos_experiments.checkout import CheckoutError
from telos_experiments.experiment import EXPORT_FILE, series_of
from telos_experiments.experiment_group import (
    ExperimentGroup,
    list_groups,
    next_group_id,
    write_group,
)
from telos_experiments.inventory import InventoryError
from telos_experiments.logins import present
from telos_experiments.stream import RECORD_FILE
from telos_experiments.tracking import (
    ArmRow,
    ControlRow,
    RepositoryRow,
    RunRow,
    TrackingStore,
    VersionRow,
)

from .config import ObserverConfig
from .interface import VIEW_POLICY, line_events
from .launch import (
    FIRST_ARM,
    LIMITS,
    METRICS,
    LaunchError,
    arm_names,
    build_manifest,
    independent_variable,
    start_build,
    start_run,
    write_manifest,
)
from .live import live_arm
from .prefill import PrefillError, form_from_manifest
from .records import (
    CARD_FIELDS,
    SECTIONS,
    VARIABLE_KEY,
    Experiment,
    builder_prompts,
    find_experiment,
    list_experiments,
    next_experiment_id,
    task_requirements,
)
from .views import measurement_views, phase_durations, record_table, run_totals

HERE = Path(__file__).resolve().parent
POLL_S = 2
WRITERS = ("system", "environment")
# The order of the interface section: the environment's views, then the system's.
VIEW_WRITERS = ("environment", "system")
FORM_PREFILL = {
    "seed": "1",
    "repeats": "5",
    "start_state": "empty",
    "limits.confidence_threshold": "0.9",
    "limits.time_limit_s": "600",
    "limits.spending_limit_usd": "1.0",
    "rule.metric": "score",
}


@dataclass
class Request:
    method: str
    path: str
    query: dict
    form: dict = field(default_factory=dict)
    # The id of the last event an event stream's page got, sent again on a reconnect.
    last_event_id: str = ""

    def get(self, name: str, default: str = "") -> str:
        return self.query.get(name, default)


@dataclass
class Response:
    status: str
    body: bytes
    content_type: str = "text/html; charset=utf-8"
    headers: list = field(default_factory=list)
    # An event stream: its chunks are written as they come, and it has no length.
    stream: Iterable[bytes] | None = None


class FlowError(ValueError):
    """The address names a repository the store does not hold, or a commit the checkout does
    not hold."""


def _one_value(data: dict) -> dict:
    return {key: values[-1] for key, values in data.items() if values}


def with_query(path: str, changes: dict) -> str:
    """The address `path` with the query keys of `changes` set; a `None` value drops a key."""
    base, _, query = path.partition("?")
    values = _one_value(parse_qs(query, keep_blank_values=True))
    for key, value in changes.items():
        if value is None:
            values.pop(key, None)
        else:
            values[key] = value
    return f"{base}?{urlencode(values)}" if values else base


def local_path(value: str | None) -> str | None:
    """A `next` address the page may redirect to: a path of this server, or nothing."""
    if value and value.startswith("/") and not value.startswith("//"):
        return value
    return None


class Observer:
    def __init__(self, config: ObserverConfig) -> None:
        self.config = config
        self.templates = Environment(
            loader=FileSystemLoader(HERE / "templates"),
            autoescape=select_autoescape(["html"]),
            trim_blocks=True,
            lstrip_blocks=True,
        )
        self.templates.filters["json"] = lambda data: json.dumps(
            data, indent=2, ensure_ascii=False, sort_keys=True
        )
        self.templates.filters["num"] = _num
        self.templates.filters["clock"] = _clock
        self.templates.filters["whole"] = lambda value: f"{round(value):,}"
        self.templates.filters["q"] = lambda text: quote(str(text), safe="")

    def store(self) -> TrackingStore:
        """One connection per request: the server has one thread per request."""
        return TrackingStore(self.config.tracking_db)

    # WSGI

    def __call__(self, environ, start_response):
        request = self._request(environ)
        response = self.dispatch(request)
        headers = [("Content-Type", response.content_type), *response.headers]
        if response.stream is not None:
            start_response(response.status, headers)
            return response.stream
        headers.append(("Content-Length", str(len(response.body))))
        start_response(response.status, headers)
        return [response.body]

    def _request(self, environ) -> Request:
        method = environ.get("REQUEST_METHOD", "GET").upper()
        path = environ.get("PATH_INFO", "/") or "/"
        query = _one_value(parse_qs(environ.get("QUERY_STRING", ""), keep_blank_values=True))
        form = {}
        if method == "POST":
            try:
                length = int(environ.get("CONTENT_LENGTH") or 0)
            except ValueError:
                length = 0
            raw = environ["wsgi.input"].read(length).decode("utf-8", "replace") if length else ""
            form = _one_value(parse_qs(raw, keep_blank_values=True))
        return Request(method, path, query, form, environ.get("HTTP_LAST_EVENT_ID", ""))

    def dispatch(self, request: Request) -> Response:
        parts = [p for p in request.path.split("/") if p]
        method = request.method
        try:
            if not parts:
                return self.ledger(request, archived=False)
            if parts == ["archive"]:
                return self.ledger(request, archived=True)
            if len(parts) == 4 and parts[:2] == ["new", "from"] and method == "GET":
                return self.new_from_run(parts[2], parts[3])
            if parts == ["new"]:
                return self.new_form(request) if method == "GET" else self.submit(request)
            if parts == ["inventory"] and method == "GET":
                return self.inventory_page(request)
            if parts == ["inventory", "register"] and method == "POST":
                return self.register(request)
            if parts == ["inventory", "build"] and method == "POST":
                return self.build(request)
            if parts[0] == "static" and len(parts) == 2:
                return self.static(parts[1])
            if parts[0] == "experiments" and len(parts) >= 2:
                if len(parts) == 2 and method == "GET":
                    return self.experiment_page(request, parts[1])
                if parts[2:] == ["archive"] and method == "POST":
                    return self.archive(parts[1])
                if parts[2:] == ["run"] and method == "POST":
                    return self.run_again(parts[1])
                if parts[2:] == ["stop"] and method == "POST":
                    return self.stop(parts[1], request.form.get("scope", ""),
                                     request.form.get("arm") or None)
            if parts[0] == "runs" and len(parts) == 4 and method == "GET":
                return self.run_page(request, parts[1], parts[2], parts[3])
            if parts[0] == "runs" and len(parts) == 6 and parts[4] == "lines" and method == "GET":
                return self.lines(request, parts[1], parts[2], parts[3], parts[5])
            if parts[0] == "runs" and len(parts) == 7 and parts[4] == "views" and method == "GET":
                return self.view_page(request, *parts[1:4], parts[5], parts[6])
        except (OSError, ValueError) as error:
            return self.page("error.html", "500 Internal Server Error", message=str(error))
        return self.page("error.html", "404 Not Found", message=f"no page at {request.path}")

    def page(self, template: str, status: str = "200 OK", **context) -> Response:
        html = self.templates.get_template(template).render(config=self.config, **context)
        return Response(status, html.encode("utf-8"))

    def not_found(self, message: str) -> Response:
        return self.page("error.html", "404 Not Found", message=message)

    @staticmethod
    def redirect(location: str) -> Response:
        return Response("303 See Other", b"", "text/plain", [("Location", location)])

    def static(self, name: str) -> Response:
        path = HERE / "static" / name
        if not path.is_file() or path.parent != HERE / "static":
            return Response("404 Not Found", b"no such file", "text/plain")
        kind = mimetypes.guess_type(name)[0] or "application/octet-stream"
        return Response("200 OK", path.read_bytes(), f"{kind}; charset=utf-8")

    # The ledger

    def ledger_rows(
        self, store: TrackingStore, archived: bool, tag: str | None,
        group_id: str | None = None,
    ) -> list[dict]:
        """One row per experiment: its manifest joined with its runs in the store."""
        experiments_dir = self.config.archive_dir if archived else self.config.experiments_dir
        rows = []
        for experiment in list_experiments(experiments_dir):
            if tag and tag not in experiment.tags:
                continue
            if group_id and group_id != experiment.group_id:
                continue
            runs = store.runs.runs(experiment.id)
            latest = runs[0] if runs else None
            stage_count = len((latest.manifest or {}).get("stages", [])) if latest else 0
            arms = store.runs.arms(latest.id, stage_count) if latest else []
            verdict = run_verdict(latest) if latest else ""
            difference = run_difference(latest) if latest else None
            if latest is not None and latest.status != "running" and experiment.repeats > 1:
                judged = series_of(store, experiment.id, latest.id)
                if judged is not None and judged["verdict"] is not None:
                    verdict = judged["verdict"]
                    difference = judged["stages"][0]["contrasts"][0]["difference"]
            rows.append(
                {
                    "experiment": experiment,
                    "runs": len(runs),
                    "latest": latest,
                    "status": latest.status if latest else "no run",
                    "verdict": verdict,
                    "difference": difference,
                    "scores": [arm.score for arm in arms],
                    "variable": experiment.variable(),
                }
            )
        return rows

    def ledger(self, request: Request, archived: bool) -> Response:
        tag = request.get("tag") or None
        group_id = request.get("group") or None
        store = self.store()
        groups = list_groups(self.config.groups_dir)
        if group_id and group_id not in {group.group_id for group in groups}:
            return self.not_found(f"no group {group_id}")
        rows = self.ledger_rows(store, archived, tag, group_id)
        all_rows = self.ledger_rows(store, archived, None, group_id)
        tags = sorted({t for row in all_rows for t in row["experiment"].tags})
        return self.page("ledger.html", rows=rows, tags=tags, tag=tag,
                         groups=groups, group_id=group_id, archived=archived)

    def archive(self, experiment_id: str) -> Response:
        experiment = find_experiment(self.config.experiments_dir, experiment_id)
        if experiment is None:
            return self.not_found(f"no experiment {experiment_id}")
        store = self.store()
        runs = store.runs.runs(experiment_id)
        if any(run.status == "running" for run in runs) or self._starting(store, experiment_id):
            message = f"{experiment_id} has a run in progress; archive it when the run has ended"
            return self.page("error.html", "409 Conflict", message=message)
        self.config.archive_dir.mkdir(parents=True, exist_ok=True)
        target = self.config.archive_dir / experiment_id
        if target.exists():
            return self.page("error.html", "409 Conflict", message=f"{target} exists")
        shutil.move(str(experiment.path), str(target))
        runs_path = self.config.runs_dir / experiment_id
        if runs_path.is_dir():
            self.config.archived_runs_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(runs_path), str(self.config.archived_runs_dir / experiment_id))
        return self.redirect("/")

    # The inventory

    def inventory_page(
        self, request: Request, message: str | None = None, status: str = "200 OK"
    ) -> Response:
        """The repositories of each kind with their versions, the builds in progress, the
        register form, and the build form. One read of the store and of each checkout."""
        store = self.store()
        building = store.controls.unacted(command="build")
        kinds = [
            {
                "kind": kind,
                "repositories": [
                    repository_view(store, row) for row in inventory.repositories(store, kind)
                ],
            }
            for kind in WRITERS
        ]
        address = "/inventory"
        return self.page(
            "inventory.html",
            status,
            kinds=kinds,
            building=building,
            message=message,
            browse=self.browse(request) if "browse" in request.query else None,
            browse_url=with_query(address, {"browse": ""}),
            with_browse=lambda path: with_query(address, {"browse": path}),
            next=address,
            kind_fixed=None,
            running=bool(building),
            poll_s=POLL_S,
        )

    @staticmethod
    def browse(request: Request) -> dict:
        """The directories under `?browse=<path>`, the home directory when empty."""
        text = request.get("browse")
        path = (Path(text).expanduser() if text else Path.home()).resolve()
        listing = {
            "path": str(path),
            "parent": str(path.parent) if path.parent != path else None,
            "directories": [],
            "repository": False,
            "name": path.name.lower(),
            "message": None,
        }
        if not path.is_dir():
            listing["message"] = f"no directory at {path}"
            return listing
        try:
            children = [p for p in path.iterdir() if p.is_dir() and not p.name.startswith(".")]
        except OSError as error:
            listing["message"] = f"cannot list {path}: {error}"
            return listing
        listing["directories"] = sorted(children, key=lambda p: p.name)
        listing["repository"] = checkout.is_repository(path)
        return listing

    def register(self, request: Request) -> Response:
        """Write one repository row through the port. A refusal re-renders the page, 400."""
        form = request.form
        path = form.get("checkout", "").strip()
        try:
            if not path:
                raise InventoryError("the checkout path is empty")
            row = inventory.register(
                self.store(), form.get("kind", ""), form.get("name", "").strip(), path, "observer"
            )
        except InventoryError as error:
            return self.asking_page(request, str(error))
        target = local_path(form.get("next")) or "/inventory"
        choose = form.get("choose")
        if choose in WRITERS:
            target = with_query(target, {choose: row.name})
        return self.redirect(target)

    def asking_page(self, request: Request, message: str) -> Response:
        """The page that sent a register form, rendered again with the refusal, 400: the
        select page of the flow when `next` is a flow address, else the inventory page."""
        target = local_path(request.form.get("next")) or "/inventory"
        base, _, query = target.partition("?")
        if base == "/new":
            asked = Request("GET", "/new", _one_value(parse_qs(query, keep_blank_values=True)))
            return self.new_form(asked, message=message, status="400 Bad Request")
        return self.inventory_page(request, message=message, status="400 Bad Request")

    def build(self, request: Request) -> Response:
        """Write one `build` row through the port, then the build process on it. A refusal
        is a 409 page with the port's message."""
        form = request.form
        counterpart = form.get("counterpart", "").strip() or None
        try:
            row = control.build(
                self.store(), form.get("name", ""), form.get("ref", "").strip(), "observer",
                counterpart,
            )  # fmt: skip
        except control.ControlError as error:
            return self.page("error.html", "409 Conflict", message=str(error))
        start_build(self.config, row.id)
        return self.redirect(local_path(form.get("next")) or "/inventory")

    # The launch flow: seven pages, one GET each, the choices in the address

    def source_run(self, store: TrackingStore, experiment_id: str, run_id: str) -> dict:
        """The run's manifest and copied initial workspace: from the export of a finished
        run, and from the store rows of a running run, which has no export yet."""
        run = store.runs.run(run_id)
        if run is None or run.experiment_id != experiment_id or run.kind != "experiment":
            raise PrefillError(f"no experiment run {run_id} of {experiment_id}")
        roots = (self.config.runs_dir / experiment_id / run_id,
                 self.config.archived_runs_dir / experiment_id / run_id)
        if run.status == "running":
            root = roots[0]
            export = {"run_id": run_id, "runs": [run.model_dump(mode="json")],
                      "arms": [arm.model_dump(mode="json") for arm in store.runs.arms(run_id)]}
        else:
            root = next((path for path in roots if (path / "run.export.json").is_file()), None)
            if root is None:
                raise PrefillError(f"run {run_id} has no run.export.json in its artifact root")
            try:
                export = json.loads((root / "run.export.json").read_text(encoding="utf-8"))
            except (OSError, ValueError) as error:
                raise PrefillError(f"cannot read the export of run {run_id}: {error}") from error
        rows = export.get("runs", [])
        if (export.get("run_id") != run_id or len(rows) != 1
                or rows[0].get("id") != run_id
                or rows[0].get("experiment_id") != experiment_id):
            raise PrefillError(f"the export of run {run_id} does not identify that run")
        manifest = rows[0].get("manifest")
        if not isinstance(manifest, dict):
            raise PrefillError(f"the export of run {run_id} has no manifest")
        arms = manifest.get("arms")
        arm_rows = export.get("arms", [])
        if (not isinstance(arms, dict) or not isinstance(arm_rows, list)
                or any(not isinstance(row, dict) for row in arm_rows)):
            raise PrefillError(f"the export of run {run_id} has no valid arm order")
        stage_rows = [row for row in arm_rows if row.get("stage") == 1]
        if any(not isinstance(row.get("position"), int) for row in stage_rows):
            raise PrefillError(f"the export of run {run_id} has no valid arm order")
        first_stage = sorted(
            stage_rows,
            key=lambda row: row["position"],
        )
        positions = [row.get("position") for row in first_stage]
        names = [row.get("name") for row in first_stage]
        if (len(first_stage) != len(arms)
                or positions != list(range(len(arms)))
                or any(not isinstance(name, str) for name in names)
                or set(names) != set(arms)):
            raise PrefillError(f"the export of run {run_id} has no valid arm order")
        # The store sorts JSON keys in the manifest. Arm rows retain the original positions.
        manifest["arms"] = {name: arms[name] for name in names}
        workspace = None
        if manifest.get("initial_workspace") is not None:
            workspace = root / "initial_workspace"
            if not workspace.is_dir():
                raise PrefillError(f"run {run_id} has no copied initial workspace")
        return {"manifest": manifest, "workspace": workspace,
                "identity": rows[0].get("identity") or {},
                "experiment_id": experiment_id, "run_id": run_id}

    def new_from_run(self, experiment_id: str, run_id: str) -> Response:
        try:
            source = self.source_run(self.store(), experiment_id, run_id)
        except PrefillError as error:
            return self.page("error.html", "409 Conflict", message=str(error))
        manifest = source["manifest"]
        query = {"from_experiment": experiment_id, "from_run": run_id}
        for kind in WRITERS:
            pair = manifest[kind]
            query[kind] = pair["repository"]
            query[f"{kind}_commit"] = pair["commit"]
        return self.redirect(self.address(query))

    @staticmethod
    def address(query: dict) -> str:
        """The address of the flow: the choices made so far, without the browse path."""
        keys = ["from_experiment", "from_run"] + [
            f"{kind}{suffix}" for kind in WRITERS for suffix in ("", "_commit")
        ]
        return with_query("/new", {key: query[key] for key in keys if query.get(key)})

    def pair_state(self, store: TrackingStore, query: dict, kind: str) -> dict:
        """The pair of one kind as the address names it: the repository row, the commit
        resolved in the checkout, the latest version row, and the state of the pair. The
        state is a query over `versions` and `controls`: `none`, `building`, `failed`, or
        `passed`. A name the store does not hold, or a commit the checkout does not hold, is
        a `FlowError`."""
        name = query.get(kind, "")
        repository = store.inventory.repository(name)
        if repository is None or repository.kind != kind:
            raise FlowError(f"the store holds no {kind} repository {name!r}")
        pair = {"kind": kind, "repository": repository, "commit": None, "latest": None,
                "building": [], "state": None}  # fmt: skip
        ref = query.get(f"{kind}_commit", "")
        if not ref:
            return pair
        try:
            commit = checkout.resolve(repository.checkout, ref)
        except CheckoutError as error:
            raise FlowError(str(error)) from error
        latest = inventory.latest(store, name, commit)
        building = store.controls.unacted(command="build", repository=name, commit=commit)
        if building:
            state = "building"
        elif latest is None:
            state = "none"
        else:
            state = "passed" if latest.passed else "failed"
        pair.update(commit=commit, ref=ref, latest=latest, building=building, state=state,
                    view=version_view(latest) if latest else None)  # fmt: skip
        return pair

    def flow(self, store: TrackingStore, query: dict) -> dict:
        """Which of the seven pages the address names, and what it shows.

        The address holds the choices so far. The page is the first step not yet made: the
        select page of a kind with no name, the commit page of a name with no commit, the
        version page of a pair whose latest row is not passed, else the form. A ref that is
        not the full hash is a redirect to the address with the hash, so the address is the
        state and a branch name never stands in it.
        """
        chosen = []
        query = dict(query)
        for kind in WRITERS:
            if not query.get(kind):
                return {"page": "select", "kind": kind, "chosen": chosen, "query": query}
            pair = self.pair_state(store, query, kind)
            if pair["commit"] is None:
                return {"page": "commit", "kind": kind, "chosen": chosen, "query": query,
                        "pair": pair}  # fmt: skip
            if pair["commit"] != pair["ref"]:
                query[f"{kind}_commit"] = pair["commit"]
                return {"page": "redirect", "address": self.address(query)}
            chosen.append(pair)
            if pair["state"] != "passed":
                return {"page": "version", "kind": kind, "chosen": chosen, "query": query,
                        "pair": pair}  # fmt: skip
        return {"page": "form", "chosen": chosen, "query": query,
                "versions": (chosen[0]["latest"], chosen[1]["latest"])}  # fmt: skip

    def choices(self, flow: dict) -> list[dict]:
        """The line at the top of each page: each pair chosen so far, each part a link back
        to that step with the later choices dropped."""
        query = flow["query"]
        line = []
        kept: dict = {key: query[key] for key in ("from_experiment", "from_run")
                      if query.get(key)}
        for pair in flow["chosen"]:
            kind = pair["kind"]
            line.append(
                {
                    "kind": kind,
                    "name": pair["repository"].name,
                    "commit": pair["commit"],
                    "state": pair["state"],
                    "select": with_query("/new", kept),
                    "commit_page": with_query("/new", {**kept, kind: pair["repository"].name}),
                }
            )
            kept = {**kept, kind: query[kind], f"{kind}_commit": query[f"{kind}_commit"]}
        return line

    def new_form(
        self, request: Request, message: str | None = None, status: str = "200 OK"
    ) -> Response:
        store = self.store()
        source = None
        if request.get("from_experiment") or request.get("from_run"):
            try:
                source = self.source_run(store, request.get("from_experiment"),
                                         request.get("from_run"))
            except PrefillError as error:
                return self.page("error.html", "409 Conflict", message=str(error))
        try:
            flow = self.flow(store, request.query)
        except FlowError as error:
            return self.not_found(str(error))
        if flow["page"] == "redirect":
            return self.redirect(flow["address"])
        address = self.address(flow["query"])
        context = {"choices": self.choices(flow), "address": address, "message": message,
                   "source": source,
                   "query": {k: v for k, v in flow["query"].items() if k != "browse"}}  # fmt: skip
        if flow["page"] == "select":
            kind = flow["kind"]
            context.update(
                kind=kind,
                repositories=inventory.repositories(store, kind),
                kind_fixed=kind,
                choose=kind,
                next=address,
                browse=self.browse(request) if "browse" in request.query else None,
                browse_url=with_query(address, {"browse": ""}),
                with_browse=lambda path: with_query(address, {"browse": path}),
                choose_url=lambda name: with_query(address, {kind: name}),
            )
            return self.page("select.html", status, **context)
        if flow["page"] == "commit":
            context.update(kind=flow["kind"], **self.commit_context(
                store, flow["pair"], address, request.get("branch") or ""))
            return self.page("commit.html", status, **context)
        if flow["page"] == "version":
            pair = flow["pair"]
            context.update(kind=flow["kind"], pair=pair, running=pair["state"] == "building",
                           poll_s=POLL_S)  # fmt: skip
            return self.page("version.html", status, **context)
        prefill = {}
        if source:
            try:
                group_id = source["manifest"].get("group_id")
                if group_id and group_id not in {
                    group.group_id for group in list_groups(self.config.groups_dir)
                }:
                    raise PrefillError(f"group {group_id} from the run is unavailable")
                prefill = form_from_manifest(source["manifest"], flow["versions"][0].catalog,
                                             flow["versions"][1].catalog, source["workspace"])
            except (KeyError, TypeError, StopIteration, PrefillError) as error:
                return self.page("error.html", "409 Conflict",
                                 message=f"cannot prefill run {source['run_id']}: {error}")
        context.update(self.form_context(prefill, [], flow["versions"], address))
        if source:
            context["version_changed"] = any(
                source["identity"].get(f"{kind}_version") != version.id
                for kind, version in zip(WRITERS, flow["versions"])
            )
        return self.page("new.html", status, **context)

    @staticmethod
    def commit_context(store: TrackingStore, pair: dict, address: str, branch: str = "") -> dict:
        """The commit page: the branches and the recent commits of the checkout, or of the one
        branch `branch` names, newest first, each with the state of its latest version and a
        link that chooses it."""
        name = pair["repository"].name
        try:
            branch_names = checkout.branches(pair["repository"].checkout)
            commits = checkout.commits(pair["repository"].checkout, branch=branch or None)
        except CheckoutError as error:
            raise FlowError(str(error)) from error
        latest: dict[str, VersionRow] = {}
        for row in inventory.versions(store, name):  # newest first: the first seen is latest
            latest.setdefault(row.commit, row)
        building = {r.commit for r in store.controls.unacted(command="build", repository=name)}
        key = f"{pair['kind']}_commit"
        rows = []
        for commit in commits:
            row = latest.get(commit.hash)
            if commit.hash in building:
                state = "building"
            elif row is None:
                state = "none"
            else:
                state = "passed" if row.passed else "failed"
            rows.append({"commit": commit, "state": state, "version": row,
                         "address": with_query(address, {key: commit.hash})})  # fmt: skip
        branches = []
        for row in rows:
            for ref in row["commit"].refs:
                if ref not in [b["ref"] for b in branches]:
                    branches.append({"ref": ref, "address": row["address"]})
        return {"pair": pair, "commits": rows, "branches": branches, "branch_names": branch_names,
                "branch": branch}

    def form_context(
        self,
        form: dict,
        problems: list[str],
        versions: tuple[VersionRow, VersionRow],
        address: str,
        variable: str | None = None,
    ) -> dict:
        """The form over the two catalogs: the values typed so far over the prefills, one arm
        editor per name of the hidden `arms` field (one arm, the control, at first)."""
        system_version, environment_version = versions
        system, environment = system_version.catalog, environment_version.catalog
        names = arm_names(form)[0] or [FIRST_ARM]
        values = dict(FORM_PREFILL)
        for arm in names:
            for section in system[SECTIONS]:
                standard = [f for f in section["forms"] if f["standard"]][0]
                values[f"arm.{arm}.section.{section['name']}"] = standard["name"]
                for form_ in section["forms"]:
                    for param in form_["params"]:
                        key = f"arm.{arm}.param.{section['name']}.{form_['name']}.{param['name']}"
                        values[key] = _text(param["example"])
            for key, options in system["controls"].items():
                values[f"arm.{arm}.control.{key}"] = options[0]["name"] if options else ""
        values["variant"] = environment["variants"][0]["name"]
        for param in environment["difficulty"]:
            values[f"difficulty.{param['name']}"] = _text(param["example"])
        # The environment's controls, once for the experiment. Conformance uses the catalog's
        # first value; the local observer may preselect a different experiment value.
        for key, options in environment["controls"].items():
            offered = {option["name"] for option in options}
            preferred = self.config.environment_control_defaults.get(key)
            values[f"environment.control.{key}"] = (
                preferred if preferred in offered else options[0]["name"]
            )
            if (preferred is not None and preferred not in offered
                    and f"environment.control.{key}" not in form):  # fmt: skip
                problems.append(
                    f"environment control default {key}={preferred} is not in this catalog"
                )
        values.update(form)
        values["arms"] = ",".join(names)
        stage_names = [part.strip() for part in values.get("stages", "stage-1").split(",")
                       if part.strip()]  # fmt: skip
        values["stages"] = ",".join(stage_names)
        return {
            "system": system,
            "environment": environment,
            "versions": {"system": system_version, "environment": environment_version},
            "address": address,
            "form": values,
            "problems": problems,
            "variable": variable,
            "card_fields": CARD_FIELDS,
            "arms": names,
            "stage_names": stage_names,
            "builder_prompts": builder_prompts(self.config.drafts_dir),
            "requirement_drafts": task_requirements(self.config.drafts_dir),
            "sections": SECTIONS,
            "limits": LIMITS,
            "metrics": METRICS,
            # The logins this computer will hand to every container, from the harness's
            # table. Informational: an absent login blocks nothing.
            "logins": [login.name for login in present(Path.home())],
            "next_id": next_experiment_id(self.config.experiments_dir, self.config.archive_dir),
            "groups": list_groups(self.config.groups_dir),
            "next_group_id": next_group_id(self.config.groups_dir),
        }

    def submit(self, request: Request) -> Response:
        """`action=check`: the manifest of the form, parsed by the harness, shown as its
        problems or its one variable; nothing is written. Else the manifest is written, the
        `start` row follows, the runner starts, and the experiment page opens."""
        store = self.store()
        try:
            flow = self.flow(store, request.query)
        except FlowError as error:
            return self.not_found(str(error))
        if flow["page"] != "form":
            return self.not_found("the address does not name two passed versions")
        versions = flow["versions"]
        pairs = {p["kind"]: (p["repository"].name, p["commit"]) for p in flow["chosen"]}
        address = self.address(flow["query"])
        choices = self.choices(flow)
        experiment_id = next_experiment_id(self.config.experiments_dir, self.config.archive_dir)
        path = self.config.experiments_dir / experiment_id / "manifest.yaml"
        form = dict(request.form)
        group_choice = form.get("group_choice", "")
        group = None
        groups = {item.group_id: item for item in list_groups(self.config.groups_dir)}
        if group_choice == "__new__":
            try:
                group = ExperimentGroup(schema_version=1,
                                        group_id=next_group_id(self.config.groups_dir),
                                        name=form.get("group_name", "").strip(),
                                        description=form.get("group_description", "").strip())
            except ValueError:
                context = self.form_context(form, ["new group needs a name"], versions, address)
                return self.page("new.html", "400 Bad Request", choices=choices, **context)
            form["group_id"] = group.group_id
        elif group_choice:
            if group_choice not in groups:
                context = self.form_context(form, ["select an existing group"], versions, address)
                return self.page("new.html", "400 Bad Request", choices=choices, **context)
            form["group_id"] = group_choice
        else:
            form["group_id"] = ""
        try:
            manifest = build_manifest(form, versions[0].catalog, versions[1].catalog,
                                      experiment_id, self.config, path, pairs)  # fmt: skip
        except LaunchError as error:
            context = self.form_context(form, error.problems, versions, address)
            return self.page("new.html", "400 Bad Request", choices=choices, **context)
        if form.get("action") == "check":
            context = self.form_context(form, [], versions, address,
                                        variable=variable_words(independent_variable(manifest)))
            return self.page("new.html", choices=choices, **context)
        group_path = write_group(self.config.groups_dir, group) if group else None
        try:
            write_manifest(path, manifest, form.get("initial_workspace_source") or None)
        except OSError:
            if group_path is not None:
                group_path.unlink()
            raise
        self.start(path)
        return self.redirect(f"/experiments/{experiment_id}")

    def run_again(self, experiment_id: str) -> Response:
        experiment = find_experiment(self.config.experiments_dir, experiment_id)
        if experiment is None:
            return self.not_found(f"no experiment {experiment_id}")
        if self._starting(self.store(), experiment_id):
            message = f"{experiment_id} is starting; wait for its run row"
            return self.page("error.html", "409 Conflict", message=message)
        self.start(experiment.path / "manifest.yaml")
        return self.redirect(f"/experiments/{experiment_id}")

    def start(self, manifest_path: Path) -> ControlRow:
        """The request as a row, then the runner on it. The row is the record."""
        row = control.start(self.store(), manifest_path, "observer")
        start_run(self.config, manifest_path, row.id)
        return row

    def stop(self, experiment_id: str, scope: str, arm: str | None = None) -> Response:
        """Write one `stop` row for the run in progress of the experiment. The runner acts."""
        store = self.store()
        running = [run for run in store.runs.runs(experiment_id) if run.status == "running"]
        if not running:
            message = f"{experiment_id} has no run in progress; nothing to stop"
            return self.page("error.html", "409 Conflict", message=message)
        try:
            control.stop(store, running[0].id, scope, "observer", arm)
        except control.ControlError as error:
            return self.page("error.html", "409 Conflict", message=str(error))
        return self.redirect(f"/experiments/{experiment_id}")

    @staticmethod
    def _starting(store: TrackingStore, experiment_id: str) -> bool:
        """True while a `start` row of the experiment waits for its runner."""
        return bool(store.controls.unacted(experiment_id=experiment_id, command="start"))

    @staticmethod
    def _refused(store: TrackingStore, experiment_id: str) -> str | None:
        """The message of the latest `start` row of the experiment, when it was refused."""
        rows = store.controls.rows(experiment_id=experiment_id)
        starts = [row for row in rows if row.command == "start"]
        latest = starts[-1] if starts else None
        if latest is None or latest.run_id is not None or latest.outcome is None:
            return None
        return latest.outcome.get("refused")

    # The experiment page and the run view

    def experiment_page(self, request: Request, experiment_id: str) -> Response:
        archived = False
        experiment = find_experiment(self.config.experiments_dir, experiment_id)
        if experiment is None:
            experiment = find_experiment(self.config.archive_dir, experiment_id)
            archived = experiment is not None
        if experiment is None:
            return self.not_found(f"no experiment {experiment_id}")
        store = self.store()
        runs = list(reversed(store.runs.runs(experiment_id)))  # oldest first
        wanted = request.get("run")
        selected = next((run for run in runs if run.id == wanted), None)
        if selected is None and runs:
            selected = runs[-1]
        stage_count = len((selected.manifest or {}).get("stages", [])) if selected else 0
        active_stage = 1
        if selected:
            active_stage = max(
                (row.stage for row in store.runs.arms(selected.id)
                 if row.status not in ("planned", "skipped")),
                default=1,
            )
        try:
            stage = int(request.get("stage") or active_stage)
        except ValueError:
            stage = 1
        stage = max(1, min(stage, stage_count)) if stage_count else 1
        arms = store.runs.arms(selected.id, stage) if selected else []
        table = arms_table(experiment, selected, arms, stage) if selected else None
        arm = request.get("arm") or (table["first_arm"] if table else None)
        view = (
            self.run_view(store, selected, arms, arm, request.get("event") or None, stage)
            if arm else None
        )
        starting = self._starting(store, experiment_id)
        running = starting or (selected is not None and selected.status == "running")
        pending_stops = (
            store.controls.unacted(selected.id, command="stop")
            if selected is not None and selected.status == "running"
            else []
        )
        stoppable_arms = (
            {row.name for row in store.runs.arms(selected.id)
             if row.status in ("planned", "running")}
            if selected is not None and selected.status == "running"
            else set()
        )
        totals = (
            self.totals(store, selected)
            if selected is not None and selected.status != "running" and not starting
            else None
        )
        stage_summary = None
        if selected and selected.summary:
            summaries = selected.summary.get("stages") or []
            if len(summaries) >= stage:
                stage_summary = summaries[stage - 1]
        judged = series_of(store, experiment_id, selected.id) if selected else None
        series_stage = None
        if judged is not None and len(judged["stages"]) >= stage:
            series_stage = judged["stages"][stage - 1]
        return self.page(
            "experiment.html",
            series=judged,
            series_stage=series_stage,
            experiment=experiment,
            group=(next((g for g in list_groups(self.config.groups_dir)
                         if g.group_id == experiment.group_id), None)
                   if experiment.group_id else None),
            archived=archived,
            runs=runs,
            selected=selected,
            verdict=("running" if selected and selected.status == "running"
                     else (stage_summary.get("verdict") or "none") if stage_summary else None),
            contrast=run_contrast(selected, stage) if selected else None,
            stage_summary=stage_summary,
            table=table,
            stage=stage,
            stage_count=stage_count,
            arm=arm,
            view=view,
            starting=starting,
            refused=self._refused(store, experiment_id),
            pending_stops=pending_stops,
            stoppable_arms=stoppable_arms,
            running=running,
            poll_s=POLL_S,
            totals=totals,
        )

    def totals(self, store: TrackingStore, run: RunRow) -> list[dict]:
        """The totals card of an ended run: every stage of every arm, read from the store."""
        arms = store.runs.arms(run.id)
        keys = {(row.name, row.stage) for row in arms}
        measurements = {(name, stage): store.query.measurements(run.id, name, stage=stage)
                        for name, stage in keys}  # fmt: skip
        logs = {(name, stage): store.runs.log_rows(run.id, name, stage)
                for name, stage in keys}  # fmt: skip
        return run_totals(arms, measurements, logs, self.config.totals)

    @staticmethod
    def run_view(
        store: TrackingStore, run: RunRow, arms: list[ArmRow], arm: str,
        event: str | None, stage: int = 1,
    ) -> dict:
        row = next((a for a in arms if a.name == arm), None)
        if row is None:
            return {"arm": arm, "row": None, "run": run}
        return arm_view(store, run, row, event, stage)

    @staticmethod
    def run_stage(
        store: TrackingStore, request: Request, experiment_id: str, run_id: str
    ) -> tuple[RunRow, int] | str:
        """The run and the stage an address names, or the message of its 404."""
        run = store.runs.run(run_id)
        if run is None or run.experiment_id != experiment_id:
            return f"no run {run_id} of {experiment_id}"
        try:
            stage = int(request.get("stage") or 1)
        except ValueError:
            return "stage must be a number"
        if stage < 1 or stage > len((run.manifest or {}).get("stages", [])):
            return f"no stage {stage} of {run_id}"
        return run, stage

    def run_page(self, request: Request, experiment_id: str, run_id: str, arm: str) -> Response:
        store = self.store()
        found = self.run_stage(store, request, experiment_id, run_id)
        if isinstance(found, str):
            return self.not_found(found)
        run, stage = found
        arms = store.runs.arms(run_id, stage)
        view = self.run_view(store, run, arms, arm, request.get("event") or None, stage)
        views = [{**view, "writer": writer} for writer in VIEW_WRITERS
                 for view in declared_views(store, run, arm, stage, writer)[1]]  # fmt: skip
        return self.page(
            "run.html",
            experiment_id=experiment_id,
            run=run,
            view=view,
            stage=stage,
            views=views,
            arm_url=f"/runs/{quote(experiment_id)}/{quote(run.id)}/{quote(arm)}",
            running=run.status == "running",
            poll_s=POLL_S,
        )

    # The interface section

    def view_page(
        self, request: Request, experiment_id: str, run_id: str, arm: str, writer: str,
        name: str,
    ) -> Response:
        """The file of one view the version of the arm's writer declares, as the build kept
        it, with the one policy of a view's page."""
        if writer not in VIEW_WRITERS:
            return self.not_found(f"no writer {writer}")
        store = self.store()
        found = self.run_stage(store, request, experiment_id, run_id)
        if isinstance(found, str):
            return self.not_found(found)
        run, stage = found
        version, views = declared_views(store, run, arm, stage, writer)
        if version is None or name not in {view["name"] for view in views}:
            return self.not_found(f"the {writer} of arm {arm} declares no view {name}")
        path = views_dir(self.config.output_root, version.id) / f"{name}.html"
        if not path.is_file():
            return self.not_found(f"version {version.id} has no file of the view {name}")
        return Response("200 OK", path.read_bytes(), "text/html; charset=utf-8",
                        [("Content-Security-Policy", VIEW_POLICY)])  # fmt: skip

    def lines(
        self, request: Request, experiment_id: str, run_id: str, arm: str, writer: str
    ) -> Response:
        """The lines of the arm's writer as an event stream, from its record file in the
        artifact root, until the run's export exists and the file is drained."""
        if writer not in WRITERS:
            return self.not_found(f"no writer {writer}")
        store = self.store()
        found = self.run_stage(store, request, experiment_id, run_id)
        if isinstance(found, str):
            return self.not_found(found)
        run, stage = found
        if arm not in {row.name for row in store.runs.arms(run_id, stage)}:
            return self.not_found(f"no arm {arm} of {run_id}")
        root = Path(run.artifact_root)
        record_file = (root / "stages" / f"{stage:03d}" / "arms" / arm / "telemetry" / writer
                       / RECORD_FILE)  # fmt: skip
        after = int(request.last_event_id) if request.last_event_id.isdigit() else 0
        return Response("200 OK", b"", "text/event-stream; charset=utf-8",
                        [("Cache-Control", "no-store")],
                        stream=line_events(record_file, root / EXPORT_FILE, after))  # fmt: skip


def variable_words(variable: dict) -> str:
    """The variable of a manifest or a summary as words: the slot key, the configuration with
    the count of keys that differ, none, or one arm."""
    kind = variable.get("kind")
    key = variable.get("key") or variable.get(VARIABLE_KEY)
    count = variable.get("count")
    if count is None:
        count = len(variable.get("by_arm") or {})
    if kind == "slot" and key:
        return f"slot {key}"
    if kind == "configuration":
        return f"the configuration ({count} slots differ)" if count else "the configuration"
    if kind == "none":
        return "none: identical arms"
    return "none: one arm"


def run_verdict(run: RunRow) -> str:
    if run.status == "running":
        return "running"
    if len((run.summary or {}).get("stages") or []) > 1:
        return "per stage"
    return run.verdict or "none"


def run_contrast(run: RunRow, stage: int | None = None) -> dict | None:
    summaries = (run.summary or {}).get("stages") or []
    wanted = stage or len(summaries)
    if not 0 < wanted <= len(summaries):
        return None
    stage_summary = summaries[wanted - 1]
    contrasts = stage_summary.get("contrasts") or []
    if ((run.summary or {}).get("summary_schema_version") or 0) >= 2:
        winner = stage_summary.get("winning_arm")
        return next((item for item in contrasts if item["arm"] == winner), None)
    # Older saved runs used the first non-control contrast as their verdict.
    return contrasts[0] if contrasts else None


def run_difference(run: RunRow):
    if len((run.summary or {}).get("stages") or []) > 1:
        return None
    contrast = run_contrast(run)
    return contrast["difference"] if contrast else None


def repository_view(store: TrackingStore, row: RepositoryRow) -> dict:
    """One registered repository with its versions, newest first, each with the subject of
    its commit when the checkout still holds it among its recent commits."""
    try:
        subjects = {c.hash: c.subject for c in checkout.commits(row.checkout)}
    except CheckoutError:
        subjects = {}
    versions = [version_view(v, subjects.get(v.commit, "")) for v in
                inventory.versions(store, row.name)]  # fmt: skip
    return {"row": row, "versions": versions}


def version_view(row: VersionRow, subject: str = "") -> dict:
    """One version row as the pages show it: its state in one word, the first failed check,
    and the address of its conformance run."""
    failed = first_failed(row)
    if row.passed:
        state = "passed"
    elif row.image_id is None and not failed:
        state = "did not build"
    else:
        state = "failed"
    conformance = (
        f"/runs/{row.id}/{row.conformance_run_id}/conformance" if row.conformance_run_id else None
    )
    return {"row": row, "short": row.commit[:12], "subject": subject, "state": state,
            "failed_check": failed, "conformance": conformance}  # fmt: skip


def catalog_of(store: TrackingStore, image_id: str | None) -> tuple[VersionRow | None, dict]:
    """The version row whose image ran, and its catalog. An image no version row names (a run
    from before the inventory) has no catalog: its measurements draw with no role."""
    rows = store.inventory.by_image_id(image_id) if image_id else []
    row = next((r for r in rows if r.passed), rows[0] if rows else None)
    return row, (row.catalog if row is not None and row.catalog else {})


def declared_views(
    store: TrackingStore, run: RunRow, arm: str, stage: int, writer: str
) -> tuple[VersionRow | None, list[dict]]:
    """The version row of the image of the arm's writer and the views its catalog declares.
    The image id is the writer's container row's. An arm with no container of the writer yet,
    and a version from before views, declare none."""
    container = next((c for c in store.runs.containers(run.id, arm, stage)
                      if c.writer == writer), None)  # fmt: skip
    version, catalog = catalog_of(store, container.image_id if container else None)
    return version, list(catalog.get("views") or [])


def arm_view(
    store: TrackingStore, run: RunRow, arm: ArmRow, event: str | None, stage: int = 1
) -> dict:
    """The parts of the run view of one arm. Each part is a query of the store.

    For each writer: its container row, the version row of its image, its last terminal, its
    measurements drawn by the role its catalog gives them, and its record stream as a table.
    The catalog is the JSON of the version row whose image id the container row holds.
    """
    containers = {c.writer: c for c in store.runs.containers(run.id, arm.name, stage)}
    writers = []
    for writer in WRITERS:
        container = containers.get(writer)
        version, catalog = catalog_of(store, container.image_id if container else None)
        writers.append(
            {
                "writer": writer,
                "container": container,
                "version": version,
                "terminal": store.query.terminal(run.id, arm.name, writer, stage),
                "measurements": measurement_views(
                    catalog, store.query.measurements(run.id, arm.name, writer=writer,
                                                      stage=stage)
                ),
                "records": record_table(
                    store.query.records(run.id, arm.name, writer=writer, stage=stage), event
                ),
            }
        )
    identity = dict(run.identity)
    identity["configuration_hash"] = arm.configuration_hash
    log = store.runs.log_rows(run.id, arm.name, stage)
    return {
        "arm": arm.name,
        "stage": stage,
        "row": arm,
        "run": run,
        "writers": writers,
        "identity": identity,
        "network": next((c.network for c in containers.values()), None),
        "log": log,
        "durations": phase_durations(log, arm.status == "running"),
        "live": live_arm(run.artifact_root, stage, arm.name),
        "event": event,
    }


def arms_table(experiment: Experiment, run: RunRow, arms: list[ArmRow], stage: int = 1) -> dict:
    """The arms table of one run: one column for each arm; the seed is the same in each.

    The key that differs comes from the summary, or from the manifest while the run is in
    progress. Each cell is one arm row: its score, its status.
    """
    names = [arm.name for arm in arms]
    stage_summaries = (run.summary or {}).get("stages") or []
    variable = (stage_summaries[stage - 1].get("independent_variable")
                if len(stage_summaries) >= stage else None)  # fmt: skip
    if not isinstance(variable, dict):
        variable = experiment.variable()
    else:
        kind = variable.get("kind") or ("slot" if variable.get(VARIABLE_KEY) else None)
        variable = {"kind": kind, "key": variable.get(VARIABLE_KEY),
                    "count": len(experiment.differing_keys()),
                    "by_arm": variable.get("by_arm") or {}}  # fmt: skip
    variable["title"] = variable_words(variable)
    seed = run.identity.get("seed")
    if seed is None and experiment.manifest:
        seed = experiment.manifest.get("seed")
    return {"names": names, "cells": arms, "variable": variable, "seed": seed,
            "first_arm": names[0] if names else None}  # fmt: skip


def _num(value, digits: int = 4) -> str:
    """A number as text. Four decimals, because the score of the environment has four."""
    if value is None:
        return "–"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:.{digits}f}".rstrip("0").rstrip(".") if value != 0 else "0"
    return str(value)


def _clock(seconds: float) -> str:
    """Seconds as `H:MM:SS`."""
    whole = round(seconds)
    return f"{whole // 3600}:{whole % 3600 // 60:02d}:{whole % 60:02d}"


def _text(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


__all__ = ["Observer", "arm_view", "arms_table", "with_query"]
