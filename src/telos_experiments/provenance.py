"""Capture the executing package, dependencies, platform, and Git state."""

import importlib.metadata
import platform
import subprocess
import sys
from pathlib import Path

from . import __version__
from .validation import ExperimentValidationError, ValidatedExperiment, sha256


def _git(path: Path, *args: str) -> str | None:
    try:
        return subprocess.check_output(
            ["git", "-C", str(path), *args], stderr=subprocess.DEVNULL, text=True
        ).strip()
    except (FileNotFoundError, subprocess.CalledProcessError):
        return None


def git_info(path: Path) -> dict:
    root = _git(path, "rev-parse", "--show-toplevel")
    status = _git(path, "status", "--porcelain", "--untracked-files=all")
    return {
        "root": root,
        "commit": _git(path, "rev-parse", "HEAD"),
        "dirty": bool(status) if status is not None else None,
    }


def implementation_files() -> dict[str, bytes]:
    package = Path(__file__).resolve().parent
    files = {
        f"implementation/telos_experiments/{p.relative_to(package)}": p.read_bytes()
        for p in sorted(package.rglob("*.py"))
    }
    # Present for editable source installs and in the image's build-context copy.
    root = package.parent.parent
    if (root / "pyproject.toml").is_file():
        for name in ("pyproject.toml", "uv.lock"):
            if (root / name).is_file():
                files[f"implementation/{name}"] = (root / name).read_bytes()
    return files


def capture_environment(experiment: ValidatedExperiment, files: dict[str, bytes]) -> dict:
    package = Path(__file__).resolve().parent
    return {
        "package_version": __version__,
        "package_location": str(package),
        "python": sys.version,
        "executable": sys.executable,
        "operating_system": platform.platform(),
        "dependencies": sorted(
            [
                {"name": d.metadata["Name"], "version": d.version}
                for d in importlib.metadata.distributions()
            ],
            key=lambda item: item["name"] or "",
        ),
        "git": git_info(package),
        "definition_git": git_info(experiment.path.parent),
        "implementation_sha256": {name: sha256(data) for name, data in files.items()},
        "isolation": "fresh adapter per trial; shared serial Python process; no episode sandbox",
    }


def require_official_provenance(experiment: ValidatedExperiment, environment: dict) -> None:
    code = environment["git"]
    definitions = environment["definition_git"]
    if not code["commit"] or code["dirty"] is not False or code != definitions:
        raise ExperimentValidationError(
            "official runs require a clean committed checkout containing both the executing "
            "package and experiment definitions; use an editable install"
        )
    root = Path(code["root"])
    required = [experiment.path, experiment.manifest.fixture_path(experiment.path)]
    required += list(Path(__file__).resolve().parent.rglob("*.py"))
    for path in required:
        if (
            not path.is_relative_to(root)
            or _git(root, "ls-files", "--error-unmatch", "--", str(path.relative_to(root))) is None
        ):
            raise ExperimentValidationError(
                f"official input or implementation is not tracked: {path}"
            )
