-- Stage executions. The previous run ledger is discarded at cutover. Raw artifact roots
-- remain in git; inventory and passed image versions remain available for new runs.
DELETE FROM runs;
DELETE FROM controls WHERE command IN ('start', 'stop');
DROP TABLE harness_log;
DROP TABLE records;
DROP TABLE measurements;
DROP TABLE terminals;
DROP TABLE containers;
DROP TABLE arms;

CREATE TABLE arms_v6 (
    run_id TEXT NOT NULL,
    stage INTEGER NOT NULL,
    name TEXT NOT NULL,
    position INTEGER NOT NULL,
    key TEXT NOT NULL,
    status TEXT NOT NULL,
    score REAL,
    configuration TEXT NOT NULL,
    configuration_hash TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    failures TEXT NOT NULL,
    PRIMARY KEY (run_id, stage, name)
);
ALTER TABLE arms_v6 RENAME TO arms;

CREATE TABLE containers_v6 (
    run_id TEXT NOT NULL,
    stage INTEGER NOT NULL,
    arm TEXT NOT NULL,
    writer TEXT NOT NULL,
    name TEXT NOT NULL,
    image TEXT NOT NULL,
    image_id TEXT,
    network TEXT NOT NULL,
    variables TEXT NOT NULL,
    mounts TEXT NOT NULL,
    exit_code INTEGER,
    stopped_by_harness INTEGER NOT NULL,
    logins TEXT NOT NULL,
    PRIMARY KEY (run_id, stage, arm, writer)
);
ALTER TABLE containers_v6 RENAME TO containers;

CREATE TABLE harness_log (
    run_id TEXT NOT NULL, stage INTEGER, arm TEXT, seq INTEGER NOT NULL,
    time TEXT NOT NULL, event TEXT NOT NULL, details TEXT NOT NULL,
    PRIMARY KEY (run_id, seq)
);
CREATE TABLE records (
    run_id TEXT NOT NULL, stage INTEGER NOT NULL, arm TEXT NOT NULL,
    writer TEXT NOT NULL, seq INTEGER NOT NULL, time TEXT NOT NULL,
    event TEXT NOT NULL, payload TEXT NOT NULL
);
CREATE TABLE measurements (
    run_id TEXT NOT NULL, stage INTEGER NOT NULL, arm TEXT NOT NULL,
    writer TEXT NOT NULL, name TEXT NOT NULL, value REAL NOT NULL,
    "of" REAL, seq INTEGER NOT NULL, time TEXT NOT NULL
);
CREATE TABLE terminals (
    run_id TEXT NOT NULL, stage INTEGER NOT NULL, arm TEXT NOT NULL,
    writer TEXT NOT NULL, seq INTEGER NOT NULL, time TEXT NOT NULL,
    status TEXT NOT NULL, completed INTEGER, score REAL, detail TEXT NOT NULL
);
ALTER TABLE controls ADD COLUMN stage INTEGER;
CREATE INDEX records_by_stage ON records (run_id, stage, arm, writer, seq);
CREATE INDEX measurements_by_stage ON measurements (run_id, stage, arm, writer, name, seq);
CREATE INDEX terminals_by_stage ON terminals (run_id, stage, arm, writer, seq);
