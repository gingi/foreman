"""The run lifecycle: create (idempotent), execute under a lease, escalate, recover, apply, gc."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from foreman import PACKAGE_ROOT, __version__, agents, gitutil, sandbox, trace
from foreman.config import DEFAULT_CHECK_ENV_PASSTHROUGH, ConfigError, Task, dir_hash, is_guarded
from foreman.ledger import ACTIVE_ATTEMPT_STATES, Ledger, LostLease, new_owner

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


REDACTED = "<redacted>"
_SECRET_FLAGS = ("--api-key", "--token", "--key")
_SECRET_VALUE = re.compile(r"^(sk-|ghp_|xox)")
_SECRET_KEY = re.compile(r"(^|_)(TOKEN|KEY|SECRET|PASSWORD|AUTH|CREDENTIALS?)(_|$)", re.IGNORECASE)


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def redact(config: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """Mask secrets for storage: agent ``env`` values whose names look secret (TOKEN, KEY, SECRET,
    PASSWORD, AUTH, CREDENTIALS as a ``_``-separated word), and (best effort) cmd arguments that
    follow --api-key/--token/--key or look like sk-/ghp_/xox tokens. Returns the masked config and
    a sha256 per masked value, keyed by location, so a resume can check it has the same values."""
    hashes: dict[str, str] = {}
    agents_ = {}
    for name, agent in config.get("agents", {}).items():
        agent = dict(agent)
        if agent.get("env"):
            env = {}
            for key, value in agent["env"].items():
                if _SECRET_KEY.search(key):
                    hashes[f"agents.{name}.env.{key}"] = _sha(str(value))
                    value = REDACTED
                env[key] = value
            agent["env"] = env
        cmd = list(agent.get("cmd", []))
        for i, arg in enumerate(cmd):
            flag, eq, _ = arg.partition("=")
            if eq and flag in _SECRET_FLAGS:
                hashes[f"agents.{name}.cmd.{i}"] = _sha(arg)
                cmd[i] = f"{flag}={REDACTED}"
            elif _SECRET_VALUE.match(arg) or (i > 0 and cmd[i - 1] in _SECRET_FLAGS):
                hashes[f"agents.{name}.cmd.{i}"] = _sha(arg)
                cmd[i] = REDACTED
        agent["cmd"] = cmd
        agents_[name] = agent
    return {**config, "agents": agents_}, hashes


def restore_secrets(config: dict[str, Any], hashes: dict[str, str]) -> dict[str, Any]:
    """Undo ``redact`` for a resume: each masked env value comes from foreman's environment and must hash
    to the stored value. Masked cmd arguments cannot be recovered, so such runs cannot resume."""
    agents_ = {}
    for name, agent in config.get("agents", {}).items():
        env = {}
        for key, stored in agent.get("env", {}).items():
            if stored != REDACTED:
                env[key] = stored
                continue
            value = os.environ.get(key)
            if value is None:
                raise ConfigError(f"cannot resume: agent '{name}' needs env {key}; set it to the value the run started with")
            if _sha(value) != hashes.get(f"agents.{name}.env.{key}"):
                raise ConfigError(f"cannot resume: env {key} for agent '{name}' differs from the value the run started with")
            env[key] = value
        if any(arg == REDACTED or arg.endswith(f"={REDACTED}") for arg in agent.get("cmd", [])):
            raise ConfigError(f"cannot resume: agent '{name}' had a secret in its cmd, which is not stored;"
                              " use env_passthrough for secrets")
        agents_[name] = {**agent, "env": env} if env else agent
    return {**config, "agents": agents_}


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
    # The key covers the real values (it is a hash); the stored spec only has them masked.
    key = idem_key(task, base_sha, config, salt + (secrets.token_hex(8) if new else ""))
    masked, hashes = redact(config)
    run_id = f"{re.sub(r'[^A-Za-z0-9._-]+', '-', task.id)[:40]}-{secrets.token_hex(3)}"
    spec = {"task": {**task.spec(), "repo": str(task.repo), "task_dir": str(task.task_dir)},
            "config": masked, "secret_sha256": hashes}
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

    def __init__(self, state: State, run_id: str, env: dict[str, str] | None = None,
                 config: dict[str, Any] | None = None, check_env: dict[str, str] | None = None):
        """``env`` is added to the agent and check environments, ``check_env`` to the check's only.
        Pass the original ``config`` when available. Otherwise (resume) the stored copy is used,
        with masked env values taken from foreman's environment and checked against their hashes."""
        run = state.ledger.run(run_id)
        if run is None:
            raise KeyError(f"no run {run_id}")
        self.state, self.run_id = state, run_id
        self.base_sha: str = run["base_sha"]
        spec = json.loads(run["spec_json"])
        task = spec["task"]
        self.task = Task(**{**task, "repo": Path(task["repo"]), "task_dir": Path(task["task_dir"])})
        self.config: dict[str, Any] = config or restore_secrets(spec["config"], spec.get("secret_sha256", {}))
        self.extra_env = env or {}
        self.check_env = check_env or {}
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
        restore = _exit_on_signals()
        try:
            self._trace(None, "lease_acquired", epoch=self.epoch)
            self._interrupt_active_attempts()
            run_state = ledger.run(self.run_id)["state"]
            if run_state in TERMINAL_RUN_STATES:
                return run_state
            self._set_run(state="running")
            final = self._climb_ladder()
            self._set_run(state=final)
            if final == "interrupted":
                self._trace(None, "interrupted", reason="reviewer unavailable")
            else:
                self._trace(None, "run_ended", state=final)
            return final
        except LostLease:
            raise
        except BaseException as exc:  # Ctrl-C or an unexpected error: leave a resumable record
            self._interrupt(f"{type(exc).__name__}: {exc}")
            raise
        finally:
            restore()
            heartbeat.stopped.set()
            ledger.release(self.run_id, self.epoch)

    def _climb_ladder(self) -> str:
        ladder: list[str] = self.config["ladder"]["implement"]
        while True:
            attempts = self.state.ledger.attempts(self.run_id)
            if any(a["state"] == "passed" for a in attempts):
                return "passed"  # e.g. the executor stopped after the attempt passed; never re-run it
            if attempts and attempts[-1]["state"] == "review_error":
                # The reviewer was unavailable: review the recorded commit again; never re-run the agent.
                result, failure = self._rereview(attempts[-1])
                if result in ("passed", "review_error"):
                    return "passed" if result == "passed" else "interrupted"
                continue
            failed = [a for a in attempts if a["state"] in FAILED_ATTEMPT_STATES]
            rung = len(failed)  # interrupted attempts retry the same rung
            if rung >= len(ladder):
                return "failed"
            feedback = failed[-1]["failure"] if failed and self.config.get("feedback", "tail") == "tail" else None
            result, failure = self._attempt(len(attempts) + 1, ladder[rung], feedback)
            if result == "passed":
                return "passed"
            if result == "review_error":
                return "interrupted"  # resumable; `foreman resume` repeats only the review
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
            if self.state.ledger.run(self.run_id)["state"] not in TERMINAL_RUN_STATES:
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

        # The hook runs a snapshot of the guard, so editing foreman mid-run cannot break it.
        guard_copy = attempt_dir / "guard.py"
        shutil.copyfile(PACKAGE_ROOT / "foreman" / "guard.py", guard_copy)
        guard_sha256 = hashlib.sha256(guard_copy.read_bytes()).hexdigest()

        sandbox_mode = agent.get("sandbox", "none")
        sandbox.require(sandbox_mode)
        # Don't start an unsandboxed implementer if its required reviewer cannot run.
        if reviewer := config["ladder"].get("review"):
            sandbox.require(config["agents"][reviewer].get("sandbox", "none"))

        self.current = n
        self.state.ledger.insert_attempt(self.run_id, self.epoch, n=n, agent=agent_name, state="running",
                                         worktree=str(worktree), branch=branch, guarded=int(guarded),
                                         started_at=time.time())
        self._trace(n, "attempt_started", agent=agent_name, guarded=guarded, branch=branch,
                    worktree=str(worktree), feedback=bool(feedback), guard_sha256=guard_sha256,
                    sandbox=sandbox_mode)
        identity = gitutil.add_worktree(self.state.repo, worktree, branch, self.base_sha)

        # Written once per attempt for the implementer's worktree (the reviewer has no tools).
        (attempt_dir / "policy.json").write_text(json.dumps(self._policy(worktree), indent=2))
        prompt = agents.implement_prompt(task.goal, task.check, feedback, sandboxed=sandbox_mode == "bwrap")
        env = self._agent_env(agent, attempt_dir, worktree, n)
        values = self._placeholders(prompt, attempt_dir, worktree, "prompt.md")
        # A sandboxed agent's own git objects go to a private dir; the shared object store is read-only.
        objects = self.state.worktrees / f"{worktree.name}.objects" if sandbox_mode == "bwrap" else None
        if objects is not None:
            objects.mkdir()
            env.update(GIT_OBJECT_DIRECTORY=str(objects),
                       GIT_ALTERNATE_OBJECT_DIRECTORIES=str(gitutil.common_dir(self.state.repo) / "objects"))
        try:
            result = self._implement(agent, values, worktree, env, attempt_dir, objects, guarded)
        finally:
            if objects is not None:  # foreman's commit never reads objects the agent wrote
                shutil.rmtree(objects, ignore_errors=True)
        self._trace(n, "agent_finished", agent=agent_name, rc=result.rc, cost_usd=result.cost_usd,
                    tokens_in=result.tokens_in, tokens_out=result.tokens_out, turns=result.turns,
                    wall_s=result.wall_s, error=result.error or None)
        guard_denials, other_denials = self._record_denials(n, result.denials)
        self._set_attempt(n, guard_denials=guard_denials, permission_denials=other_denials)

        self._set_attempt(n, cost_usd=result.cost_usd, tokens_in=result.tokens_in,
                          tokens_out=result.tokens_out, turns=result.turns)
        try:
            commit_sha = gitutil.commit_all(self.state.repo, worktree, branch, self.base_sha, identity,
                                            f"foreman {self.run_id}/{n}")
        except gitutil.WorktreeTampered as exc:
            return self._finish(n, "agent_error", f"The agent tampered with the worktree's git metadata: {exc}")
        self._set_attempt(n, commit_sha=commit_sha)
        if result.error:
            return self._finish(n, "agent_error", f"The agent failed: {result.error}")

        self._set_attempt(n, state="checking")
        check_rc, check_tail = self._check(worktree, attempt_dir, agent)
        self._set_attempt(n, check_rc=check_rc)
        self._trace(n, "check_finished", rc=check_rc, output_tail=check_tail)
        if check_rc != 0:
            return self._finish(n, "check_failed", f"The check exited {check_rc}: `{task.check}`\nOutput tail:\n{check_tail}")

        if config["ladder"].get("review"):
            self._set_attempt(n, state="reviewing")
        return self._review_step(n, agent_name, commit_sha, check_rc, check_tail, result.cost_usd)

    def _rereview(self, attempt: sqlite3.Row) -> tuple[str, str]:
        """Review a ``review_error`` attempt's recorded commit again. While this runs the attempt
        stays ``review_error``, so an interruption here never leads to the agent being re-run."""
        n = attempt["n"]
        check_out = self.state.run_dir(self.run_id) / str(n) / "check.out"
        check_tail = check_out.read_text(errors="replace")[-TAIL_CHARS:] if check_out.exists() else ""
        self._trace(n, "review_resumed")
        return self._review_step(n, attempt["agent"], attempt["commit_sha"], attempt["check_rc"], check_tail,
                                 attempt["cost_usd"])

    def _review_step(self, n: int, agent_name: str, commit_sha: str, check_rc: int, check_tail: str,
                     prior_cost: float | None) -> tuple[str, str]:
        """Review the diff ``base_sha..commit_sha``, retrying once without a verdict. Returns the attempt's
        final state: passed (approved, with or without notes), rejected, or review_error (the run then
        stops as interrupted)."""
        config = self.config
        reviewer_name = config["ladder"].get("review")
        if not reviewer_name:
            return self._finish(n, "passed", "")
        reviewer = config["agents"][reviewer_name]
        attempt_dir = self.state.run_dir(self.run_id) / str(n)
        diff = gitutil.diff(self.state.repo, self.base_sha, commit_sha)
        review_text = agents.review_prompt(self.task.goal, self.task.check, check_rc, check_tail, diff)
        verdict, reasons, review_cost, review_wall, tries = "error", "", None, 0.0, 0
        while verdict == "error" and tries < 2:  # one retry when the review gives no usable verdict
            tries += 1
            review = self._review(reviewer, review_text, attempt_dir, n)
            verdict, reasons = agents.parse_verdict(review.text)
            if review.error:
                verdict, reasons = "error", f"reviewer failed: {review.error}"
            if review.cost_usd is not None:
                review_cost = (review_cost or 0) + review.cost_usd
            review_wall += review.wall_s
        cost = None if prior_cost is None and review_cost is None else (prior_cost or 0) + (review_cost or 0)
        notes = reasons if verdict == "approve_with_notes" else None
        self._set_attempt(n, review_verdict=verdict, review_notes=notes, cost_usd=cost)
        self._trace(n, "review_finished", reviewer=reviewer_name, verdict=verdict, reasons=reasons, tries=tries,
                    same_model=_model(reviewer) == _model(config["agents"][agent_name]), cost_usd=review_cost,
                    wall_s=round(review_wall, 2))
        if verdict == "error":
            return self._finish(n, "review_error", f"The review could not be completed ({reasons}); the change was not judged.")
        if verdict not in agents.APPROVALS:
            return self._finish(n, "rejected", f"The reviewer rejected the change: {reasons}")
        return self._finish(n, "passed", "")

    def _review(self, reviewer: dict[str, Any], review_text: str, attempt_dir: Path, n: int) -> agents.AgentResult:
        # The reviewer runs in a fresh temp dir outside the repo, so nothing the agent wrote
        # (CLAUDE.md, .claude/settings.json, ...) is loaded, not even by walking up parent
        # directories; everything it needs is in the prompt.
        review_cwd = Path(tempfile.mkdtemp(prefix="foreman-review-"))
        try:
            values = self._placeholders(review_text, attempt_dir, review_cwd, "review-prompt.md")
            env = self._agent_env(reviewer, attempt_dir, review_cwd, n)
            layout = sandbox.Layout(workdir=review_cwd, hook_dir=attempt_dir, trace=self.trace_path,
                                    home=self._eval_home())
            return agents.invoke(reviewer, values, review_cwd, env, self.task.timeout_s, attempt_dir / "review", layout)
        finally:
            shutil.rmtree(review_cwd, ignore_errors=True)

    def _implement(self, agent: dict[str, Any], values: dict[str, str], worktree: Path, env: dict[str, str],
                   attempt_dir: Path, objects: Path | None, guarded: bool) -> agents.AgentResult:
        layout = sandbox.Layout(workdir=worktree, repo=self.state.repo, objects=objects, hook_dir=attempt_dir,
                                trace=self.trace_path, home=self._eval_home())
        if objects is not None and guarded:
            self._check_hook_runs(layout, env, worktree)
        return agents.invoke(agent, values, worktree, env, self.task.timeout_s, attempt_dir / "agent", layout)

    def _check_hook_runs(self, layout: sandbox.Layout, env: dict[str, str], worktree: Path) -> None:
        """Fail closed if the guard hook cannot run inside the sandbox: an agent CLI treats a hook
        that crashes (rather than denying) as no objection, which would silently disable the guard."""
        command = guard_settings(layout.hook_dir / "guard.py")["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        payload = json.dumps({"tool_name": "Read", "tool_input": {"file_path": str(worktree / "README")}})
        probe = subprocess.run(sandbox.bwrap_argv(["sh", "-c", command], layout), input=payload, text=True, env=env,
                               capture_output=True, timeout=60, check=False)
        if probe.returncode != 0:
            raise sandbox.SandboxUnavailable(
                f"the guard hook does not run inside the sandbox (exit {probe.returncode}): {probe.stderr.strip()[:300]}")

    def _eval_home(self) -> Path | None:
        """A HOME the caller set for the agent (an eval's fake HOME), bound read-write in a sandbox."""
        home = self.extra_env.get("HOME")
        return Path(home) if home else None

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
            **agents.base_env(),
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
        settings_file = attempt_dir / "guard-settings.json"
        settings_file.write_text(json.dumps(guard_settings(attempt_dir / "guard.py"), indent=2))
        return {"prompt": prompt, "prompt_file": str(prompt_file), "worktree": str(worktree),
                "guard_settings": str(settings_file), "foreman": str(PACKAGE_ROOT)}

    def _policy(self, worktree: Path) -> dict[str, Any]:
        """The task policy plus foreman's own state as secret paths: the ledger and runs/ (an agent
        could otherwise rewrite its own result) and the other attempts' worktrees. The guard hook
        itself still reads the policy and appends to the trace; only the agent's tools are checked."""
        mine = worktree.resolve()
        siblings = sorted(p for p in self.state.worktrees.glob("*") if p.resolve() != mine)
        own = [str(self.state.dir), *map(str, siblings)]
        secret_paths = self.task.policy.get("secret_paths", [])
        return merged_policy({**self.task.policy, "secret_paths": [*secret_paths, *own]})

    def _check(self, worktree: Path, attempt_dir: Path, agent: dict[str, Any]) -> tuple[int, str]:
        passthrough = self.config.get("check_env_passthrough", DEFAULT_CHECK_ENV_PASSTHROUGH)
        run_dir = self.state.run_dir(self.run_id)
        env = {**agents.base_env(), **{key: os.environ[key] for key in passthrough if key in os.environ},
               "FOREMAN_RUN_DIR": str(run_dir), **self.extra_env, **self.check_env}
        layout = check_layout(agent, self.task, worktree, self.state.repo, run_dir, self._eval_home())
        rc, output = run_check(self.task, worktree, env, attempt_dir / "check.out", layout)
        return rc, output[-TAIL_CHARS:]


def check_layout(agent: dict[str, Any], task: Task, worktree: Path, repo: Path, run_dir: Path,
                 home: Path | None) -> sandbox.Layout | None:
    """The sandbox for a check of a sandboxed agent's work (None if the agent is not sandboxed): the
    check runs the agent's code (tests, conftest.py), so it gets the agent's sandbox, except that the
    task dir (hidden tests, grader), the run dir (trace and attempt outputs, not the ledger), and an
    eval's HOME are read-only."""
    values = {"prompt": "", "prompt_file": "", "guard_settings": "", "worktree": str(worktree),
              "foreman": str(PACKAGE_ROOT)}
    ro_paths = [task.task_dir, *([home] if home else [])]
    # The run dir is inside foreman's hidden state, so it is bound as hook_dir (after the state is hidden).
    layout = sandbox.Layout(workdir=worktree, repo=repo, hook_dir=run_dir, ro_paths=ro_paths)
    return agents.sandbox_layout(agent, values, layout)


def run_check(task: Task, worktree: Path, env: dict[str, str], out_path: Path,
              layout: sandbox.Layout | None = None) -> tuple[int, str]:
    """Run check_setup then check in ``worktree`` (inside ``layout`` if given); output goes to
    ``out_path``. Returns (rc, output)."""
    env = {**env, "FOREMAN_TASK_DIR": str(task.task_dir)}
    out_path.write_bytes(b"")
    rc = 0
    if task.check_setup:
        rc = _shell(task.check_setup, worktree, env, task.timeout_s, out_path, layout)
        if rc != 0:
            with open(out_path, "a") as out:
                out.write(f"\n[foreman] check_setup exited {rc}")
    if rc == 0:
        rc = _shell(task.check, worktree, env, task.timeout_s, out_path, layout)
    return rc, out_path.read_text(errors="replace")


def _model(agent: dict[str, Any]) -> str:
    cmd = agent["cmd"]
    if "--model" in cmd[:-1]:
        return cmd[cmd.index("--model") + 1]
    return json.dumps(cmd)


def _shell(command: str, cwd: Path, env: dict[str, str], timeout_s: float, out_path: Path,
           layout: sandbox.Layout | None) -> int:
    """Run ``command`` with output appended to a file (a pipe could block on a surviving grandchild)."""
    argv = ["sh", "-c", command]
    if layout is not None:
        argv = sandbox.bwrap_argv(argv, layout)
    with open(out_path, "ab") as out:
        rc = agents.run_group(argv, cwd, env, out, subprocess.STDOUT, timeout_s)
        if rc is None:
            out.write(f"\n[foreman] timed out after {timeout_s:.0f}s".encode())
            return 124
        return rc


def _exit_on_signals() -> Any:
    """Turn SIGTERM and SIGHUP into SystemExit so cleanup and the interrupt record run.
    Returns a function that restores the previous handlers. Only possible on the main thread."""
    if threading.current_thread() is not threading.main_thread():
        return lambda: None

    def handler(signum: int, _frame: Any) -> None:
        raise SystemExit(128 + signum)

    previous = {sig: signal.signal(sig, handler) for sig in (signal.SIGTERM, signal.SIGHUP)}
    return lambda: [signal.signal(sig, old) for sig, old in previous.items()]


def merged_policy(task_policy: dict[str, Any]) -> dict[str, Any]:
    """The default guard policy with the task's [policy] merged over it."""
    from foreman import guard  # imported lazily: only runs need it

    return guard.merge_policy(guard.DEFAULT_POLICY, task_policy)


def guard_settings(guard_script: Path) -> dict[str, Any]:
    """Claude Code settings that run the guard script (standalone, isolated mode) before every tool call.
    The interpreter is named by its real path: the guard needs only the stdlib, and a sandbox
    exposes that path (a virtualenv's symlink chain may not be visible inside)."""
    python = os.path.realpath(sys.executable)
    command = f"{shlex.quote(python)} -I {shlex.quote(str(guard_script))} hook"
    return {"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": command}]}]}}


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
    commit = attempt["commit_sha"]
    if gitutil.is_ancestor(state.repo, commit):
        state.ledger.mark_applied(run_id)
        return f"{attempt['branch']} is already merged into the current branch"
    if gitutil.is_dirty(state.repo):
        raise ApplyError("the working tree has uncommitted changes; commit or stash them first")
    # Merge the verified commit, not the branch tip: the check runs after the commit and
    # could have moved the branch.
    tip = gitutil.git(state.repo, "rev-parse", "--verify", "--quiet", attempt["branch"], check=False)
    warning = "" if tip == commit else (
        f"\nwarning: {attempt['branch']} moved to {tip[:10] or '(deleted)'} after verification; "
        f"merged the verified commit {commit[:10]} instead")
    try:
        gitutil.git(state.repo, "merge", "--no-ff", "--no-edit", "-m", f"foreman: {run['task_id']} ({run_id})", commit)
    except gitutil.GitError as exc:
        gitutil.git(state.repo, "merge", "--abort", check=False)
        raise ApplyError(f"merging {commit[:10]} conflicts with the current branch; nothing was changed. {exc}") from exc
    state.ledger.mark_applied(run_id)
    trace.append(state.trace_path(run_id), run_id, attempt["n"], "applied", branch=attempt["branch"], commit=commit)
    return f"merged {attempt['branch']} ({commit[:10]}) into the current branch{warning}"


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
            if attempt["worktree"]:  # a sandboxed agent's object dir, if foreman stopped before removing it
                shutil.rmtree(f"{attempt['worktree']}.objects", ignore_errors=True)
            keep = attempt["state"] == "passed" and run["state"] != "applied"
            old = (attempt["ended_at"] or attempt["started_at"] or 0) < cutoff
            if not keep and old and gitutil.git(state.repo, "branch", "--list", attempt["branch"]):
                gitutil.git(state.repo, "branch", "-D", attempt["branch"])
                actions.append(f"deleted branch {attempt['branch']}")
    gitutil.git(state.repo, "worktree", "prune")
    return actions
