"""Thin wrappers around the git commands foreman needs."""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path

# Foreman's own git calls never run hooks or an fsmonitor command that an agent could plant.
_SAFE = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false"]
# Commits foreman makes on its own branches should not depend on user identity.
_IDENTITY = ["-c", "user.name=foreman", "-c", "user.email=foreman@localhost", "-c", "commit.gpgsign=false"]


class GitError(Exception):
    pass


class WorktreeTampered(GitError):
    """The worktree's ``.git`` link no longer points at the worktree foreman created."""


def git(repo: Path, *args: str, check: bool = True) -> str:
    proc = subprocess.run(["git", *_SAFE, "-C", str(repo), *args], capture_output=True, text=True, check=False)
    if check and proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout.strip()


def toplevel(path: Path) -> Path:
    return Path(git(path, "rev-parse", "--show-toplevel"))


def state_dir(repo: Path) -> Path:
    """``<git common dir>/foreman``: shared by all worktrees, never in a working tree."""
    return Path(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")) / "foreman"


def worktree_root(repo: Path) -> Path:
    """``${XDG_STATE_HOME:-~/.local/state}/foreman/worktrees/<repo-id>``.

    Worktrees must not live under a ``.git`` directory: agents such as Claude Code refuse
    to edit files there. ``<repo-id>`` is the repository name plus a short hash of the
    real git common dir, so two clones with the same name never share a directory.
    """
    common = Path(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()
    name = common.parent.name if common.name == ".git" else common.name.removesuffix(".git")
    repo_id = f"{name}-{hashlib.sha256(str(common).encode()).hexdigest()[:10]}"
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return base / "foreman" / "worktrees" / repo_id


def resolve(repo: Path, rev: str) -> str:
    return git(repo, "rev-parse", "--verify", f"{rev}^{{commit}}")


def add_worktree(repo: Path, path: Path, branch: str, base_sha: str) -> None:
    git(repo, "worktree", "add", "--quiet", "-b", branch, str(path), base_sha)


def remove_worktree(repo: Path, path: Path) -> None:
    git(repo, "worktree", "remove", "--force", str(path))


def _admin_dir(repo: Path, worktree: Path) -> Path:
    """The git dir foreman created for ``worktree``: ``<common>/worktrees/<name>``."""
    return Path(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")) / "worktrees" / worktree.name


def verify_worktree(repo: Path, worktree: Path) -> None:
    """Report an agent that repointed the worktree's ``.git`` file. The file is only read,
    never used: foreman's own git commands name the git dir explicitly (``worktree_git``)."""
    expected = _admin_dir(repo, worktree)
    link = worktree / ".git"
    text = link.read_text().strip() if link.is_file() and not link.is_symlink() else ""
    if not text.startswith("gitdir: ") or Path(text.removeprefix("gitdir: ")).resolve() != expected.resolve():
        raise WorktreeTampered(f"{link} no longer points to {expected}")


def worktree_git(repo: Path, worktree: Path, *args: str) -> str:
    """Run git on ``worktree`` with its git dir given explicitly, so its ``.git`` file is never read."""
    return git(worktree, f"--git-dir={_admin_dir(repo, worktree)}", f"--work-tree={worktree}", *args)


def commit_all(repo: Path, worktree: Path, message: str) -> str:
    """Commit everything in the worktree, including untracked files; returns the commit SHA."""
    verify_worktree(repo, worktree)
    # Bytecode caches are never part of a change (task repos may have no .gitignore).
    worktree_git(repo, worktree, "add", "-A", "--", ".", ":(exclude,glob)**/__pycache__/**", ":(exclude,glob)**/*.pyc")
    worktree_git(repo, worktree, *_IDENTITY, "commit", "--quiet", "--no-verify", "--allow-empty", "-m", message)
    return worktree_git(repo, worktree, "rev-parse", "HEAD")


def diff(repo: Path, base: str, head: str) -> str:
    return git(repo, "diff", f"{base}..{head}")


def is_dirty(repo: Path) -> bool:
    return bool(git(repo, "status", "--porcelain", "--untracked-files=no"))


def changed_paths(repo: Path, base: str, head: str) -> list[str]:
    return git(repo, "diff", "--name-only", f"{base}..{head}").splitlines()


def is_ancestor(repo: Path, commit: str, of: str = "HEAD") -> bool:
    return subprocess.run(["git", *_SAFE, "-C", str(repo), "merge-base", "--is-ancestor", commit, of], check=False).returncode == 0
