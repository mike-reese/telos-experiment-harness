"""Validate before creating a run; never repair ambiguous source data."""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import ValidationError

from .manifest import Identifier, Manifest, Schema


class ExperimentValidationError(ValueError):
    pass


class UniqueKeyLoader(yaml.SafeLoader):
    pass


def _mapping(loader, node, deep=False):
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if not isinstance(key, str):
            raise ExperimentValidationError("YAML mapping keys must be strings")
        if key in result:
            raise ExperimentValidationError(f"duplicate YAML key: {key!r}")
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


class Episode(Schema):
    id: Identifier
    input: str
    expected: dict[str, str]


@dataclass(frozen=True)
class ValidatedExperiment:
    path: Path
    manifest: Manifest
    manifest_bytes: bytes
    fixture_bytes: bytes
    episodes: tuple[Episode, ...]


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def validation_message(error: ValidationError) -> str:
    return "\n".join(
        f"{'.'.join(map(str, e['loc'])) or 'manifest'}: {e['msg']}"
        for e in error.errors(include_url=False)
    )


def _read(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as error:
        raise ExperimentValidationError(f"cannot read {path}: {error}") from error


def load_manifest(path: str | Path) -> Manifest:
    return parse_manifest(_read(Path(path)))


def parse_manifest(raw: bytes) -> Manifest:
    try:
        data = yaml.load(raw.decode("utf-8"), Loader=UniqueKeyLoader)
        return Manifest.model_validate(data)
    except ValidationError as error:
        raise ExperimentValidationError(validation_message(error)) from error
    except (yaml.YAMLError, UnicodeError, RecursionError) as error:
        raise ExperimentValidationError(f"invalid YAML: {error}") from error


def _unique_json(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key!r}")
        result[key] = value
    return result


def validate_experiment(path: str | Path) -> ValidatedExperiment:
    path = Path(path).resolve()
    raw = _read(path)
    manifest = parse_manifest(raw)
    fixture = _read(manifest.fixture_path(path))
    if manifest.episode_source.sha256 and sha256(fixture) != manifest.episode_source.sha256:
        raise ExperimentValidationError("episode_source.sha256: fixture hash does not match")
    try:
        lines = fixture.decode("utf-8").splitlines()
    except UnicodeError as error:
        raise ExperimentValidationError(f"episodes must be UTF-8: {error}") from error
    episodes = []
    ids = set()
    condition_ids = {c.id for c in manifest.conditions}
    for number, line in enumerate(lines, 1):
        try:
            episode = Episode.model_validate(json.loads(line, object_pairs_hook=_unique_json))
            if episode.id in ids:
                raise ValueError(f"duplicate episode ID: {episode.id}")
            if set(episode.expected) != condition_ids:
                raise ValueError("expected must map every declared condition ID to a string")
        except (ValueError, RecursionError) as error:
            message = (
                validation_message(error) if isinstance(error, ValidationError) else str(error)
            )
            raise ExperimentValidationError(f"episodes line {number}: {message}") from error
        ids.add(episode.id)
        episodes.append(episode)
    if not episodes:
        raise ExperimentValidationError("episode_source: at least one episode is required")
    return ValidatedExperiment(path, manifest, raw, fixture, tuple(episodes))


def resolved_manifest(experiment: ValidatedExperiment) -> dict:
    data = experiment.manifest.model_dump(mode="json")
    data["episode_source"] = {"path": "episodes.jsonl", "sha256": sha256(experiment.fixture_bytes)}
    return data
