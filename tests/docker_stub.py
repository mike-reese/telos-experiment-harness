"""A stub container runtime for the tests. It records each call and plays the replies.

It starts no container. The "containers" are dictionaries. `hold` runs the holder of an arm's
network namespace; the system and the environment join it. A container is created, filled by
`cp` (the staged login directory: the stub records its name and the files in it, and reads no
content), and started. Each container's stdout is a pipe; `records` reads it as the real
runtime's `docker logs --follow` does, and the pipe closes when the container stops or dies.
Each stub writes the example `ready` record to its stdout at its start. The system stub writes
the rest of the example system records at the submission and one file into the workspace, as
the system stub image would. The environment stub writes the agent's request, its
measurement, and the terminal that graded it at the submission (the moment the stub system's
agent would reach it), the grade terminal on the grade signal (`signal(name, "USR1")`), and
one more terminal at its stop. No container is told its arm, and no Docker name carries it: the
stub reads the arm and the stage from the host path of the container's workspace mount,
`<root>/stages/<stage>/arms/<arm>/workspace`, as a test's `modes={"control": "never-end"}`
names it; the modes of the start apply to the system container. `copy_out` of the system's
data directory writes one file.

`on_submit` is the seam of the control plane: a callable the stub runs once, inside the
submission `POST` before the reply. It is the moment a person would press stop while an arm
is in progress. A test passes `lambda: control.stop(store, RUN_ID, "arm", "test")`; the row is
in the store when the runner enters its first wait after the submission, and the first check
finds it, before the system's terminal in the same file is fed, so the stop wins over the end
by the order of the checks. No thread, no timing. `on_stop` is the same seam at the other
moment a person can press stop: it runs once, at the first `docker stop` of an environment
container, the last stop of the first arm, after both phases have ended and before the
drain. A row written there is unacted at the check between arms, or at the end of a one-arm
run.
`on_signal` is the seam of the grade phase: it runs once, inside the first `signal`, before the
environment stub writes anything, so a stop row written there is found by the first check of
the grade wait, before the grade terminal is fed.

The probes of a conformance episode: `exec_run` plays `root 444` for the `stat` of the
configuration file (`config-open` plays `agent 644`), `agent` for the `stat` of the agent
home (`no-agent-home` fails the command, as `stat` does on a directory that does not exist),
and `ro,relatime` for the `awk` over `/proc/mounts` (`workspace-open` plays `rw,relatime`, the
options of a mount that is not read-only); `exec_http` answers `GET /control/` with 404
(`control-open` with 200). A container records its mounts as host to target and the targets
mounted read-only, as the flag was given. The environment stub
writes one request record for `GET /` at its start, as the stub system's episode makes that
request. `build` records the build and returns the image id of its tag and a log; `build-fails`
raises `DockerError`. `run_once(image, ["view", name])` prints the document the `views` map
holds for the image and the name, or fails as a command that exits non-zero when it holds none.

The network, as Docker gives it: a container in the namespace of another has the network only
while that other container runs. An environment whose namespace owner is not running at the
grade signal cannot reach its model provider: its grade terminal carries score 0 and the
error of the judge, as a grader's does when its model call fails.

The modes of the system container. `never-end` writes no `terminal`, so the arm waits until
its time limit. `exit-after-receipt` writes half of its records and puts its exit on the exit
stream. `late-terminal` writes its records without the terminal at the `POST` and writes the
terminal from a shell subprocess 0.3 s later, so the arm completes through a real wake.
`late-exit` puts no exit on the stream at the system's stop; the exit lands when the
environment gets the grade signal, as a `die` event that arrives late would, and the grade
terminal comes from a shell subprocess 0.3 s later, so the grade wait reads the exit first.
`unknown-measurement` names a measurement its catalog does not declare. `no-data` keeps no
data directory: `copy_out` fails as `docker cp` does on a missing path.

The modes of the environment container. `never-grade` writes nothing on the signal, so the
grade wait runs to `grade_limit_s`; the stop still writes its terminal. `exit-on-grade` puts
the environment's exit on the stream on the signal and writes nothing. `no-outcome` writes no
terminal at all. `failed-grade` writes each grade terminal with status `failed`, `completed`
null, and score null, as an environment does when its judge gives no report.
"""

import json
import os
import re
import subprocess
from pathlib import Path

from telos_contracts import examples_dir

from telos_experiments.docker import DockerError, ExitStream
from telos_experiments.stream import RecordStream

MODES = ("ok", "never-ready", "ready-twice", "exit-after-receipt", "never-end", "late-terminal",
         "late-exit", "invalid-line", "failed-report", "unknown-measurement", "no-data",
         "no-outcome", "never-grade", "exit-on-grade", "indeterminate-grade", "failed-grade",
         "config-open", "control-open", "no-agent-home",
         "workspace-open", "build-fails")  # fmt: skip
DATA_FILE = "state.txt"  # the one file the stub system keeps in its data directory


def example(*parts: str) -> str:
    return examples_dir().joinpath("episode-001", *parts).read_text(encoding="utf-8")


def built_image_id(tag: str) -> str:
    """The id of the image a build of the double made: one for each tag, as Docker gives each
    image its own."""
    return f"sha256:built-{tag}"


def example_records(writer: str) -> list[str]:
    return example("telemetry", writer, "records.jsonl").splitlines()


def arm_and_stage_of_mount(mounts: dict) -> tuple[str, str]:
    """The arm and the stage in the host path of the workspace mount,
    `<root>/stages/<stage>/arms/<arm>/workspace`: the artifact root's layout, which the stub
    reads for its modes. No variable and no name of the container carries them."""
    for host, inside in mounts.items():
        if inside == "/workspace":
            found = re.search(r"/stages/0*([0-9]+)/arms/([^/]+)/workspace$", str(host))
            if found:
                return found.group(2), found.group(1)
    return "", "1"


def with_seq(line: str, seq: int) -> str:
    return json.dumps({**json.loads(line), "seq": seq})


class StubRuntime:
    def __init__(
        self,
        images: dict | None = None,
        modes: dict | None = None,
        catalogs: dict | None = None,
        views: dict | None = None,
        scores: dict[str, float] | None = None,
        on_submit=None,
        on_stop=None,
        on_signal=None,
    ) -> None:
        # image -> {}. An image that is not here is absent. A tag built through `build` joins.
        self.images = images if images is not None else {}
        self.modes = modes or {}
        self.on_submit = on_submit
        self.submitted_once = False
        self.on_stop = on_stop
        self.stopped_once = False
        self.on_signal = on_signal
        self.signalled_once = False
        self.pending_exits: list[tuple[str, int]] = []  # `late-exit`: exits not yet on the stream
        # image -> the catalog its `catalog` command prints.
        self.catalogs = catalogs or {}
        # image -> {view name: the document its `view <name>` command prints}.
        self.views = views or {}
        self.scores = scores or {}
        self.calls: list[tuple] = []
        self.containers: dict[str, dict] = {}
        self.networks: list[str] = []
        self.submissions: dict[str, dict] = {}
        self.exit_pipes: list[tuple[list[str], int]] = []  # the names filtered, the write end
        self.builds: list[dict] = []  # each `build` call: the tree's files, the tag, the contexts

    def _note(self, *call) -> None:
        self.calls.append(call)

    def _arm_and_stage(self, name: str) -> tuple[str, str]:
        return arm_and_stage_of_mount(self.containers[name]["mounts"])

    def _mode(self, name: str) -> str:
        """The mode of the arm of the container: `"test"`, or `"s2-test"` for one stage
        of it."""
        arm, stage = self._arm_and_stage(name)
        if not arm:
            return "ok"
        return self.modes.get(f"s{stage}-{arm}", self.modes.get(arm, "ok"))

    def build(self, context: Path, tag: str, contexts: dict[str, Path]) -> tuple[str, str]:
        """Record what `docker build` would get; the image joins `images` under its tag."""
        files = sorted(str(p.relative_to(context)) for p in Path(context).rglob("*") if p.is_file())
        named = {
            name: sorted(p.name for p in Path(path).iterdir()) for name, path in contexts.items()
        }
        self._note("build", tag, files, sorted(contexts))
        self.builds.append({"tag": tag, "files": files, "contexts": named})
        if self.modes.get("build") == "build-fails":
            raise DockerError("docker build: the stub refused the build\nstep 3/4 failed")
        self.images[tag] = {}
        return built_image_id(tag), f"stub build of {tag}: {len(files)} files\n"

    # Images

    def image_id(self, image: str) -> str | None:
        self._note("image_id", image)
        if image not in self.images:
            return None
        built = image in {b["tag"] for b in self.builds}
        return built_image_id(image) if built else f"sha256:{image}-id"

    def image_label(self, image: str, label: str) -> str | None:
        return self.images.get(image, {}).get("labels", {}).get(label)

    def run_once(self, image: str, args: list[str], timeout: float = 120) -> str:
        self._note("run_once", image, list(args))
        if image not in self.images:
            raise DockerError(f"docker run: no such image {image}")
        if args == ["catalog"] and image in self.catalogs:
            return json.dumps(self.catalogs[image])
        if args[:1] == ["view"] and len(args) == 2 and args[1] in self.views.get(image, {}):
            return self.views[image][args[1]]
        raise DockerError(f"docker run: {image} has no command {args}")

    # Networks and containers

    def network_create(self, name: str) -> None:
        self._note("network_create", name)
        assert name not in self.networks
        self.networks.append(name)

    def network_rm(self, name: str) -> None:
        self._note("network_rm", name)
        self.networks.remove(name)

    def hold(self, name: str, image: str, network: str) -> None:
        """The holder of a namespace: a running container on a network of the stub, with no
        variable, no mount, and no login."""
        self._note("hold", name, image, network)
        assert network in self.networks and name not in self.containers
        self.containers[name] = {"image": image, "env": {}, "mounts": {}, "read_only": [],
                                 "status": "running", "copied": [], "writer": None,
                                 "stdout": None}  # fmt: skip

    def create(self, name, image, env, mounts, *, network=None, network_of=None) -> None:
        """A container on a network of the stub, or in the namespace of a container of the
        stub. The environment is the one with `ENV_CONFIG`. It runs at `start`."""
        where = network if network is not None else f"container:{network_of}"
        recorded = [(str(m.host), m.inside) for m in mounts]
        self._note("create", name, image, where, dict(env), recorded)
        assert (network is None) != (network_of is None) and name not in self.containers
        assert network is None or network in self.networks
        assert network_of is None or network_of in self.containers
        self.containers[name] = {"image": image, "env": dict(env),
                                 "mounts": {m.host: m.inside for m in mounts},
                                 "read_only": [m.inside for m in mounts if m.read_only],
                                 "status": "created", "copied": [],
                                 "writer": "environment" if "ENV_CONFIG" in env else "system",
                                 "stdout": os.pipe()}
        if network_of is not None:
            self.containers[name]["network_of"] = network_of

    def cp(self, source: Path, name: str, target: str) -> None:
        """The copy of a staged directory's contents into a created container: the stub
        records the directory's name, the names of its files, and the target; no content."""
        assert Path(source).is_dir() and self.containers[name]["status"] == "created"
        files = sorted(p.name for p in Path(source).iterdir())
        self._note("cp", Path(source).name, files, name, target)
        self.containers[name]["copied"].append((Path(source).name, files, target))

    def start(self, name: str) -> None:
        self._note("start", name)
        container = self.containers[name]
        container["status"] = "running"
        self._write_ready(name, container["writer"])

    def records(self, name: str, path: Path) -> RecordStream:
        """The container's stdout, as `docker logs --follow` gives it: from its first line."""
        self._note("records", name)
        read_end, _ = self.containers[name]["stdout"]
        return RecordStream(os.fdopen(read_end, "rb", buffering=0), path)

    def _print(self, name: str, lines: list[str]) -> None:
        """Lines on the container's stdout."""
        _, write_end = self.containers[name]["stdout"]
        if lines and write_end is not None:
            os.write(write_end, ("\n".join(lines) + "\n").encode())

    def _close_stdout(self, name: str) -> None:
        """The container stopped or died: its stdout ends, and the follow ends with it."""
        container = self.containers[name]
        if container["stdout"] is not None and container["stdout"][1] is not None:
            os.close(container["stdout"][1])
            container["stdout"] = (container["stdout"][0], None)

    def _write_ready(self, name: str, writer: str) -> None:
        """The first line of the stream, as the process writes it once its listener is bound.
        The environment also records the one `GET /` the stub system makes."""
        mode = self._mode(name) if writer == "system" else "ok"
        records = example_records(writer)
        ready = records[0]
        lines = {"never-ready": [], "ready-twice": [ready, with_seq(ready, 1)]}.get(mode, [ready])
        if writer == "environment":
            lines = records[:2]
        self._print(name, lines)

    def _rest(self, name: str, writer: str) -> list[str]:
        """The example records of the system the start did not write, renumbered when it
        wrote two."""
        lines = example_records(writer)[1:]
        if self._mode(name) == "ready-twice":
            lines = [with_seq(line, json.loads(line)["seq"] + 1) for line in lines]
        return lines

    def _environment_lines(self, name: str) -> list[str]:
        return example_records("environment")

    def _environment_of(self, system: str) -> str | None:
        """The environment container in the same namespace as this system container."""
        owner = self.containers[system].get("network_of", system)
        return next(
            (n for n, c in self.containers.items()
             if c["writer"] == "environment" and c.get("network_of") == owner), None
        )  # fmt: skip

    def _has_network(self, name: str) -> bool:
        """A container in the namespace of another has the network while that one runs."""
        owner = self.containers[name].get("network_of")
        return owner is None or self.containers[owner]["status"] == "running"

    def exits(self, names: list[str]) -> ExitStream:
        """A stream over a pipe. The stub writes `<name> <code>` to it when a container exits."""
        self._note("exits", list(names))
        read_end, write_end = os.pipe()
        self.exit_pipes.append((list(names), write_end))
        return ExitStream(os.fdopen(read_end, "rb", buffering=0))

    def _exit(self, name: str, code: int) -> None:
        """The container died, or the harness stopped it: the exit goes on the streams that
        filter for its name, as `docker events` would report it."""
        container = self.containers[name]
        container["status"] = "exited"
        container["exit_code"] = code
        self._close_stdout(name)
        for names, write_end in self.exit_pipes:
            if name in names:
                os.write(write_end, f"{name} {code}\n".encode())

    def _workspace(self, name: str) -> Path:
        mounts = self.containers[name]["mounts"]
        return next(host for host, inside in mounts.items() if inside == "/workspace")

    def exec_run(self, name: str, args: list[str]) -> str:
        """`docker exec`: the `stat` of the configuration file or of the agent home, and the
        `awk` over `/proc/mounts`, as the probes ask them."""
        self._note("exec_run", name, list(args))
        container = self.containers[name]
        if container["status"] != "running":
            raise DockerError(f"docker exec: {name} is not running")
        mode = self._mode(name)
        if args[:1] == ["stat"] and args[-1] == "/home/agent":
            if mode == "no-agent-home":
                raise DockerError("docker exec: stat: cannot statx '/home/agent': No such file")
            return "agent\n"
        if args[:1] == ["stat"]:
            return "agent 644\n" if mode == "config-open" else "root 444\n"
        if args[:1] == ["awk"] and args[-1] == "/proc/mounts":
            return "rw,relatime\n" if mode == "workspace-open" else "ro,relatime\n"
        raise DockerError(f"docker exec: the stub has no command {args}")

    def exec_http(self, name: str, method: str, url: str, body=None) -> tuple[int, str]:
        self._note("exec_http", name, method, url, body)
        container = self.containers[name]
        if container["status"] != "running":
            return 0, "no such container"
        mode = self._mode(name)
        if method == "GET" and url.endswith("/control/"):
            # The environment in the namespace: no control route, unless the mode opens one.
            return (200, "{}") if mode == "control-open" else (404, "")
        if method != "POST":
            return 404, "{}"  # The system serves the submit call and nothing else.
        submission_id = f"submission-{len(self.submissions) + 1:03d}"
        self.submissions[submission_id] = dict(body)
        lines = self._rest(name, "system")
        late = None
        if mode == "exit-after-receipt":
            lines = lines[: len(lines) // 2]  # no terminal
        if mode == "never-end":
            lines = [line for line in lines if json.loads(line)["event"] != "terminal"]
        if mode == "late-terminal":
            *lines, late = lines
        if mode == "invalid-line":
            lines[2] = json.dumps({k: v for k, v in json.loads(lines[2]).items() if k != "time"})
        if mode == "failed-report":
            terminal = json.loads(lines[-1])
            terminal["payload"].update(status="failed", detail={"stop_reason": "stub_failure"})
            lines[-1] = json.dumps(terminal)
        if mode == "unknown-measurement":
            index = next(i for i, line in enumerate(lines) if '"measurement"' in line)
            lines[index] = lines[index].replace('"total_tokens"', '"tokens_by_moon"')
        self._print(name, lines)
        # The agent's work reaches the environment: its request, its measurement, and the
        # terminal that graded it, the example lines 2 to 4.
        environment = self._environment_of(name)
        if environment is not None and self.containers[environment]["status"] == "running":
            self._write_environment(environment, self._environment_lines(environment)[2:5])
        if late is not None:
            # A foreign process writes the terminal later: the arm ends through a wake.
            self._later(name, late)
        arm, stage = self._arm_and_stage(name)
        (self._workspace(name) / f"notes-{arm}-stage-{stage}.txt").write_text(
            "The agent wrote this file.\n"
        )
        receipt = json.loads(example("receipt.json"))
        receipt.update(submission_id=submission_id)
        if self.on_submit is not None and not self.submitted_once:
            self.submitted_once = True
            self.on_submit()
        if mode == "exit-after-receipt":
            self._exit(name, 3)
        return 201, json.dumps(receipt)

    def _later(self, name: str, line: str) -> None:
        """One line on the container's stdout from a shell subprocess 0.3 s from now."""
        _, write_end = self.containers[name]["stdout"]
        subprocess.Popen(["sh", "-c", 'sleep 0.3; printf "%s\\n" "$1"', "sh", line],
                         stdout=write_end)  # fmt: skip

    def _write_environment(self, name: str, lines: list[str]) -> None:
        """The environment's lines, as the mode changes them, on its stdout."""
        container = self.containers[name]
        mode = self._mode(name)
        if lines:
            container["last_seq"] = json.loads(lines[-1])["seq"]
        if mode == "no-outcome":
            lines = [line for line in lines if json.loads(line)["event"] != "terminal"]
        arm = self._arm_and_stage(name)[0]
        if arm in self.scores:
            adjusted = []
            for line in lines:
                record = json.loads(line)
                if record["event"] == "terminal":
                    record["payload"]["score"] = self.scores[arm]
                adjusted.append(json.dumps(record))
            lines = adjusted
        self._print(name, lines)

    def _grade_terminal(self, name: str) -> str:
        """The example's grade terminal, its last line, at the next seq of this container."""
        container = self.containers[name]
        seq = container.get("last_seq", 1) + 1
        grade = json.loads(with_seq(self._environment_lines(name)[-1], seq))
        if self._mode(name) == "indeterminate-grade":
            grade["payload"]["completed"] = None
        if self._mode(name) == "failed-grade":
            grade["payload"].update(status="failed", completed=None, score=None)
        return json.dumps(grade)

    def signal(self, name: str, sig: str) -> None:
        """`docker kill --signal`: the grade signal to the environment. The stub grades what
        it has: it writes the rest of the example records, the grade terminal last."""
        self._note("signal", name, sig)
        container = self.containers[name]
        if container["status"] != "running":
            raise DockerError(f"docker kill: {name} is not running")
        assert sig == "USR1" and container["writer"] == "environment"
        for pending in self.pending_exits:
            self._exit(*pending)
        self.pending_exits = []
        if self.on_signal is not None and not self.signalled_once:
            self.signalled_once = True
            self.on_signal()
        mode = self._mode(name)
        if mode == "exit-on-grade":
            self._exit(name, 5)
            return
        if mode == "never-grade":
            return
        grade = self._grade_terminal(name)
        if not self._has_network(name):
            grade = json.loads(grade)
            grade["payload"].update(score=0, detail={"errors": {"judge": "no network"}})
            grade = json.dumps(grade)
        if mode == "late-exit":
            # A foreign process writes the grade later: the wait reads the exit first.
            container["last_seq"] = json.loads(grade)["seq"]
            self._later(name, grade)
            return
        self._write_environment(name, [grade])

    def stop(self, name: str, timeout_s: int = 10) -> None:
        self._note("stop", name)
        container = self.containers[name]
        environment = container["writer"] == "environment"
        if environment and self.on_stop is not None and not self.stopped_once:
            self.stopped_once = True
            self.on_stop()
        if environment:
            # The environment: its stop writes one more terminal, what it knew.
            self._write_environment(name, [self._grade_terminal(name)])
        elif self._mode(name) == "late-exit":
            # Its stdout ends at the stop; its `die` event is late.
            container["status"] = "exited"
            self._close_stdout(name)
            self.pending_exits.append((name, 0))
            return
        self._exit(name, 0)

    def logs(self, name: str) -> str:
        return f"{name}: one line of stderr\n"

    def copy_out(self, name: str, source: str, target: Path) -> None:
        """`docker cp` of the system's data directory out of the stopped container: one file,
        or the error of a missing path in the mode `no-data`."""
        self._note("copy_out", name, source, str(target))
        if self._mode(name) == "no-data":
            raise DockerError(f"docker cp: Could not find the file {source} in container {name}")
        Path(target).mkdir(parents=True)
        (Path(target) / DATA_FILE).write_text(f"the state of {name}\n")

    def rm(self, name: str) -> None:
        self._note("rm", name)
        self.containers[name]["status"] = "removed"
