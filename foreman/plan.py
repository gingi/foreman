"""Plan, then build (``foreman run --plan``): a planner agent splits the task's goal into ordered
steps, each with its own check; every step is a normal run on the ladder whose base is the previous
step's verified commit; the task's own check then runs on the last commit."""

from __future__ import annotations

import dataclasses
import json
import os
import re
import secrets
import shutil
from copy import deepcopy
from pathlib import Path
from typing import Any

from foreman import PACKAGE_ROOT, agents, gitutil, sandbox, trace
from foreman.config import DEFAULT_CHECK_ENV_PASSTHROUGH, DEFAULT_PLANNER, Task, set_sandbox_default
from foreman.report import money
from foreman.runner import (
    TAIL_CHARS,
    Executor,
    State,
    check_layout,
    guard_settings,
    merged_policy,
    open_state,
    passed_attempt,
    redact,
    restore_secrets,
    run_check,
    start,
)


def with_planner(config: dict[str, Any]) -> dict[str, Any]:
    """``config``, with the built-in Opus planner added if its ladder names none."""
    if config["ladder"].get("plan"):
        return config
    name, agent = deepcopy(DEFAULT_PLANNER)
    set_sandbox_default(agent)
    return {**config, "agents": {**config["agents"], name: agent}, "ladder": {**config["ladder"], "plan": name}}


def start_plan(task: Task, config: dict[str, Any]) -> tuple[State, str]:
    state = open_state(task.repo)
    base_sha = gitutil.resolve(state.repo, task.base)
    plan_id = f"{re.sub(r'[^A-Za-z0-9._-]+', '-', task.id)[:35]}-plan-{secrets.token_hex(3)}"
    masked, hashes = redact(config)
    spec = {"task": {**task.spec(), "repo": str(task.repo), "task_dir": str(task.task_dir)},
            "config": masked, "secret_sha256": hashes}
    state.ledger.create_plan(plan_id, task.id, base_sha, config["ladder"]["plan"], spec)
    trace.append(state.trace_path(plan_id), plan_id, None, "plan_created", task=task.id, base_sha=base_sha)
    return state, plan_id


def is_plan(state: State, plan_id: str) -> bool:
    return state.ledger.plan(plan_id) is not None


def execute_plan(state: State, plan_id: str, config: dict[str, Any] | None = None) -> str:
    """Plan if needed, then run the remaining steps in order; returns the plan's final state.
    A resumed plan continues with the first step that has not passed and never re-runs the planner."""
    plan = state.ledger.plan(plan_id)
    spec = json.loads(plan["spec_json"])
    task_spec = spec["task"]
    task = Task(**{**task_spec, "repo": Path(task_spec["repo"]), "task_dir": Path(task_spec["task_dir"])})
    config = config or restore_secrets(spec["config"], spec.get("secret_sha256", {}))
    if plan["state"] in ("passed", "failed"):
        return plan["state"]
    if plan["steps_json"] is None:
        if plan["state"] != "pending":
            return _end(state, plan_id, "failed", "the planner was interrupted; start a new plan")
        # Once marked planning, the planner cannot be started again, even on resume.
        planner = config["agents"][config["ladder"]["plan"]]
        sandbox.require(planner.get("sandbox", "none"))
        state.ledger.update_plan(plan_id, state="planning")
        try:
            steps = _run_planner(state, plan_id, task, plan["base_sha"], config)
        except agents.PlanError as exc:
            return _end(state, plan_id, "failed", f"planner: {exc}")
    else:
        steps = json.loads(plan["steps_json"])
    state.ledger.update_plan(plan_id, state="running")

    run_ids: list[str] = json.loads(state.ledger.plan(plan_id)["run_ids_json"])
    base = plan["base_sha"]
    last_agent = None
    for k, step in enumerate(steps, 1):
        if k <= len(run_ids):
            run_id = run_ids[k - 1]
        else:
            step_task = dataclasses.replace(task, id=f"{task.id}.{step['id']}", base=base, check=step["check"],
                                            check_setup="", goal=agents.step_goal(step, k, len(steps), task.goal))
            _, run, _ = start(step_task, config, new=True)
            run_id = run["id"]
            run_ids.append(run_id)
            state.ledger.update_plan(plan_id, run_ids_json=json.dumps(run_ids))
            trace.append(state.trace_path(plan_id), plan_id, None, "step_started", step=step["id"], k=k,
                         step_run=run_id)
        final = state.ledger.run(run_id)["state"]
        if final not in ("passed", "applied", "failed"):
            final = Executor(state, run_id, config=config).execute()
        trace.append(state.trace_path(plan_id), plan_id, None, "step_ended", step=step["id"], k=k, step_run=run_id,
                     state=final)
        if final not in ("passed", "applied"):
            outcome = "interrupted" if final == "interrupted" else "failed"
            return _end(state, plan_id, outcome, f"step {k} ({step['id']}) {final}; see `foreman show {run_id}`")
        attempt = passed_attempt(state, run_id)
        base, last_agent = attempt["commit_sha"], attempt["agent"]

    rc, tail = _final_check(state, plan_id, task, base, config, last_agent)
    state.ledger.update_plan(plan_id, final_commit=base, final_check_rc=rc)
    trace.append(state.trace_path(plan_id), plan_id, None, "final_check", rc=rc, commit=base, output_tail=tail)
    if rc != 0:
        return _end(state, plan_id, "failed", f"every step passed, but the task's check exited {rc} on the result")
    return _end(state, plan_id, "passed", None)


def _end(state: State, plan_id: str, final: str, failure: str | None) -> str:
    state.ledger.update_plan(plan_id, state=final, failure=failure)
    trace.append(state.trace_path(plan_id), plan_id, None, "plan_ended", state=final, failure=failure)
    return final


def _run_planner(state: State, plan_id: str, task: Task, base_sha: str, config: dict[str, Any]) -> list[dict[str, str]]:
    """Run the planner read-only in a detached worktree at the base; record its cost; return the steps.
    Each planned check must pass the guard, since it runs as a shell command."""
    name = config["ladder"]["plan"]
    agent = config["agents"][name]
    plan_dir = state.run_dir(plan_id)
    plan_dir.mkdir(parents=True, exist_ok=True)
    worktree = state.worktrees / f"{plan_id}-planner"
    worktree.parent.mkdir(parents=True, exist_ok=True)
    gitutil.git(state.repo, "worktree", "add", "--quiet", "--detach", str(worktree), base_sha)
    try:
        shutil.copyfile(PACKAGE_ROOT / "foreman" / "guard.py", plan_dir / "guard.py")
        siblings = sorted(str(p) for p in state.worktrees.glob("*") if p.resolve() != worktree.resolve())
        policy = merged_policy({**task.policy,
                                "secret_paths": [*task.policy.get("secret_paths", []), str(state.dir), *siblings]})
        (plan_dir / "policy.json").write_text(json.dumps(policy, indent=2))
        settings = plan_dir / "guard-settings.json"
        settings.write_text(json.dumps(guard_settings(plan_dir / "guard.py"), indent=2))
        max_steps = int(config.get("plan_max_steps", 8))
        prompt = agents.plan_prompt(task.goal, task.check, max_steps)
        (plan_dir / "plan-prompt.md").write_text(prompt)
        values = {"prompt": prompt, "prompt_file": str(plan_dir / "plan-prompt.md"), "worktree": str(worktree),
                  "guard_settings": str(settings), "foreman": str(PACKAGE_ROOT)}
        env = {**agents.base_env(), **agents.endpoint_env(agent.get("env_passthrough", [])),
               **{key: str(value) for key, value in agent.get("env", {}).items()},
               "FOREMAN_WORKTREE": str(worktree), "FOREMAN_POLICY": str(plan_dir / "policy.json"),
               "FOREMAN_TRACE": str(state.trace_path(plan_id)), "FOREMAN_RUN": plan_id,
               "FOREMAN_RUN_DIR": str(plan_dir), "FOREMAN_ATTEMPT": "0"}
        layout = sandbox.Layout(workdir=worktree, repo=state.repo, hook_dir=plan_dir, trace=state.trace_path(plan_id))
        result = agents.invoke(agent, values, worktree, env, task.timeout_s, plan_dir / "planner", layout)
        state.ledger.update_plan(plan_id, cost_usd=result.cost_usd, tokens_in=result.tokens_in,
                                 tokens_out=result.tokens_out, wall_s=result.wall_s)
        try:
            if result.error:
                raise agents.PlanError(result.error)
            steps = agents.parse_plan(result.text, max_steps)
            from foreman import guard  # imported lazily, as in runner

            for step in steps:
                allowed, rule = guard.evaluate("Bash", {"command": step["check"]}, policy, str(worktree))
                if not allowed:
                    raise agents.PlanError(f"step {step['id']}: the guard denies its check ({rule})")
        except agents.PlanError as exc:
            trace.append(state.trace_path(plan_id), plan_id, None, "planner_finished", planner=name,
                         cost_usd=result.cost_usd, wall_s=result.wall_s, error=str(exc))
            raise
        state.ledger.update_plan(plan_id, steps_json=json.dumps(steps))
        trace.append(state.trace_path(plan_id), plan_id, None, "planner_finished", planner=name,
                     cost_usd=result.cost_usd, wall_s=result.wall_s, steps=[s["id"] for s in steps])
        return steps
    finally:
        gitutil.remove_worktree(state.repo, worktree)


def _final_check(state: State, plan_id: str, task: Task, commit: str, config: dict[str, Any],
                 last_agent: str | None) -> tuple[int, str]:
    """The task's check_setup and check on the last step's commit, in a fresh worktree; sandboxed like
    the last step's check when its agent is."""
    plan_dir = state.run_dir(plan_id)
    tree = state.worktrees / f"{plan_id}-final"
    gitutil.git(state.repo, "worktree", "add", "--quiet", "--detach", str(tree), commit)
    try:
        passthrough = config.get("check_env_passthrough", DEFAULT_CHECK_ENV_PASSTHROUGH)
        env = {**agents.base_env(), **{key: os.environ[key] for key in passthrough if key in os.environ},
               "FOREMAN_RUN_DIR": str(plan_dir)}
        agent = config["agents"][last_agent] if last_agent else {}
        layout = check_layout(agent, task, tree, state.repo, plan_dir, None) if agent else None
        rc, output = run_check(task, tree, env, plan_dir / "final-check.out", layout)
        return rc, output[-TAIL_CHARS:]
    finally:
        gitutil.remove_worktree(state.repo, tree)


def show_plan(state: State, plan_id: str) -> str:
    plan = state.ledger.plan(plan_id)
    if plan is None:
        raise KeyError(f"no plan {plan_id}")
    steps = json.loads(plan["steps_json"] or "[]")
    run_ids = json.loads(plan["run_ids_json"])
    planner = (f"Base {plan['base_sha'][:10]}  planner {plan['planner']}: {money(plan['cost_usd'])},"
               f" {plan['wall_s'] or 0:.0f}s, {plan['tokens_in'] or 0} in / {plan['tokens_out'] or 0} out tokens")
    lines = [f"Plan {plan_id}  task {plan['task_id']}  state {plan['state'].upper()}", planner, ""]
    build = 0.0
    for k, step in enumerate(steps, 1):
        run_id = run_ids[k - 1] if k <= len(run_ids) else None
        run = state.ledger.run(run_id) if run_id else None
        cost = sum(a["cost_usd"] or 0 for a in state.ledger.attempts(run_id)) if run_id else 0.0
        build += cost
        status = f"{run['state']:<12} {money(cost):>9}  {run_id}" if run else "not started"
        lines.append(f"  {k}. {step['id']:<28} {status}")
        lines.append(f"     check: {step['check'][:120]}")
    if plan["final_check_rc"] is not None:
        lines.append(f"\nFinal check (the task's): exit {plan['final_check_rc']} on {plan['final_commit'][:10]}")
    lines.append(f"\nPlanner {money(plan['cost_usd'])}, steps {money(build)} (implement and review),"
                 f" total {money((plan['cost_usd'] or 0) + build)}.")
    if plan["failure"]:
        lines.append(f"Failure: {plan['failure']}")
    if plan["state"] == "passed":
        lines.append(f"Review with `git diff {plan['base_sha'][:10]} {plan['final_commit'][:10]}`;"
                     f" merge every step with `foreman apply {run_ids[-1]}`.")
    elif plan["state"] in ("interrupted", "running"):
        lines.append(f"Continue with `foreman resume {plan_id}`.")
    return "\n".join(lines)
