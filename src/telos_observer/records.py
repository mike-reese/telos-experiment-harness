"""The experiments: each directory under `experiments/` with a manifest of the kind `experiment`.

The name of the directory is only a name. Everything about a run is a query of the store.
"""

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

NEW_ID = re.compile(r"^E[0-9]{3}$")
# Two keys the observer reads as keys of the contract and of the harness summary, never as a
# name: the configured sections of an arm in a manifest and a catalog, and the key that differs
# in the run's summary. No name inside them is in this package. The kinds of variable are the
# harness's words.
SECTIONS = "slots"
VARIABLE_KEY = "slot"
VARIABLE_KINDS = ("slot", "configuration", "none")
CARD_FIELDS = ("title", "question", "hypothesis", "prediction", "falsifier", "tags",
               "parent_question", "depends_on")  # fmt: skip


def read_yaml(path: Path):
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None


@dataclass(frozen=True)
class Experiment:
    id: str
    path: Path
    manifest: dict | None

    @property
    def group_id(self) -> str | None:
        value = (self.manifest or {}).get("group_id")
        return value if isinstance(value, str) else None

    @property
    def card(self) -> dict:
        card = (self.manifest or {}).get("card")
        return card if isinstance(card, dict) else {}

    @property
    def tags(self) -> list[str]:
        tags = self.card.get("tags")
        return [str(t) for t in tags] if isinstance(tags, list) else []

    @property
    def arms(self) -> dict:
        arms = (self.manifest or {}).get("arms")
        return arms if isinstance(arms, dict) else {}

    @property
    def repeats(self) -> int:
        value = (self.manifest or {}).get("repeats")
        return value if isinstance(value, int) and value > 0 else 1

    def differing_keys(self) -> dict:
        """The keys of the configuration where an arm differs from the first, with each value."""
        names = list(self.arms)
        if not names:
            return {}
        first = self.arms[names[0]].get(SECTIONS) or {}
        found = {}
        for name in names[1:]:
            section = self.arms[name].get(SECTIONS) or {}
            for key in sorted(set(first) | set(section)):
                if first.get(key) != section.get(key):
                    found.setdefault(key, {names[0]: first.get(key)})[name] = section.get(key)
        return found

    def variable(self) -> dict:
        """What the manifest says differs, with what the ledger finds: `kind` (the manifest's
        `variable`), `key` (the one differing key for `slot`), `count` (the differing keys),
        and `by_arm` (the value of the key for each arm, for `slot`)."""
        found = self.differing_keys()
        kind = (self.manifest or {}).get("variable")
        kind = kind if kind in VARIABLE_KINDS else None
        key = next(iter(found), None) if len(found) == 1 else None
        return {"kind": kind, "key": key, "count": len(found),
                "by_arm": found.get(key, {}) if key else {}}  # fmt: skip


def _experiment(path: Path) -> Experiment | None:
    """The experiment of one directory, or None: a manifest whose `kind` is `experiment`."""
    if path.name == "archive" or path.name.startswith(".") or not path.is_dir():
        return None
    manifest = read_yaml(path / "manifest.yaml")
    if not isinstance(manifest, dict) or manifest.get("kind") != "experiment":
        return None
    return Experiment(path.name, path, manifest)


def list_experiments(directory: Path) -> list[Experiment]:
    """Each experiment under the directory, in name order."""
    if not directory.is_dir():
        return []
    found = [_experiment(path) for path in sorted(directory.iterdir())]
    return [experiment for experiment in found if experiment is not None]


def _drafts(directory: Path, kind: str) -> list[dict[str, str]]:
    """Markdown drafts of one kind, from each set under the drafts directory, in name order.

    A set is a subdirectory, `<set>/<kind>/*.md`. It is not an experiment and has no manifest.
    """
    drafts = []
    if not directory.is_dir():
        return drafts
    for draft_set in sorted(directory.iterdir()):
        draft_dir = draft_set / kind
        if draft_set.is_symlink() or not draft_dir.is_dir() or draft_dir.is_symlink():
            continue
        for path in sorted(draft_dir.glob("*.md")):
            if not path.is_file() or path.is_symlink():
                continue
            content = path.read_text(encoding="utf-8")
            if content.strip():
                drafts.append({
                    "id": f"{draft_set.name}/{path.stem}",
                    "label": f"{draft_set.name} / {path.stem}",
                    "text": content,
                })
    return drafts


def builder_prompts(directory: Path) -> list[dict[str, str]]:
    """Builder prompt drafts for the new-experiment form."""
    return _drafts(directory, "prompts")


def task_requirements(directory: Path) -> list[dict[str, str]]:
    """Build task requirement drafts for the new-experiment form."""
    return _drafts(directory, "task_requirements")


def find_experiment(directory: Path, experiment_id: str) -> Experiment | None:
    if "/" in experiment_id or experiment_id in (".", ".."):
        return None
    return _experiment(directory / experiment_id)


def next_experiment_id(*directories: Path) -> str:
    """The first free `E<3 digits>` over each directory, archive included. The form names new
    experiments so; a name is only a name."""
    used = set()
    for directory in directories:
        if directory.is_dir():
            used.update(p.name for p in directory.iterdir() if NEW_ID.match(p.name))
    number = 1
    while f"E{number:03d}" in used:
        number += 1
    return f"E{number:03d}"
