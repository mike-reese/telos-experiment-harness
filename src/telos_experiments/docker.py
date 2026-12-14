"""The container runtime: each `docker` call of the harness goes through this one class.

The tests inject a stub with the same methods. No other module calls `docker`. The harness
never mounts the Docker socket, a credential, or a home directory; `cp` of a staged login
directory, into a created container before its start, is the one copy into a container.

The death of a container reaches the harness through `exits`: one `docker events` subprocess
per arm, filtered to the `die` event of the arm's three names, whose stdout is a descriptor the
arm's wait sleeps on. It is the one source of a container's exit and its code; nothing
reads the state of a container after it started. A container's records reach the harness
through `records`: one `docker logs --follow` subprocess per container, whose stdout is the
container's stdout. `copy_out` takes the system's data directory out of the stopped container.
"""

import json
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from .stream import RecordStream


class DockerError(RuntimeError):
    """A docker command failed."""


@dataclass(frozen=True)
class Mount:
    """One bind mount of a container: a host directory at a path inside. `read_only` is the
    `:ro` flag of the mount, a property of this mount and not of the directory: the same
    directory is mounted read-write into one container and read-only into another."""

    host: Path
    inside: str
    read_only: bool = False

    def flag(self) -> str:
        """The value of `-v`: `<host>:<inside>`, with `:ro` when read-only."""
        return f"{self.host}:{self.inside}" + (":ro" if self.read_only else "")


class DockerRuntime:
    def docker(self, *args: str, timeout: float = 120, stdin: str | None = None) -> str:
        """Run one docker command and return its stdout. A failure raises `DockerError`."""
        done = subprocess.run(
            ["docker", *args], capture_output=True, text=True, timeout=timeout, input=stdin
        )
        if done.returncode != 0:
            raise DockerError(f"docker {args[0]}: {done.stderr.strip()[:500]}")
        return done.stdout

    # Images

    def image_id(self, image: str) -> str | None:
        """The id of the image, or None when the image is absent."""
        try:
            return self.docker("image", "inspect", "-f", "{{.Id}}", image).strip() or None
        except DockerError:
            return None

    def image_label(self, image: str, label: str) -> str | None:
        """Read one declared capability from an image's labels."""
        try:
            labels = json.loads(
                self.docker("image", "inspect", "-f", "{{json .Config.Labels}}", image)
            )
        except (DockerError, json.JSONDecodeError):
            return None
        return labels.get(label) if isinstance(labels, dict) else None

    def build(self, context: Path, tag: str, contexts: dict[str, Path]) -> tuple[str, str]:
        """`docker build -t <tag> --build-context <name>=<dir> ... <context>`, no build argument.

        The build process hands it the tree of a commit, the named context `contracts`, and,
        when the host has a codex, the named context `codex`.
        Return the image id and the build log. A failed build raises `DockerError` with the
        log. The bound is 1800 s.
        """
        args = ["build", "-t", tag]
        for name, path in contexts.items():
            args += ["--build-context", f"{name}={path}"]
        args.append(str(context))
        done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=1800)
        log = done.stdout + done.stderr
        if done.returncode != 0:
            raise DockerError(f"docker build {tag} failed:\n{log[-4000:]}")
        image_id = self.image_id(tag)
        if image_id is None:
            raise DockerError(f"docker build {tag} left no image:\n{log[-4000:]}")
        return image_id, log

    def run_once(self, image: str, args: list[str], timeout: float = 120) -> str:
        """`docker run --rm <image> <args>`: the stdout of one short command of an image."""
        return self.docker("run", "--rm", image, *args, timeout=timeout)

    # Networks and containers

    def network_create(self, name: str) -> None:
        self.docker("network", "create", name)

    def network_rm(self, name: str) -> None:
        self.docker("network", "rm", name)

    def hold(self, name: str, image: str, network: str) -> None:
        """Run the holder of an arm's network namespace: a container of `image` on `network`
        whose only process is `sleep infinity`. It has no variable, no mount, and no login. The
        two containers of the arm join its namespace, so the namespace, and the exit to the
        internet, outlive the stop of either one. The image must carry `sleep`."""
        self.docker("run", "-d", "--name", name, "--network", network,
                    "--entrypoint", "sleep", image, "infinity")  # fmt: skip

    def create(
        self,
        name: str,
        image: str,
        env: dict,
        mounts: list[Mount],
        *,
        network: str | None = None,
        network_of: str | None = None,
    ) -> None:
        """Create a container with the variables and the mounts, on its own network
        (`network`) or in the network namespace of another container (`network_of`). A mount
        marked read-only gets `:ro`. The container does not run until `start`; `cp` may fill
        it first."""
        if (network is None) == (network_of is None):
            raise ValueError("create takes network or network_of, one of the two")
        where = network if network is not None else f"container:{network_of}"
        args = ["create", "--name", name, "--network", where]
        for key, value in env.items():
            args += ["-e", f"{key}={value}"]
        for mount in mounts:
            args += ["-v", mount.flag()]
        self.docker(*args, image)

    def cp(self, source: Path, name: str, target: str) -> None:
        """Copy the contents of the directory `source` into the directory `target` of the
        container. `docker cp <source>/. <name>:<target>` creates `target` when it does not
        exist, and fills it when it does; a copy of the directory itself would nest it."""
        self.docker("cp", f"{source}/.", f"{name}:{target}")

    def start(self, name: str) -> None:
        self.docker("start", name)

    def exits(self, names: list[str]) -> "ExitStream":
        """The `die` events of these containers, from now on, as an `ExitStream`.

        Start it before the containers exist: `--since` replays anything between the
        timestamp and the connection, so no exit is missed. The harness's own `docker stop`
        raises `die` too, so the stream carries the exit code of a container the harness
        stopped.
        """
        args = ["events", "--since", str(int(time.time()) - 1), "--filter", "type=container",
                "--filter", "event=die"]  # fmt: skip
        for name in names:
            args += ["--filter", f"container={name}"]
        args += ["--format", "{{.Actor.Attributes.name}} {{.Actor.Attributes.exitCode}}"]
        process = subprocess.Popen(
            ["docker", *args], stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, text=False
        )
        return ExitStream(process.stdout, process)

    def records(self, name: str, path: Path) -> RecordStream:
        """`docker logs --follow <name>`: the container's stdout from its start, as a
        `RecordStream` that appends each whole line to `path`.

        Start it after `start`: the log replays everything from the container's first line, so
        nothing is missed. The subprocess exits when the container stops, and the stream ends.
        The container's stderr is not read here; `logs` keeps it.
        """
        process = subprocess.Popen(
            ["docker", "logs", "--follow", name],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
        )  # fmt: skip
        return RecordStream(process.stdout, path, process)

    def copy_out(self, name: str, source: str, target: Path) -> None:
        """`docker cp <name>:<source> <target>`: a directory of a container, running or
        stopped, into the host path `target`, which must not exist yet. A source that does not
        exist raises `DockerError`."""
        self.docker("cp", f"{name}:{source}", str(target), timeout=600)

    def exec_run(self, name: str, args: list[str]) -> str:
        """`docker exec <name> <args>`: the stdout of one command inside a running container.

        A command that exits non-zero raises `DockerError`. The `stat` probes of the
        conformance episode run through here.
        """
        return self.docker("exec", name, *args, timeout=60)

    def exec_http(
        self, name: str, method: str, url: str, body: dict | None = None
    ) -> tuple[int, str]:
        """One HTTP call with `curl` inside the container: the status and the body.

        The status is 0 when there is no reply.
        """
        data = None if body is None else json.dumps(body)
        args = ["exec", "-i", name, "curl", "-s", "-S", "-X", method, "-w", "\n%{http_code}"]
        if data is not None:
            args += ["-H", "Content-Type: application/json", "--data-binary", "@-"]
        try:
            out = self.docker(*args, url, timeout=60, stdin=data)
        except DockerError as error:
            return 0, str(error)
        *body_lines, status = out.split("\n")
        return int(status or 0), "\n".join(body_lines)

    def signal(self, name: str, sig: str) -> None:
        """`docker kill --signal=<sig> <name>`: one signal to the container's process. The
        grade signal of an arm, `USR1` to the environment, goes through here."""
        self.docker("kill", f"--signal={sig}", name)

    def stop(self, name: str, timeout_s: int = 10) -> None:
        self.docker("stop", "-t", str(timeout_s), name, timeout=timeout_s + 30)

    def logs(self, name: str) -> str:
        """The container's stderr: its logs and diagnostics. Its stdout is the record stream."""
        try:
            done = subprocess.run(
                ["docker", "logs", name], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                encoding="utf-8", errors="replace", timeout=60,
            )  # fmt: skip
        except (OSError, subprocess.TimeoutExpired) as error:
            return f"(no logs: {error})\n"
        return done.stderr

    def rm(self, name: str) -> None:
        self.docker("rm", "-f", name)


class ExitStream:
    """The exits of the containers of one arm, one line each: `<name> <exit code>`.

    `fileno()` is the read end, for the wait. `read()` takes the lines available without
    blocking. `close()` ends the subprocess. A stub gives the same shape over a pipe.
    """

    def __init__(self, pipe, process: subprocess.Popen | None = None) -> None:
        self.pipe = pipe
        self.process = process
        self.tail = b""
        os.set_blocking(self.pipe.fileno(), False)

    def fileno(self) -> int:
        return self.pipe.fileno()

    def read(self) -> list[tuple[str, int]]:
        """The exits reported since the last call, in order. Empty when there is none."""
        data = b""
        while True:
            try:
                chunk = os.read(self.pipe.fileno(), 65536)
            except BlockingIOError:
                break
            if not chunk:
                break
            data += chunk
        *whole, self.tail = (self.tail + data).split(b"\n")
        exits = []
        for line in whole:
            name, _, code = line.decode("utf-8", "replace").strip().partition(" ")
            if name:
                exits.append((name, int(code) if code.lstrip("-").isdigit() else -1))
        return exits

    def close(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.pipe.close()
