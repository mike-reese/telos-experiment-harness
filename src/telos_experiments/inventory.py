"""The inventory port: register a repository, read the repositories and the versions.

The inventory is the harness's memory of what it can launch and the evidence for it: a
repository is registered once (a kind, a name, a git checkout on this computer); its versions
accumulate as commits are built (`control.build`, acted on by `build.py`). Registering is a
fact, not work, so it is a synchronous row through this port; no process, no Docker. The reads
here serve the terminal, the observer, and the runner. Commits are read from the checkout,
never stored.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

from . import checkout
from .tracking import RepositoryRow, TrackingStore, VersionRow

KINDS = ("system", "environment")
NAME = re.compile(r"[a-z0-9][a-z0-9._-]*")
# The contracts' stub checkouts are registered under these names. `control.build` looks for
# them as the default counterpart of the other kind.
STUB_NAMES = {"system": "stub-system", "environment": "stub-environment"}


class InventoryError(ValueError):
    """The request is refused. No row is written."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def counterpart_kind(kind: str) -> str:
    return "environment" if kind == "system" else "system"


def register(
    store: TrackingStore, kind: str, name: str, checkout_path: str | Path, requested_by: str
) -> RepositoryRow:
    """Register one git checkout under a name. Write the row and return it.

    Refused: a kind that is not `system` or `environment`; a name that is not
    `[a-z0-9][a-z0-9._-]*`; a path that is not the root of a git repository; a name already
    registered. The checkout is stored as an absolute path.
    """
    if kind not in KINDS:
        raise InventoryError(f"kind must be one of {', '.join(KINDS)}, not {kind!r}")
    if not NAME.fullmatch(name):
        raise InventoryError(f"the name {name!r} is not of the form {NAME.pattern}")
    path = Path(checkout_path).resolve()
    if not checkout.is_repository(path):
        raise InventoryError(
            f"{path} is not the root of a git repository (item 4 of the standard, "
            "docs/mountable_repository.md)"
        )
    if store.inventory.repository(name) is not None:
        raise InventoryError(f"the name {name!r} is already registered")
    return store.inventory.register(
        {
            "name": name,
            "kind": kind,
            "checkout": str(path),
            "registered_by": requested_by,
            "registered_at": utc_now(),
        }
    )


def repositories(store: TrackingStore, kind: str | None = None) -> list[RepositoryRow]:
    return store.inventory.repositories(kind)


def repository(store: TrackingStore, name: str) -> RepositoryRow:
    """The row of one registered name. An unknown name is an `InventoryError`."""
    row = store.inventory.repository(name)
    if row is None:
        raise InventoryError(f"the store holds no repository {name!r}; register it first")
    return row


def versions(
    store: TrackingStore, name: str | None = None, commit: str | None = None
) -> list[VersionRow]:
    return store.inventory.versions(name, commit)


def latest(store: TrackingStore, name: str, commit: str | None = None) -> VersionRow | None:
    return store.inventory.latest(name, commit)


def latest_passed(store: TrackingStore, name: str, commit: str | None = None) -> VersionRow | None:
    return store.inventory.latest_passed(name, commit)


def commits(store: TrackingStore, name: str, limit: int = checkout.COMMITS_LIMIT) -> list:
    """The commits of the registered checkout, newest first, read from git now."""
    return checkout.commits(repository(store, name).checkout, limit)
