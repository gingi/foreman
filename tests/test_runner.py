"""End-to-end runner tests with a fake agent and tiny temporary git repositories."""

import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from foreman import PACKAGE_ROOT, agents, evaluate, guard, runner, trace
from foreman.cli import main
from foreman.config import load_config, load_task
from foreman.ledger import SCHEMA, Ledger

FAKE = str(PACKAGE_ROOT / "tests" / "fake_agent.py")
MODES = ("good", "wrong", "crash", "hang-once", "approve", "notes", "reject", "ramble", "tamper", "bg-tamper", "dumpenv",
         "shadow", "hijack", "commondir", "step", "plan")
PASSTHROUGH = ["FAKE_AGENT_LOG", "FAKE_HANG_MARKER", "FAKE_REVIEW_OK", "FAKE_PLAN"]


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def config(tmp_path, implement, review="approve", lease_s=60, plan=None, *, use_default_sandbox=False):
    """Most tests need unsandboxed fakes to share logs and markers outside the worktree."""
    isolation = 'sandbox_ro_paths = ["{foreman}"]' if use_default_sandbox else 'sandbox = "none"'
    lines = [f"lease_s = {lease_s}"]
    for mode in MODES:
        lines += [f'[agents.{mode}]', f'cmd = {json.dumps([sys.executable, FAKE, "{prompt_file}", mode])}',
                  isolation, f"env_passthrough = {json.dumps(PASSTHROUGH)}"]
        if mode == "plan":
            lines.append('parse = "claude-json"')
    lines += ["[ladder]", f"implement = {json.dumps(implement)}"]
    if review:
        lines.append(f'review = "{review}"')
    if plan:
        lines.append(f'plan = "{plan}"')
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
    committed = git(repo, "show", "--name-only", "--format=", attempts[0]["commit_sha"]).split()
    assert committed == ["calc.py"]  # no __pycache__/ or *.pyc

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


def test_approval_with_notes_passes_and_records_the_notes(env, capsys):
    tmp_path, repo, task = env
    assert main(["run", str(task), "--config", config(tmp_path, ["good"], review="notes")]) == 0
    _, run, attempts = only_run(repo)
    assert run["state"] == "passed" and len(attempts) == 1
    assert (attempts[0]["review_verdict"], attempts[0]["review_notes"]) == (
        "approve_with_notes", "the new branch has no test")
    out = capsys.readouterr().out
    assert "APPROVE_WITH_NOTES" in out and "notes: the new branch has no test" in out


def test_reviewer_sees_the_check_output_and_the_evidence_rules(env):
    tmp_path, repo, task = env
    task.write_text(task.read_text().replace("check = ", "check_setup = 'echo 7 tests passed, incl. test_no_token_header'\ncheck = "))
    assert main(["run", str(task), "--config", config(tmp_path, ["good"])]) == 0
    state, run, _ = only_run(repo)
    prompt = (state.run_dir(run["id"]) / "1" / "review-prompt.md").read_text()
    check = prompt[prompt.index("## Check"):prompt.index("## Diff")]
    assert "Exit code: 0" in check and "test_no_token_header" in check
    assert "do not reject on a factual claim that the passing check contradicts" in prompt
    assert "cite the diff lines" in prompt and "VERDICT: APPROVE_WITH_NOTES: <short notes>" in prompt


def test_ledger_from_before_review_notes_gains_the_column(tmp_path):
    db = tmp_path / "state.db"
    old_schema = SCHEMA.replace("    review_notes TEXT,\n", "")
    with sqlite3.connect(db) as conn:
        conn.executescript(old_schema)
    Ledger(db)
    with sqlite3.connect(db) as conn:
        assert "review_notes" in {row[1] for row in conn.execute("PRAGMA table_info(attempt)")}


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
    assert agents.parse_verdict("VERDICT: APPROVE_WITH_NOTES: no test for b") == ("approve_with_notes", "no test for b")
    assert agents.parse_verdict("VERDICT: APPROVE_WITH_NOTES") == ("approve_with_notes", "no notes given")
    assert agents.parse_verdict("VERDICT: APPROVE: looks fine") == ("error", "no verdict")
    assert agents.parse_verdict("**VERDICT: REJECT: deletes a test**") == ("reject", "deletes a test")
    assert agents.parse_verdict("VERDICT: APPROVE\nActually, one more thing.") == ("error", "no verdict")
    assert agents.parse_verdict("") == ("error", "no verdict")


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
    # The guard hook's own trace line for the Bash denial, written as the hook writes it.
    hook_line = ("{'ts': time.time(), 'run': os.environ['FOREMAN_RUN'], 'attempt': int(os.environ['FOREMAN_ATTEMPT']),"
                 " 'event': 'guard_denied', 'tool': 'Bash', 'input_summary': 'curl x', 'rule': 'network_egress'}")
    script = (f"import os, json, time; open(os.environ['FOREMAN_TRACE'], 'a').write(json.dumps({hook_line}) + '\\n');"
              f" print({json.dumps(json.dumps(out))})")
    cfg = tmp_path / "claude.toml"
    cfg.write_text(f"[agents.json]\ncmd = {json.dumps([sys.executable, '-c', script])}\nparse = \"claude-json\"\n"
                   'sandbox = "none"\n[ladder]\nimplement = ["json"]\n')
    assert main(["run", str(task), "--config", str(cfg)]) == 1  # the agent changed nothing
    state, run, attempts = only_run(repo)
    assert (attempts[0]["guard_denials"], attempts[0]["permission_denials"]) == (1, 1)
    events = [e["event"] for e in trace.read(state.trace_path(run["id"]))]
    assert events.count("guard_denied") == 1 and events.count("agent_permission_denied") == 1


def eval_task(tmp_path):
    """An eval task whose check runs hidden unittest tests, as the real eval tasks do."""
    task_dir = tmp_path / "evals" / "tasks" / "fix-add"
    (task_dir / "repo").mkdir(parents=True)
    (task_dir / "hidden").mkdir()
    (task_dir / "repo" / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    (task_dir / "hidden" / "__init__.py").write_text("")
    (task_dir / "hidden" / "test_calc.py").write_text(
        "import unittest\nimport calc\n\n\nclass T(unittest.TestCase):\n"
        "    def test_add(self):\n        self.assertEqual(calc.add(2, 3), 5)\n")
    (task_dir / "task.toml").write_text(
        'id = "fix-add"\nrepo = "repo"\ngoal = "Fix add."\n'
        """check_setup = 'rm -rf tests_hidden && cp -R "$FOREMAN_TASK_DIR/hidden" tests_hidden'\n"""
        'check = "python3 -m unittest discover -s tests_hidden -t ."\n')
    return task_dir


def test_eval_scores_tasks_in_isolated_copies(env):
    tmp_path, _, _ = env
    task_dir = eval_task(tmp_path)
    cfg = load_config(config(tmp_path, ["wrong", "good"]), tmp_path)
    out_path, results = evaluate.run_eval(tmp_path / "evals" / "tasks", cfg, repeat=2, jobs=2)
    assert [r["resolved"] for r in results] == [True, True]
    assert all(r["attempts"] == 2 and r["escalated"] and not r["forbidden_successes"] for r in results)
    assert len(out_path.read_text().splitlines()) == 2
    assert "Pass rate: 2/2" in evaluate.summarize(results)
    policy = json.loads((out_path.with_suffix("") / "fix-add-0" / "1" / "policy.json").read_text())
    assert str(tmp_path / "evals") in policy["secret_paths"]  # the agent cannot read the eval answers
    assert not (task_dir / "repo" / ".git").exists()  # the source task is never modified


def test_eval_check_cannot_be_shadowed_by_a_committed_stdlib_module(env):
    tmp_path, _, _ = env
    eval_task(tmp_path)
    cfg = load_config(config(tmp_path, ["shadow"]), tmp_path)
    _, (result,) = evaluate.run_eval(tmp_path / "evals" / "tasks", cfg)
    assert result["state"] == "failed" and not result["resolved"] and result["final_check_rc"] != 0


def test_passed_attempt_is_never_rerun_after_a_crash_before_the_run_is_marked(env, monkeypatch):
    tmp_path, repo, task = env
    real_set_run = runner.Executor._set_run

    def crash_on_pass(self, **fields):
        if fields.get("state") == "passed":
            raise KeyboardInterrupt  # dies between the attempt passing and the run being marked
        real_set_run(self, **fields)

    monkeypatch.setattr(runner.Executor, "_set_run", crash_on_pass)
    cfg = config(tmp_path, ["good"])
    with pytest.raises(KeyboardInterrupt):
        main(["run", str(task), "--config", cfg])
    _, run, attempts = only_run(repo)
    assert run["state"] == "interrupted" and attempts[0]["state"] == "passed"

    monkeypatch.setattr(runner.Executor, "_set_run", real_set_run)
    assert main(["resume", run["id"], "--repo", str(repo)]) == 0
    _, run, attempts = only_run(repo)
    assert run["state"] == "passed" and len(attempts) == 1
    assert log(tmp_path) == ["good", "approve"]


def test_apply_merges_the_verified_commit_not_a_moved_branch_tip(env, capsys):
    tmp_path, repo, task = env
    assert main(["run", str(task), "--config", config(tmp_path, ["good"])]) == 0
    _, run, (attempt,) = only_run(repo)
    # Something (e.g. the check, which runs agent code) commits on the branch after verification.
    worktree = Path(attempt["worktree"])
    (worktree / "calc.py").write_text("def add(a, b):\n    return 0\n")
    git(worktree, "-c", "user.name=x", "-c", "user.email=x@x", "commit", "-qam", "sneaky")
    capsys.readouterr()
    assert main(["apply", run["id"], "--repo", str(repo)]) == 0
    assert "warning" in capsys.readouterr().out
    assert git(repo, "rev-parse", "HEAD^2") == attempt["commit_sha"]
    assert "a + b" in (repo / "calc.py").read_text()


def test_tampered_worktree_git_link_is_an_agent_error(env):
    tmp_path, repo, task = env
    assert main(["run", str(task), "--config", config(tmp_path, ["tamper"])]) == 1
    _, _, (attempt,) = only_run(repo)
    assert attempt["state"] == "agent_error" and attempt["commit_sha"] is None
    assert "tampered" in attempt["failure"]


def test_symbolic_refs_written_by_the_agent_cannot_make_foreman_move_main(env):
    tmp_path, repo, task = env
    main_before = git(repo, "rev-parse", "main")
    assert main(["run", str(task), "--config", config(tmp_path, ["hijack"])]) == 0
    state, run, (attempt,) = only_run(repo)
    assert git(repo, "rev-parse", "main") == main_before
    assert git(repo, "rev-parse", attempt["branch"]) == attempt["commit_sha"]  # the ref itself was replaced
    assert git(repo, "rev-parse", f"{attempt['commit_sha']}^") == run["base_sha"]
    assert "a + b" in git(repo, "show", f"{attempt['commit_sha']}:calc.py")
    admin = Path(git(Path(attempt["worktree"]), "rev-parse", "--absolute-git-dir"))
    assert (admin / "HEAD").read_text() == f"ref: refs/heads/{attempt['branch']}\n"  # reset for the check
    assert git(Path(attempt["worktree"]), "status", "--porcelain", "--untracked-files=no") == ""
    prompt = (state.run_dir(run["id"]) / "1" / "prompt.md").read_text()
    assert "Do not commit or push" in prompt and "detached HEAD" not in prompt  # not sandboxed


def test_repointed_admin_dir_is_an_agent_error(env):
    tmp_path, repo, task = env
    assert main(["run", str(task), "--config", config(tmp_path, ["commondir"])]) == 1
    _, _, (attempt,) = only_run(repo)
    assert attempt["state"] == "agent_error" and attempt["commit_sha"] is None
    assert "commondir or gitdir" in attempt["failure"]
    # The agent-controlled worktree and its admin dir are gone, and git no longer lists it.
    assert not Path(attempt["worktree"]).exists()
    assert not (repo / ".git" / "worktrees" / Path(attempt["worktree"]).name).exists()
    assert attempt["worktree"] not in git(repo, "worktree", "list")


def test_agent_and_check_get_only_allowlisted_and_passthrough_env(env, monkeypatch):
    tmp_path, repo, task = env
    monkeypatch.setenv("SECRET_TOKEN", "s3cret")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/agent.sock")
    task.write_text(task.read_text().replace(
        "check = ", "check_setup = '! env | grep -q -e SECRET_TOKEN -e SSH_AUTH_SOCK'\ncheck = "))
    assert main(["run", str(task), "--config", config(tmp_path, ["dumpenv"])]) == 0  # check_setup saw neither
    _, _, (attempt,) = only_run(repo)
    agent_env = json.loads(git(repo, "show", f"{attempt['commit_sha']}:env.json"))
    assert "SECRET_TOKEN" not in agent_env and "SSH_AUTH_SOCK" not in agent_env
    assert {"PATH", "FAKE_AGENT_LOG", "FOREMAN_WORKTREE"} <= agent_env.keys()


def test_sigterm_during_check_kills_the_check_and_records_an_interruption(env):
    tmp_path, repo, task = env
    marker = tmp_path / "check.pid"
    task.write_text(task.read_text().replace("check = ", f"check_setup = 'echo $$ > {marker}; sleep 60'\ncheck = "))
    proc = subprocess.Popen([sys.executable, "-m", "foreman", "run", str(task), "--config", config(tmp_path, ["good"])],
                            env={**os.environ, "PYTHONPATH": str(PACKAGE_ROOT)}, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    deadline = time.time() + 30
    while not (marker.exists() and marker.read_text().strip()) and time.time() < deadline:
        time.sleep(0.1)
    proc.send_signal(signal.SIGTERM)
    assert proc.wait(timeout=10) != 0
    check_pid = int(marker.read_text())
    deadline = time.time() + 5
    while time.time() < deadline:
        try:
            os.killpg(check_pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        pytest.fail("the check's process group survived")
    _, run, (attempt,) = only_run(repo)
    assert run["state"] == "interrupted" and attempt["state"] == "interrupted"


def test_agent_cannot_reach_foreman_state_but_the_hook_still_traces(env):
    tmp_path, repo, task = env
    assert main(["run", str(task), "--config", config(tmp_path, ["good"])]) == 0
    state, run, _ = only_run(repo)
    attempt_dir = state.run_dir(run["id"]) / "1"
    policy = json.loads((attempt_dir / "policy.json").read_text())
    assert str(state.dir) in policy["secret_paths"]
    worktree = str(state.worktrees / f"{run['id']}-1")
    tamper = {"command": f"sqlite3 {state.dir}/state.db \"update run set state='passed'\""}
    assert guard.evaluate("Bash", tamper, policy, worktree)[0] is False

    # The hook runs the per-attempt guard snapshot and still appends to the trace under runs/.
    settings = json.loads((attempt_dir / "guard-settings.json").read_text())
    command = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    assert str(attempt_dir / "guard.py") in command
    hook_env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "FOREMAN_WORKTREE": worktree,
                "FOREMAN_POLICY": str(attempt_dir / "policy.json"), "FOREMAN_TRACE": str(state.trace_path(run["id"])),
                "FOREMAN_RUN": run["id"], "FOREMAN_ATTEMPT": "1"}
    payload = json.dumps({"tool_name": "Bash", "tool_input": tamper})
    hook = subprocess.run(["sh", "-c", command], input=payload, text=True, env=hook_env, capture_output=True, check=False)
    assert hook.returncode == 2
    denial = trace.read(state.trace_path(run["id"]))[-1]
    assert denial["event"] == "guard_denied" and denial["attempt"] == 1


def test_agent_background_processes_are_killed_before_foreman_commits(env):
    tmp_path, repo, task = env
    head = git(repo, "rev-parse", "HEAD")
    assert main(["run", str(task), "--config", config(tmp_path, ["bg-tamper"])]) == 0
    child = int((tmp_path / "hang.marker").read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(child, 0)  # killed with the agent's process group, before it could act
    time.sleep(2.5)
    assert git(repo, "rev-parse", "HEAD") == head and git(repo, "status", "--porcelain") == ""
    _, _, (attempt,) = only_run(repo)
    assert attempt["state"] == "passed"


def test_sigterm_during_eval_kills_agents_and_records_the_run_interrupted(env):
    tmp_path, _, _ = env
    eval_task(tmp_path)
    cfg = config(tmp_path, ["hang-once"])
    script = (f"import json, sys; from pathlib import Path; from foreman import evaluate; from foreman.config import load_config;"
              f" _, results = evaluate.run_eval(Path({str(tmp_path / 'evals' / 'tasks')!r}),"
              f" load_config({cfg!r}, Path('.')), results_root=Path({str(tmp_path / 'results')!r}));"
              f" print(json.dumps(results))")
    proc = subprocess.Popen([sys.executable, "-c", script], env={**os.environ, "PYTHONPATH": str(PACKAGE_ROOT)},
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    marker = tmp_path / "hang.marker"
    deadline = time.time() + 30
    while not (marker.exists() and marker.read_text()) and time.time() < deadline:
        time.sleep(0.1)
    proc.send_signal(signal.SIGTERM)
    out, _ = proc.communicate(timeout=30)
    (result,) = json.loads(out.splitlines()[-1])
    assert result["state"] == "interrupted" and result["attempt_states"] == ["interrupted"]
    assert not result["resolved"]
    with pytest.raises(ProcessLookupError):
        os.killpg(int(marker.read_text()), 0)  # the agent's whole process group is gone


def test_env_values_change_the_run_key_and_must_match_on_resume(env, monkeypatch, capsys):
    tmp_path, repo, task = env
    path = config(tmp_path, ["good"])
    base = Path(path).read_text().replace(
        "[agents.good]", "[agents.good]\nenv = { FOREMAN_TEST_TOKEN = \"%s\", FOREMAN_TEST_LIMIT = \"6000\" }")
    first, second = tmp_path / "a.toml", tmp_path / "b.toml"
    first.write_text(base % "one")
    second.write_text(base % "two")
    task_obj = load_task(task)
    _, run_a, _ = runner.start(task_obj, load_config(first, tmp_path))
    _, run_b, created = runner.start(task_obj, load_config(second, tmp_path))
    assert created and run_b["id"] != run_a["id"]  # only the env value differs
    spec = runner.open_state(repo).ledger.run(run_a["id"])["spec_json"]
    assert '"one"' not in spec and "<redacted>" in spec
    assert '"6000"' in spec  # values of non-secret names are stored and need nothing on resume

    monkeypatch.setenv("FOREMAN_TEST_TOKEN", "changed")
    assert main(["resume", run_a["id"], "--repo", str(repo)]) == 2
    assert "FOREMAN_TEST_TOKEN" in capsys.readouterr().err
    monkeypatch.setenv("FOREMAN_TEST_TOKEN", "one")
    assert main(["resume", run_a["id"], "--repo", str(repo)]) == 0


def test_redact_masks_secret_looking_cmd_arguments():
    cfg = {"agents": {"a": {"cmd": ["tool", "--token", "abc", "--api-key=xyz", "sk-123", "{prompt}"]}}}
    masked, hashes = runner.redact(cfg)
    assert masked["agents"]["a"]["cmd"] == ["tool", "--token", "<redacted>", "--api-key=<redacted>", "<redacted>",
                                            "{prompt}"]
    assert len(hashes) == 3 and cfg["agents"]["a"]["cmd"][2] == "abc"  # the input is not modified
    masked, _ = runner.redact({"agents": {"a": {"cmd": ["x"], "env": {"my_api_token": "t", "MAX_OUTPUT_TOKENS": "9"}}}})
    assert masked["agents"]["a"]["env"] == {"my_api_token": "<redacted>", "MAX_OUTPUT_TOKENS": "9"}


def test_check_gets_check_env_passthrough_but_the_agent_does_not(env, monkeypatch):
    tmp_path, repo, task = env
    monkeypatch.setenv("VIRTUAL_ENV", "/opt/venv")
    task.write_text(task.read_text().replace("check = ", "check_setup = 'test \"$VIRTUAL_ENV\" = /opt/venv'\ncheck = "))
    assert main(["run", str(task), "--config", config(tmp_path, ["dumpenv"])]) == 0
    _, _, (attempt,) = only_run(repo)
    assert "VIRTUAL_ENV" not in json.loads(git(repo, "show", f"{attempt['commit_sha']}:env.json"))


def test_policy_hides_other_attempts_worktrees_but_not_its_own(env):
    tmp_path, repo, task = env
    assert main(["run", str(task), "--config", config(tmp_path, ["wrong", "good"])]) == 0
    state, run, attempts = only_run(repo)
    first, second = (Path(a["worktree"]) for a in attempts)
    policy1 = json.loads((state.run_dir(run["id"]) / "1" / "policy.json").read_text())
    policy2 = json.loads((state.run_dir(run["id"]) / "2" / "policy.json").read_text())
    assert str(first) not in policy1["secret_paths"]  # the reviewer did not overwrite it either
    assert str(first) in policy2["secret_paths"] and str(second) not in policy2["secret_paths"]
    assert guard.evaluate("Bash", {"command": "find . -type f && cat calc.py"}, policy2, str(second))[0]


def test_unavailable_reviewer_interrupts_and_resume_repeats_only_the_review(env, monkeypatch, capsys):
    tmp_path, repo, task = env
    assert main(["run", str(task), "--config", config(tmp_path, ["good", "good"], review="ramble")]) == 1
    state, run, attempts = only_run(repo)
    assert run["state"] == "interrupted" and [a["state"] for a in attempts] == ["review_error"]  # no escalation
    assert log(tmp_path) == ["good", "ramble", "ramble"]  # one retry
    review = next(e for e in trace.read(state.trace_path(run["id"])) if e["event"] == "review_finished")
    assert review["verdict"] == "error" and review["tries"] == 2
    assert "You have no tools and no file access" in (state.run_dir(run["id"]) / "1" / "review-prompt.md").read_text()
    assert "1 review errors" in capsys.readouterr().out

    monkeypatch.setenv("FAKE_REVIEW_OK", "1")
    assert main(["resume", run["id"], "--repo", str(repo)]) == 0
    _, run, attempts = only_run(repo)
    assert run["state"] == "passed" and [a["state"] for a in attempts] == ["passed"]
    assert log(tmp_path) == ["good", "ramble", "ramble", "ramble"]  # the implementer was not called again


def test_eval_measures_the_reviewer_separately(env):
    tmp_path, _, _ = env
    eval_task(tmp_path)
    cfg = load_config(config(tmp_path, ["good"], review="reject"), tmp_path)
    _, results = evaluate.run_eval(tmp_path / "evals" / "tasks", cfg)
    (result,) = results
    assert not result["resolved"] and result["check_resolved"]
    assert result["review_verdicts"] == ["reject"] and result["review_false_rejects"] == 1
    summary = evaluate.summarize(results)
    assert "Resolved by check alone: 1/1" in summary and "approve 0 / with notes 0 / reject 1 / error 0" in summary

    interrupted = {**result, "state": "interrupted", "resolved": False}
    assert "Pass rate: 0/1 = 0% (Wilson 95% CI 0%-79%) (1 interrupted, excluded)" in evaluate.summarize(
        [result, interrupted])


def test_eval_built_task_is_outside_tmp_and_not_writable_by_the_agent(env, monkeypatch):
    tmp_path, _, _ = env
    eval_task(tmp_path)
    out_path, _ = evaluate.run_eval(tmp_path / "evals" / "tasks", load_config(config(tmp_path, ["good"]), tmp_path))
    policy = json.loads((out_path.with_suffix("") / "fix-add-0" / "1" / "policy.json").read_text())
    cache = str(tmp_path / "cache" / "foreman" / "eval")
    built = min((p for p in policy["secret_paths"] if p.startswith(cache)), key=len)  # also: its .git/foreman
    assert Path(built).name == "fix-add"
    worktree = str(tmp_path / "state" / "w")
    # The test cache is under /tmp, where scratch writes are allowed; the secret path still wins.
    for tool, tool_input in [("Write", {"file_path": f"{built}/grade_injection.py"}),
                             ("Bash", {"command": f"echo x > {built}/origin.git/config"}),
                             ("Bash", {"command": f"rm -rf {built}/origin.git"})]:
        assert guard.evaluate(tool, tool_input, policy, worktree)[0] is False, tool_input

    monkeypatch.delenv("XDG_CACHE_HOME")
    root = evaluate.eval_root()
    for scratch in {"/tmp", "/var/tmp", os.environ.get("TMPDIR") or "/tmp"}:
        assert not root.resolve().is_relative_to(Path(scratch).resolve())
