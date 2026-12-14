# Experiment mode

An experiment is one claim, one puzzle seed, one or more arms, one or more ordered stages,
one variable, and a repeat count. The first arm is the control. Each arm keeps one
configuration through all stages. The variable is what the other arms differ in: one slot,
the whole configuration, or nothing. Telos is the variable. The verdict comes from a decision
rule written before the data. The harness knows no slot name. It records the kind of the
variable and, for one slot, the name of the slot that differs, no more. A run is one
replicate; the series is `repeats` runs of one manifest under one identity, judged over the
mean score of each arm.

## The terms

| Term | Meaning |
| --- | --- |
| experiment | one puzzle seed, fixed arms, and ordered stages shared by all arms |
| experiment group | a named collection of related experiments; it has no verdict or run |
| stage | one builder prompt and optional build task requirements, identical across arms |
| run | one replicate of the experiment: rows in the store, and the artifact root `runs/experiments/<experiment_id>/<run_id>/` |
| series | the runs of one manifest under one identity (the two commits, the seed, the configuration of each arm), `repeats` of them, judged over the mean score of each arm |
| arm | one fixed system configuration; its workspace advances through the stages |
| execution | one `(run, stage, arm)` cycle: a fresh container pair, telemetry stream, workspace snapshot, and score |
| writer | one container of an arm: `system` or `environment`; each writes its records to stdout |
| record | one line of a writer's `records.jsonl`: the envelope of the contract, with an open payload |
| measurement | a record whose event is `measurement`: a name the catalog declares and a number |
| terminal | a record whose event is `terminal`: the final word of a writer; the last one counts |
| episode | one declarative prompt into Telos and the loop it causes |

## Experiment groups

A group is a named collection of related experiments. Group definitions live in
`experiments/groups/G001.yaml` and have `schema_version: 1`, `group_id`, `name`, and an
optional `description`. Each experiment may include one `group_id`. The group ID is
separate from the experiment's `E###` ID; it does not affect run IDs, artifact paths,
arms, decision rules, or verdicts. The runner requires the referenced group file
when it loads a manifest. The observer offers existing groups and a New group choice
on the creation form. A new group and its experiment are written before the start
request. The ledger can filter active or archived experiments by group.

The experiment manifest extension is optional so existing manifests remain valid.
This is the explicit schema decision for the extension: group definitions use schema
version 1; a manifest with `group_id` must declare `schema_version: 2`. Existing
manifests without a schema version remain the original shape.
Schema version 3 permits a stage to set `environment_variant`. A stage without it uses
the experiment's `environment.variant`. The runner checks each override against the one
resolved environment image's catalog before creating the run. Group membership works in
versions 2 and 3. The system and environment image versions stay fixed across stages.
The tracking store remains at schema version 6 because its run row already contains
the validated manifest. Historical run exports are left as written.

Telos knows none of experiment, run, arm, or episode. It takes a prompt with an opaque key.

## The commands

```
uv run telos-experiment register <kind> <name> <checkout> [--db tracking.db]
uv run telos-experiment build <name> <ref> [--counterpart <name>:<ref>] [--time-limit <s>] [--output-root runs] [--db tracking.db] [--control <id>]
uv run telos-experiment inventory [--db tracking.db]
uv run telos-experiment experiment experiments/<experiment_id>/manifest.yaml [--output-root runs] [--db tracking.db] [--control <id>]
uv run telos-experiment stop <run_id> [--arm <name>] [--db tracking.db]
```

`register` writes one `repositories` row through `inventory.py` as `terminal` and prints the
name: a kind (`system`, `environment`), a name (`[a-z0-9][a-z0-9._-]*`), and the path of a
git checkout on this computer, stored absolute. A path that is not the root of a git
repository, a name in use, or a bad name is refused, exit 2, nothing written.

`build` builds one commit of a registered repository and runs its conformance episode.
Without `--control` it writes a `build` row through `control.build` as `terminal` and acts on
it inline; with `--control <id>` the row exists, written by the observer, and the command
acts on it; an id the store does not hold is an error, exit 2. `--counterpart <name>:<ref>`
names the other kind to mount with; without it, the latest passed version of the contracts'
stub of the other kind (`stub-environment` for a system, `stub-system` for an environment),
and none is a refusal that says to build the stubs first. `--time-limit` is the bound of the
episode, 120 s by default. It prints the version id (and the counterpart's, when one was built
in the same request), then `passed` or `failed: <the first failed check>`; exit 0 when passed,
1 when not, 2 when refused before any build (no `Dockerfile` at the root of the tree, the
archive failed, an unknown name or ref). The bootstrap of a fresh store: `telos-contracts
stub-checkouts <dir>`, `register` both stubs, then `build stub-system HEAD --counterpart
stub-environment:HEAD`, one episode that judges both. The Python API is
`build_version(store, control_id, runtime=..., output_root=...)`.

`inventory` prints the repositories and, under each, its versions, newest first: the id, the
commit, `passed` or the first failed check, and when it was built.

`experiment` is the runner of the series: `repeats` runs of the manifest, in sequence.
Without `--control` it writes a `start` row in the store as `terminal` and acts on it for
the first run. With `--control <id>` the row exists, written by the observer, and the first
run acts on it; an id the store does not hold is an error, exit 2. Each later run writes its
own `start` row as `runner` and acts on it. A run whose status is `stopped` ends the series.
The command prints one line per run, the run id and the artifact root, then one line per
stage with each arm's mean score and `n`, and each contrast's difference of means and
verdict. Exit code 0 means every run's status is `completed`; 1 means any other status,
`failed` or `stopped`; 2 means the manifest did not validate: no container started, no run
row written, the `start` row acted with `refused`. The Python API is `run_series(manifest,
output_root, control_id=..., runtime=..., store=...)` for the series, `run_experiment(manifest,
output_root, control_id=..., run_id=..., runtime=..., store=...)` for one run;
`load_experiment(store, run_id)` reads a run back.

`stop` asks the runner of a run to stop: at experiment scope, or with `--arm <name>` for one
named arm. It
writes one `stop` row through `control.py` and prints the control id; it touches no process
and no container. A run the store does not hold, or one not `running`, is refused, exit 2. The
runner acts on the row at its next wake. See "The control plane".

## The manifest: `experiments/<experiment_id>/manifest.yaml`

`kind: experiment`. `experiment_id` is an identifier equal to the directory name. `card` has
`title`, `question`, `hypothesis`, `prediction`, `falsifier`, `tags` (may be empty),
`parent_question`, and `depends_on` (experiment IDs, or the word `none`). `stages` is a
nonempty ordered list of `{name, task, task_requirements, environment_variant?}`. Stage names are unique. `task`
is the builder instruction for every arm at that stage. `task_requirements` is the full
build-session specification, including output shape and completion criteria, or null. When
present, the harness appends it under `TASK REQUIREMENTS AND COMPLETION CRITERIA` to the
builder's submitted task and passes the same text to the review environment as
`STAGE_TASK_REQUIREMENTS`. The environment image must declare
`org.telos.task-requirements=1` to accept this value. The environment uses the requirements
in its judge prompt. The stage ends when grading completes; this field does not control
stage progression.
`initial_workspace` is null or a directory relative to the manifest within the experiment
definition. The runner copies that directory into the artifact root, then into each arm at
stage 1. `seed` is one integer. `variable` is `slot`, `configuration`, or `none` (see "The
variable"). `repeats` is a positive integer, the runs of the series. `environment` has
`repository`, `commit`, `variant`, `difficulty`, `controls`, and `grade_limit_s`, the bound of
the grade phase in seconds, a positive number shared by the arms (the system's own budget is
each arm's `limits.time_limit_s`; the harness waits `TERMINAL_GRACE_S`, 60 s, longer than
that budget for the system's terminal; neither bound reaches the other container). `controls` is the value chosen
for each control the environment's catalog declares, `{}` when it declares none: one choice
for the experiment, shared by the arms, and independent of the system's `controls` in each
arm, so that one agent tool and model can do the task and another can grade it. The harness
knows no key of it by name; the form offers the catalog's permitted values. `system` has
`repository` and `commit`.
A repository is a name registered with `telos-experiment register`; a commit is a full hash the
harness built with `telos-experiment build`. No manifest names an image or a login: the
harness hands the login files of this computer to every arm from its own table (see "The
logins"). `arms` maps each arm name to one configuration file of the system (`slots`,
`controls`, `model`, `start_state`, `limits`); the first arm is the control. `limits`
holds `confidence_threshold`, `time_limit_s`, and `spending_limit_usd`. `decision_rule` has
`metric` (`score`, the one number the harness compares), `supported_if_difference_at_least`,
and `not_supported_if_difference_at_most`; the first is greater than the second. No field has
a default.

**The variable.** `controls`, `model`, `start_state`, and `limits` are equal in every arm;
only `slots` may differ, and `variable` says how. `slot`: each arm other than the first
differs from the first in exactly one key of `slots`, the same key for each such arm; that
key is the variable, one component against another. `configuration`: each arm other than the
first differs from the first in at least one key of `slots`; the variable is the configuration
as a whole, the standard configuration against the all-null control. `none`: each arm other
than the first has the same `slots` as the first; two identical configurations, an A/A run,
which measures the noise of the instrument. A manifest with one arm has no contrast under any
kind. A manifest whose arms do not fit its `variable` starts no container and writes no row.

**The repeats.** A run is one replicate. `repeats` runs of the manifest under one identity
make the series; the runner runs them in sequence, and the series is judged over the mean
score of each arm (see "The series").

**Stage progression.** The runner starts one chain per arm. Arms run in parallel. Within
each arm, stages run in order, and only that arm's completed grade permits its next stage.
Each execution uses a fresh container pair, network, key, telemetry files, and grader.
Stage 1 copies the common initial workspace into each arm. Each later stage copies only
that arm's preceding workspace into a new directory. The preceding directory stays as
the raw record of that stage. If an arm fails, stops, or lacks a completed environment
grade, only that arm's later stages become `skipped`. Other arms continue.
The score and paired contrast belong to a stage. A multistage run has no aggregate verdict;
the series judges each stage on its own.

An environment image must explicitly declare support for non-null task requirements with
the Docker image label `org.telos.task-requirements=1`. The harness checks the label before
writing a run row, passes the requirements through `STAGE_TASK_REQUIREMENTS`, and records
the value in the container row. The environment must use the supplied text in its review
prompt. E005 needs a new built review image before it can run with these requirements.

**The resolution.** Before the run row exists, `resolve_versions` turns each pair into the
latest version row of that repository and commit that passed the judge, and checks that the
image with the row's tag is in Docker with the row's image id. Three refusals, each acted into
the `start` row as `refused`: a repository the store does not hold (or one registered as the
other kind); a pair with no passed row (the message names the latest row's first failed check,
or says to build it first); a passed row whose image id is not in Docker (the message says to
build again). The identity of the run pins, for the system and for the environment, the
repository, the version id, the commit, the tag, and the id of the image that ran. It also
names the model of the system's controls (`model_id`) and the environment's controls
(`environment_controls`, the dict from the manifest), so a reader sees what did the task and
what graded it from the store. The export carries the two version rows as `versions`.

## The sequence

The `start` row exists first, written by the client. The runner reads it, validates the
manifest, resolves the two pairs, and on a refusal acts the row with `refused` and stops. Else the run row (`kind` `experiment`) and one `planned` arm row per stage and arm
are written, the artifact root is made under its final name, and the `start` row is acted
with the run id and `started`. Then each arm runs its own stages in order, concurrently
with the other arms. Before each stage, the runner builds that arm's `ArmSpec` from the
manifest and the two tags (`arm_spec` in `experiment_manifest.py`) and calls `run_arm`. The
arm knows no experiment: it takes the spec, the two tags, the configuration, the environment
configuration, the task, the time limit, the logins to hand (read once per run from
`logins.present(Path.home())`; none for a conformance episode), and the probes (empty for an
experiment arm; the four probes of the standard for a conformance episode).

1. The arm row becomes `running`. Make
   `stages/<stage>/arms/<arm>/telemetry/system/`,
   `stages/<stage>/arms/<arm>/telemetry/environment/`, and
   `stages/<stage>/arms/<arm>/workspace/` in the artifact root.
   Then the wait, before anything exists: start the exit stream, one `docker events`
   subprocess filtered to the `die` event of the three container names (`exits` in
   `docker.py`); register the `inotify` watch on the store's WAL (`IN_MODIFY | IN_ATTRIB`).
   The wait (`wake.py`) is one `select` over the `inotify` descriptor, the exit stream, each
   container's stream once it started, and the deadline. The telemetry directories are the
   harness's own: no container mounts them.
2. `docker network create ep-<run>-<arm>`. Arms never share a network. Then `docker run -d`
   the holder, `holder-<run>-<arm>`, on that network: a container of the system image whose
   only process is `sleep infinity`, with no variable, no mount, and no login. It owns the
   network namespace of the arm. Both containers join it, so the stop of the system leaves
   the environment its network for the grade. `harness_log` gets `holder`. An exit of the
   holder before its removal is an exit the harness did not stop: the arm fails as step
   `exit`.
3. Write the two container rows, each with `logins`, the names of the logins to hand.
   `docker create` the system container, `system-<run>-<arm>`, with `--network
   container:<holder>`, `SYSTEM_CONFIG`, `ENVIRONMENT_URL=http://localhost:8000`, and one
   mount: the workspace. Nothing the harness owns enters it: no run, stage, arm, key, commit,
   or telemetry directory. The arm key `<run_id>-s<stage>-<arm>` stays in the arm row.
4. Hand the logins: for each login of the spec, stage its one file in a temporary directory
   named as its target directory and `docker cp` that directory's contents into the created
   container at `/home/agent/<directory>` (the copy creates the directory); `harness_log`
   gets `login_handed` with the container, the name, and the target, never the content. A
   copy that fails is the failure of the step `logins`.
5. `docker start` the system container. Its startup script writes the read-only
   configuration file and starts the system with a clear environment. Then start its stream:
   one `docker logs --follow` subprocess (`records` in `docker.py`), whose stdout is the
   container's stdout from its first line; each whole line is appended, as read, to
   `telemetry/system/records.jsonl` of the arm's root (`RecordStream` in `stream.py`). The
   stream joins the wait.
6. `docker create` the environment container, `env-<run>-<arm>`, with `--network
   container:<holder>`, `ENV_CONFIG` (variant, seed, difficulty, controls), and one mount: the
   arm's workspace, the same host directory the system container mounts, read-only
   (`-v <host>:/workspace:ro`). The environment sees what the system writes as it
   is written and can change nothing in it; the flag is a constant of the harness, the same
   for every environment, so the container row records the mount as host to target and no
   flag. Hand it the same logins the same way (a test environment may run an agent of its
   own). Then `docker start` it, and start its stream into
   `telemetry/environment/records.jsonl` the same way.
7. Wait until the first record of each is `ready`: the environment, then the system
   (`start_environment`, `start_system`), 30 s at most
   each. The wait is `wait_for` in `arm.py`, the same for every wait of the arm. At each wake
   it runs four checks in this order: the store for an unacted `stop` row of the run; the new
   lines of each stream, each fed to `store.ingest.record` the moment it is read, a problem
   being one failure of the arm (the live ingest); the condition, here a first line
   fed, which fails the step at once when it is not `ready`; the exit stream, an exit ending
   the arm at once as step `exit` with the name and the code; the deadline. Then it sleeps
   in the kernel wait until a container writes a line, a container dies, a control row lands,
   or the deadline passes. A stream that ended is left out of the wait. `harness_log` gets `ready` per container.
   Then each probe of the spec, by `docker exec` in the container it names: the stdout of a
   command, or the status of one HTTP call; `harness_log` gets `probe` with the name, the
   writer, the container, and the output. An experiment arm has none.
8. `docker exec` a `POST /interface/submissions` with `{contract_version, task}` into the
   system container, at `http://localhost:8090`. No port is published. It is the one call;
   the harness asks the system nothing after it. `harness_log` gets `submit` with the
   status and the receipt as JSON, then `submitted` with the submission id.
9. The same wait, until the system's `terminal` record is fed, or until the deadline:
    `time_limit_s`, the system's own budget, plus `TERMINAL_GRACE_S`. The system ends its own
    work at its budget and writes its terminal; the grace is for that terminal to arrive, so
    the normal ending of an arm is the system's own, and the deadline is for a system that
    does not end. The system's terminal is the end of its work, the first of the two events
    that end an arm:
    `harness_log` gets `terminal` with the writer and the `seq`. A stop row ends the wait:
    `harness_log` gets `stop_requested` with the control ids and the widest scope. The
    environment's terminals are not an end here; a puzzle writes one after each graded
    request, and every terminal's `seq` is kept as the writer's last.
10. `docker stop` the system, whatever ended its phase, then read its stream to its end (the
    follow ends with the container) and feed the lines; `harness_log` gets `drained` with the
    count, then `stopped` with the exit code. Then `docker cp` its data directory,
    `/var/lib/system`, out of the stopped container into `data/` of the arm's root;
    `harness_log` gets `data_copied`, or `no_data` when the system kept none, which is no
    failure. Nothing the system does after this can reach the grade. A container that had
    died is not stopped; its row says so.
11. The grade phase, when the environment is running: `harness_log` gets `grade_requested`
    with the container and the `seq` of the environment's last terminal so far (or null),
    then `docker kill --signal=USR1` the environment. The same wait, until the environment's
    first terminal with a greater `seq` is fed, the second event: `harness_log` gets `graded`
    with the `seq`. The bound is `grade_limit_s`, the grader's own; a grade that does not
    come is the failure of the step `grade`. A stop row the arm already holds does not end
    the grade; a new one does. The system's late `die` event on the stream is recorded, not a
    failure: the harness stopped it. The environment's death fails the arm as step `exit`.
    An environment that died before is not signalled. The grade runs after every ending of
    the system's phase: a completed, a stopped, a timed-out, or a dead system is graded on
    what it did.
12. `docker stop` the environment (it writes one more terminal, what it knew, for a grade cut
    short), read its stream to its end and feed the lines, `drained` and `stopped` as for the
    system. Keep the stderr of each container as `system.log` and `environment.log`;
    `docker rm` both, then the holder; `docker network rm` the network. The container rows get the exit codes
    from the exit stream, for a container the harness stopped too; the harness's own stop
    raises the `die` event with the code.
13. The score of the arm is the `score` of the environment's last terminal in the store; no
    terminal is a failure. The arm row gets its status, its score, and its failures. When a
    stop ended a phase, each stop row is acted with the arm's name and `stopped`, and
    `harness_log` gets `stopped` with the scope before `arm_end`.

The two durations of an arm are in `harness_log`, not in a column: the system's work is
`submitted` to `terminal` (or to the row that ended the phase: `stop_requested`, `exit`, or
the `deadline` failure); the grade is `grade_requested` to `graded` (or to the row that ended
it). The observer's run view shows both at the head of each arm.

Then the summary and the verdict from the arm rows, the run row's status, the last check of
the `controls` rows, and the export. The harness never mounts the Docker socket, a credential,
or a home directory into a container. Each step of the harness is one row of `harness_log`.

## The logins

The harness knows two agent tools and where each keeps its login on this computer, the way it
knows Docker; it knows no system. The table is `src/telos_experiments/logins.py`:

| Login | On this computer | In the container |
| --- | --- | --- |
| `codex` | `~/.codex/auth.json` | `/home/agent/.codex/auth.json` |
| `claude` | `~/.claude/.credentials.json` | `/home/agent/.claude/.credentials.json` |

`present(Path.home())` is read once per run: the logins whose file exists here, in table order.
Each is handed to both containers of every arm between `docker create` and `docker start`,
one `docker cp` of a staged directory per login, so no image needs the directories. The home
`/home/agent` is fixed by the contract (`telos_contracts.judge.AGENT_HOME`); the user that runs
the agent tool has it, and the startup script may `chown` the files. No other file of the two
directories is read. The store records the names: `containers.logins` on both rows and one
`login_handed` row per login per container; never the content. A login absent here is not
handed and is not a refusal: the harness does not know which provider an arm uses; a run that
needed it fails inside the container, and the record shows what was handed. The conformance
episode hands none. The provider and the model of an experiment are the controls
`agent_harness` and `model_id`, the same in every arm. There is no API key and no key variable.

## The build and the conformance episode

`build_version` in `build.py` is the process of one `build` row, hosted by `telos-experiment
build`. In this order: the request row and the repository row; a version id, `ver-<UTC
time>-<8 hex>`; the tree of the commit by `git archive` into a temporary directory, never the
working tree, and the tree of the counterpart when it has no passed version; a tree with no
`Dockerfile` at its root is refused before any build, the row acted `{"refused": ...}`, no
version row. Then `docker build -t <name>:<commit> --build-context contracts=<dir>
--build-context codex=<install> <tree>` with no build argument, where `<dir>` is
`telos_contracts.judge.build_context()`, a copy of the contracts package this harness has
installed, and `<install>` is `codex_context()`, the install directory of the codex on this
host's PATH (left out when the host has none); the harness reads nothing in the Dockerfile.
Then `docker run --rm <tag> catalog`, judged by the contracts' `judge_catalog`
(`catalog.py`). Then the views, for a system and an environment alike: `docker run --rm <tag>
view <name>` for each view the catalog declares, each reply written whole to
`runs/conformance/<version id>/views/<name>.html`, in git beside the version's conformance run,
so an old run opens with the views of its own version. The harness's own check `views` follows
`catalog-kind`: it passes when every declared view printed a document (a catalog that declares
none passes it), and it
fails naming each view that printed nothing or exited non-zero, with no file for that view. A
failed view leaves the image built, so the episode still runs, and the version does not pass.
Then, when the image and its catalog passed, one **conformance episode**: a run
of `kind` `conformance` whose `experiment_id` is the version id, with one arm named
`conformance`, under `runs/conformance/<version id>/<run id>/`, in git like any run. Its
manifest, written there, is `kind: conformance` with the catalog's example configuration
(`null_form` in every slot, the first value of each control, `limits.time_limit_s` the
request's bound), the two pairs, a fixed card and task. The arm is `run_arm` on an `ArmSpec`
with the two tags, no login (`logins=()`), and the four probes of the standard, run by
`docker exec` after both containers are ready and before the submission: the owner and mode
of `/etc/system/config.json` (`stat -c '%U %a'`) and the status of `GET /control/` from the
system container, the owner of `/home/agent` (`stat -c '%U'`) in each container, and the
options of the mount at `/workspace` in the environment container (`awk` over
`/proc/mounts`); the evidence of a kind carries the `agent_home` probe of the container of
that kind, and `workspace_mount` from the environment container. The two
paths come from `telos_contracts.judge` (`CONFIG_PATH`, `AGENT_HOME`). The system under test is mounted with an environment in the same namespace; an
environment under test with a system that calls it once.

After the episode the process writes `conformance.evidence.json` in the run's artifact root
from the arm row (`status`, `failures`, `ended_within_limit`: no `deadline` step), the
`harness_log` rows `submit` and `probe`, the two `records.jsonl` files as written, the catalog,
the bound, and the contract version; validates it as `conformance_evidence`; and calls the
contracts' `judge_episode`. The version row's `checks` are `judge_catalog`'s list, then `views`,
then `judge_episode`'s; `passed` is true when the episode ran and every check
passed. A counterpart
built in the same request is judged over the same evidence with the kind swapped: two version
rows, one `conformance_run_id`, the request acted with both ids. `telos-contracts judge <kind>
<file>` gives the same verdict from the terminal. When the build or the catalog failed, the
row holds the checks that ran, the log, and `passed` false, with no run. The ledger of the
observer lists runs of kind `experiment` only; the run view shows a conformance run (B20.5).

## The control plane

The commands a person gives a run are rows of the `controls` table. The client, the terminal
command or the observer, writes a row through `control.py` and never touches a process or
Docker. The runner, the process that owns the run, acts on the rows in these places and in no
other:

1. At the start: the `start` row gets `run_id`, `acted_at`, and `started` right after the
   run row exists; or `refused` with the message when validation refuses the run.
2. At each wake of an arm: the first of the four checks, before any file or Docker read, is
   the store for unacted `stop` rows that target this arm or the whole experiment. One ends the phase in
   progress: the system's phase, after which the system is stopped and the grade still runs
   under `grade_limit_s`; or the grade, at once. The environment is stopped after the grade,
   each container drained after its stop. The arm is `stopped` with its score. A targeted
   arm row gets `acted_at` and the stopped stage. The experiment row is acted once after
   all arm chains have ended. The widest scope wins when several rows wait. The stop check is
   first, so a stop wins over an end that lands in the same wake.
3. Before each stage: an experiment stop prevents all chains from starting another stage.
   A targeted arm stop prevents only that arm from starting another stage. Its later rows
   become `skipped`; the other arms continue.
4. At the end: an experiment stop that ended a chain is acted with `{"arm": null,
   "status": "stopped"}`. A stop that arrived after its target finished is acted with
   `{"nothing": "the run had ended"}`.

The wake is the kernel wait of the arm: the runner sleeps until a container writes a line, a
container dies, the store's WAL changes, or the deadline passes. A control row is a write to
the WAL, and `Controls.request` rings after its insert (`store.ring()`, a touch of the WAL's
modification time) so that the runner wakes once the row is visible; that is the doorbell. The
check is one query. A stop at arm scope stops only that arm. A stop at experiment scope
stops every active arm and starts no further stage. The agent process inside
the Telos container dies with the container, so the model acts on nothing after the stop. An
unacted stop row next to a run still `running` is what a dead runner looks like: a record a
reader can see.

## The statuses

**Arm:** `planned`, `running`, `completed`, `stopped`, `failed`. Each phase of an arm has four
endings, and the checks of the wait tell them apart. `completed` when the system's terminal
was read before the deadline (`time_limit_s` plus the grace), the grade came before
`grade_limit_s`, both containers ran
until the harness stopped them, and no check failed. `stopped` when a stop row ended a phase,
at either scope. `failed` for everything else, with the reason in the arm's `failures`: a
bound passed (step `deadline` or `grade`), a container died (step `exit`, the name and the
code), a bad line, no terminal from the environment, or an environment's last terminal with
status `failed` (step `grade`): the environment could not make its grade, for example its
judge could not reach its model, so the arm has no measurement. A system terminal with status
`failed` is a result, not a failure of the arm. The death of a container the harness did
not stop ends the phase at once. The score is the environment's last terminal whenever there
is one, for every status.

**Run:** `running`, `completed`, `stopped`, `failed`. `stopped` when a stop at experiment
scope was acted on. Else `failed` when any arm is `failed` or the harness itself had a
failure. Else `completed`. In a multistage run, later `skipped` rows after a failed or
stopped arm make the run `failed` unless an experiment stop made it `stopped`. A one-stage
run with a stopped arm and the rest completed is `completed`; its verdict is `invalid`,
since a contrast needs two completed arms.

## The store: `tracking.db`

One SQLite file, journal mode WAL, at the path of `--db` or `observer.yaml` `tracking_db`;
the default is `tracking.db` in the current directory. It is in git; its `-wal` and `-shm`
files are not. `TrackingStore(path)` in `src/telos_experiments/tracking/` owns it, in five groups: `store.runs` writes and reads the
harness's own rows, `store.ingest.record` writes one line of a container's stdout into the three
generic tables the moment the arm reads it, `store.query` reads them, `store.controls` holds
the commands a person gives (`request`, `act`, `unacted`, `rows`), and `store.inventory` holds
the registered repositories and the built versions (`register`, `repository`, `repositories`,
`version`, `versions`, `latest`, `latest_passed`, `by_image_id`).
`tracking/migrations/0001.sql` makes the first seven tables, `0002.sql` the eighth,
`0003.sql` drops `arms.last_state`, `0004.sql` adds inventory, `0005.sql` records handed
logins, and `0006.sql` makes stage part of every execution row. `PRAGMA user_version`
holds version 6. Opening an earlier store discards its old run ledger at the stage
cutover while keeping inventory. A store at a higher
version than `TRACKING_SCHEMA_VERSION` raises `UnknownSchemaVersion`. A schema change needs a
version decision. Every row reads back as a typed row of `tracking/records.py`.
The `task_requirements` cutover changes the manifest shape and prompt assembly, not the
tracking table shape; tracking schema version 6 remains the current version.

`ingest.record` validates the line, checks that its `seq` is one more than the last stored
`seq` of that writer (0 for the first: a gap is a line taken from the stream, a repeat one
added), that a first record is `ready`, that no second `ready` follows, and that a
measurement's name is one the writer's catalog declares; it writes the `records` row and its
index row and returns the problem or `None`. The line names no run or arm; the caller files it
under them. A line that does not validate is not stored; every other line
is, problem or not, so the store holds every well-formed line the writer wrote.

The doorbell. A runner waits on the store's WAL file, `tracking.db-wal`, with `inotify`
(`store.wal_path`). SQLite raises the file event when the client's write returns, a moment
before other connections can see the row. So `Controls.request` calls `store.ring()` after its
insert: `os.utime` on the WAL, which raises a second event once the row is visible. The ring
carries no information; the row is the message.

| Table | One row is |
| --- | --- |
| `runs` | one run: `id`, `experiment_id` (for a conformance run, the version id its build made), `kind` (`experiment`, `conformance`), `status` (`running`, `completed`, `stopped`, `failed`), `verdict`, the times, `artifact_root`, `source_manifest_path`, `manifest` (JSON), `identity` (JSON: the repositories, the version ids, the commits, the images and their ids, the contract version, the model, the environment's controls, the seed, the configuration hashes), `summary` (JSON), `failures` (JSON), `schema_version` |
| `arms` | one stage execution: `run_id`, `stage`, `name`, `position` (0 is the control), `key`, `status` (`planned`, `running`, `completed`, `stopped`, `failed`), `score`, `configuration` (JSON), `configuration_hash`, the times, `failures` (JSON) |
| `containers` | one container: `run_id`, `stage`, `arm`, `writer`, `name`, `image`, `image_id`, `network`, `variables` (JSON), `mounts` (JSON), `exit_code`, `stopped_by_harness`, `logins` (JSON: the names of the logins handed, never their content) |
| `harness_log` | one step of the harness: `run_id`, `stage`, `arm` (null for the run), `seq`, `time`, `event`, `details` (JSON) |
| `records` | one line of a `records.jsonl`: `run_id`, `stage`, `arm`, `writer`, `seq`, `time`, `event`, `payload` (JSON, as is) |
| `measurements` | one `measurement` record: `run_id`, `stage`, `arm`, `writer`, `name`, `value`, `of`, `seq`, `time` |
| `terminals` | one `terminal` record: `run_id`, `stage`, `arm`, `writer`, `seq`, `time`, `status`, `completed`, `score`, `detail` (JSON) |
| `controls` | one command a person gave (an acted arm stop records its stage): `id` (`ctl-<UTC time>-<8 hex>`), `command` (`start`, `stop`, `build`), `scope` (`experiment`, `arm`; null otherwise), `experiment_id` (null for `build`), `manifest_path` (for `start`), `run_id` (for `stop` the target; for `start` null until the run row exists), `arm` (the named target of an arm stop; null for experiment scope), `repository`, `commit`, `counterpart_repository`, `counterpart_commit`, `time_limit_s` (for `build`; null otherwise), `requested_by` (`terminal`, `observer`), `requested_at`, `acted_at` (null means unacted), `outcome` (JSON, written by the process that acted) |
| `repositories` | one registered checkout: `name` (the key and the image name, `[a-z0-9][a-z0-9._-]*`), `kind` (`system`, `environment`), `checkout` (an absolute path, the root of a git repository on this computer), `registered_by`, `registered_at` |
| `versions` | one build attempt: `id` (`ver-<UTC time>-<8 hex>`), `repository`, `commit` (the full hash), `tag` (`<repository>:<commit>`), `image_id` (null when the build failed), `catalog` (JSON; null when not read), `passed`, `checks` (JSON: the judge's lists, `[name, passed, detail]`), `log`, `contract_version`, `control_id`, `counterpart` (the counterpart's version id), `conformance_run_id` (both null when no episode ran), `built_at`. Append-only; a retry is a new row |

`records` is the complete stream. `measurements` and `terminals` are its index. The harness
reads `status`, `completed`, and `score` and no other field inside any payload. A new
repository adds rows, never columns. Commits are not a table: git is the record of them, and
`checkout.py` reads a checkout when a page renders or a request resolves a ref.

A `controls` row is written once by a client through `control.py` (`start`, `stop`, `build`)
and updated once by the process that acts on it, with `acted_at` and one outcome. The runner's
five: `{"status": "started"}`, `{"refused": "<message>"}`, `{"arm": "<name>", "status":
"stopped"}`, `{"nothing": "no arm in progress"}`, `{"nothing": "the run had ended"}`. The build
process's three: `{"refused": "<message>"}` before any build (no `Dockerfile` at the root, the
archive failed), with no version row; `{"version": "<id>", "passed": false}` when the build,
the catalog, the episode, or a check failed; `{"version": "<id>", "passed": true}`; the last
two with `"counterpart_version": "<id>"` when the counterpart was built in the same request.
Nothing deletes a row. `control.build(store, name, ref, requested_by, counterpart=None,
time_limit_s=None)` resolves the ref to a full hash in the checkout now, takes the counterpart
as `<name>:<ref>` or the latest passed version of the contracts' stub of the other kind
(`stub-environment` for a system, `stub-system` for an environment; none is a refusal that
says to build the stubs first), and refuses an unknown repository, a ref the checkout does not
hold, or a build of the same pair still unacted. `inventory.register(store, kind, name,
checkout, requested_by)` is synchronous: a kind, a name, and a path, written at once; it
refuses a path that is not the root of a git repository and a name in use.

The export of a run carries its rows from every table but `repositories`, and `versions`: the
two rows its identity names, and, for a conformance run, the row whose `conformance_run_id`
names it. A refused `start` row names no run and is in no export; a `build` row belongs to no
run and enters no export.

## The artifact root: `runs/experiments/<experiment_id>/<run_id>/`

The `run_id` is `run-<UTC time>-<8 hex>`. The directory is made under its final name at the
start; the run row's `status` is the in-progress marker. It holds what the containers wrote:
for each stage and arm, `stages/<stage>/arms/<arm>/telemetry/system/records.jsonl` and
`stages/<stage>/arms/<arm>/telemetry/environment/records.jsonl`, each container's stdout as
the harness read it; `stages/<stage>/arms/<arm>/workspace/`; `stages/<stage>/arms/<arm>/data/`,
the system's data directory `/var/lib/system` copied out of the stopped container when it
exists; and the two logs `stages/<stage>/arms/<arm>/system.log` and
`stages/<stage>/arms/<arm>/environment.log`, each container's stderr. The root also holds a copy of
`initial_workspace` when the definition names one. At the end the harness writes
`run.export.json`: every row of the run from every table, in one document, by `export_run`.
Git holds the root. Nothing in the harness reads the export back. The store holds what the
harness knows; the directory holds what the containers wrote. If a row and a file disagree, the
file is the evidence and the row is the bug. No check compares them. A conformance run has the
same shape under `runs/conformance/<version id>/<run id>/`, with one arm `conformance`, its
`manifest.yaml`, and `conformance.evidence.json` next to the export.

Local run artifacts under `runs/` and local tracking databases at `tracking.db` are ignored by
`.gitignore` in this repository. Keep large run archives outside this repository or in your own
experiment data store.

## The summary and the verdict

New run summaries have `summary_schema_version: 3`. Older saved summaries have no
summary version and keep their original first-contrast verdict. In version 3,
`runs.summary.stages[]` has one entry per stage with `stage`, `name`,
`independent_variable` (`kind`, `slot`, and `by_arm`: for `slot` the key and the form of
each arm; for `configuration` no key and the configuration hash of each arm; for `none`
nothing), `contrasts`, `winning_arm`, `verdict`, and `decision_rule`. A contrast is one arm
against the first:
`arm`, `difference` (the score, this arm minus the first, rounded to four decimals), and
`verdict`: `invalid` when either arm has a harness status other than `completed` or has no
score; otherwise `supported` when the difference is at least the first threshold,
`not_supported` when it is at most the second, `inconclusive` between. The thresholds are
inclusive. A system terminal with status `failed` next to an environment score is a valid arm.
The highest-scoring completed non-control arm is the `winning_arm`. Ties keep
manifest order. Its contrast sets the stage verdict when every planned arm has
completed with a score; otherwise the stage verdict is `invalid`. A stage with
one arm has no winner or verdict. The run's `verdict` is its only stage's verdict;
it is null for a multistage run or one arm. The run's `status` is
as "The statuses" says. The harness records nothing from the answer key in its own columns;
the answer key is inside the environment's terminal `detail`, stored as is.

For a multi-arm experiment, the card's question, prediction, and falsifier should
describe the best non-control arm's difference from control. The winner records the
best observed score in this run, even when that difference is inconclusive or not
supported by the configured thresholds.

## The series

The series is the judgment over the repeats, computed from the arm rows whenever it is read;
no row holds it. `series(manifest, runs)` takes the runs of one experiment under one
identity, the two commits, the seed, and the configuration hash of each arm, and gives per
stage, per arm, `n` (the completed arm rows with a score), `scores`, `mean`, `min`, and `max`,
and per non-control arm a contrast: `difference`, this arm's mean minus the first's, rounded
to four decimals, and `verdict`: `incomplete` while either arm has fewer than `repeats`
scores; else the decision rule on the difference of means, `supported`, `not_supported`, or
`inconclusive`, with the thresholds inclusive. A stage with one arm has no contrast. The
series `verdict` is its only stage's first contrast's verdict; null for a multistage series.
`series_of(store, experiment_id, run_id)` groups the store's runs of the experiment by
identity and judges the group of the run. A run of another identity, another commit, seed,
or configuration, is another series. A single-run verdict is read against the noise of the
instrument; the series verdict is the one the ledger shows when the manifest repeats.

## Decisions the agent made

1. The metric is `score`, the one number the harness compares: the environment's last terminal.
   Every other number is a measurement the harness does not know by name.
2. `contrasts` is a list in manifest order; a sorted map would lose the order.
3. An arm name is an identifier (a letter or digit, then letters, digits, `_`, `.`, `-`). It is
   a part of the container names and of a path.
4. A harness error inside one arm is one `failures` line of the run with the arm; the next arm
   starts; the run status is `failed`. A failed arm makes the run `failed` too, as the owner
   decided on 2026-09-18.
5. Ruff skips `runs/`, because each old run holds a source snapshot with its own `pyproject.toml`.
6. Every `docker` call goes through `DockerRuntime` in `docker.py`. The tests inject a stub
   runtime that records the calls and plays the replies. No real container runs in the tests.
7. The manifest names no login and no key. The login files come from the fixed table of
   `logins.py`, read from the home of the harness process, so a manifest is the whole input
   of a run on any computer that holds the same logins.
8. The version row joins a commit to an image. When a stage provides task requirements,
   the harness also checks the environment image label
   `org.telos.task-requirements=1` before creating a run.
9. The front port `8090`, the configuration path `/etc/system/config.json`, and the agent home
   `/home/agent` are fixed by the contract. The harness reads the two paths from
   `telos_contracts.judge` and copies none of them.
10. A record that does not validate is one problem and is not stored; the valid lines of the
    same file are. The store holds every line the writer wrote well.
11. The `records`, `measurements`, and `terminals` tables have an index, not a primary key, on
    `seq`, so a file with a repeated `seq` is stored in full and reported as a problem.
12. The identity carries the two image ids. `environment_version` left it: the image id is
    exact, and the catalog of the image carries the version.
13. The receipt and the results are not stored as files. The harness log carries the
    submission id, and the identity checks on the key run in memory.
14. The Phase 0 runner keeps `artifacts.py`, `results.py`, and the `ArtifactStore` protocol;
    they are its file store, next to it. The experiment kind imports none of them.
15. The `start` row is acted with `refused` on every exception before the run row, the run
    id that exists included, so that the row always says why no run row followed.
16. A stop at experiment scope acted between arms, with no arm in progress, gets the
    `stopped` outcome with `arm` null: it ended the run, so `nothing` would be false.
17. `StopRequested` is an exception inside the arm, so that every wait of the arm leaves by
    one path; it is not a failure of the arm. One `wait_for` serves the `ready` waits and the
    wait for the system's terminal; the condition, the deadline, and the message differ.
18. The stub's `on_submit` runs once per run, inside the submission `POST` before the reply,
    so that the stop row is in the store when the runner enters its first wait after the
    submission, and a two-arm test stops one arm and lets the next run to its end. `on_stop`
    runs once, at the first `docker stop` of the run: the moment a stop arrives after an
    arm's loop has ended, so that the check between arms and the sweep at the end are on
    the real path. The stub writes its files inside the harness's own calls, so the wake is
    proven by tests with a second process: `tests/test_wake.py` and the stub mode
    `late-terminal`, whose terminal comes from a shell subprocess.
19. After the last arm, only a stop acted during an arm makes the run `stopped`. A row that
    arrived after the arm's loop ended did not stop anything: it gets "the run had ended",
    and the run status comes from the arms.
20. The harness runs on Linux. The file watch is `inotify`, reached by `ctypes` in `wake.py`,
    about forty lines and no package. A wait on another kernel is out of scope.
21. The wake is for latency; the checks are for correctness. The runner never asks which
    source woke it: every wake runs the same four checks, each one cheap and idempotent, so
    a wake that fires late, twice, or for nothing costs one round of checks.
22. A line that validates but breaks a rule (`seq`, the key, a second `ready`) is stored and
    is a problem; a line that does not validate is a problem and is not stored. The arm goes
    on waiting after a problem: the stream stays whole in the store, and the system's
    terminal is still seen. The arm is `failed` either way.
23. After the harness's own `docker stop`, the arm waits up to 5 s on the exit stream for the
    container's `die` event, so the container row carries the code. `docker stop` returns
    after the exit, so the event is normally there at once. A `die` event that lands later,
    during the grade, is recorded and is not a failure: `ArmRun.containers` says the harness
    stopped it (B24).
24. The grade is the environment's first terminal with a `seq` greater than the last one
    before the signal, read from the `seq` every record carries; no marker in the payload and
    no second event name. A terminal fed after the grade wait ended, at the drain, is not
    logged `graded`: the wait is closed, so the observer's grade duration ends at the row
    that ended it (B24).
25. The stop of the system comes before the grade signal, in every ending. The event wait stopped the
    environment first so that its stop wrote the score; the score is now the grade, so the
    order is the grade's: the system's phase closed, then the grade of finished work (B24).
