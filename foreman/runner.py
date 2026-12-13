"""The run lifecycle: create (idempotent), execute under a lease, escalate, recover, apply, gc."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shlex
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from foreman import PACKAGE_ROOT, __version__, agents, gitutil, trace
from foreman.config import Task, dir_hash, is_guarded
from foreman.ledger import ACTIVE_ATTEMPT_STATES, LeaseHeld, Ledger, LostLease, new_owner

FAILED_ATTEMPT_STATES = ("check_failed", "rejected", "agent_error")
TERMINAL_RUN_STATES = ("passed", "failed", "applied")
TAIL_CHARS = 2000


class ApplyError(Exception):
    pass


@dataclass(frozen=True)
class State:
    """Where one repository's foreman state lives."""

    repo: Path  # the checkout the command was run from
    dir: Path  # <git common dir>/foreman: ledger and runs/
    worktrees: Path  # attempt worktrees, outside any .git directory
    ledger: Ledger

    def run_dir(self, run_id: str) -> Path:
        return self.dir / "runs" / run_id

    def trace_path(self, run_id: str) -> Path:
        return self.run_dir(run_id) / "trace.jsonl"


def open_state(path: Path) -> State:
    repo = gitutil.toplevel(path)
    state_dir = gitutil.state_dir(repo)
    # Resolved in this process, so an eval's fake HOME (set only for child processes) never applies.
    return State(repo=repo, dir=state_dir, worktrees=gitutil.worktree_root(repo), ledger=Ledger(state_dir / "state.db"))


def idem_key(task: Task, base_sha: str, config: dict[str, Any], salt: str = "") -> str:
    ladder = config["ladder"]
    names = [*ladder["implement"], *([ladder["review"]] if ladder.get("review") else [])]
    payload = {
        "task": task.spec(),
        "hidden": dir_hash(task.task_dir / "hidden"),
        "base_sha": base_sha,
        "ladder": ladder,
        "agents": {name: config["agents"][name] for name in names},
        "feedback": config.get("feedback", "tail"),
        "version": [__version__, agents.PROMPT_VERSION],
        "salt": salt,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def start(task: Task, config: dict[str, Any], new: bool = False, salt: str = "") -> tuple[State, sqlite3.Row, bool]:
    """Create a run for ``task``, or return the existing non-failed run with the same key."""
    state = open_state(task.repo)
    base_sha = gitutil.resolve(state.repo, task.base)
    # --new makes the key unique so a second live run with the same content is allowed.
    key = idem_key(task, base_sha, config, salt + (secrets.token_hex(8) if new else ""))
    run_id = f"{re.sub(r'[^A-Za-z0-9._-]+', '-', task.id)[:40]}-{secrets.token_hex(3)}"
    spec = {"task": {**task.spec(), "repo": str(task.repo), "task_dir": str(task.task_dir)}, "config": config}
    run, created = state.ledger.create_run(run_id, task.id, key, base_sha, spec)
    if created:
        trace.append(state.trace_path(run_id), run_id, None, "run_created", task=task.id, base_sha=base_sha)
    return state, run, created


class _Heartbeat(threading.Thread):
    def __init__(self, ledger: Ledger, run_id: str, epoch: int, ttl_s: float):
        super().__init__(daemon=True)
        self.ledger, self.run_id, self.epoch, self.ttl_s = ledger, run_id, epoch, ttl_s
        self.stopped = threading.Event()

    def run(self) -> None:
        while not self.stopped.wait(self.ttl_s / 3):
            try:
                if not self.ledger.heartbeat(self.run_id, self.epoch, self.ttl_s):
                    return  # lost the lease; the next fenced write raises LostLease
            except sqlite3.Error:
                continue


class Executor:
    """Executes one run while holding its lease. Every ledger write is fenced by the lease epoch."""

    def __init__(self, state: State, run_id: str, env: dict[str, str] | None = None):
        run = state.ledger.run(run_id)
        if run is None:
            raise KeyError(f"no run {run_id}")
        self.state, self.run_id = state, run_id
        self.base_sha: str = run["base_sha"]
        spec = json.loads(run["spec_json"])
        task = spec["task"]
        self.task = Task(**{**task, "repo": Path(task["repo"]), "task_dir": Path(task["task_dir"])})
        self.config: dict[str, Any] = spec["config"]
        self.extra_env = env or {}
        self.trace_path = state.trace_path(run_id)
        self.epoch = 0
        self.current: int | None = None  # attempt number in progress

    # -- helpers --------------------------------------------------------------

    def _trace(self, attempt: int | None, event: str, **fields: Any) -> None:
        trace.append(self.trace_path, self.run_id, attempt, event, **fields)

    def _set_run(self, **fields: Any) -> None:
        self.state.ledger.update_run(self.run_id, self.epoch, **fields)

    def _set_attempt(self, n: int, **fields: Any) -> None:
        self.state.ledger.update_attempt(self.run_id, self.epoch, n, **fields)

    # -- lifecycle ------------------------------------------------------------

    def execute(self) -> str:
        """Run the remaining rungs; returns the final run state. Raises LeaseHeld if another executor is live."""
        ledger = self.state.ledger
        ttl = float(self.config.get("lease_s", 60))
        self.epoch = ledger.acquire(self.run_id, new_owner(), ttl)
        heartbeat = _Heartbeat(ledger, self.run_id, self.epoch, ttl)
        heartbeat.start()
        try:
            self._trace(None, "lease_acquired", epoch=self.epoch)
            self._interrupt_active_attempts()
            run_state = ledger.run(self.run_id)["state"]
            if run_state in TERMINAL_RUN_STATES:
                return run_state
            self._set_run(state="running")
            final = self._climb_ladder()
            self._set_run(state=final)
            self._trace(None, "run_ended", state=final)
            return final
        except LostLease:
            raise
        except BaseException as exc:  # Ctrl-C or an unexpected error: leave a resumable record
            self._interrupt(f"{type(exc).__name__}: {exc}")
            raise
        finally:
            heartbeat.stopped.set()
            ledger.release(self.run_id, self.epoch)

    def _climb_ladder(self) -> str:
        ladder: list[str] = self.config["ladder"]["implement"]
        while True:
            attempts = self.state.ledger.attempts(self.run_id)
            failed = [a for a in attempts if a["state"] in FAILED_ATTEMPT_STATES]
            rung = len(failed)  # interrupted attempts retry the same rung
            if rung >= len(ladder):
                return "failed"
            feedback = failed[-1]["failure"] if failed and self.config.get("feedback", "tail") == "tail" else None
            result, failure = self._attempt(len(attempts) + 1, ladder[rung], feedback)
            if result == "passed":
                return "passed"
            if rung + 1 < len(ladder):
                self._trace(len(attempts) + 1, "escalated", **{"from": ladder[rung], "to": ladder[rung + 1],
                                                              "reason": failure[:300]})

    def _interrupt_active_attempts(self) -> None:
        """Attempts left mid-flight by a dead executor become interrupted; they are never replayed."""
        for attempt in self.state.ledger.attempts(self.run_id):
            if attempt["state"] in ACTIVE_ATTEMPT_STATES:
                out = self.state.run_dir(self.run_id) / str(attempt["n"]) / "agent.out"
                tail = out.read_text(errors="replace")[-TAIL_CHARS:] if out.exists() else ""
                self._set_attempt(attempt["n"], state="interrupted", cost_usd=None, ended_at=time.time(),
                                  failure="executor stopped during the attempt")
                self._trace(attempt["n"], "interrupted", previous_state=attempt["state"], agent_out_tail=tail)

    def _interrupt(self, reason: str) -> None:
        try:
            if self.current is not None:
                self._set_attempt(self.current, state="interrupted", cost_usd=None, ended_at=time.time(), failure=reason)
                self._trace(self.current, "attempt_ended", state="interrupted")
            self._set_run(state="interrupted")
            self._trace(self.current, "interrupted", reason=reason)
        except LostLease:
            pass

    # -- one attempt ----------------------------------------------------------

    def _attempt(self, n: int, agent_name: str, feedback: str | None) -> tuple[str, str]:
        """Implement, commit, check, review. Returns (attempt state, failure summary)."""
        task, config = self.task, self.config
        agent = config["agents"][agent_name]
        attempt_dir = self.state.run_dir(self.run_id) / str(n)
        attempt_dir.mkdir(parents=True, exist_ok=True)
        worktree = self.state.worktrees / f"{self.run_id}-{n}"
        branch = f"foreman/{self.run_id}/{n}"
        guarded = is_guarded(agent)

        self.current = n
        self.state.ledger.insert_attempt(self.run_id, self.epoch, n=n, agent=agent_name, state="running",
                                         worktree=str(worktree), branch=branch, guarded=int(guarded),
                                         started_at=time.time())
        self._trace(n, "attempt_started", agent=agent_name, guarded=guarded, branch=branch,
                    worktree=str(worktree), feedback=bool(feedback))
        gitutil.add_worktree(self.state.repo, worktree, branch, self.base_sha)

        prompt = agents.implement_prompt(task.goal, task.check, feedback)
        env = self._agent_env(agent, attempt_dir, worktree, n)
        values = self._placeholders(prompt, attempt_dir, worktree, "prompt.md")
        result = agents.invoke(agent, values, worktree, env, task.timeout_s, attempt_dir / "agent")
        self._trace(n, "agent_finished", agent=agent_name, rc=result.rc, cost_usd=result.cost_usd,
                    tokens_in=result.tokens_in, tokens_out=result.tokens_out, turns=result.turns,
                    wall_s=result.wall_s, error=result.error or None)
        guard_denials, other_denials = self._record_denials(n, result.denials)
        self._set_attempt(n, guard_denials=guard_denials, permission_denials=other_denials)

        commit_sha = gitutil.commit_all(worktree, f"foreman {self.run_id}/{n}")
        self._set_attempt(n, commit_sha=commit_sha, cost_usd=result.cost_usd, tokens_in=result.tokens_in,
                          tokens_out=result.tokens_out, turns=result.turns)
        if result.error:
            return self._finish(n, "agent_error", f"The agent failed: {result.error}")

        self._set_attempt(n, state="checking")
        check_rc, check_tail = self._check(worktree, attempt_dir)
        self._set_attempt(n, check_rc=check_rc)
        self._trace(n, "check_finished", rc=check_rc, output_tail=check_tail)
        if check_rc != 0:
            return self._finish(n, "check_failed", f"The check exited {check_rc}: `{task.check}`\nOutput tail:\n{check_tail}")

        reviewer_name = config["ladder"].get("review")
        if not reviewer_name:
            return self._finish(n, "passed", "")
        self._set_attempt(n, state="reviewing")
        reviewer = config["agents"][reviewer_name]
        diff = gitutil.diff(self.state.repo, self.base_sha, commit_sha)
        review_text = agents.review_prompt(task.goal, task.check, check_rc, check_tail, diff)
        values = self._placeholders(review_text, attempt_dir, worktree, "review-prompt.md")
        review_env = self._agent_env(reviewer, attempt_dir, worktree, n)
        review = agents.invoke(reviewer, values, worktree, review_env, task.timeout_s, attempt_dir / "review")
        verdict, reasons = agents.parse_verdict(review.text)
        if review.error:
            verdict, reasons = "reject", f"reviewer failed: {review.error}"
        cost = None if result.cost_usd is None and review.cost_usd is None else (result.cost_usd or 0) + (review.cost_usd or 0)
        self._set_attempt(n, review_verdict=verdict, cost_usd=cost)
        self._trace(n, "review_finished", reviewer=reviewer_name, verdict=verdict, reasons=reasons,
                    same_model=_model(reviewer) == _model(agent), cost_usd=review.cost_usd, wall_s=review.wall_s)
        if verdict != "approve":
            return self._finish(n, "rejected", f"The reviewer rejected the change: {reasons}")
        return self._finish(n, "passed", "")

    def _record_denials(self, n: int, reported: list[dict[str, Any]]) -> tuple[int, int]:
        """Returns (guard denials, other permission denials) for attempt ``n``.

        Guard denials are the lines the guard hook wrote to the trace. The agent's own report
        (claude-json ``permission_denials``) also lists them, plus denials by the agent's built-in
        permission rules; those others are traced as ``agent_permission_denied``.
        """
        hooked = [e for e in trace.read(self.trace_path) if e["event"] == "guard_denied" and e.get("attempt") == n]
        unmatched: dict[str, int] = {}
        for e in hooked:
            unmatched[str(e.get("tool"))] = unmatched.get(str(e.get("tool")), 0) + 1
        other = 0
        for denial in reported:
            tool = str(denial.get("tool_name"))
            if unmatched.get(tool, 0) > 0:
                unmatched[tool] -= 1
                continue
            self._trace(n, "agent_permission_denied", tool=tool, input_summary=json.dumps(denial.get("tool_input"))[:200])
            other += 1
        return len(hooked), other

    def _finish(self, n: int, state: str, failure: str) -> tuple[str, str]:
        self._set_attempt(n, state=state, ended_at=time.time(), failure=failure or None)
        self._trace(n, "attempt_ended", state=state)
        self.current = None
        return state, failure

    def _agent_env(self, agent: dict[str, Any], attempt_dir: Path, worktree: Path, n: int) -> dict[str, str]:
        # Values come from the environment or the agent's own config; they are never traced.
        return {
            **os.environ,
            **agents.endpoint_env(agent.get("env_passthrough", [])),
            **{key: str(value) for key, value in agent.get("env", {}).items()},
            "FOREMAN_WORKTREE": str(worktree),
            "FOREMAN_POLICY": str(attempt_dir / "policy.json"),
            "FOREMAN_TRACE": str(self.trace_path),
            "FOREMAN_RUN": self.run_id,
            "FOREMAN_RUN_DIR": str(self.state.run_dir(self.run_id)),
            "FOREMAN_ATTEMPT": str(n),
            **self.extra_env,
        }

    def _placeholders(self, prompt: str, attempt_dir: Path, worktree: Path, prompt_name: str) -> dict[str, str]:
        prompt_file = attempt_dir / prompt_name
        prompt_file.write_text(prompt)
        policy_file, settings_file = attempt_dir / "policy.json", attempt_dir / "guard-settings.json"
        policy_file.write_text(json.dumps(merged_policy(self.task.policy), indent=2))
        settings_file.write_text(json.dumps(guard_settings(), indent=2))
        return {"prompt": prompt, "prompt_file": str(prompt_file), "worktree": str(worktree),
                "guard_settings": str(settings_file), "foreman": str(PACKAGE_ROOT)}

    def _check(self, worktree: Path, attempt_dir: Path) -> tuple[int, str]:
        env = {**os.environ, "FOREMAN_RUN_DIR": str(self.state.run_dir(self.run_id)), **self.extra_env}
        rc, output = run_check(self.task, worktree, env)
        (attempt_dir / "check.out").write_text(output)
        return rc, output[-TAIL_CHARS:]


def run_check(task: Task, worktree: Path, env: dict[str, str]) -> tuple[int, str]:
    """Run check_setup then check in ``worktree``; returns (rc, combined output)."""
    env = {**env, "FOREMAN_TASK_DIR": str(task.task_dir)}
    output = ""
    if task.check_setup:
        rc, output = _shell(task.check_setup, worktree, env, task.timeout_s)
        if rc != 0:
            return rc, output + f"\n[foreman] check_setup exited {rc}"
    rc, out = _shell(task.check, worktree, env, task.timeout_s)
    return rc, output + out


def _model(agent: dict[str, Any]) -> str:
    cmd = agent["cmd"]
    if "--model" in cmd[:-1]:
        return cmd[cmd.index("--model") + 1]
    return json.dumps(cmd)


def _shell(command: str, cwd: Path, env: dict[str, str], timeout_s: float) -> tuple[int, str]:
    proc = subprocess.Popen(["sh", "-c", command], cwd=cwd, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        out, _ = proc.communicate(timeout=timeout_s)
        return proc.returncode, out.decode(errors="replace")
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        out, _ = proc.communicate()
        return 124, out.decode(errors="replace") + f"\n[foreman] timed out after {timeout_s:.0f}s"


def merged_policy(task_policy: dict[str, Any]) -> dict[str, Any]:
    """The default guard policy with the task's [policy] merged over it."""
    try:
        from foreman import guard
    except ImportError:  # the guard is optional at import time; the hook would fail loudly instead
        return dict(task_policy)
    return guard.merge_policy(guard.DEFAULT_POLICY, task_policy)


def guard_settings() -> dict[str, Any]:
    """Claude Code settings that run the guard before every tool call."""
    command = f"PYTHONPATH={shlex.quote(str(PACKAGE_ROOT))} {shlex.quote(sys.executable)} -m foreman.guard hook"
    return {"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": command}]}]}}


def recover_stale(state: State) -> list[str]:
    """Mark runs whose executor died as interrupted. Returns the recovered run ids."""
    recovered = []
    for run in state.ledger.runs():
        if run["state"] != "running":
            continue
        executor = Executor(state, run["id"])
        try:
            executor.epoch = state.ledger.acquire(run["id"], new_owner(), 30)
        except LeaseHeld:
            continue
        try:
            executor._interrupt_active_attempts()
            executor._set_run(state="interrupted")
            executor._trace(None, "interrupted", reason="executor stopped")
            recovered.append(run["id"])
        finally:
            state.ledger.release(run["id"], executor.epoch)
    return recovered


def passed_attempt(state: State, run_id: str) -> sqlite3.Row:
    for attempt in state.ledger.attempts(run_id):
        if attempt["state"] == "passed":
            return attempt
    raise ApplyError(f"run {run_id} has no passed attempt")


def apply(state: State, run_id: str, patch: bool = False) -> str:
    """The approval gate: print the patch, or merge the passed branch into the current branch."""
    run = state.ledger.run(run_id)
    if run is None:
        raise ApplyError(f"no run {run_id}")
    if run["state"] not in ("passed", "applied"):
        raise ApplyError(f"run {run_id} is {run['state']}; only passed runs can be applied")
    attempt = passed_attempt(state, run_id)
    if patch:
        return gitutil.diff(state.repo, run["base_sha"], attempt["commit_sha"])
    if gitutil.is_ancestor(state.repo, attempt["commit_sha"]):
        state.ledger.mark_applied(run_id)
        return f"{attempt['branch']} is already merged into the current branch"
    if gitutil.is_dirty(state.repo):
        raise ApplyError("the working tree has uncommitted changes; commit or stash them first")
    gitutil.git(state.repo, "merge", "--no-ff", "--no-edit", "-m",
                f"foreman: {run['task_id']} ({run_id})", attempt["branch"])
    state.ledger.mark_applied(run_id)
    trace.append(state.trace_path(run_id), run_id, attempt["n"], "applied", branch=attempt["branch"])
    return f"merged {attempt['branch']} into the current branch"


def gc(state: State, days: float = 7) -> list[str]:
    """Remove worktrees of finished attempts and old branches that are no longer needed."""
    cutoff = time.time() - days * 86400
    actions = []
    for run in state.ledger.runs():
        if run["state"] == "running" and (run["lease_expires"] or 0) > time.time():
            continue
        for attempt in state.ledger.attempts(run["id"]):
            if attempt["state"] in ACTIVE_ATTEMPT_STATES:
                continue
            worktree = Path(attempt["worktree"] or "")
            if attempt["worktree"] and worktree.exists():
                gitutil.remove_worktree(state.repo, worktree)
                actions.append(f"removed worktree {worktree}")
            keep = attempt["state"] == "passed" and run["state"] != "applied"
            old = (attempt["ended_at"] or attempt["started_at"] or 0) < cutoff
            if not keep and old and gitutil.git(state.repo, "branch", "--list", attempt["branch"]):
                gitutil.git(state.repo, "branch", "-D", attempt["branch"])
                actions.append(f"deleted branch {attempt['branch']}")
    gitutil.git(state.repo, "worktree", "prune")
    return actions
