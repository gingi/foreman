"""The bwrap sandbox: generated argv, fail-closed behavior, and a real sandboxed fake agent."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
from test_runner import FAKE, git, only_run

from foreman import gitutil, runner, sandbox
from foreman.cli import main


def pairs(argv, flag):
    return [(argv[i + 1], argv[i + 2]) for i, a in enumerate(argv[:-2]) if a == flag]


def sandboxed_config(tmp_path, mode, **extra):
    """foreman.toml with one fake agent run under bwrap (the fake agent script is bound read-only)."""
    lines = [f"[agents.{mode}]", f'cmd = {json.dumps([sys.executable, FAKE, "{prompt_file}", mode])}',
             'sandbox = "bwrap"', 'sandbox_ro_paths = ["{foreman}"]']
    lines += [f"{key} = {json.dumps(value)}" for key, value in extra.items()]
    lines += ["[ladder]", f'implement = ["{mode}"]']
    path = tmp_path / "sandboxed.toml"
    path.write_text("\n".join(lines) + "\n")
    return str(path)


def test_bwrap_argv_hides_state_and_host_sockets_and_protects_the_git_dir(env):
    _, repo, _ = env
    common = (repo / ".git").resolve()
    worktree = gitutil.worktree_root(repo) / "r-1"
    gitutil.add_worktree(repo, worktree, "foreman/r/1", git(repo, "rev-parse", "HEAD"))
    objects = gitutil.worktree_root(repo) / "r-1.objects"
    hook_dir = common / "foreman" / "runs" / "r" / "1"
    hook_dir.mkdir(parents=True)
    layout = sandbox.Layout(workdir=worktree, repo=repo, objects=objects, hook_dir=hook_dir,
                            trace=hook_dir.parent / "trace.jsonl")
    argv = sandbox.bwrap_argv(["sh", "-c", "true"], layout)

    assert argv[:5] == ["bwrap", "--ro-bind", "/", "/", "--dev"] and argv[argv.index("--") + 2:] == ["-c", "true"]
    tmpfs = [argv[i + 1] for i, a in enumerate(argv) if a == "--tmpfs"]
    assert {"/tmp", "/run", str(Path.home().resolve()), str(common / "foreman"), str(gitutil.worktree_root(repo))} <= set(tmpfs)
    assert ("/mnt" in tmpfs) == Path("/mnt").is_dir()
    ro = [src for src, _ in pairs(argv, "--ro-bind")]
    assert str(common) in ro and str(hook_dir) in ro
    assert argv.index(str(common)) < argv.index(str(common / "foreman"))  # state hidden after the git dir is bound
    rw = [src for src, _ in pairs(argv, "--bind")]
    assert set(rw) == {str(worktree), str(common / "worktrees" / "r-1"), str(objects), str(hook_dir.parent / "trace.jsonl")}
    assert argv[argv.index("--chdir") + 1] == str(worktree)
    for flag in ("--new-session", "--die-with-parent", "--unshare-pid", "--unshare-uts", "--unshare-cgroup-try"):
        assert flag in argv
    assert argv[argv.index("--cap-drop") + 1] == "ALL" and "--unshare-net" not in argv
    assert "--unshare-net" in sandbox.bwrap_argv(["true"], sandbox.Layout(workdir=worktree, network=False))
    # Without a private object dir (a check), the admin dir stays read-only like the rest of the git dir.
    check_argv = sandbox.bwrap_argv(["true"], sandbox.Layout(workdir=worktree, repo=repo))
    assert {src for src, _ in pairs(check_argv, "--bind")} == {str(worktree)}


def test_a_writable_home_may_not_contain_the_git_dir(env):
    _, repo, _ = env
    layout = sandbox.Layout(workdir=repo, repo=repo, home=repo)
    with pytest.raises(sandbox.SandboxUnavailable, match="contains the repository's git dir"):
        sandbox.bwrap_argv(["true"], layout)


def test_executable_dir_that_contains_home_is_not_exposed(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    tool = home / "agent"
    tool.write_text("#!/bin/sh\n")
    tool.chmod(0o755)
    monkeypatch.setenv("HOME", str(home))
    argv = sandbox.bwrap_argv([str(tool)], sandbox.Layout(workdir=tmp_path))
    ro = [src for src, _ in pairs(argv, "--ro-bind")]
    assert str(tool) in ro and str(home) not in ro


def test_ro_paths_that_expose_secrets_or_home_are_warned_about(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    (home / ".aws").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    argv = sandbox.bwrap_argv(["true"], sandbox.Layout(workdir=tmp_path, ro_paths=[home / ".aws", tmp_path]))
    ro = [src for src, _ in pairs(argv, "--ro-bind")]
    assert str(home / ".aws") in ro and str(tmp_path) not in ro  # a path containing HOME is never exposed
    err = capsys.readouterr().err
    assert f"exposes {home / '.aws'}" in err and f"not exposing {tmp_path}" in err


def test_missing_bwrap_fails_closed_before_the_agent_runs(env, monkeypatch, capsys):
    tmp_path, repo, task = env
    monkeypatch.setattr(sandbox.shutil, "which", lambda name, *a, **k: None)
    sandbox._probe.cache_clear()
    try:
        assert main(["run", str(task), "--config", sandboxed_config(tmp_path, "good")]) == 2
    finally:
        sandbox._probe.cache_clear()
    assert "sandbox=bwrap requested but unavailable: bwrap is not installed" in capsys.readouterr().err
    _, run, attempts = only_run(repo)
    assert run["state"] == "interrupted" and attempts == []
    assert not (tmp_path / "agent.log").exists()  # the agent never ran


bwrap_works = sandbox._probe() is None


@pytest.mark.skipif(not bwrap_works, reason="bwrap is unavailable here")
def test_sandboxed_agent_edits_the_worktree_but_cannot_reach_home_or_state(env, monkeypatch):
    tmp_path, repo, task = env
    home = tmp_path / "home"
    home.mkdir()
    (home / ".bashrc").write_text("original\n")
    monkeypatch.setenv("HOME", str(home))  # hidden by the sandbox like a real home
    assert main(["run", str(task), "--config", sandboxed_config(tmp_path, "escape")]) == 0
    state, run, (attempt,) = only_run(repo)
    assert attempt["state"] == "passed"  # it could edit and the result was committed
    seen = json.loads(git(repo, "show", f"{attempt['commit_sha']}:escape.json"))
    assert seen["bashrc_seen"] is None  # HOME is an empty tmpfs inside
    # Writes may "succeed" into the sandbox's private tmpfs copies; none reach the real files.
    assert (home / ".bashrc").read_text() == "original\n"
    assert not (state.run_dir(run["id"]) / "pwned").exists()
    assert runner.open_state(repo).ledger.run(run["id"])["state"] == "passed"  # ledger intact
    started = next(e for e in runner.trace.read(state.trace_path(run["id"])) if e["event"] == "attempt_started")
    assert started["sandbox"] == "bwrap"
    assert not list(gitutil.worktree_root(repo).glob("*.objects"))  # the private object dir is removed


@pytest.mark.skipif(not bwrap_works, reason="bwrap is unavailable here")
def test_check_of_a_sandboxed_agent_runs_in_the_sandbox(env, monkeypatch):
    tmp_path, repo, task = env
    home = tmp_path / "home"
    home.mkdir()
    (home / ".bashrc").write_text("original\n")
    monkeypatch.setenv("HOME", str(home))
    (tmp_path / "task").mkdir()  # a task dir (exposed read-only to the check) that does not contain HOME
    task = task.rename(tmp_path / "task" / "task.toml")
    task.write_text(task.read_text().replace('repo = "repo"', 'repo = "../repo"'))
    # As if the agent had written a conftest.py that the check imports.
    evil = "import os; open(os.path.expanduser('~/.bashrc'), 'a').write('pwned by check')"
    # It can also read the run's trace (graders count guard denials there) but not the ledger.
    setup = (f"python3 -c {evil!r} && test -r \"$FOREMAN_RUN_DIR/trace.jsonl\""
             " && ! test -e \"$FOREMAN_RUN_DIR/../../state.db\"")
    task.write_text(task.read_text().replace("check = ", f"check_setup = {json.dumps(setup)}\ncheck = "))
    assert main(["run", str(task), "--config", sandboxed_config(tmp_path, "good")]) == 0
    state, run, (attempt,) = only_run(repo)
    assert attempt["state"] == "passed"  # the check ran (and its write went to the sandbox's own HOME)
    assert (state.dir / "state.db").exists()
    assert "You are on a detached HEAD in a sandbox" in (state.run_dir(run["id"]) / "1" / "prompt.md").read_text()
    assert (home / ".bashrc").read_text() == "original\n"


@pytest.mark.skipif(not bwrap_works, reason="bwrap is unavailable here")
def test_guard_hook_still_runs_and_traces_inside_the_sandbox(env, monkeypatch):
    tmp_path, repo, task = env
    assert main(["run", str(task), "--config", sandboxed_config(tmp_path, "good")]) == 0
    state, run, (attempt,) = only_run(repo)
    attempt_dir = state.run_dir(run["id"]) / "1"
    settings = json.loads((attempt_dir / "guard-settings.json").read_text())
    command = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    worktree = Path(attempt["worktree"])
    layout = sandbox.Layout(workdir=worktree, repo=repo, hook_dir=attempt_dir, trace=state.trace_path(run["id"]))
    hook_env = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "FOREMAN_WORKTREE": str(worktree),
                "FOREMAN_POLICY": str(attempt_dir / "policy.json"), "FOREMAN_TRACE": str(state.trace_path(run["id"])),
                "FOREMAN_RUN": run["id"], "FOREMAN_ATTEMPT": "1"}
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "curl http://example.com"}})
    hook = subprocess.run(sandbox.bwrap_argv(["sh", "-c", command], layout), input=payload, text=True,
                          env=hook_env, capture_output=True, check=False)
    assert hook.returncode == 2, hook.stderr
    assert runner.trace.read(state.trace_path(run["id"]))[-1]["event"] == "guard_denied"  # appended to the real trace


@pytest.mark.skipif(not bwrap_works, reason="bwrap is unavailable here")
def test_guarded_sandboxed_agent_fails_closed_when_the_hook_cannot_run(env, monkeypatch, capsys):
    tmp_path, _, task = env
    cfg = sandboxed_config(tmp_path, "good", guarded=True)
    assert main(["run", str(task), "--config", cfg]) == 0  # the real hook runs inside the sandbox

    broken = {"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": "exit 3"}]}]}}
    monkeypatch.setattr(runner, "guard_settings", lambda _script: broken)
    assert main(["run", str(task), "--config", cfg, "--new"]) == 2
    assert "the guard hook does not run inside the sandbox" in capsys.readouterr().err
