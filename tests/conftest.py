"""Shared fixture: a tiny repository with a bug, and a task to fix it."""

import json
import subprocess

import pytest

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
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("FAKE_AGENT_LOG", str(tmp_path / "agent.log"))
    monkeypatch.setenv("FAKE_HANG_MARKER", str(tmp_path / "hang.marker"))
    return tmp_path, repo, task
