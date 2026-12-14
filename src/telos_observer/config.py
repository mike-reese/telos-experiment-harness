"""`observer.yaml`: the harness command, paths, optional form defaults, and optional totals.

Each path is relative to the file. The experiments live in `experiments/` next to the file.
The file names no image: the launch flow chooses a system and an environment from the
inventory of the store. It names no login: the harness copies the login files of this computer
from their fixed locations, `~/.codex` and `~/.claude`, into every container it starts.
`totals` names, as `writer.measurement`, the measurements the totals card of a finished run
sums or reads; the observer's code names none.
"""

from dataclasses import dataclass, field
from pathlib import Path

import yaml

KEYS = ("harness_command", "output_root", "tracking_db")
TOTALS = ("build_tokens", "review_tokens", "final_lines", "final_complexity")
WRITERS = ("system", "environment")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class ObserverConfig:
    path: Path
    harness_command: list[str]
    output_root: Path
    tracking_db: Path
    environment_control_defaults: dict[str, str]
    totals: dict[str, list[str]] = field(default_factory=dict)

    @property
    def root(self) -> Path:
        """The directory of the file. The harness command runs here."""
        return self.path.parent

    @property
    def experiments_dir(self) -> Path:
        return self.root / "experiments"

    @property
    def groups_dir(self) -> Path:
        return self.experiments_dir / "groups"

    @property
    def drafts_dir(self) -> Path:
        """Sets of stage text drafts for the new-experiment form. No experiment lives here."""
        return self.experiments_dir / "drafts"

    @property
    def archive_dir(self) -> Path:
        return self.experiments_dir / "archive"

    @property
    def runs_dir(self) -> Path:
        return self.output_root / "experiments"

    @property
    def archived_runs_dir(self) -> Path:
        return self.runs_dir / "archive"


def _command(data: dict, name: str) -> list[str]:
    value = data.get(name)
    if not isinstance(value, list) or not value or not all(isinstance(v, str) for v in value):
        raise ConfigError(f"{name} must be a list of strings")
    return list(value)


def load_config(path: str | Path) -> ObserverConfig:
    path = Path(path).resolve()
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise ConfigError(f"cannot read {path}: {error}") from error
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must hold a mapping")
    missing = [key for key in KEYS if key not in data]
    if missing:
        raise ConfigError(f"{path} lacks {', '.join(missing)}")
    for name in ("output_root", "tracking_db"):
        if not isinstance(data[name], str) or not data[name]:
            raise ConfigError(f"{name} must be a path")
    defaults = data.get("environment_control_defaults", {})
    if not isinstance(defaults, dict) or not all(
        isinstance(key, str) and isinstance(value, str) and key and value
        for key, value in defaults.items()
    ):
        raise ConfigError("environment_control_defaults must map control names to values")
    totals = data.get("totals", {})
    if not isinstance(totals, dict) or not all(
        key in TOTALS and isinstance(names, list) and names and all(_qualified(n) for n in names)
        for key, names in totals.items()
    ):
        raise ConfigError(f"totals must map {', '.join(TOTALS)} to lists of writer.measurement")
    root = path.parent
    return ObserverConfig(
        path=path,
        harness_command=_command(data, "harness_command"),
        output_root=(root / data["output_root"]).resolve(),
        tracking_db=(root / data["tracking_db"]).resolve(),
        environment_control_defaults=dict(defaults),
        totals={key: list(names) for key, names in totals.items()},
    )


def _qualified(name) -> bool:
    """`writer.measurement`, where the writer is one of the two containers."""
    if not isinstance(name, str):
        return False
    writer, dot, measurement = name.partition(".")
    return writer in WRITERS and bool(dot) and bool(measurement)
