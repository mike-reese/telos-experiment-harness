"""The launch: the form becomes one manifest file, and the harness command starts.

The observer writes the manifest first, always. The file is the truth. The harness reads it and
checks it one more time. The observer knows no form name: each name comes from the catalog. The
two pairs of the manifest, a repository and a commit each, are the two passed version rows the
flow chose. The arms are as many as the claim needs, named by the person; the first is the
control. The person names the variable, one slot or the whole configuration or none, and the
repeat count; the rule of each variable is stated once, in the harness's parser; the form asks
it and shows its message.

The request to run is a `start` row in the store, written through `control.py` before the
command starts; the row is the record of the request, and the runner writes its outcome into
it. A build is the same shape: a `build` row through `control.py`, then the build process on
it. The observer keeps no handle on either process.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import yaml

from telos_experiments.experiment_manifest import VARIABLES, parse_experiment_manifest
from telos_experiments.validation import ExperimentValidationError

from .config import ObserverConfig
from .forms import CatalogFailure, param_value
from .records import CARD_FIELDS, SECTIONS

ARM_NAME = re.compile(r"^[a-z][a-z0-9_-]*$")
# The name of the one arm a new form starts with: the first arm is the control.
FIRST_ARM = "control"
LIMITS = (
    ("confidence_threshold", "number"),
    ("time_limit_s", "number"),
    ("spending_limit_usd", "number"),
)
METRICS = ("score",)


class LaunchError(ValueError):
    """The form does not make a manifest. Nothing is written."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


def _list(text: str) -> list[str]:
    return [part.strip() for part in text.replace("\n", ",").split(",") if part.strip()]


def card_from_form(form: dict) -> tuple[dict, list[str]]:
    """The card and the problems. Each field is required, except tags."""
    card = {}
    problems = []
    for name in CARD_FIELDS:
        text = form.get(f"card.{name}", "").strip()
        if name == "tags":
            card[name] = _list(text)
        elif name == "depends_on":
            items = _list(text)
            card[name] = "none" if items == ["none"] else items
            if not items:
                problems.append("the card field depends_on is empty; write none or the IDs")
        else:
            card[name] = text
            if not text:
                problems.append(f"the card field {name} is empty")
    return card, problems


def arm_names(form: dict) -> tuple[list[str], list[str]]:
    """The arm names of the hidden `arms` field, in order, and the problems. Each name is
    `[a-z][a-z0-9_-]*`, unique; at least one; the first is the control."""
    names = [part.strip() for part in form.get("arms", "").split(",") if part.strip()]
    problems = []
    if not names:
        problems.append("the form names no arm; the first arm is the control")
    for name in names:
        if not ARM_NAME.match(name):
            problems.append(f"the arm name {name!r} is not of the form {ARM_NAME.pattern}")
    repeated = sorted({name for name in names if names.count(name) > 1})
    if repeated:
        problems.append(f"the arm names repeat: {', '.join(repeated)}")
    return names, problems


def stages_from_form(form: dict) -> tuple[list[dict], list[str]]:
    """The ordered prompts and requirements shared by every arm."""
    names = [part.strip() for part in form.get("stages", "stage-1").split(",") if part.strip()]
    problems = []
    if not names:
        problems.append("the experiment needs at least one stage")
    if len(names) != len(set(names)):
        problems.append("stage names must be unique")
    stages = []
    for name in names:
        if not ARM_NAME.match(name):
            problems.append(f"invalid stage name {name!r}")
        task = form.get(f"stage.{name}.task", "").strip()
        if not task:
            problems.append(f"stage {name}: the task is empty")
        requirements = form.get(f"stage.{name}.task_requirements", "").strip()
        stage = {"name": name, "task": task, "task_requirements": requirements or None}
        if form.get(f"stage.{name}.environment_variant"):
            stage["environment_variant"] = form[f"stage.{name}.environment_variant"]
        stages.append(stage)
    return stages, problems


def arm_from_form(form: dict, arm: str, catalog: dict) -> tuple[dict, list[str]]:
    """The sections and the controls of one arm from the form fields, typed by the catalog."""
    problems = []
    sections = {}
    for section in catalog[SECTIONS]:
        chosen = form.get(f"arm.{arm}.section.{section['name']}", "")
        forms = {f["name"]: f for f in section["forms"]}
        if chosen not in forms:
            problems.append(f"{arm}: no form is chosen for {section['name']}")
            continue
        params = {}
        for param in forms[chosen]["params"]:
            key = f"arm.{arm}.param.{section['name']}.{chosen}.{param['name']}"
            try:
                params[param["name"]] = param_value(param, form.get(key, ""))
            except CatalogFailure as error:
                problems.append(f"{arm}, {section['name']}: {error}")
        sections[section["name"]] = {"form": chosen, "params": params}
    controls = {}
    for key, options in catalog["controls"].items():
        chosen = form.get(f"arm.{arm}.control.{key}", "")
        if chosen not in {o["name"] for o in options}:
            problems.append(f"{arm}: no value is chosen for the control {key}")
        controls[key] = chosen
    return {SECTIONS: sections, "controls": controls}, problems


def shared_from_form(
    form: dict, environment_catalog: dict, pairs: dict[str, tuple[str, str]]
) -> tuple[dict, list[str]]:
    """The seed, the environment, the two pairs of the address, and the fields each arm
    shares. `pairs` is `{kind: (repository, commit)}` for `system` and `environment`. The
    environment's controls are chosen once, from the values its catalog permits; the
    observer knows no key of them by name."""
    problems = []
    try:
        seed = int(form.get("seed", "").strip())
    except ValueError:
        problems.append("seed is not an integer")
        seed = None
    variant = form.get("variant", "")
    if variant not in {v["name"] for v in environment_catalog["variants"]}:
        problems.append("no variant is chosen")
    difficulty = {}
    for param in environment_catalog["difficulty"]:
        text = form.get(f"difficulty.{param['name']}", "")
        try:
            difficulty[param["name"]] = param_value(param, text)
        except CatalogFailure as error:
            problems.append(f"difficulty: {error}")
    controls = {}
    for key, options in environment_catalog["controls"].items():
        chosen = form.get(f"environment.control.{key}", "")
        if chosen not in {o["name"] for o in options}:
            problems.append(f"environment: no value is chosen for the control {key}")
        controls[key] = chosen
    # The bound of the grade phase: the grader's, not the system's, and shared by the arms.
    try:
        grade_limit_s = float(form.get("grade_limit_s", "").strip())
    except ValueError:
        problems.append("grade_limit_s is not a number")
        grade_limit_s = None
    if grade_limit_s is not None and grade_limit_s <= 0:
        problems.append("grade_limit_s is not positive")
    limits = {}
    for name, kind in LIMITS:
        try:
            limits[name] = param_value({"name": name, "type": kind}, form.get(f"limits.{name}", ""))
        except CatalogFailure as error:
            problems.append(f"limits: {error}")
    rule = {"metric": form.get("rule.metric", "")}
    if rule["metric"] not in METRICS:
        problems.append("decision_rule: no metric is chosen")
    for name in ("supported_if_difference_at_least", "not_supported_if_difference_at_most"):
        try:
            rule[name] = float(form.get(f"rule.{name}", "").strip())
        except ValueError:
            problems.append(f"decision_rule: {name} is not a number")
    variable = form.get("variable", "")
    if variable not in VARIABLES:
        problems.append("no variable is chosen: slot, configuration, or none")
    try:
        repeats = int(form.get("repeats", "").strip())
    except ValueError:
        problems.append("repeats is not an integer")
        repeats = None
    if repeats is not None and repeats < 1:
        problems.append("repeats is not positive")
    return {
        "seed": seed,
        "variable": variable,
        "repeats": repeats,
        "variant": variant,
        "difficulty": difficulty,
        "controls": controls,
        "grade_limit_s": grade_limit_s,
        "system": dict(zip(("repository", "commit"), pairs["system"])),
        "environment": dict(zip(("repository", "commit"), pairs["environment"])),
        "start_state": form.get("start_state", "").strip(),
        "limits": limits,
        "decision_rule": rule,
    }, problems


def build_manifest(
    form: dict,
    system_catalog: dict,
    environment_catalog: dict,
    experiment_id: str,
    config: ObserverConfig,
    manifest_path: Path,
    pairs: dict[str, tuple[str, str]],
) -> dict:
    """The manifest of the form, checked as the harness checks it. Raise `LaunchError`.

    `pairs` are the system and environment pairs of the address, `{kind: (repository,
    commit)}`. The arms are built by name; the harness's parser states the one-variable rule,
    and its message is the problem shown.
    """
    card, problems = card_from_form(form)
    names, name_problems = arm_names(form)
    problems += name_problems
    arms = {}
    for name in names:
        arm, arm_problems = arm_from_form(form, name, system_catalog)
        problems += arm_problems
        arms[name] = arm
    shared, shared_problems = shared_from_form(form, environment_catalog, pairs)
    problems += shared_problems
    stages, stage_problems = stages_from_form(form)
    problems += stage_problems
    offered_variants = {item["name"] for item in environment_catalog["variants"]}
    for stage in stages:
        variant = stage.get("environment_variant")
        if variant is not None and variant not in offered_variants:
            problems.append(
                f"stage {stage['name']}: environment variant {variant!r} is unavailable"
            )
    seed_source = form.get("initial_workspace_source", "").strip()
    if seed_source:
        seed_path = Path(seed_source).expanduser().resolve()
        if not seed_path.is_dir():
            problems.append("initial workspace source is not a directory")
        elif any(path.is_symlink() for path in seed_path.rglob("*")):
            problems.append("initial workspace source cannot contain symlinks")
    if problems:
        raise LaunchError(problems)
    control = arms[names[0]]
    # The model, the start state, and the limits are the same in each arm. The model is its
    # id alone: the agent tool reaches it, and the contract asks for no endpoint.
    common = {
        "model": {"id": control["controls"]["model_id"]},
        "start_state": shared["start_state"],
        "limits": shared["limits"],
    }
    # Each arm gets its own copy, so that the YAML has no aliases.
    manifest = {
        "kind": "experiment",
        "experiment_id": experiment_id,
        "card": card,
        "stages": stages,
        "initial_workspace": "seed" if seed_source else None,
        "seed": shared["seed"],
        "variable": shared["variable"],
        "repeats": shared["repeats"],
        "arms": {name: {**arm, **json.loads(json.dumps(common))} for name, arm in arms.items()},
        "environment": {
            **shared["environment"],
            "variant": shared["variant"],
            "difficulty": shared["difficulty"],
            "controls": shared["controls"],
            "grade_limit_s": shared["grade_limit_s"],
        },
        "system": shared["system"],
        "decision_rule": shared["decision_rule"],
    }
    if any(stage.get("environment_variant") is not None for stage in stages):
        manifest["schema_version"] = 3
    if form.get("group_id"):
        manifest.setdefault("schema_version", 2)
        manifest["group_id"] = form["group_id"]
    try:
        parse_experiment_manifest(manifest_bytes(manifest), experiment_id)
    except ExperimentValidationError as error:
        raise LaunchError(str(error).splitlines()) from error
    return manifest


def independent_variable(manifest: dict) -> dict:
    """What differs between the arms, as the harness's parser states it: `kind`, `slot`,
    `by_arm`. The manifest is one `build_manifest` returned, so it parses."""
    parsed = parse_experiment_manifest(manifest_bytes(manifest), manifest["experiment_id"])
    return parsed.independent_variable()


def manifest_bytes(manifest: dict) -> bytes:
    return yaml.safe_dump(manifest, sort_keys=False, allow_unicode=True).encode("utf-8")


def write_manifest(path: Path, manifest: dict, seed_source: str | None = None) -> None:
    """Write the file once. A directory that exists is a refusal, not an overwrite."""
    path.parent.mkdir(parents=True, exist_ok=False)
    if seed_source:
        shutil.copytree(Path(seed_source).expanduser().resolve(), path.parent / "seed")
    with path.open("xb") as stream:
        stream.write(manifest_bytes(manifest))


def start_run(config: ObserverConfig, manifest_path: Path, control_id: str) -> None:
    """Start the runner on the `start` row `control_id`, in the root of the config.

    The command is `<harness_command> experiment <manifest> --output-root <root> --db
    <tracking_db> --control <id>`. Its output goes to the terminal of the observer. The store
    is the record: the row says `starting` until the runner acts on it. No handle is kept.
    """
    arguments = ["experiment", str(manifest_path), *_store_args(config), "--control", control_id]
    _spawn(config, arguments)


def start_build(config: ObserverConfig, control_id: str) -> None:
    """Start the build process on the `build` row `control_id`, in the root of the config.

    The command is `<harness_command> build --output-root <root> --db <tracking_db> --control
    <id>`: the same program the terminal runs, on the row the observer wrote. The row is
    "building" until the process acts on it. No handle is kept.
    """
    _spawn(config, ["build", *_store_args(config), "--control", control_id])


def _store_args(config: ObserverConfig) -> list[str]:
    return ["--output-root", str(config.output_root), "--db", str(config.tracking_db)]


def _spawn(config: ObserverConfig, arguments: list[str]) -> None:
    command = [*config.harness_command, *arguments]
    subprocess.Popen(command, cwd=config.root, stdin=subprocess.DEVNULL)
