# Canonical run artifacts

This page describes the artifacts of the Phase 0 smoke experiment only. An experiment of the
Telos program is recorded in the tracking store and its artifact root; see
[experiment mode](experiment_mode.md).

A run normally ends at `runs/<experiment-id>/<run-id>/`. UTC timestamps plus random
UUID material generate the run ID. A caller can set an ID through the Python API
for testing; existing IDs are never overwritten. The runner reserves an exclusive
`.<run-id>.in-progress` directory, writes there,
and renames it to the final run ID only at a terminal state.

| Artifact | Purpose |
| --- | --- |
| `manifest.source.yaml` | Exact submitted manifest bytes. |
| `manifest.resolved.yaml` | Validated values, explicit defaults, copied-fixture path and hash. |
| `episodes.jsonl` | Exact fixture bytes; includes inputs and expected answers. |
| `requests.jsonl` | Complete constructed request plan, flushed before any adapter executes. |
| `responses.jsonl` | Structured model responses including unmodified `text` and `raw` fields. |
| `scores.jsonl` | One terminal outcome per planned trial: `ok`, `failed`, or `skipped`. |
| `summary.json` | Counts, condition and episode means, paired differences, acceptance results. |
| `run.started.json` | Initial metadata and running state, useful for crash diagnosis. |
| `run.json` | Final metadata, terminal status, start/finish times, identities, input hashes. |
| `environment.json` | Python, OS, installed dependency versions, package location, code and definition Git states, implementation hashes, isolation limits. |
| `implementation/` | Exact Python source snapshot, plus project metadata and lockfile when available beside the executing package. |
| `logs/events.jsonl` | Dispatch events, error stage/type/message, and tracebacks. |
| `checksums.json` | SHA-256 inventory of every other file in the finalized directory. |

Requests are a **plan**, not a claim that dispatch succeeded. A dispatch event means
execution was entered. A response proves a response returned. A failed evaluator
still leaves its raw response. Skipped trials have a score record and reason but
no response. `on_error: continue` retains all failures and attempts the remaining
trials; `stop` retains the failure and marks all remaining trials skipped.

The response contract uses JSON-serializable structured data. JSON encoding can
escape characters; decoded strings and fields remain unchanged. There is no
network provider or byte-stream capture in Phase 0. A future provider must define
its raw capture boundary explicitly before claiming wire-level preservation.

## Terminal status and interruption

`completed` means every planned trial was evaluated successfully. It does not
mean an acceptance threshold passed. `failed` includes trial failures or invalid
official provenance. `aborted` records a caught KeyboardInterrupt/SystemExit during
a trial. All three terminal states are finalized and inspectable.

A hard kill, machine loss, disk-full error, or interruption outside the protected
trial call can leave an in-progress directory. Keep it for diagnosis; never call
it completed or silently resume it. Raw files are individually flushed with fsync.
There is no crash recovery, automatic resume, or forensic repair command. Start a
new run after diagnosing the fault. `load_run` and `summarize` reject unfinished runs.

## The finished run

A finished run is a directory in git. Nothing in the harness locks it: no read-only
mode, no hash check on load. Git is the record of what changed, when, and by whom.
`checksums.json` is an inventory of the files at the end of the run, for a reader;
nothing enforces it. `load_run` refuses only a run that is still in progress.
Use a local filesystem with reliable rename/fsync semantics.

Git metadata identifies the checkout when available. The source snapshot and
installed dependency versions identify dirty exploratory or non-Git image runs.
The snapshot is source evidence, not a complete archived interpreter, an image
of the operating system, or an executable dependency bundle.

Summaries never recompute model outputs. `load_run(path)` reads a finished run;
`result.records("scores")` and `result.inspect_episode(id)` expose saved records.
Do not edit a notebook and treat its new output as a correction to canonical results.
Create a new run for changed logic or fixtures.
