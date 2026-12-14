import argparse
import json
import sys
from importlib.metadata import entry_points

import yaml

from . import control, inventory
from .build import BuildRefused, build_version, first_failed, format_version
from .experiment import DEFAULT_DB, run_series, series
from .results import load_run
from .runner import run_experiment as run_prompt_experiment
from .tracking import TrackingStore
from .validation import resolved_manifest, validate_experiment


def extra_commands() -> dict:
    """The commands that other packages add, by the entry point group. The harness names none."""
    return {entry.name: entry for entry in entry_points(group="telos_experiment.commands")}


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    extra = extra_commands()
    if argv and argv[0] in extra:
        return extra[argv[0]].load()(argv[1:])
    parser = argparse.ArgumentParser(prog="telos-experiment")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("validate", "describe", "run"):
        command = commands.add_parser(name)
        command.add_argument("manifest")
        if name == "run":
            command.add_argument("--output-root", default="runs")
    commands.add_parser("summarize").add_argument("run_directory")
    command = commands.add_parser(
        "experiment", help="run one experiment: the runner of its series, `repeats` runs"
    )
    command.add_argument("manifest")
    command.add_argument("--output-root", default="runs")
    command.add_argument("--db", default=DEFAULT_DB, help="the tracking store (SQLite)")
    command.add_argument(
        "--control",
        metavar="ID",
        help="the start row to act on; without it, the command writes one as `terminal`",
    )
    command = commands.add_parser("stop", help="ask the runner of a run to stop; writes one row")
    command.add_argument("run_id")
    command.add_argument("--arm", metavar="NAME", help="stop this arm; else stop the experiment")
    command.add_argument("--db", default=DEFAULT_DB, help="the tracking store (SQLite)")
    command = commands.add_parser("register", help="register a git checkout under a name")
    command.add_argument("kind", choices=list(inventory.KINDS))
    command.add_argument("name")
    command.add_argument("checkout")
    command.add_argument("--db", default=DEFAULT_DB, help="the tracking store (SQLite)")
    command = commands.add_parser(
        "build", help="build one commit of a repository and run its conformance episode"
    )
    command.add_argument("name", nargs="?", help="the registered name; not needed with --control")
    command.add_argument(
        "ref", nargs="?", help="a commit, a branch, or a tag of the checkout; not with --control"
    )
    command.add_argument(
        "--counterpart", metavar="NAME:REF", help="the other kind to mount with; default: its stub"
    )
    command.add_argument("--time-limit", type=float, metavar="S", help="the bound; default 120")
    command.add_argument("--output-root", default="runs")
    command.add_argument("--db", default=DEFAULT_DB, help="the tracking store (SQLite)")
    command.add_argument(
        "--control",
        metavar="ID",
        help="the build row to act on; without it, the command writes one as `terminal`",
    )
    command = commands.add_parser("inventory", help="the repositories and their versions")
    command.add_argument("--db", default=DEFAULT_DB, help="the tracking store (SQLite)")
    args = parser.parse_args(argv)
    try:
        if args.command == "validate":
            experiment = validate_experiment(args.manifest)
            print(
                f"Valid: {experiment.manifest.experiment_id}; {len(experiment.episodes)} episodes"
            )
        elif args.command == "describe":
            print(
                yaml.safe_dump(
                    resolved_manifest(validate_experiment(args.manifest)), sort_keys=False
                ),
                end="",
            )
        elif args.command == "run":
            result = run_prompt_experiment(args.manifest, args.output_root)
            print(result.path)
            return (
                0
                if (
                    result.metadata["status"] == "completed"
                    and result.summary["acceptance_passed"] is not False
                )
                else 1
            )
        elif args.command == "experiment":
            store = TrackingStore(args.db)
            control_id = args.control or control.start(store, args.manifest, "terminal").id
            runs = run_series(args.manifest, args.output_root, control_id=control_id,
                              store=store)  # fmt: skip
            for run in runs:
                print(f"{run.run.id} {run.path}")
            judged = series(runs[0].run.manifest, [(run.run, run.arms) for run in runs])
            for stage in judged["stages"]:
                means = ", ".join(f"{arm['arm']} {arm['mean']} (n={arm['n']})"
                                  for arm in stage["arms"])  # fmt: skip
                line = f"stage {stage['stage']} {stage['name']}: {means}"
                for item in stage["contrasts"]:
                    line += f"; {item['arm']} minus {stage['arms'][0]['arm']} = "
                    line += f"{item['difference']} {item['verdict']}"
                print(line)
            return 0 if all(run.run.status == "completed" for run in runs) else 1
        elif args.command == "stop":
            scope = "arm" if args.arm else "experiment"
            row = control.stop(TrackingStore(args.db), args.run_id, scope, "terminal", args.arm)
            print(row.id)
        elif args.command == "register":
            row = inventory.register(
                TrackingStore(args.db), args.kind, args.name, args.checkout, "terminal"
            )
            print(row.name)
        elif args.command == "build":
            if args.control is None and (args.name is None or args.ref is None):
                parser.error("build needs <name> <ref>, or --control <id> of a build row")
            store = TrackingStore(args.db)
            control_id = (
                args.control
                or control.build(
                    store, args.name, args.ref, "terminal", args.counterpart, args.time_limit
                ).id
            )
            try:
                row = build_version(store, control_id, output_root=args.output_root)
            except BuildRefused as refusal:
                print(f"refused: {refusal}", file=sys.stderr)
                return 2
            outcome = store.controls.row(control_id).outcome
            print(row.id)
            if "counterpart_version" in outcome:
                print(outcome["counterpart_version"])
            if row.passed:
                print("passed")
            else:
                failed = first_failed(row)
                print(f"failed: {failed}" if failed else f"failed: {row.log.strip()[-200:]}")
            return 0 if row.passed and outcome.get("counterpart_passed", True) else 1
        elif args.command == "inventory":
            store = TrackingStore(args.db)
            for repository in inventory.repositories(store):
                print(f"{repository.name}  {repository.kind}  {repository.checkout}")
                for version in inventory.versions(store, repository.name):
                    print(format_version(version))
        else:
            print(json.dumps(load_run(args.run_directory).summary, indent=2, allow_nan=False))
    except (ValueError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
