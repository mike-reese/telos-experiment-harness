"""The export: every row of one run from every table, in one document.

The harness writes it as `run.export.json` in the artifact root at the end of the run, so git
holds the harness's record of the run next to the raw record of the containers. Nothing in the
harness reads it back. `versions` holds the version rows the run used: the two its identity
names, and, for a conformance run, the row that names it. Each container row carries
`logins`, the names of the logins the harness handed it, as stored. `repositories` are not in
it; a `build` row belongs to no run and enters no export.
"""

from .records import MODELS
from .store import TrackingStore

# The tables selected by `run_id`. `versions` is joined by the identity instead.
TABLES = tuple(table for table in MODELS if table not in ("repositories", "versions"))
VERSION_KEYS = ("system_version", "environment_version")


def export_run(store: TrackingStore, run_id: str) -> dict:
    """The rows of one run, one list per table, as JSON-ready dictionaries."""
    document = {"run_id": run_id, "tracking_schema_version": store.version}
    for table in TABLES:
        where = {"id": run_id} if table == "runs" else {"run_id": run_id}
        order = {"runs": "id", "arms": "stage, position",
                 "containers": "stage, arm, writer",
                 "harness_log": "seq", "controls": "requested_at, id"}  # fmt: skip
        rows = store.select(table, where, order.get(table, "stage, arm, writer, seq"))
        document[table] = [row.model_dump(mode="json") for row in rows]
    document["versions"] = [row.model_dump(mode="json") for row in versions_of(store, run_id)]
    return document


def versions_of(store: TrackingStore, run_id: str) -> list:
    """The version rows of one run: the identity's two, then the one a conformance run made."""
    run = store.runs.run(run_id)
    rows = []
    if run is not None:
        for key in VERSION_KEYS:
            version_id = run.identity.get(key)
            row = store.inventory.version_row(version_id) if version_id else None
            if row is not None and row not in rows:
                rows.append(row)
    for row in store.select("versions", {"conformance_run_id": run_id}, "built_at, id"):
        if row not in rows:
            rows.append(row)
    return rows
