"""Turn a completed run's manifest into fields of the new-experiment form."""

from pathlib import Path

from .launch import LIMITS
from .records import CARD_FIELDS, SECTIONS


class PrefillError(ValueError):
    """A saved run cannot be represented by the selected catalogs."""


def _text(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def form_from_manifest(manifest: dict, system: dict, environment: dict,
                       initial_workspace: Path | None) -> dict[str, str]:
    """Fill each editable field, preserving arm and stage order from the run."""
    form: dict[str, str] = {}
    problems = []
    card = manifest["card"]
    for name in CARD_FIELDS:
        value = card[name]
        form[f"card.{name}"] = ", ".join(value) if isinstance(value, list) else str(value)
    form["group_choice"] = manifest.get("group_id") or ""
    stages = manifest["stages"]
    form["stages"] = ",".join(stage["name"] for stage in stages)
    for stage in stages:
        prefix = f"stage.{stage['name']}."
        form[prefix + "task"] = stage["task"]
        form[prefix + "task_requirements"] = stage.get("task_requirements") or ""
        variant = stage.get("environment_variant") or ""
        form[prefix + "environment_variant"] = variant
        if variant and variant not in {item["name"] for item in environment["variants"]}:
            problems.append(f"stage {stage['name']}: environment variant {variant} is unavailable")
    form["initial_workspace_source"] = str(initial_workspace) if initial_workspace else ""

    arms = manifest["arms"]
    form["arms"] = ",".join(arms)
    catalog_sections = {section["name"]: section for section in system[SECTIONS]}
    for name, arm in arms.items():
        for missing in catalog_sections.keys() - arm[SECTIONS].keys():
            problems.append(f"{name}: run has no value for system section {missing}")
        for section_name, slot in arm[SECTIONS].items():
            section = catalog_sections.get(section_name)
            selected = next((item for item in section["forms"]
                             if item["name"] == slot["form"]), None) if section else None
            if selected is None:
                problems.append(f"{name}: form {slot['form']} of {section_name} is unavailable")
                continue
            form[f"arm.{name}.section.{section_name}"] = slot["form"]
            offered = {param["name"] for param in selected["params"]}
            for missing in offered - slot["params"].keys():
                problems.append(f"{name}: run has no value for param {missing} of {section_name}")
            for param_name, value in slot["params"].items():
                if param_name not in offered:
                    problems.append(f"{name}: param {param_name} of {section_name} is unavailable")
                else:
                    key = f"arm.{name}.param.{section_name}.{slot['form']}.{param_name}"
                    form[key] = _text(value)
        for key, value in arm["controls"].items():
            offered = {option["name"] for option in system["controls"].get(key, [])}
            if value not in offered:
                problems.append(f"{name}: system control {key}={value} is unavailable")
            else:
                form[f"arm.{name}.control.{key}"] = value
        for missing in system["controls"].keys() - arm["controls"].keys():
            problems.append(f"{name}: run has no value for system control {missing}")

    env = manifest["environment"]
    form["seed"] = _text(manifest["seed"])
    form["variant"] = env["variant"]
    if env["variant"] not in {item["name"] for item in environment["variants"]}:
        problems.append(f"environment variant {env['variant']} is unavailable")
    difficulty = {param["name"] for param in environment["difficulty"]}
    for key, value in env["difficulty"].items():
        if key not in difficulty:
            problems.append(f"environment difficulty {key} is unavailable")
        else:
            form[f"difficulty.{key}"] = _text(value)
    for missing in difficulty - env["difficulty"].keys():
        problems.append(f"run has no value for environment difficulty {missing}")
    for key, value in env["controls"].items():
        offered = {option["name"] for option in environment["controls"].get(key, [])}
        if value not in offered:
            problems.append(f"environment control {key}={value} is unavailable")
        else:
            form[f"environment.control.{key}"] = value
    for missing in environment["controls"].keys() - env["controls"].keys():
        problems.append(f"run has no value for environment control {missing}")
    form["grade_limit_s"] = _text(env["grade_limit_s"])
    control = next(iter(arms.values()))
    form["start_state"] = control["start_state"]
    offered_limits = {name for name, _ in LIMITS}
    for key, value in control["limits"].items():
        if key not in offered_limits:
            problems.append(f"system limit {key} is unavailable")
        else:
            form[f"limits.{key}"] = _text(value)
    for missing in offered_limits - control["limits"].keys():
        problems.append(f"run has no value for system limit {missing}")
    for key, value in manifest["decision_rule"].items():
        form[f"rule.{key}"] = _text(value)
    form["variable"] = manifest.get("variable", "")
    form["repeats"] = _text(manifest.get("repeats", 1))
    if problems:
        raise PrefillError("; ".join(problems))
    return form
