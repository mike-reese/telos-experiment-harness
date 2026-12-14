-- Tracking schema version 1. The harness's own tables, then the three generic tables.
-- `id` columns are text. A column that holds JSON is JSON text.

CREATE TABLE runs (
    id TEXT PRIMARY KEY,
    experiment_id TEXT NOT NULL,
    status TEXT NOT NULL,              -- running, completed, failed
    verdict TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    artifact_root TEXT NOT NULL,
    source_manifest_path TEXT NOT NULL,
    manifest TEXT NOT NULL,            -- JSON: the validated manifest
    identity TEXT NOT NULL,            -- JSON: the commits, the images, the seed, the hashes
    summary TEXT,                      -- JSON: independent_variable, contrasts, decision_rule
    failures TEXT NOT NULL,            -- JSON: the failures of the harness itself
    schema_version INTEGER NOT NULL
);

CREATE TABLE arms (
    run_id TEXT NOT NULL,
    name TEXT NOT NULL,
    position INTEGER NOT NULL,         -- 0 is the control
    key TEXT NOT NULL,
    status TEXT NOT NULL,              -- planned, running, completed, failed
    score REAL,                        -- null until the environment's terminal says it
    configuration TEXT NOT NULL,       -- JSON
    configuration_hash TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    last_state TEXT,
    failures TEXT NOT NULL,            -- JSON
    PRIMARY KEY (run_id, name)
);

CREATE TABLE containers (
    run_id TEXT NOT NULL,
    arm TEXT NOT NULL,
    writer TEXT NOT NULL,              -- system, environment
    name TEXT NOT NULL,
    image TEXT NOT NULL,
    image_id TEXT,
    network TEXT NOT NULL,
    variables TEXT NOT NULL,           -- JSON
    mounts TEXT NOT NULL,              -- JSON
    exit_code INTEGER,
    stopped_by_harness INTEGER NOT NULL,
    codex_home_path TEXT,
    PRIMARY KEY (run_id, arm, writer)
);

CREATE TABLE harness_log (
    run_id TEXT NOT NULL,
    arm TEXT,
    seq INTEGER NOT NULL,
    time TEXT NOT NULL,
    event TEXT NOT NULL,
    details TEXT NOT NULL,             -- JSON
    PRIMARY KEY (run_id, seq)
);

-- The three generic tables. A new repository adds rows, never columns.
-- `records` is the complete stream; `measurements` and `terminals` are its index.

CREATE TABLE records (
    run_id TEXT NOT NULL,
    arm TEXT NOT NULL,
    writer TEXT NOT NULL,
    seq INTEGER NOT NULL,
    time TEXT NOT NULL,
    event TEXT NOT NULL,
    payload TEXT NOT NULL              -- JSON, stored as is
);
CREATE INDEX records_by_writer ON records (run_id, arm, writer, seq);

CREATE TABLE measurements (
    run_id TEXT NOT NULL,
    arm TEXT NOT NULL,
    writer TEXT NOT NULL,
    name TEXT NOT NULL,
    value REAL NOT NULL,
    "of" REAL,
    seq INTEGER NOT NULL,
    time TEXT NOT NULL
);
CREATE INDEX measurements_by_name ON measurements (run_id, arm, writer, name, seq);

CREATE TABLE terminals (
    run_id TEXT NOT NULL,
    arm TEXT NOT NULL,
    writer TEXT NOT NULL,
    seq INTEGER NOT NULL,
    time TEXT NOT NULL,
    status TEXT NOT NULL,
    completed INTEGER,
    score REAL,
    detail TEXT NOT NULL               -- JSON
);
CREATE INDEX terminals_by_writer ON terminals (run_id, arm, writer, seq);
