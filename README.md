# Telos experiment harness

`telos-experiment-harness` plans, runs, records, scores, and compares controlled AI agent experiments in isolated Docker containers. It knows nothing about any specific agent or benchmark. It reads versioned repositories, enforces conformance against [telos-contracts](https://github.com/mike-reese/telos-contracts), streams container stdout into a SQLite tracking database, and serves a local observer web UI.

The repository contains two Python packages:

- `src/telos_experiments` implements manifest validation, repository registration, image conformance builds, container arm execution, SQLite tracking, and the `telos-experiment` CLI.
- `src/telos_observer` implements a local WSGI web UI that reads the SQLite ledger, compares arm scores, inspects per-stage telemetry, and launches new runs. See [docs/observer.md](docs/observer.md).

## How an experiment runs

An experiment pairs one seed and one or more ordered stages against one or more arms. The first arm is the control. Each arm runs one system configuration against an isolated copy of the same environment.

For every stage of an arm, `telos-experiment` performs these steps:

1. Starts a holder container on a dedicated per-arm Docker network.
2. Starts the system container and the environment container inside the holder's network namespace.
3. Mounts one host workspace directory at `/workspace`, read-write in the system container and read-only in the environment container.
4. Sends the stage prompt to the system container with `docker exec` and streams stdout records from both containers into SQLite.
5. Stops the system container after its terminal record or `time_limit_s`, sends `SIGUSR1` to the environment container to grade the final workspace within `grade_limit_s`, and records the verdict against a preregistered decision rule.

Every `docker` call goes through one module, `src/telos_experiments/docker.py`. See [docs/experiment_mode.md](docs/experiment_mode.md) and [docs/isolation.md](docs/isolation.md).

## Quickstart

Requirements are Python 3.11 or newer, Linux, and [uv](https://docs.astral.sh/uv/). Linux is required because the stream reader uses `select` and kernel `inotify`. Offline tests and the observer UI require no Docker daemon and no API keys.

Install all packages, including test and observer dependencies:

```bash
uv sync --extra dev --extra observer
```

Run the offline test suite and linter:

```bash
uv run --extra dev --extra observer pytest
uv run --extra dev ruff check .
```

The test suite uses a stub Docker runtime that records `docker` calls and replays fixtures from `telos-contracts`. No test starts a container or calls a model API.

Run the deterministic Phase 0 smoke test without Docker or a model:

```bash
uv run telos-experiment validate experiments/smoke/manifest.yaml
uv run telos-experiment run experiments/smoke/manifest.yaml --output-root runs
```

## Inspecting the sample ledger

This repository ships a synthetic SQLite tracking database at `examples/sample_tracking.db` with a completed two-arm run for `experiments/envoy/manifest.yaml`. The default `observer.yaml` points at that file.

Start the local observer web UI:

```bash
uv run --extra observer telos-experiment observe
```

Open `http://127.0.0.1:8765/` in your browser to inspect the experiment ledger, arm scores, phase durations, measurements, and container records. Set `PORT` with `make observe PORT=9000` or pass `--port` directly. For live Docker runs, change `tracking_db` in `observer.yaml` to `tracking.db` or pass a separate config file with `--config`.

## Running live Docker experiments

Register a system or environment checkout, build and conformance-test a commit, and run a manifest:

```bash
uv run telos-experiment register system <name> <path-to-git-checkout>
uv run telos-experiment build <name> <git-ref>
uv run telos-experiment experiment experiments/joint-test/manifest.yaml --db tracking.db
uv run telos-experiment stop <run_id> --db tracking.db
```

Exit codes for `telos-experiment experiment` follow one convention:

- `0` means the run finished with status `completed`.
- `1` means the run ended with another status, such as `failed` or `stopped`.
- `2` means the manifest failed validation or referenced an unpassed version.

To join this runner, a system or environment repository must meet the build and runtime standard in [docs/mountable_repository.md](docs/mountable_repository.md) and the contract specification in [telos-contracts](https://github.com/mike-reese/telos-contracts/blob/main/docs/joining-the-harness/README.md).

## Method and documentation

- [docs/experimental_method.md](docs/experimental_method.md) covers causal contrast design, controls, stop rules, and preregistered decision rules.
- [docs/creating_an_experiment.md](docs/creating_an_experiment.md) walks through authoring a manifest.
- [docs/manifest_reference.md](docs/manifest_reference.md) lists manifest fields and validation rules.
- [docs/run_artifacts.md](docs/run_artifacts.md) describes run directories, checksums, and exports.
- [docs/promoting_findings_to_regressions.md](docs/promoting_findings_to_regressions.md) explains how to turn experimental findings into deterministic checks.
- [TESTING_INVARIANTS.md](TESTING_INVARIANTS.md) defines the testing rules for this repository.

## License

MIT. See [LICENSE](LICENSE).
