"""The observer holds no name from any catalog: not a section, a form, or a measurement."""

import json
import subprocess
from pathlib import Path

from telos_contracts import CORE_MEASUREMENTS, examples_dir

ROOT = Path(__file__).resolve().parents[1]


def catalog_names() -> list[str]:
    system = json.loads((examples_dir() / "catalogs/system.json").read_text(encoding="utf-8"))
    environment = json.loads(
        (examples_dir() / "catalogs/environment.json").read_text(encoding="utf-8")
    )
    names = []
    for section in system["slots"]:
        names.append(section["name"])
        names += [form["name"] for form in section["forms"]]
    names += [m["name"] for m in system["measurements"] + environment["measurements"]]
    names += [v["name"] for v in environment["variants"]]
    # `model` is an example form name and also the key `model` of the configuration, which
    # the launch form writes. The four core measurements and `score` are named by the contract,
    # not by a catalog. Those names are the contract's; the test keeps the other names.
    return sorted(set(names) - {"model", "score"} - set(CORE_MEASUREMENTS))


def test_the_names_of_the_example_catalogs_are_absent_from_the_observer():
    names = catalog_names()
    assert "null_form" in names and "stages_completed" in names
    found = subprocess.run(
        ["git", "grep", "--untracked", "-n", "-w", "-E", "|".join(names), "--",
         "src/telos_observer"],
        cwd=ROOT, capture_output=True, text=True,
    )  # fmt: skip
    assert found.stdout == "", found.stdout
