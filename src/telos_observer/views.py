"""Pure functions from rows to the parts of the run view. No name from any catalog is here.

A measurement is drawn by the role its catalog gives it. The record stream is a table of the
rows, filtered by event name. The observer holds the rule, never the name.
"""

from datetime import datetime

from telos_experiments.tracking import ArmRow, HarnessLogRow, MeasurementRow, RecordRow

ROLES = ("progress", "count", "cost")


def measurement_views(catalog: dict, rows: list[MeasurementRow]) -> list[dict]:
    """One view per measurement the catalog declares, in catalog order, with its values.

    A `progress` measurement with `of` is drawn as a strip of steps: `last` and `of`. Any other
    role is a table of value by `seq`. A name in the rows that the catalog does not declare is
    listed last, with no role, so nothing is hidden.
    """
    by_name: dict[str, list[MeasurementRow]] = {}
    for row in rows:
        by_name.setdefault(row.name, []).append(row)
    views = []
    declared = set()
    for measurement in catalog.get("measurements", []):
        declared.add(measurement["name"])
        views.append(_view(measurement, by_name.get(measurement["name"], [])))
    for name in by_name:
        if name not in declared:
            views.append(_view({"name": name, "description": "not in the catalog", "role": None},
                               by_name[name]))  # fmt: skip
    return views


def _view(measurement: dict, rows: list[MeasurementRow]) -> dict:
    rows = sorted(rows, key=lambda r: r.seq)
    last = rows[-1] if rows else None
    return {
        "name": measurement["name"],
        "description": measurement["description"],
        "role": measurement["role"],
        "points": [{"seq": r.seq, "time": r.time, "value": r.value, "of": r.of} for r in rows],
        "last": last.value if last else None,
        "of": last.of if last else None,
        "strip": measurement["role"] == "progress" and last is not None and last.of is not None,
    }


def record_table(rows: list[RecordRow], event: str | None) -> dict:
    """The record stream of one writer as a table, filtered by one event name when given."""
    names = sorted({row.event for row in rows})
    kept = [row for row in rows if event is None or row.event == event]
    return {"events": names, "event": event, "rows": sorted(kept, key=lambda r: r.seq),
            "total": len(rows)}  # fmt: skip


# The two phases of an arm, each from its first row to the row that ended it. The system's
# work: `submitted` to `terminal`, or to the `stop_requested`, `exit`, or `deadline` failure
# that ended the phase. The grade: `grade_requested` to `graded`, or to the `stop_requested`,
# the environment's `exit`, or the `grade` failure that ended it. The instrument's own clock,
# from `harness_log`; no column.
PHASES = (
    ("system", "the system's work", "submitted", "terminal", "deadline"),
    ("grade", "the grade", "grade_requested", "graded", "grade"),
)


def phase_durations(log: list[HarnessLogRow], running: bool) -> list[dict]:
    """The duration of each phase of one arm, from its `harness_log` rows.

    Each entry: `phase`, `title`, `start` and `end` (the rows, or None), `seconds` (None
    while the phase has no end row), and `state`: `not started` when there is no start row,
    `in progress` while the arm is running and the phase has no end row, `ended` when the
    phase has both rows, `cut short` when the arm ended without the end row.
    """
    views = []
    for phase, title, first, last, failed_step in PHASES:
        start = next((row for row in log if row.event == first), None)
        end = None
        if start is not None:
            after = [row for row in log if row.seq > start.seq]
            end = next((row for row in after if _ends(row, phase, last, failed_step)), None)
        seconds = None
        if start is not None and end is not None:
            seconds = round((_time(end.time) - _time(start.time)).total_seconds(), 3)
        if start is None:
            state = "not started"
        elif end is not None:
            state = "ended"
        else:
            state = "in progress" if running else "cut short"
        views.append({"phase": phase, "title": title, "start": start, "end": end,
                      "seconds": seconds, "state": state})  # fmt: skip
    return views


def _ends(row: HarnessLogRow, phase: str, last: str, failed_step: str) -> bool:
    if row.event in (last, "stop_requested"):
        return True
    if row.event == "failure":
        return row.details.get("step") == failed_step
    if row.event == "exit":
        # During the grade the system's late exit is the harness's own; the environment's
        # ends it. During the system's phase either exit ends it.
        return phase == "system" or row.details.get("writer") == "environment"
    return False


def _time(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def run_totals(
    arms: list[ArmRow],
    measurements: dict[tuple[str, int], list[MeasurementRow]],
    logs: dict[tuple[str, int], list[HarnessLogRow]],
    names: dict[str, list[str]],
) -> list[dict]:
    """The totals of one ended run: one entry per arm, in arm order, over all its stages.

    The scores and the times are the harness's own: the arm rows, and the `system` and `grade`
    phases of `harness_log`. Token counts, lines, and complexity are measurements the observer file
    names under `totals`, as `writer.measurement`; the first recorded name of a list counts.
    A sum is `{"value", "stages"}`: `stages` says how many stages had the number. A number
    no stage recorded is None, never zero.
    """
    by_arm: dict[str, list[ArmRow]] = {}
    for row in sorted(arms, key=lambda row: (row.position, row.stage)):
        by_arm.setdefault(row.name, []).append(row)
    totals = []
    for name, rows in by_arm.items():
        def measured(key: str, row: ArmRow) -> float | None:
            return _first_recorded(measurements.get((name, row.stage), []), names.get(key, []))

        def phase(which: str, row: ArmRow) -> float | None:
            views = phase_durations(logs.get((name, row.stage), []), running=False)
            return next(view["seconds"] for view in views if view["phase"] == which)

        scores = [row.score for row in rows if row.score is not None]
        build_tokens = _sum([measured("build_tokens", row) for row in rows])
        review_tokens = _sum([measured("review_tokens", row) for row in rows])
        final = next((row for row in reversed(rows) if row.started_at), rows[-1])
        totals.append({
            "arm": name,
            "stages": len(rows),
            "scores": [{"stage": row.stage, "score": row.score} for row in rows],
            "mean_score": sum(scores) / len(scores) if scores else None,
            "scored_stages": len(scores),
            "build_tokens": build_tokens,
            "review_tokens": review_tokens,
            "total_tokens": _add(build_tokens, review_tokens),
            "build_s": _sum([phase("system", row) for row in rows]),
            "review_s": _sum([phase("grade", row) for row in rows]),
            "total_s": _sum([_elapsed(row) for row in rows]),
            "final_stage": final.stage,
            "final_lines": measured("final_lines", final),
            "final_complexity": measured("final_complexity", final),
        })
    return totals


def _first_recorded(rows: list[MeasurementRow], names: list[str]) -> float | None:
    """The last value of the first `writer.measurement` in `names` that the rows hold."""
    for qualified in names:
        writer, _, measurement = qualified.partition(".")
        found = [row for row in rows if row.writer == writer and row.name == measurement]
        if found:
            return max(found, key=lambda row: row.seq).value
    return None


def _sum(values: list[float | None]) -> dict:
    present = [value for value in values if value is not None]
    return {"value": sum(present) if present else None, "stages": len(present)}


def _add(first: dict, second: dict) -> dict:
    """Two sums as one. It has a value only when both do; its stages are the fewer of the two."""
    if first["value"] is None or second["value"] is None:
        return {"value": None, "stages": 0}
    return {"value": first["value"] + second["value"],
            "stages": min(first["stages"], second["stages"])}  # fmt: skip


def _elapsed(row: ArmRow) -> float | None:
    if not row.started_at or not row.finished_at:
        return None
    return round((_time(row.finished_at) - _time(row.started_at)).total_seconds(), 3)
