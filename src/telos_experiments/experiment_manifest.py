"""The experiment manifest: one claim, fixed arms, ordered stages, one decision rule, one
variable, and a repeat count.

`system` and `environment` each name a registered repository and a commit; the runner
resolves each pair to the latest version that passed the judge. A manifest of `kind:
conformance` is the one the build process writes for a conformance episode: one arm, the
catalog's example configuration, a fixed card. The first arm is the control. Each arm is one
full configuration file of the system. The controls, the model, the start state, and the
limits are equal in every arm; only the slots may differ. `variable` names what differs:

- `slot`: each arm other than the first differs from the first in exactly one key of `slots`,
  the same key for every such arm. That key is the variable. One component against another.
- `configuration`: each arm other than the first differs from the first in at least one key
  of `slots`. The variable is the configuration as a whole. The standard configuration
  against the all-null control.
- `none`: each arm other than the first has the same `slots` as the first. Two identical
  configurations: an A/A run, which measures the noise of the instrument.

A manifest with one arm has no contrast and no verdict, whatever its `variable`. `repeats` is
how many runs of the manifest make one series; the runner runs them in sequence, and the
series is judged over the mean score of each arm. The harness records the variable and does
not know what a slot means. No field has a default. The manifest names no login: the harness
hands the login files of its computer to every arm from a fixed table.
"""

from pathlib import Path
from typing import Annotated, Literal

import yaml
from jsonschema import ValidationError as SchemaError
from pydantic import (
    Field,
    PositiveFloat,
    PositiveInt,
    StringConstraints,
    ValidationError,
    model_validator,
)
from telos_contracts import configuration_hash, validate

from .arm import ArmSpec, Probe
from .experiment_group import GroupId, load_group
from .logins import Login
from .manifest import Identifier, Schema, Text
from .validation import ExperimentValidationError, UniqueKeyLoader, validation_message

# The ID of an experiment. It is the name of its directory under `experiments/`. The same
# type names the experiment and cites it, so every experiment that exists can be cited.
ExperimentId = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}$")]
# The name of a registered repository, and a full commit hash. The runner resolves the pair.
RepositoryName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9._-]*$")]
CommitHash = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]

# The one metric a decision rule can name: the score of the environment's terminal record.
METRICS = ("score",)
# The fields of an arm that must be equal in every arm. Only `slots` may differ.
SHARED = ("controls", "model", "start_state", "limits")
# What differs between the arms: one slot, the whole configuration, or nothing.
VARIABLES = ("slot", "configuration", "none")


class Card(Schema):
    title: Text
    question: Text
    hypothesis: Text
    prediction: Text
    falsifier: Text
    tags: list[Text]
    parent_question: Text
    depends_on: Literal["none"] | list[ExperimentId]


class ModelSpec(Schema):
    id: Text
    # Optional in the contract since 0.15.0: the agent tool reaches the model.
    endpoint: Text | None = None


class Arm(Schema):
    """One configuration file of the system, as the contract `configuration` says it."""

    slots: dict
    controls: dict
    model: ModelSpec
    start_state: Text
    limits: dict


class EnvironmentSpec(Schema):
    """The environment of every arm. `grade_limit_s` is the bound of the grade phase: how
    long the harness waits for the environment's terminal after the grade signal. It is the
    grader's bound, shared by the arms, never in `ENV_CONFIG` and never in the system's
    configuration; the system's bound is `limits.time_limit_s` of each arm. `controls` is
    the value chosen for each control the environment's catalog declares, `{}` when it
    declares none: chosen once for the experiment, shared by the arms, carried in
    `ENV_CONFIG`, and independent of the system's controls in each arm."""

    repository: RepositoryName
    commit: CommitHash
    variant: Text
    difficulty: dict
    controls: dict[str, str]
    grade_limit_s: PositiveFloat


class SystemSpec(Schema):
    repository: RepositoryName
    commit: CommitHash


class DecisionRule(Schema):
    metric: Literal["score"]
    supported_if_difference_at_least: float
    not_supported_if_difference_at_most: float


class Stage(Schema):
    """One shared builder prompt and its requirements for both builder and reviewer."""

    name: Identifier
    task: Text
    task_requirements: Text | None
    environment_variant: Text | None = None

    @property
    def builder_prompt(self) -> str:
        """The builder receives the prompt and the same requirements sent to review."""
        if self.task_requirements is None:
            return self.task
        return (
            f"{self.task.rstrip()}\n\nTASK REQUIREMENTS AND COMPLETION CRITERIA\n"
            f"{self.task_requirements}"
        )


class ExperimentManifest(Schema):
    kind: Literal["experiment", "conformance"]
    experiment_id: ExperimentId
    schema_version: Literal[2, 3] | None = None
    group_id: GroupId | None = None
    card: Card
    stages: list[Stage] = Field(min_length=1)
    initial_workspace: Text | None
    seed: int
    variable: Literal["slot", "configuration", "none"]
    repeats: PositiveInt
    arms: dict[Identifier, Arm] = Field(min_length=1)
    environment: EnvironmentSpec
    system: SystemSpec
    decision_rule: DecisionRule

    @model_validator(mode="after")
    def check_group_version(self):
        if self.group_id is not None and self.schema_version not in (2, 3):
            raise ValueError("group_id requires experiment schema_version 2 or 3")
        if (any(stage.environment_variant is not None for stage in self.stages)
                and self.schema_version != 3):
            raise ValueError("stage environment_variant requires experiment schema_version 3")
        return self

    @property
    def arm_names(self) -> list[str]:
        return list(self.arms)

    @property
    def control(self) -> str:
        """The first arm is the control."""
        return self.arm_names[0]

    @property
    def model_id(self) -> str:
        return self.arms[self.control].controls["model_id"]

    def configuration(self, arm: str) -> dict:
        """The configuration file of one arm, as `SYSTEM_CONFIG` carries it. An arm given no
        `model.endpoint` carries none: the field is optional in the contract."""
        configuration = self.arms[arm].model_dump(mode="json")
        if configuration["model"]["endpoint"] is None:
            del configuration["model"]["endpoint"]
        return configuration

    def environment_config(self, stage: Stage | None = None) -> dict:
        """The value of `ENV_CONFIG`: the variant, the seed, the difficulty, and the
        environment's controls."""
        return {
            "variant": (stage.environment_variant if stage and stage.environment_variant is not None
                        else self.environment.variant),
            "seed": self.seed,
            "difficulty": dict(self.environment.difficulty),
            "controls": dict(self.environment.controls),
        }

    def arm_spec(
        self,
        arm: str,
        stage: Stage,
        system_image: str,
        environment_image: str,
        logins: tuple[Login, ...],
        declared: dict[str, frozenset[str]],
        probes: tuple[Probe, ...] = (),
    ) -> ArmSpec:
        """What the arm mounts and runs: this manifest's part, the two tags the runner
        resolved the pairs to, the logins of this computer to hand, and the measurement names
        each of the two catalogs declares."""
        return ArmSpec(
            system_image=system_image,
            environment_image=environment_image,
            configuration=self.configuration(arm),
            environment_config=self.environment_config(stage),
            task=stage.builder_prompt,
            task_requirements=stage.task_requirements,
            time_limit_s=float(self.arms[arm].limits["time_limit_s"]),
            grade_limit_s=float(self.environment.grade_limit_s),
            logins=tuple(logins),
            declared=dict(declared),
            probes=tuple(probes),
        )

    def differing_slots(self, arm: str) -> set[str]:
        """The keys of `slots` in which the arm differs from the control."""
        first = self.arms[self.control].slots
        slots = self.arms[arm].slots
        return {key for key in set(first) | set(slots) if first.get(key) != slots.get(key)}

    def independent_variable(self) -> dict:
        """What differs between the arms, checked against `variable`.

        `{"kind", "slot", "by_arm"}`: for `slot`, the one key and the form each arm gives it;
        for `configuration`, no key and the configuration hash of each arm; for `none`, no key
        and nothing by arm. A manifest whose arms do not fit its `variable` is refused.
        """
        kind = self.variable
        keys = None
        for name in self.arm_names[1:]:
            differing = self.differing_slots(name)
            if kind == "slot" and len(differing) != 1:
                raise ExperimentValidationError(
                    f"variable is slot, but arm {name!r} differs from arm {self.control!r} in "
                    f"{len(differing)} slots, not 1: {sorted(differing)}"
                )
            if kind == "slot" and keys is not None and differing != keys:
                raise ExperimentValidationError(
                    f"arm {name!r} differs from arm {self.control!r} in slot "
                    f"{differing.pop()!r}, not in {keys.copy().pop()!r} like the arm before it"
                )
            if kind == "configuration" and not differing:
                raise ExperimentValidationError(
                    f"variable is configuration, but arm {name!r} has the same slots as arm "
                    f"{self.control!r}"
                )
            if kind == "none" and differing:
                raise ExperimentValidationError(
                    f"variable is none, but arm {name!r} differs from arm {self.control!r} in "
                    f"{sorted(differing)}"
                )
            keys = differing
        if kind == "slot" and keys:
            slot = keys.copy().pop()
            return {"kind": kind, "slot": slot,
                    "by_arm": {name: self.arms[name].slots.get(slot)
                               for name in self.arm_names}}  # fmt: skip
        if kind == "configuration" and len(self.arm_names) > 1:
            return {"kind": kind, "slot": None,
                    "by_arm": {name: configuration_hash(self.configuration(name))
                               for name in self.arm_names}}  # fmt: skip
        return {"kind": kind, "slot": None, "by_arm": {}}


def parse_experiment_manifest(raw: bytes, directory_name: str) -> ExperimentManifest:
    """Parse and check one manifest. `directory_name` is the name of its directory."""
    try:
        data = yaml.load(raw.decode("utf-8"), Loader=UniqueKeyLoader)
        manifest = ExperimentManifest.model_validate(data)
    except ValidationError as error:
        raise ExperimentValidationError(validation_message(error)) from error
    except (yaml.YAMLError, UnicodeError, RecursionError) as error:
        raise ExperimentValidationError(f"invalid YAML: {error}") from error
    if manifest.experiment_id != directory_name:
        raise ExperimentValidationError(
            f"experiment_id {manifest.experiment_id!r} must be equal to the directory name "
            f"{directory_name!r}"
        )
    rule = manifest.decision_rule
    if rule.supported_if_difference_at_least <= rule.not_supported_if_difference_at_most:
        raise ExperimentValidationError(
            "decision_rule: supported_if_difference_at_least must be greater than "
            "not_supported_if_difference_at_most"
        )
    control = manifest.configuration(manifest.control)
    for name in manifest.arm_names:
        arm = manifest.configuration(name)
        try:
            validate("configuration", arm)
        except SchemaError as error:
            path = ".".join(map(str, error.absolute_path))
            raise ExperimentValidationError(f"arms.{name}.{path}: {error.message}") from error
        if arm["model"]["id"] != arm["controls"]["model_id"]:
            raise ExperimentValidationError(
                f"arms.{name}.model.id must be equal to arms.{name}.controls.model_id"
            )
        for field in SHARED:
            if arm[field] != control[field]:
                raise ExperimentValidationError(
                    f"arms.{name}.{field} differs from arms.{manifest.control}.{field}; "
                    f"only the slots may differ between arms"
                )
    manifest.independent_variable()
    names = [stage.name for stage in manifest.stages]
    if len(names) != len(set(names)):
        raise ExperimentValidationError("stage names must be unique")
    return manifest


def load_experiment_manifest(path: str | Path) -> tuple[ExperimentManifest, bytes]:
    """The manifest and its exact bytes."""
    path = Path(path).resolve()
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise ExperimentValidationError(f"cannot read {path}: {error}") from error
    manifest = parse_experiment_manifest(raw, path.parent.name)
    if manifest.group_id is not None:
        definitions = path.parent.parent
        if definitions.name == "archive":
            definitions = definitions.parent
        group_path = definitions / "groups" / f"{manifest.group_id}.yaml"
        load_group(group_path)
    return manifest, raw
