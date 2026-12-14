"""Small, explicit version-1 manifest schema."""

from pathlib import Path
from string import Formatter
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Identifier = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}$")]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Variable(Schema):
    name: Text
    description: Text


class Condition(Schema):
    id: Identifier
    description: Text
    value: str


class EpisodeSource(Schema):
    path: Text
    sha256: Digest | None = None


class AdapterSpec(Schema):
    kind: Literal["deterministic_echo"] = "deterministic_echo"
    version: Literal["1"] = "1"


class EvaluatorSpec(Schema):
    kind: Literal["deterministic_exact_match"] = "deterministic_exact_match"
    version: Literal["1"] = "1"


class Execution(Schema):
    evidence_mode: Literal["exploratory", "official"] = "exploratory"
    strategy: Literal["serial"] = "serial"
    on_error: Literal["continue", "stop"] = "continue"


class Randomization(Schema):
    condition_order: Literal["declared", "shuffle"] = "declared"
    seed: int | None = None

    @model_validator(mode="after")
    def check_seed(self):
        if (self.condition_order == "shuffle") != (self.seed is not None):
            raise ValueError("shuffle requires a seed; declared order must omit the seed")
        return self


class Criterion(Schema):
    id: Identifier
    condition: Identifier
    metric: Literal["exact_match"]
    minimum_mean: float = Field(ge=0, le=1)
    rationale: Text
    source_finding: Text | None = None


class ArtifactPolicy(Schema):
    preserve_raw: Literal[True] = True

    @field_validator("preserve_raw", mode="before")
    @classmethod
    def require_boolean(cls, value):
        if type(value) is not bool:
            raise ValueError("must be the boolean true")
        return value


class Manifest(Schema):
    schema_version: Literal[1]
    experiment_id: Identifier
    experiment_version: Text
    title: Text
    experiment_type: Literal["mechanical_test", "behavioral_regression", "generalization"]
    status: Literal["draft", "locked", "retired"]
    claim: Text
    scope: Text
    independent_variable: Variable
    conditions: list[Condition] = Field(min_length=2)
    controls: list[Text] = Field(min_length=1)
    stop_conditions: list[Text] = Field(min_length=1)
    episode_source: EpisodeSource
    # Construction has only two placeholders; no expressions or arbitrary code.
    request_template: Annotated[str, StringConstraints(min_length=1)]
    model_adapter: AdapterSpec
    evaluator: EvaluatorSpec
    repetitions_per_episode: int = Field(ge=1)
    execution: Execution = Field(default_factory=Execution)
    randomization: Randomization = Field(default_factory=Randomization)
    acceptance_criteria: list[Criterion] = Field(default_factory=list)
    artifact_policy: ArtifactPolicy = Field(default_factory=ArtifactPolicy)
    notes: str = ""

    @field_validator("schema_version", mode="before")
    @classmethod
    def require_integer_version(cls, value):
        # Python considers True == 1 == 1.0; a versioned schema must not.
        if type(value) is not int:
            raise ValueError("schema_version must be an integer")
        return value

    @model_validator(mode="after")
    def check_design(self):
        ids = [c.id for c in self.conditions]
        if len(ids) != len(set(ids)):
            raise ValueError("conditions must have unique IDs")
        if len({c.value for c in self.conditions}) != len(ids):
            raise ValueError("conditions must declare distinct independent-variable values")
        fields = []
        for _, field, spec, conversion in Formatter().parse(self.request_template):
            if field is not None:
                if field not in {"input", "condition_value"} or spec or conversion:
                    raise ValueError("request_template allows only {input} and {condition_value}")
                fields.append(field)
        if set(fields) != {"input", "condition_value"}:
            raise ValueError("request_template must use both {input} and {condition_value}")
        criteria_ids = [c.id for c in self.acceptance_criteria]
        if len(criteria_ids) != len(set(criteria_ids)):
            raise ValueError("acceptance_criteria must have unique IDs")
        if any(c.condition not in ids for c in self.acceptance_criteria):
            raise ValueError("acceptance criteria must reference a declared condition")
        if self.status == "locked" and self.episode_source.sha256 is None:
            raise ValueError("locked manifests require episode_source.sha256")
        if self.execution.evidence_mode == "official" and self.status != "locked":
            raise ValueError("official runs require status: locked")
        if self.experiment_type == "behavioral_regression":
            if not self.acceptance_criteria:
                raise ValueError("behavioral_regression requires explicit acceptance criteria")
            if any(c.source_finding is None for c in self.acceptance_criteria):
                raise ValueError("regression criteria require a scoped source_finding reference")
        return self

    def fixture_path(self, manifest_path: Path) -> Path:
        return (manifest_path.parent / self.episode_source.path).resolve()
