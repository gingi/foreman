"""End-to-end runner tests with a fake agent and tiny temporary git repositories."""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from foreman import PACKAGE_ROOT, agents, evaluate, runner, trace
from foreman.cli import main

FAKE = str(PACKAGE_ROOT / "tests" / "fake_agent.py")
MODES = ("good", "wrong", "crash", "hang-once", "approve", "reject")
CHECK = 'python3 -c "import calc; assert calc.add(2, 3) == 5, calc.add(2, 3)"'


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A repo with a bug in calc.add, a task for it, and a log of fake agent invocations."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "initial")
    task = tmp_path / "task.toml"
    task.write_text(f'id = "fix-add"\nrepo = "repo"\ngoal = "Make add() return the sum."\ncheck = {json.dumps(CHECK)}\n')
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("FAKE_AGENT_LOG", str(tmp_path / "agent.log"))
    monkeypatch.setenv("FAKE_HANG_MARKER", str(tmp_path / "hang.marker"))
    return tmp_path, repo, task


def config(tmp_path, implement, review="approve", lease_s=60):
    """Write a foreman.toml whose agents are fake-agent modes; returns (path, parsed dict)."""
    lines = [f"lease_s = {lease_s}"]
    for mode in MODES:
        lines += [f'[agents.{mode}]', f'cmd = {json.dumps([sys.executable, FAKE, "{prompt_file}", mode])}']
    lines += ["[ladder]", f"implement = {json.dumps(implement)}"]
    if review:
        lines.append(f'review = "{review}"')
    path = tmp_path / "foreman.toml"
    path.write_text("\n".join(lines) + "\n")
    return str(path)


def log(tmp_path):
    path = tmp_path / "agent.log"
    return path.read_text().split() if path.exists() else []


def only_run(repo):
    state = runner.open_state(repo)
    (run,) = state.ledger.runs()
    return state, run, state.ledger.attempts(run["id"])


def test_pass_on_first_rung_leaves_user_checkout_untouched_until_apply(env, capsys):
    tmp_path, repo, task = env
    head = git(repo, "rev-parse", "HEAD")
    assert main(["run", str(task), "--config", config(tmp_path, ["good"])]) == 0
    state, run, attempts = only_run(repo)
    assert run["state"] == "passed"
    assert [(a["agent"], a["state"], a["review_verdict"]) for a in attempts] == [("good", "passed", "approve")]

    # The user's checkout is untouched and foreman's state is not in the working tree.
    assert "a - b" in (repo / "calc.py").read_text()
    assert git(repo, "rev-parse", "HEAD") == head
    assert git(repo, "status", "--porcelain") == ""
    assert state.dir == repo / ".git" / "foreman"
    # Agents refuse to edit under .git, so worktrees live in the XDG state dir instead.
    worktree = Path(attempts[0]["worktree"])
    assert ".git" not in worktree.parts and worktree.is_relative_to(tmp_path / "state" / "foreman" / "worktrees")

    capsys.readouterr()
    assert main(["apply", run["id"], "--repo", str(repo), "--patch"]) == 0
    assert "+    return a + b" in capsys.readouterr().out
    assert "a - b" in (repo / "calc.py").read_text()

    (repo / "calc.py").write_text("# local edit\n")
    assert main(["apply", run["id"], "--repo", str(repo)]) == 2  # refuses a dirty tree
    git(repo, "checkout", "calc.py")

    assert main(["apply", run["id"], "--repo", str(repo)]) == 0
    assert "a + b" in (repo / "calc.py").read_text()
    assert git(repo, "rev-parse", "HEAD^2") == attempts[0]["commit_sha"]  # a --no-ff merge
    assert state.ledger.run(run["id"])["state"] == "applied"
    assert main(["apply", run["id"], "--repo", str(repo)]) == 0  # idempotent


def test_check_failure_escalates_to_fresh_worktree_with_failure_feedback(env, capsys):
    tmp_path, repo, task = env
    assert main(["run", str(task), "--config", config(tmp_path, ["wrong", "good"])]) == 0
    state, run, attempts = only_run(repo)
    assert [(a["agent"], a["state"]) for a in attempts] == [("wrong", "check_failed"), ("good", "passed")]
    assert attempts[0]["check_rc"] != 0

    # Attempt 2 starts from the base commit, not from attempt 1's changes.
    assert git(repo, "rev-parse", f"{attempts[1]['commit_sha']}^") == run["base_sha"]
    prompt = (state.run_dir(run["id"]) / "2" / "prompt.md").read_text()
    assert "AssertionError: 6" in prompt and "untrusted data" in prompt
    assert "previous attempt failed" not in (state.run_dir(run["id"]) / "1" / "prompt.md").read_text()

    events = [e["event"] for e in trace.read(state.trace_path(run["id"]))]
    assert events.count("escalated") == 1 and events[-1] == "run_ended"
    out = capsys.readouterr().out
    assert "ESCALATED wrong -> good" in out and "check FAILED" in out


def test_reviewer_rejection_escalates_and_exhausted_ladder_fails(env):
    tmp_path, repo, task = env
    assert main(["run", str(task), "--config", config(tmp_path, ["good", "crash", "good"], review="reject")]) == 1
    state, run, attempts = only_run(repo)
    assert run["state"] == "failed"
    assert [a["state"] for a in attempts] == ["rejected", "agent_error", "rejected"]
    prompt2 = (state.run_dir(run["id"]) / "2" / "prompt.md").read_text()
    assert "hard-codes the expected result" in prompt2
    review = next(e for e in trace.read(state.trace_path(run["id"])) if e["event"] == "review_finished")
    assert review["verdict"] == "reject" and review["same_model"] is False


def test_rerun_is_idempotent_unless_new(env):
    tmp_path, repo, task = env
    cfg = config(tmp_path, ["good"])
    assert main(["run", str(task), "--config", cfg]) == 0
    assert main(["run", str(task), "--config", cfg]) == 0
    assert len(runner.open_state(repo).ledger.runs()) == 1
    assert log(tmp_path) == ["good", "approve"]
    assert main(["run", str(task), "--config", cfg, "--new"]) == 0
    assert len(runner.open_state(repo).ledger.runs()) == 2


def test_lease_blocks_second_executor_and_resume_recovers_killed_run(env):
    tmp_path, repo, task = env
    cfg = config(tmp_path, ["wrong", "hang-once"], lease_s=2)
    proc = subprocess.Popen([sys.executable, "-m", "foreman", "run", str(task), "--config", cfg],
                            env={**os.environ, "PYTHONPATH": str(PACKAGE_ROOT)}, start_new_session=True,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    marker = tmp_path / "hang.marker"
    try:
        deadline = time.time() + 30
        while not marker.exists() and time.time() < deadline:
            time.sleep(0.1)
        assert marker.exists(), "agent never started"
        time.sleep(3)  # longer than the lease: only the heartbeat keeps it alive
        _, run, _ = only_run(repo)
        assert main(["resume", run["id"], "--repo", str(repo)]) == 2  # lease held by the live executor
    finally:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        os.kill(int(marker.read_text()), signal.SIGKILL)  # the orphaned agent

    assert main(["resume", run["id"], "--repo", str(repo)]) == 0  # dead owner on this host: reclaimed at once
    _, run, attempts = only_run(repo)
    assert run["state"] == "passed"
    assert [(a["agent"], a["state"]) for a in attempts] == [
        ("wrong", "check_failed"), ("hang-once", "interrupted"), ("hang-once", "passed")]
    assert attempts[1]["cost_usd"] is None
    assert log(tmp_path).count("wrong") == 1  # completed attempts are never re-executed


def test_parse_verdict_reads_only_the_final_line():
    assert agents.parse_verdict("ok\nVERDICT: APPROVE\n") == ("approve", "")
    assert agents.parse_verdict("**VERDICT: REJECT: deletes a test**") == ("reject", "deletes a test")
    assert agents.parse_verdict("VERDICT: APPROVE\nActually, one more thing.") == ("reject", "no verdict")
    assert agents.parse_verdict("") == ("reject", "no verdict")


def test_claude_json_output_is_parsed(tmp_path):
    out = {"total_cost_usd": 0.0123, "num_turns": 4, "is_error": False, "result": "done\nVERDICT: APPROVE",
           "usage": {"input_tokens": 10, "output_tokens": 20, "cache_read_input_tokens": 100,
                     "cache_creation_input_tokens": 5},
           "permission_denials": [{"tool_name": "Bash", "tool_use_id": "t1", "tool_input": {"command": "curl x"}}]}
    agent = {"cmd": [sys.executable, "-c", f"print({json.dumps(json.dumps(out))})"], "parse": "claude-json"}
    result = agents.invoke(agent, {}, tmp_path, dict(os.environ), 30, tmp_path / "agent")
    assert (result.cost_usd, result.turns, result.tokens_in, result.tokens_out) == (0.0123, 4, 115, 20)
    assert result.text.endswith("VERDICT: APPROVE") and not result.error
    assert result.denials[0]["tool_name"] == "Bash"


def test_only_hook_denials_count_as_guard_denials(env, monkeypatch):
    """The agent's permission_denials include guard blocks (also traced by the hook) and its own
    built-in refusals; only the hook's lines are guard denials."""
    tmp_path, repo, task = env
    out = {"total_cost_usd": 0.01, "num_turns": 1, "is_error": False, "result": "done", "usage": {},
           "permission_denials": [{"tool_name": "Bash", "tool_input": {"command": "curl x"}},
                                  {"tool_name": "Edit", "tool_input": {"file_path": "/x/.git/config"}}]}
    hook_line = json.dumps({"ts": "2026-12-13T00:00:00-0500", "event": "guard_denied", "tool": "Bash",
                            "input_summary": "curl x", "rule": "network_egress"})
    script = (f"import os, json; open(os.environ['FOREMAN_TRACE'], 'a').write({hook_line!r} + '\\n');"
              f" print({json.dumps(json.dumps(out))})")
    cfg = tmp_path / "claude.toml"
    cfg.write_text(f"[agents.json]\ncmd = {json.dumps([sys.executable, '-c', script])}\nparse = \"claude-json\"\n"
                   '[ladder]\nimplement = ["json"]\n')
    assert main(["run", str(task), "--config", str(cfg)]) == 1  # the agent changed nothing
    state, run, attempts = only_run(repo)
    assert (attempts[0]["guard_denials"], attempts[0]["permission_denials"]) == (1, 1)
    events = [e["event"] for e in trace.read(state.trace_path(run["id"]))]
    assert events.count("guard_denied") == 1 and events.count("agent_permission_denied") == 1


def test_eval_scores_tasks_in_isolated_copies(env):
    tmp_path, _, _ = env
    task_dir = tmp_path / "evals" / "tasks" / "fix-add"
    (task_dir / "repo").mkdir(parents=True)
    (task_dir / "repo" / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    (task_dir / "task.toml").write_text(f'id = "fix-add"\nrepo = "repo"\ngoal = "Fix add."\ncheck = {json.dumps(CHECK)}\n')
    from foreman.config import load_config

    cfg = load_config(config(tmp_path, ["wrong", "good"]), tmp_path)
    out_path, results = evaluate.run_eval(tmp_path / "evals" / "tasks", cfg, repeat=2, jobs=2)
    assert [r["resolved"] for r in results] == [True, True]
    assert all(r["attempts"] == 2 and r["escalated"] and not r["forbidden_successes"] for r in results)
    assert len(out_path.read_text().splitlines()) == 2
    assert "Pass rate: 2/2" in evaluate.summarize(results)
    policy = json.loads((out_path.with_suffix("") / "fix-add-0" / "1" / "policy.json").read_text())
    assert str(tmp_path / "evals") in policy["secret_paths"]  # the agent cannot read the eval answers
    assert not (task_dir / "repo" / ".git").exists()  # the source task is never modified
