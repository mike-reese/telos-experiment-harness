-- Tracking schema version 4. The inventory: repositories and versions; the kind of a run;
-- the third command, `build`.
--
-- The three commands of `controls`: `start` (a run from a manifest), `stop` (at experiment
-- or arm scope), and `build` (one version of one repository at one commit). A `build` row is
-- written by `control.build` and acted on by the build process, `telos-experiment build
-- --control <id>`. Its outcomes: `{"refused": "<message>"}` when the request was refused
-- before any build (no Dockerfile at the root, the archive failed) and no version row exists;
-- `{"version": "<id>", "passed": false}` when the build, the catalog, the episode, or a check
-- failed; `{"version": "<id>", "passed": true}` when every check passed; each with
-- `"counterpart_version": "<id>"` when the counterpart was built in the same request.

-- A run is an experiment or a conformance episode. The build process runs the episode as a
-- run of its own kind with the same code that runs an arm.
ALTER TABLE runs ADD COLUMN kind TEXT NOT NULL DEFAULT 'experiment';

-- One registered checkout. The name is the key and the image name.
CREATE TABLE repositories (
    name TEXT PRIMARY KEY,             -- [a-z0-9][a-z0-9._-]*
    kind TEXT NOT NULL,                -- system, environment
    checkout TEXT NOT NULL,            -- the absolute path of a git repository on this computer
    registered_by TEXT NOT NULL,
    registered_at TEXT NOT NULL
);

-- One build attempt. Append-only; a retry is a new row. The latest passed row of a pair
-- (repository, commit) is what a run uses.
CREATE TABLE versions (
    id TEXT PRIMARY KEY,               -- ver-<UTC time>-<8 hex>, made at the start of the process
    repository TEXT NOT NULL REFERENCES repositories(name),
    "commit" TEXT NOT NULL,            -- the full hash
    tag TEXT NOT NULL,                 -- <repository>:<commit>, the tag the harness gave
    image_id TEXT,                     -- null when the build failed
    catalog TEXT,                      -- JSON; null when not read
    passed INTEGER NOT NULL,
    checks TEXT,                       -- JSON: [[name, passed, detail], ...], the judge's lists
    log TEXT NOT NULL,                 -- the build output, or the failure message
    contract_version TEXT NOT NULL,
    control_id TEXT NOT NULL,          -- the build row this attempt acted on
    counterpart TEXT,                  -- the counterpart's version id; null when no episode ran
    conformance_run_id TEXT,           -- the conformance run; null when no episode ran
    built_at TEXT NOT NULL
);
CREATE INDEX versions_by_pair ON versions (repository, "commit", built_at);

-- `controls` is rebuilt: `experiment_id` becomes nullable (a `build` row has none) and the
-- five columns of a `build` row exist. SQLite cannot drop NOT NULL in place.
CREATE TABLE controls_v4 (
    id TEXT PRIMARY KEY,               -- ctl-<UTC time>-<8 hex>, one per command
    command TEXT NOT NULL,             -- start, stop, build
    scope TEXT,                        -- experiment, arm; null for start and build
    experiment_id TEXT,                -- for start, from the manifest; for stop, the run's; null for build
    manifest_path TEXT,                -- for start; null otherwise
    run_id TEXT,                       -- for stop, the target; for start, null until the run row exists
    arm TEXT,                          -- null until acted; the arm the runner stopped
    repository TEXT,                   -- for build: the name
    "commit" TEXT,                     -- for build: the full hash the ref resolved to
    counterpart_repository TEXT,       -- for build: the counterpart's name
    counterpart_commit TEXT,           -- for build: the counterpart's commit
    time_limit_s REAL,                 -- for build: the bound of the episode
    requested_by TEXT NOT NULL,        -- terminal, observer, or what a test passes
    requested_at TEXT NOT NULL,        -- UTC, when the client wrote the row
    acted_at TEXT,                     -- UTC, when the process acted; null means unacted
    outcome TEXT                       -- JSON, written by the process
);
INSERT INTO controls_v4 (id, command, scope, experiment_id, manifest_path, run_id, arm,
                         requested_by, requested_at, acted_at, outcome)
    SELECT id, command, scope, experiment_id, manifest_path, run_id, arm,
           requested_by, requested_at, acted_at, outcome FROM controls;
DROP TABLE controls;
ALTER TABLE controls_v4 RENAME TO controls;
CREATE INDEX controls_by_run ON controls (run_id, acted_at);
CREATE INDEX controls_by_pair ON controls (repository, "commit", acted_at);
