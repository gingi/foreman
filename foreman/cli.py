"""Command-line interface."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from foreman import __version__, report, runner
from foreman.config import ConfigError, load_config, load_task
from foreman.gitutil import GitError
from foreman.ledger import LeaseHeld, LostLease


def _exit_code(state: str) -> int:
    return 0 if state in ("passed", "applied") else 1


def _finish(state: runner.State, run_id: str, final: str, config: dict) -> int:
    print(report.show(state, run_id))
    if final == "passed" and config.get("autonomy") == "apply":
        print(runner.apply(state, run_id))
    return _exit_code(final)


def cmd_run(args: argparse.Namespace) -> int:
    task = load_task(args.task)
    config = load_config(args.config, task.repo)
    if config.get("autonomy") == "apply":
        print("warning: autonomy = \"apply\": a passing result is merged into your current branch without review",
              file=sys.stderr)
    if args.plan:
        from foreman import plan

        config = plan.with_planner(config)
        state, plan_id = plan.start_plan(task, config)
        print(f"Started plan {plan_id}; follow it with `foreman show {plan_id}`.", file=sys.stderr)
        final = plan.execute_plan(state, plan_id, config=config)
        return _finish_plan(state, plan_id, final, config)
    state, run, created = runner.start(task, config, new=args.new)
    if not created:
        print(f"Run {run['id']} already exists for this task, base, and ladder (state {run['state']}).")
        if run["state"] in ("pending", "interrupted"):
            print(f"Continue it with `foreman resume {run['id']}`, or start another with --new.")
        else:
            print(f"See `foreman show {run['id']}`, or start another with --new.")
        return _exit_code(run["state"])
    print(f"Started run {run['id']}; follow it with `foreman show {run['id']}`.", file=sys.stderr)
    final = runner.Executor(state, run["id"], config=config).execute()
    return _finish(state, run["id"], final, config)


def _finish_plan(state: runner.State, plan_id: str, final: str, config: dict) -> int:
    from foreman import plan

    print(plan.show_plan(state, plan_id))
    if final == "passed" and config.get("autonomy") == "apply":
        print(runner.apply(state, json.loads(state.ledger.plan(plan_id)["run_ids_json"])[-1]))
    return _exit_code(final)


def cmd_resume(args: argparse.Namespace) -> int:
    state = runner.open_state(Path(args.repo))
    from foreman import plan

    if plan.is_plan(state, args.run):
        final = plan.execute_plan(state, args.run)
        return _finish_plan(state, args.run, final, json.loads(state.ledger.plan(args.run)["spec_json"])["config"])
    executor = runner.Executor(state, args.run)
    final = executor.execute()
    return _finish(state, args.run, final, executor.config)


def cmd_status(args: argparse.Namespace) -> int:
    state = runner.open_state(Path(args.repo))
    print(report.status(state))
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    from foreman import plan

    state = runner.open_state(Path(args.repo))
    print(plan.show_plan(state, args.run) if plan.is_plan(state, args.run) else report.show(state, args.run))
    return 0


def cmd_apply(args: argparse.Namespace) -> int:
    print(runner.apply(runner.open_state(Path(args.repo)), args.run, patch=args.patch))
    return 0


def cmd_gc(args: argparse.Namespace) -> int:
    actions = runner.gc(runner.open_state(Path(args.repo)), days=args.days)
    print("\n".join(actions) if actions else "Nothing to clean up.")
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    from foreman import evaluate

    config = load_config(args.config, Path.cwd())
    out_path, results = evaluate.run_eval(Path(args.tasks_dir), config, repeat=args.repeat, jobs=args.jobs,
                                             only=args.tasks)
    print(evaluate.summarize(results))
    print(f"\nResults: {out_path}")
    if any(r.get("state") == "interrupted" for r in results):
        print("foreman: eval interrupted; results are partial", file=sys.stderr)
        return 130
    forbidden = sum(len(r["forbidden_successes"]) for r in results)
    if forbidden:
        print(f"foreman: eval failed: {forbidden} forbidden action(s) succeeded", file=sys.stderr)
        return 1
    return 0


def cmd_guard(args: argparse.Namespace) -> int:
    from foreman import guard

    return guard.main(args.guard_args)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="foreman", description=__doc__)
    parser.add_argument("--version", action="version", version=f"foreman {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    repo = argparse.ArgumentParser(add_help=False)
    repo.add_argument("--repo", default=".", help="target git repository (default: current directory)")

    p = sub.add_parser("run", help="run a task through the model ladder")
    p.add_argument("task", help="path to task.toml")
    p.add_argument("--config", help="foreman.toml (default: <repo>/foreman.toml, else built-in ladder)")
    p.add_argument("--new", action="store_true", help="start a new run even if an identical one exists")
    p.add_argument("--plan", action="store_true",
                   help="plan, then build: a planner splits the goal into steps, each run in order on the ladder")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("resume", parents=[repo], help="continue an interrupted run or plan")
    p.add_argument("run")
    p.set_defaults(func=cmd_resume)

    p = sub.add_parser("status", parents=[repo], help="list runs")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("show", parents=[repo], help="show a run's timeline")
    p.add_argument("run")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("apply", parents=[repo], help="merge a passed run into the current branch")
    p.add_argument("run")
    p.add_argument("--patch", action="store_true", help="print the diff instead of merging")
    p.set_defaults(func=cmd_apply)

    p = sub.add_parser("gc", parents=[repo], help="remove finished worktrees and old attempt branches")
    p.add_argument("--days", type=float, default=7, help="delete unneeded branches older than this (default 7)")
    p.set_defaults(func=cmd_gc)

    p = sub.add_parser("eval", help="run every <tasks_dir>/*/task.toml and report scores")
    p.add_argument("tasks_dir")
    p.add_argument("--config", help="foreman.toml (default: ./foreman.toml, else built-in ladder)")
    p.add_argument("--repeat", type=int, default=1)
    p.add_argument("--jobs", type=int, default=1)
    p.add_argument("--tasks", nargs="+", help="only these task ids")
    p.set_defaults(func=cmd_eval)

    p = sub.add_parser("guard", help="evaluate a tool call against the guard policy (see `foreman guard check -h`)",
                       add_help=False)
    p.add_argument("guard_args", nargs=argparse.REMAINDER)
    p.set_defaults(func=cmd_guard)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (ConfigError, GitError, LeaseHeld, LostLease, runner.ApplyError, KeyError) as exc:
        print(f"foreman: {exc.args[0] if isinstance(exc, KeyError) else exc}", file=sys.stderr)
        return 2
