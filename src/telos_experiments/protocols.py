"""Typed boundaries. Providers receive requests, never mutable conversations."""

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .manifest import Condition
from .validation import Episode


@dataclass(frozen=True)
class Message:
    role: str
    content: str


@dataclass(frozen=True)
class ModelRequest:
    trial_id: str
    episode_id: str
    condition_id: str
    repetition: int
    messages: tuple[Message, ...]


@dataclass(frozen=True)
class ModelResponse:
    text: str
    raw: dict


@dataclass(frozen=True)
class Evaluation:
    scores: dict[str, float]
    observations: dict


class ModelAdapter(Protocol):
    identity: str

    def generate(self, request: ModelRequest) -> ModelResponse: ...


class Evaluator(Protocol):
    identity: str

    def evaluate(
        self, episode: Episode, condition: Condition, response: ModelResponse
    ) -> Evaluation: ...


class ArtifactStore(Protocol):
    path: Path

    def write_bytes(self, name: str, data: bytes) -> None: ...
    def write_json(self, name: str, data: object) -> None: ...
    def append_json(self, name: str, data: object) -> None: ...
    def finalize(self) -> Path: ...
