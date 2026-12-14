"""One arm: one system container and one environment sidecar, one prompt, one score.

The arm knows no experiment. It takes an `ArmSpec`: the two image tags, the configuration,
the environment configuration, the task, the two bounds, the logins to hand, the measurement
names each catalog declares, and the probes. An experiment arm and a conformance episode are
the same code with different inputs. The harness starts the holder of the arm's network
namespace, creates each container in that namespace, copies each login into its agent home,
starts it, reads its stdout, waits for the `ready` record of each, runs each probe by `docker
exec`, and sends the prompt into the system by `docker exec`. The arm's workspace is one host
directory, mounted read-write into the system container and read-only into the environment
container, both at `/workspace`, from the start of the arm: an environment that grades code
reads there what the system wrote and can change nothing in it. The mount is the same for
every environment.

A container is told nothing the harness owns: no run, no stage, no arm, no key, no commit, no
telemetry directory. The system gets `SYSTEM_CONFIG` and `ENVIRONMENT_URL`; the environment gets
`ENV_CONFIG`, and `STAGE_TASK_REQUIREMENTS` when the stage has them. Each writes its records
to stdout, and the harness reads that stdout with one `docker logs --follow` per container:
the adapter. Each whole line goes, as read, into `telemetry/<writer>/records.jsonl` of the
arm's artifact root and into the store under the run, the stage, the arm, and the writer.

The end of an arm is two events, and the arm has two phases. The system's phase ends with the
system's `terminal` record, a stop row, the system's death, or the deadline: `time_limit_s`,
the system's own budget, plus the grace the harness allows for its terminal. Then the
harness stops the system container, reads its stdout to the end, keeps its stderr, and copies
its data directory, `/var/lib/system`, into `data/` of the arm's root when it exists. Then the
grade phase: the harness sends the environment's process the grade signal (`SIGUSR1`) and waits
for the environment's first `terminal` after it, the grade, under `grade_limit_s`; a stop row
or the environment's death ends the grade too. Then the harness stops the environment, reads its
stdout to the end, and removes both containers, the holder, and the network. The grade runs
after every ending of the system's phase while the environment is alive, so a stopped or
timed-out system is graded on what it did.

The holder is a container of the system image whose only process is `sleep`. It owns the
network namespace that the system and the environment share, so the stop of the system
leaves the environment its network: a grader that calls its model provider during the grade
reaches it. The holder runs from before the system until after the environment is removed.
The holder's name is the DNS identity of the shared namespace, so it, the network, and the
two containers are named from one random token: no Docker name carries the run, the stage,
or the arm. The `containers` table maps each name to its execution and writer.

Each wait is the one kernel wait (`wake.py`) on the two containers' streams, the store's WAL,
the exit stream of the two containers, and the deadline. At each wake it runs the same four
checks in the same order: an unacted `stop` row the arm does not hold yet; the new lines of
each stream, each one a row of the store the moment it is read; the exit stream, where
the death of a container the harness did not stop fails the arm; the deadline. The harness
knows nothing about the system, reads only `event` and `seq` of a record's envelope, and never
reads inside the configuration. The score of the arm is the score of the environment's last
terminal record.
"""

import json
import tempfile
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from jsonschema import ValidationError as SchemaError
from telos_contracts import CONTRACT_VERSION, validate

from .docker import DockerError, DockerRuntime, ExitStream, Mount
from .logins import Login
from .stream import RECORD_FILE
from .tracking import ControlRow, TrackingStore
from .wake import WAL_MASK, Inotify, Wake

FRONT = "http://localhost:8090"
ENVIRONMENT_URL = "http://localhost:8000"
DATA_DIR = "/var/lib/system"  # the system's data directory, named by the contract
DATA_COPY = "data"  # where it lands in the arm's artifact root
READY_TIMEOUT_S = 30.0
DRAIN_TIMEOUT_S = 30.0  # after a stop, how long the rest of a stream may take to arrive
# The system's own budget, `limits.time_limit_s`, ends its work: it stops its agent and writes
# its terminal. The harness waits this much longer for that terminal, so the normal ending of
# an arm is the system's own terminal, and the harness's deadline is for a system that does
# not end.
TERMINAL_GRACE_S = 60.0
# Docker's own grace after SIGTERM, for a process that ignores it. No record depends on it.
STOP_TIMEOUT_S = 10
EXIT_WAIT_S = 5.0  # after the harness's own stop, how long to wait for the exit on the stream
GRADE_SIGNAL = "USR1"
WRITERS = ("system", "environment")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class StepFailure(Exception):
    """One step of the arm failed. The arm goes on to the steps that still apply."""

    def __init__(self, step: str, message: str) -> None:
        super().__init__(f"{step}: {message}")
        self.step = step
        self.message = message


class StopRequested(Exception):
    """A person asked for a stop. The arm leaves its loop; the stop rows are on `ArmRun`."""


def widest_scope(rows: list[ControlRow]) -> str:
    """The scope that wins when several stop rows wait: `experiment` over `arm`."""
    return "experiment" if any(row.scope == "experiment" for row in rows) else "arm"


@dataclass(frozen=True)
class Probe:
    """One check the arm runs by `docker exec` after both containers are ready and before the
    submission. `writer` names the container. `kind` is `exec`, the stdout of `args`, or
    `http`, the status of `args[0] args[1]` by `exec_http`. The output is a `harness_log` row
    `probe`. Empty for an experiment arm; the two isolation rules of the standard for a
    conformance episode."""

    name: str
    writer: str
    args: tuple[str, ...]
    kind: str = "exec"


@dataclass(frozen=True)
class ArmSpec:
    """What one arm mounts and runs. The runner builds one per arm from the manifest and the
    two version rows; the build process builds one for the conformance episode. `time_limit_s`
    is the system's own budget, the value its configuration carries; the harness waits
    `TERMINAL_GRACE_S` longer for its terminal. `grade_limit_s` bounds the grade phase.
    Neither bound reaches the other container.
    `logins` are the login files of this computer to copy into both containers before their
    start; the conformance episode passes none. `declared` maps each writer to the measurement
    names its catalog declares: a measurement of another name is a failure of the arm."""

    system_image: str
    environment_image: str
    configuration: dict
    environment_config: dict
    task: str
    time_limit_s: float
    grade_limit_s: float
    logins: tuple[Login, ...]
    declared: dict[str, frozenset[str]]
    probes: tuple[Probe, ...] = ()
    task_requirements: str | None = None


@dataclass
class ArmRun:
    """The state of one arm while it runs."""

    runtime: DockerRuntime
    spec: ArmSpec
    arm: str
    run_id: str
    root: Path  # the arm's directory in the artifact root
    store: TrackingStore
    stage: int = 1
    failures: list = field(default_factory=list)
    containers: dict = field(default_factory=dict)  # name -> stopped by the harness
    network: str | None = None
    submission_id: str | None = None
    stop_rows: list = field(default_factory=list)  # the unacted stop rows that ended the arm
    streams: dict = field(default_factory=dict)  # writer -> the RecordStream of its stdout
    first_event: dict = field(default_factory=dict)  # writer -> the event of its first line
    ended: bool = False  # the system's terminal was fed to the store
    terminal_seq: dict = field(default_factory=dict)  # writer -> the seq of its last terminal
    grade_requested: bool = False  # the grade signal was sent
    grade_seq_before: int | None = None  # the environment's last terminal seq at the signal
    graded: bool = False  # the environment's terminal after the signal was fed to the store
    grade_closed: bool = False  # the grade wait ended, by the grade or without it
    exit_codes: dict = field(default_factory=dict)  # name -> code, from the exit stream
    exits: ExitStream | None = None
    wake: Wake | None = None
    # The one token the Docker names of this execution are made from. It names nothing.
    token: str = field(default_factory=lambda: uuid.uuid4().hex[:12])

    @property
    def key(self) -> str:
        """The store's identity of the execution. It enters no Docker name."""
        return f"{self.run_id}-s{self.stage}-{self.arm}"

    @property
    def system(self) -> str:
        return f"system-{self.token}"

    @property
    def environment(self) -> str:
        return f"environment-{self.token}"

    @property
    def holder(self) -> str:
        return f"host-{self.token}"

    @property
    def network_name(self) -> str:
        return f"net-{self.token}"

    def writer_of(self, name: str) -> str:
        """The writer a Docker name belongs to: `system`, `environment`, or `holder`."""
        return {self.system: "system", self.environment: "environment"}.get(name, "holder")

    def telemetry_dir(self, writer: str) -> Path:
        return self.root / "telemetry" / writer

    def log(self, event: str, **details: object) -> None:
        self.store.runs.log(self.run_id, self.arm, utc_now(), event, details, stage=self.stage)

    def fail(self, step: str, message: str) -> None:
        self.failures.append({"step": step, "message": message})
        self.log("failure", step=step, message=message)

    def stop_requested(self) -> None:
        """The check at each wake: one query for the unacted `stop` rows of the run.

        A row the arm already holds ended an earlier phase and does not end this one: the
        cord was pulled once, and the grade of a stopped system still runs. When new rows
        exist, `harness_log` gets `stop_requested` with their ids and the widest scope, the
        rows join the arm's, and the loop ends by `StopRequested`.
        """
        held = {row.id for row in self.stop_rows}
        rows = [
            row for row in self.store.controls.unacted(self.run_id, command="stop")
            if row.id not in held and (row.scope == "experiment" or row.arm == self.arm)
        ]
        if not rows:
            return
        self.stop_rows = self.stop_rows + rows
        self.log("stop_requested", controls=[row.id for row in rows], scope=widest_scope(rows))
        raise StopRequested()

    def checked(self, step: str, schema: str, data: object) -> dict:
        try:
            validate(schema, data)
        except SchemaError as error:
            raise StepFailure(step, f"{schema} does not validate: {error.message}") from error
        return data

    def submit(self, submission: dict) -> dict:
        """The one call: `POST /interface/submissions` by `docker exec` into the system.

        `harness_log` gets `submit` with the status and the receipt as JSON (null when the
        body is not JSON) before anything is judged, so the evidence holds what came back.
        """
        url = f"{FRONT}/interface/submissions"
        status, raw = self.runtime.exec_http(self.system, "POST", url, submission)
        try:
            receipt = json.loads(raw)
        except ValueError:
            receipt = None
        self.log("submit", url=url, status=status, receipt=receipt)
        if status != 201:
            raise StepFailure("submit", f"POST {url} gave {status}, not 201: {raw[:300]}")
        if receipt is None:
            raise StepFailure("submit", f"POST {url} gave no JSON: {raw[:300]}")
        return receipt

    def probe(self, probe: Probe) -> None:
        """One probe by `docker exec`; its output is a `harness_log` row `probe` with the
        writer it ran in. A command that fails inside the container leaves an empty output
        and the error, not a failed arm: the judge reads the row."""
        container = self.system if probe.writer == "system" else self.environment
        error = None
        try:
            if probe.kind == "http":
                output, _ = self.runtime.exec_http(container, probe.args[0], probe.args[1])
            else:
                output = self.runtime.exec_run(container, list(probe.args)).strip()
        except DockerError as failure:
            output, error = "", str(failure)
        self.log("probe", name=probe.name, writer=probe.writer, container=container,
                 output=output, error=error)  # fmt: skip

    def feed(self, writer: str, drain: bool = False) -> int:
        """The live ingest: each new line of the writer's stdout becomes a row now.

        With `drain`, read the stream to its end first: after the container's stop. A problem
        is one failure of the arm. The first line's event is kept for the ready wait. Every
        `terminal` updates the writer's last terminal `seq`. The system's `terminal` is the end
        of its work: `harness_log` gets `terminal` and `ended` is set. The environment's first
        `terminal` after the grade signal is the grade: `harness_log` gets `graded` and
        `graded` is set. Return the count of lines fed.
        """
        stream = self.streams.get(writer)
        if stream is None:
            return 0
        lines = stream.drain(DRAIN_TIMEOUT_S) if drain else stream.lines()
        for line in lines:
            problem = self.store.ingest.record(
                self.run_id, self.arm, writer, line, stage=self.stage,
                declared=self.spec.declared.get(writer),
            )  # fmt: skip
            if problem is not None:
                self.fail("records", problem)
            event, seq = envelope_of(line)
            if writer not in self.first_event:
                self.first_event[writer] = event
            if event != "terminal":
                continue
            if isinstance(seq, int):
                self.terminal_seq[writer] = seq
            if writer == "system" and not self.ended:
                self.ended = True
                self.log("terminal", writer=writer, seq=seq)
            if writer == "environment" and self.grade_requested and not self.grade_closed:
                floor = -1 if self.grade_seq_before is None else self.grade_seq_before
                if isinstance(seq, int) and seq > floor:
                    self.graded = True
                    self.log("graded", writer=writer, seq=seq)
        return len(lines)

    def read_exits(self) -> list[tuple[str, int]]:
        """The exits the stream reports, kept on the arm and logged, in order."""
        exits = self.exits.read()
        for name, code in exits:
            self.exit_codes[name] = code
            self.log("exit", container=name, writer=self.writer_of(name), code=code)
        return exits

    def wait_for(
        self, condition: Callable[[], bool], deadline: float, step: str, what: str
    ) -> None:
        """Sleep until the condition holds. The one wait of the arm, and its four checks.

        At each wake, in this order: an unacted `stop` row the arm does not hold ends the
        phase (`StopRequested`); the new lines of each container's stream go to the store; the
        condition; an exit on the stream of a container the harness did not stop fails the
        step `exit` (the exit of one it stopped is recorded only: the system's late `die`
        during the grade is not a failure of the grade); the deadline fails `step`. Then the
        kernel wait. A change that lands after a check is seen at the next wake; the checks
        decide, not the wake, so a spurious wake cannot make the arm wrong.
        """
        while True:
            self.stop_requested()
            for writer in list(self.streams):
                self.feed(writer)
            if condition():
                return
            for name, code in self.read_exits():
                if not self.containers.get(name):
                    raise StepFailure("exit", f"{name} exited with code {code} before {what}")
            if time.monotonic() > deadline:
                raise StepFailure(step, f"{what} did not come: {self.deadline_message(what)}")
            self.wake.wait(deadline)

    def deadline_message(self, what: str) -> str:
        if what == "the system's terminal":
            return (f"limits.time_limit_s ({self.spec.time_limit_s}) and the grace "
                    f"({TERMINAL_GRACE_S} s) passed before {what}")
        if what == "the grade":
            return f"environment.grade_limit_s ({self.spec.grade_limit_s}) passed before {what}"
        return f"no ready record in {READY_TIMEOUT_S} s"

    def wait_ready(self, step: str, writer: str, name: str) -> None:
        """Wait until the first record of the container is `ready`; fail at once when it is
        another record, when the container exits before it, or after READY_TIMEOUT_S."""
        deadline = time.monotonic() + READY_TIMEOUT_S
        self.wait_for(lambda: writer in self.first_event, deadline, step, f"{name} ready")
        if self.first_event[writer] != "ready":
            raise StepFailure(step, f"{name}: the first record is not ready")
        self.log("ready", container=name)

    def exit_of(self, name: str) -> int | None:
        """The exit code of a container the harness stopped, from the stream, or None when the
        stream did not report it within EXIT_WAIT_S."""
        deadline = time.monotonic() + EXIT_WAIT_S
        while name not in self.exit_codes:
            self.read_exits()
            if name in self.exit_codes or time.monotonic() > deadline:
                break
            self.wake.wait(deadline)
        return self.exit_codes.get(name)

    def close(self) -> None:
        if self.wake is not None:
            self.wake.close()
        if self.exits is not None:
            self.exits.close()
        for stream in self.streams.values():
            stream.close()


def envelope_of(line: str) -> tuple[str | None, int | None]:
    """The `event` and `seq` of one record line; None for each when the line is not a record."""
    try:
        record = json.loads(line)
    except ValueError:
        return None, None
    if not isinstance(record, dict):
        return None, None
    return record.get("event"), record.get("seq")


def run_arm(
    runtime: DockerRuntime,
    store: TrackingStore,
    run_id: str,
    arm: str,
    spec: ArmSpec,
    artifact_root: Path,
    *,
    stage: int = 1,
) -> str:
    """Run one execution under `stages/<stage>/arms/<arm>/` and write its row.

    The system's phase, then the stop of the system, then the grade phase, then the stop of
    the environment, then the removal. Return the status of the arm: `stopped` when a stop
    row ended a phase, at either scope; `completed` when the system's terminal was read
    before its bound, the grade came before its bound, both containers ran until the harness
    stopped them, and no check failed; else `failed`: a bound passed, a container died, a bad
    line, no terminal from the environment, or an environment's last terminal with status
    `failed`, a grade the environment could not make. The score is the environment's last terminal
    whenever there is one. After the arm row is written, each stop row that ended a phase is
    acted with the arm's name.
    """
    arm_root = artifact_root / "stages" / f"{stage:03d}" / "arms" / arm
    run = ArmRun(runtime, spec, arm, run_id, arm_root, store, stage=stage)
    store.runs.update_arm(run_id, arm, stage=stage, status="running", started_at=utc_now())
    run.log("arm_start")
    _phase(run, _steps)
    ran = _stop(run, run.system, "system")
    _phase(run, _grade)
    ran = _stop(run, run.environment, "environment") and ran
    _remove(run)
    run.close()
    terminal = store.query.terminal(run_id, arm, "environment", stage=stage)
    if terminal is None:
        run.fail("terminal", "the environment wrote no terminal record")
    elif terminal.status == "failed":
        # The environment is the measurement: a grade it could not make leaves no measurement.
        run.fail("grade", "the environment's grade has status failed")
    score = None if terminal is None else terminal.score
    if run.stop_rows:
        status = "stopped"
    elif run.ended and run.graded and ran and not run.failures:
        status = "completed"
    else:
        status = "failed"
    store.runs.update_arm(
        run_id, arm, stage=stage, status=status, score=score, failures=run.failures,
        finished_at=utc_now()
    )
    if run.stop_rows:
        acted_at = utc_now()
        for row in run.stop_rows:
            if row.scope != "arm":
                continue  # The run coordinator acts the experiment-wide request once.
            store.controls.act(
                row.id, acted_at, arm=arm, stage=stage,
                outcome={"arm": arm, "stage": stage, "status": "stopped"}
            )
        run.log("stopped", scope=widest_scope(run.stop_rows),
                controls=[row.id for row in run.stop_rows])  # fmt: skip
    run.log("arm_end", status=status, score=score)
    return status


def _phase(run: ArmRun, phase: Callable[[ArmRun], None]) -> None:
    """One phase of the arm. A stop row ends it and is on the arm; a failed step is one
    failure; the arm goes on to what still applies."""
    try:
        phase(run)
    except StopRequested:
        pass
    except StepFailure as error:
        run.fail(error.step, error.message)
    except DockerError as error:
        run.fail("docker", str(error))
    except Exception as error:  # An error of the harness itself. The arm is kept in full.
        run.fail("harness", f"{type(error).__name__}: {error}")


def _steps(run: ArmRun) -> None:
    """The system's phase: the containers, their streams, the ready waits, the probes, the
    prompt, and the wait for the system's terminal under `time_limit_s` plus the grace."""
    spec, runtime = run.spec, run.runtime
    workspace = run.root / "workspace"
    for directory in (run.telemetry_dir("system"), run.telemetry_dir("environment"), workspace):
        directory.mkdir(parents=True, exist_ok=True)

    # The wait, before anything exists: the exit stream from before the containers, so no
    # exit is missed; the WAL watch before the first check, so no control row is missed. Each
    # container's stream joins the wait at its start; the log replays from its first line.
    run.exits = runtime.exits([run.holder, run.system, run.environment])
    inotify = Inotify()
    inotify.add(run.store.wal_path, WAL_MASK)
    run.wake = Wake(inotify, run.exits)

    run.network = run.network_name
    runtime.network_create(run.network)
    run.log("network", name=run.network)
    # The holder of the namespace, on the network, before either container. An exit of the
    # holder before the harness removes it is an exit the harness did not stop: a failure.
    runtime.hold(run.holder, spec.system_image, run.network)
    run.containers[run.holder] = False
    run.log("holder", container=run.holder, image=spec.system_image)

    # Nothing the harness owns: no run, arm, key, commit, or telemetry directory.
    system_env = {
        "SYSTEM_CONFIG": json.dumps(spec.configuration, sort_keys=True),
        "ENVIRONMENT_URL": ENVIRONMENT_URL,
    }
    environment_env = {"ENV_CONFIG": json.dumps(spec.environment_config, sort_keys=True)}
    if spec.task_requirements is not None:
        environment_env["STAGE_TASK_REQUIREMENTS"] = spec.task_requirements
    # The names of the logins handed, the same on both rows; never their content.
    handed = [login.name for login in spec.logins]
    head = {"run_id": run.run_id, "stage": run.stage, "arm": run.arm,
            "network": run.network, "exit_code": None,
            "stopped_by_harness": False, "logins": handed}  # fmt: skip
    run.store.runs.container(
        {
            **head,
            "writer": "system",
            "name": run.system,
            "image": spec.system_image,
            "image_id": runtime.image_id(spec.system_image),
            "variables": system_env,
            "mounts": {str(workspace): "/workspace"},
        }
    )
    run.store.runs.container(
        {
            **head,
            "writer": "environment",
            "name": run.environment,
            "image": spec.environment_image,
            "image_id": runtime.image_id(spec.environment_image),
            "variables": environment_env,
            "mounts": {str(workspace): "/workspace"},
        }
    )
    # Each container: create, the logins into its agent home, start, its stream. The system
    # first, then the environment, both in the holder's network namespace.
    runtime.create(
        run.system, spec.system_image, system_env, [Mount(workspace, "/workspace")],
        network_of=run.holder,
    )  # fmt: skip
    run.containers[run.system] = False
    run.log("created", container=run.system)
    _hand_logins(run, run.system)
    runtime.start(run.system)
    run.log("started", container=run.system)
    _attach(run, "system", run.system)
    # The environment's mount of the workspace is read-only: the grader reads the tree the
    # system wrote and cannot change it. The record keeps `mounts` as host to target; the
    # flag is a constant of the harness, recorded by the conformance probe, not by the row.
    runtime.create(
        run.environment, spec.environment_image, environment_env,
        [Mount(workspace, "/workspace", read_only=True)],
        network_of=run.holder,
    )  # fmt: skip
    run.containers[run.environment] = False
    run.log("created", container=run.environment)
    _hand_logins(run, run.environment)
    runtime.start(run.environment)
    run.log("started", container=run.environment)
    _attach(run, "environment", run.environment)
    run.wait_ready("start_environment", "environment", run.environment)
    run.wait_ready("start_system", "system", run.system)
    for probe in spec.probes:
        run.probe(probe)

    submission = run.checked(
        "submission", "submission", {"contract_version": CONTRACT_VERSION, "task": spec.task}
    )
    receipt = run.submit(submission)
    run.checked("submit", "submission_receipt", receipt)
    run.submission_id = receipt["submission_id"]
    run.log("submitted", submission_id=run.submission_id)
    deadline = time.monotonic() + spec.time_limit_s + TERMINAL_GRACE_S
    # The end of the system's work is its terminal record. The harness asks it nothing more.
    run.wait_for(lambda: run.ended, deadline, "deadline", "the system's terminal")


def _attach(run: ArmRun, writer: str, container: str) -> None:
    """Read the started container's stdout into its file in the artifact root, and wait on it."""
    stream = run.runtime.records(container, run.telemetry_dir(writer) / RECORD_FILE)
    run.streams[writer] = stream
    run.wake.add(stream)


def _hand_logins(run: ArmRun, container: str) -> None:
    """Copy each login of the spec into the created container, before its start.

    One `docker cp` per login, of a staged directory that holds the one file, into the
    login's directory under the agent home: the copy creates the directory. One
    `harness_log` row `login_handed` per login, with the name and the target, never the
    content. A copy that fails is the failure of the step `logins`.
    """
    if not run.spec.logins:
        return
    with tempfile.TemporaryDirectory(prefix="telos-logins-") as tmp:
        for login in run.spec.logins:
            try:
                run.runtime.cp(login.stage(Path(tmp)), container, login.target)
            except DockerError as error:
                raise StepFailure("logins", f"{login.name} into {container}: {error}") from error
            run.log("login_handed", container=container, name=login.name, target=login.target)


def _grade(run: ArmRun) -> None:
    """The grade phase: the signal to the environment, then the wait for its terminal after
    it under `grade_limit_s`.

    It runs after every ending of the system's phase, when the environment is running. The
    `harness_log` row `grade_requested` carries the container and the `seq` of the
    environment's last terminal so far, or null; the grade is its first terminal with a
    greater `seq`, and `feed` logs `graded` when it lands. A grade that does not come is the
    failure of the step `grade`; a terminal fed after the wait ended, at the drain, is not
    the grade. An environment that died before is not signalled: its death is already the
    failure `exit`.
    """
    if run.environment not in run.containers:
        return
    run.read_exits()
    if run.environment in run.exit_codes:
        return
    run.grade_seq_before = run.terminal_seq.get("environment")
    run.grade_requested = True
    run.log(
        "grade_requested", container=run.environment, terminal_seq_before=run.grade_seq_before
    )
    run.runtime.signal(run.environment, GRADE_SIGNAL)
    deadline = time.monotonic() + run.spec.grade_limit_s
    try:
        run.wait_for(lambda: run.graded, deadline, "grade", "the grade")
    finally:
        run.grade_closed = True


def _stop(run: ArmRun, name: str, writer: str) -> bool:
    """Stop one container and read its stdout to the end after the stop. Keep its stderr as
    `<writer>.log`. For the system, copy its data directory out of the stopped container.

    Return True when the container was running until the harness stopped it. The exit code
    comes from the exit stream, for a container the harness stopped too. A container that
    died is not stopped; its row gets the code the stream reported.
    """
    if name not in run.containers:
        return False
    ran = True
    try:
        run.read_exits()
        if name in run.exit_codes:
            ran = False
            fields = {"exit_code": run.exit_codes[name], "stopped_by_harness": 0}
        else:
            run.runtime.stop(name, STOP_TIMEOUT_S)
            run.containers[name] = True
            fields = {"exit_code": run.exit_of(name), "stopped_by_harness": 1}
        # The drain: the rest of the stream, to its end, after the stop.
        run.log("drained", writer=writer, lines=run.feed(writer, drain=True))
        run.store.runs.update_container(run.run_id, run.arm, writer, stage=run.stage, **fields)
        (run.root / f"{writer}.log").write_bytes(run.runtime.logs(name).encode("utf-8", "replace"))
        run.log("stopped", container=name, **fields)
        if writer == "system":
            _copy_data(run, name)
    except DockerError as error:
        run.fail("stop", str(error))
        ran = False
    return ran


def _copy_data(run: ArmRun, name: str) -> None:
    """The system's data directory into `data/` of the arm's root, from the stopped container.
    A system that keeps no state has none: `harness_log` says so, and it is no failure."""
    target = run.root / DATA_COPY
    try:
        run.runtime.copy_out(name, DATA_DIR, target)
    except DockerError as error:
        run.log("no_data", container=name, source=DATA_DIR, error=str(error)[:300])
        return
    run.log("data_copied", container=name, source=DATA_DIR, target=DATA_COPY)


def _remove(run: ArmRun) -> None:
    """Remove both containers, then the holder, then the network, after the grade."""
    for name in reversed(run.containers):
        try:
            run.runtime.rm(name)
        except DockerError as error:
            run.fail("stop", str(error))
    if run.network is not None:
        try:
            run.runtime.network_rm(run.network)
        except DockerError as error:
            run.fail("stop", str(error))
