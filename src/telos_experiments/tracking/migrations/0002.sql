-- Tracking schema version 2. The `controls` table: the commands a person gives a run.
-- The statuses of version 2:
--   arms.status: planned, running, completed, stopped, failed
--   runs.status: running, completed, stopped, failed
-- `stopped` is a person's stop, acted on by the runner. A time limit passed is `failed`.
-- A run is `stopped` when a stop at experiment scope was acted on; else `failed` when any
-- arm is `failed` or the harness itself had a failure; else `completed`.

-- A row is the request and the record. The client writes it once. The runner updates it
-- once, with `acted_at` and `outcome`. Nothing deletes it.
CREATE TABLE controls (
    id TEXT PRIMARY KEY,               -- ctl-<UTC time>-<8 hex>, one per command
    command TEXT NOT NULL,             -- start, stop
    scope TEXT,                        -- experiment, arm; null for start
    experiment_id TEXT NOT NULL,       -- for start, from the manifest; for stop, the run's
    manifest_path TEXT,                -- for start; null for stop
    run_id TEXT,                       -- for stop, the target; for start, null until the run row exists
    arm TEXT,                          -- null until acted; the arm the runner stopped
    requested_by TEXT NOT NULL,        -- terminal, observer, or what a test passes
    requested_at TEXT NOT NULL,        -- UTC, when the client wrote the row
    acted_at TEXT,                     -- UTC, when the runner acted; null means unacted
    outcome TEXT                       -- JSON, written by the runner
);
CREATE INDEX controls_by_run ON controls (run_id, acted_at);
