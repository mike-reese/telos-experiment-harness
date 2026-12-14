"""Versioned, git-backed definitions of experiment groups."""

from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import StringConstraints, ValidationError

from .manifest import Schema, Text
from .validation import ExperimentValidationError, UniqueKeyLoader, validation_message

GroupId = Annotated[str, StringConstraints(pattern=r"^G[0-9]{3,}$")]


class ExperimentGroup(Schema):
    schema_version: Literal[1]
    group_id: GroupId
    name: Text
    description: str = ""


def load_group(path: Path) -> ExperimentGroup:
    try:
        data = yaml.load(path.read_text(encoding="utf-8"), Loader=UniqueKeyLoader)
        group = ExperimentGroup.model_validate(data)
    except (OSError, yaml.YAMLError, UnicodeError, ValidationError) as error:
        detail = validation_message(error) if isinstance(error, ValidationError) else str(error)
        raise ExperimentValidationError(f"invalid group {path}: {detail}") from error
    if group.group_id != path.stem:
        raise ExperimentValidationError(f"group_id must match {path.name}")
    return group


def list_groups(directory: Path) -> list[ExperimentGroup]:
    return [load_group(path) for path in sorted(directory.glob("G*.yaml"))]


def next_group_id(directory: Path) -> str:
    used = {group.group_id for group in list_groups(directory)}
    number = 1
    while f"G{number:03d}" in used:
        number += 1
    return f"G{number:03d}"


def write_group(directory: Path, group: ExperimentGroup) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{group.group_id}.yaml"
    with path.open("x", encoding="utf-8") as stream:
        yaml.safe_dump(group.model_dump(mode="json"), stream, sort_keys=False)
    return path
