# Isolation

One arm is two containers that live as long as each other. `src/telos_experiments/arm.py` is the
sequence, `docker.py` the one place that calls `docker`.

## One stage execution

- The holder, `holder-<run>-s<stage>-<arm>`, joins one network of its own,
  `ep-<run>-s<stage>-<arm>`, with NAT to the internet. Arms never share a network. Docker
  drops traffic between user networks. The holder is a container of the system image whose
  only process is `sleep infinity`, with no variable, no mount, and no login. It runs from
  before the system starts until after the environment is removed.
- The system container and the environment container join the network namespace of the
  holder (`--network container:<holder>`). The puzzle is `http://localhost:8000` from the
  system and unreachable from anywhere else. Each container keeps its own filesystem and
  processes. The stop of the system does not end the namespace, so the
  environment keeps its network for the grade. Until 2026-09-23 the environment joined the
  namespace of the system container, and lost its network when the system stopped before the
  grade: the judge of E008 could not reach its model provider.
- The internet is open to both containers, for the whole arm: the model provider and
  research for the system, the model provider for an environment that grades with a model. The image
  holds a checkout at one commit, no git remote, no credential. Before start, the login files
  of this computer are copied into both containers, one file each, from the harness's table
  (`~/.codex/auth.json` to `/home/agent/.codex/auth.json`, `~/.claude/.credentials.json` to
  `/home/agent/.claude/.credentials.json`), only those that exist here. The session history
  and every other file stay on this computer. The store records the names handed, never the
  content. A conformance episode copies none.
- The environment has one listener, the front. The capture part has no port. Its outcome is a
  record on its own stdout.
- No container is told anything the harness owns: no run, stage, arm, key, commit, or
  telemetry directory. The system gets `SYSTEM_CONFIG` and `ENVIRONMENT_URL`, the environment
  `ENV_CONFIG`. Each writes its records to stdout; the harness reads each stdout with `docker
  logs --follow` and keeps the lines in its own artifact root. Nothing of the harness's storage
  is in a container, so nothing in the system, its inner-loop agent included, can read a key
  that names the arm or a record of a score.
- Each container mounts one directory: the stage workspace, read-write in the system
  container and read-only in the environment container (`-v <host>:/workspace:ro`), in every
  arm and every conformance episode. One host directory, two mounts: the system writes the
  tree, an environment that grades code reads it on the grade signal, and the kernel refuses a
  write from the environment. The answer key exists in the environment's memory and on its
  stdout, which only the harness reads.
- The system's data directory, `/var/lib/system`, stays in its container while it runs. The
  harness copies it out after the system stops.
- The environment container shares the exit to the internet. An environment that grades with
  a model uses it to reach its model provider. Accepted trade.

## The boundaries

| Boundary | What it stops |
| --- | --- |
| The shared namespace | any other container, the host, or the harness reaching this puzzle. |
| No control listener | a port scan from the system finding anything but the front. |
| Separate mount and pid namespaces | the agent's shell reading the puzzle source, the seed, the outcome, or the puzzle process memory. |
| The network per arm, one member | reaching the other arm. Host services bound to loopback are not reachable from a container. |
| The read-only configuration file | the system or the agent changing the configuration during the arm. |
| The read-only workspace mount | the grader changing what the system wrote. |
| Records on stdout, no mount, no key | the system learning its arm, its run, or that a score exists. |
| The `seq` of every record | a line taken from a container's stdout or added to it going unseen (any process of the container's account can do either through `/proc/<pid>/fd/1`). |

None is a rule in a prompt. Two duties remain with people: the harness never mounts the Docker
socket, a credential, or a home directory into a container; and the environment front never
serves the key or grades on a page, which the environment's own tests check.

## What isolation does not do

Isolation does not make an experiment valid. Validity also depends on the variable the
manifest declares and its rule, the same seed in each arm, the repeats, the decision rule
written before the data, and honest interpretation.
Host-owner or root tampering is outside this boundary.
