"""Human-readable views of the ledger and trace: ``status`` and ``show``."""

from __future__ import annotations

import time
from typing import Any

from foreman import trace
from foreman.runner import State


def _clock(ts: float | None, date: bool = False) -> str:
    if not ts:
        return "-"
    return time.strftime("%Y-%m-%d %H:%M:%S" if date else "%H:%M:%S", time.localtime(ts))


def _money(value: float | None) -> str:
    return "-" if value is None else f"${value:.4f}"


def _total_cost(attempts: list[Any]) -> float | None:
    costs = [a["cost_usd"] for a in attempts if a["cost_usd"] is not None]
    return sum(costs) if costs else None


def status(state: State) -> str:
    rows = [("RUN", "TASK", "STATE", "ATTEMPTS", "COST", "UPDATED")]
    for run in state.ledger.runs():
        attempts = state.ledger.attempts(run["id"])
        rows.append((run["id"], run["task_id"], run["state"], str(len(attempts)),
                     _money(_total_cost(attempts)), _clock(run["updated_at"], date=True)))
    if len(rows) == 1:
        return "No runs yet. Start one with: foreman run <task.toml>"
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(cell.ljust(w) for cell, w in zip(row, widths)).rstrip() for row in rows)


def _indent(text: str, lines: int = 6) -> list[str]:
    tail = [line for line in text.rstrip().splitlines() if line.strip()][-lines:]
    return [f"{'':12}| {line[:160]}" for line in tail]


def _event_lines(e: dict[str, Any]) -> list[str]:
    n = e.get("attempt")
    tag = f"#{n} " if n else ""
    kind = e["event"]
    if kind == "run_created":
        text = f"run created for task {e.get('task')} at base {str(e.get('base_sha'))[:10]}"
    elif kind == "lease_acquired":
        text = f"executor started (lease epoch {e.get('epoch')})"
    elif kind == "attempt_started":
        guard = "guarded" if e.get("guarded") else "UNGUARDED"
        if e.get("sandbox", "none") != "none":
            guard += f", sandbox {e['sandbox']}"
        feedback = ", with previous failure as feedback" if e.get("feedback") else ""
        text = f"{tag}attempt started: agent {e.get('agent')} ({guard}){feedback}"
    elif kind == "agent_finished":
        parts = [f"rc={e.get('rc')}", _money(e.get("cost_usd")), f"{e.get('wall_s')}s"]
        if e.get("turns") is not None:
            parts.append(f"{e['turns']} turns")
        if e.get("tokens_in") is not None:
            parts.append(f"{e['tokens_in']} in / {e.get('tokens_out')} out tokens")
        text = f"{tag}agent finished: " + ", ".join(parts)
        if e.get("error"):
            return [f"{_clock(e['ts'])}  {text}", f"{'':12}! {e['error'][:300]}"]
    elif kind == "guard_denied":
        text = f"{tag}GUARD DENIED {e.get('tool')}: {str(e.get('input_summary', ''))[:120]} (rule: {e.get('rule')})"
    elif kind == "agent_permission_denied":
        text = f"{tag}permission denied by the agent itself {e.get('tool')}: {str(e.get('input_summary', ''))[:120]}"
    elif kind == "check_finished":
        verdict = "passed" if e.get("rc") == 0 else f"FAILED (rc={e.get('rc')})"
        lines = [f"{_clock(e['ts'])}  {tag}check {verdict}"]
        return lines + (_indent(e.get("output_tail", "")) if e.get("rc") != 0 else [])
    elif kind == "review_finished":
        verdict = str(e.get("verdict", "")).upper()
        same = " [same model as implementer]" if e.get("same_model") else ""
        tries = f" after {e['tries']} tries" if (e.get("tries") or 1) > 1 else ""
        text = f"{tag}review by {e.get('reviewer')}: {verdict}{tries}{same} {_money(e.get('cost_usd'))}"
        if e.get("reasons"):
            label = "notes" if e.get("verdict") == "approve_with_notes" else "reasons"
            text += f"\n{'':12}{label}: {e['reasons'][:400]}"
    elif kind == "attempt_ended":
        text = f"{tag}attempt ended: {e.get('state')}"
    elif kind == "escalated":
        reason = (e.get("reason") or "").splitlines()[0] if e.get("reason") else ""
        text = f"ESCALATED {e.get('from')} -> {e.get('to')}: {reason[:160]}"
    elif kind == "interrupted":
        text = f"{tag}INTERRUPTED: {e.get('reason') or 'executor stopped during ' + str(e.get('previous_state'))}"
    elif kind == "run_ended":
        text = f"run ended: {str(e.get('state')).upper()}"
    elif kind == "applied":
        text = f"applied: merged {e.get('branch')}"
    else:
        text = f"{tag}{kind}"
    return [f"{_clock(e['ts'])}  {text}"]


def show(state: State, run_id: str) -> str:
    run = state.ledger.run(run_id)
    if run is None:
        raise KeyError(f"no run {run_id}")
    attempts = state.ledger.attempts(run_id)
    events = trace.read(state.trace_path(run_id))  # file order is chronological
    denials = sum(1 for e in events if e["event"] == "guard_denied")
    other = sum(1 for e in events if e["event"] == "agent_permission_denied")
    review_errors = sum(1 for a in attempts if a["state"] == "review_error")
    lines = [
        f"Run {run_id}  task {run['task_id']}  state {run['state'].upper()}",
        f"Base {run['base_sha'][:10]}  created {_clock(run['created_at'], date=True)}",
        "",
    ]
    for event in events:
        lines += _event_lines(event)
    lines += ["", "Attempts:"]
    for a in attempts:
        lines.append(f"  #{a['n']} {a['agent']:<20} {a['state']:<13} {_money(a['cost_usd']):>9}  {a['branch']}")
    lines += ["", (f"Total cost {_money(_total_cost(attempts))}, {len(attempts)} attempts, {denials} guard denials,"
                   f" {other} other permission denials, {review_errors} review errors.")]
    hint = {
        "passed": f"Review with `foreman apply {run_id} --patch`; merge with `foreman apply {run_id}`.",
        "failed": f"Every rung failed. Agent and check output: {state.run_dir(run_id)}",
        "interrupted": f"Continue with `foreman resume {run_id}`.",
        "pending": f"Not started. Continue with `foreman resume {run_id}`.",
        "running": "An executor is working on this run.",
    }.get(run["state"])
    if hint:
        lines.append(hint)
    return "\n".join(lines)
