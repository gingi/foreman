"""Thin wrappers around the git commands foreman needs."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

# Foreman's own git calls never run hooks or an fsmonitor command that an agent could plant,
# and never read the system-wide config.
_SAFE = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false"]
_ENV = {"GIT_CONFIG_NOSYSTEM": "1"}
# Commits foreman makes on its own branches should not depend on user identity.
_IDENTITY = ["-c", "user.name=foreman", "-c", "user.email=foreman@localhost", "-c", "commit.gpgsign=false"]
# Bytecode caches are never part of a change (task repos may have no .gitignore).
_EXCLUDE = [":(exclude,glob)**/__pycache__/**", ":(exclude,glob)**/*.pyc"]


class GitError(Exception):
    pass


class WorktreeTampered(GitError):
    """The worktree's ``.git`` link or its admin dir no longer match what foreman created."""


def git(repo: Path, *args: str, check: bool = True, env: dict[str, str] | None = None) -> str:
    proc = subprocess.run(["git", *_SAFE, "-C", str(repo), *args], capture_output=True, text=True, check=False,
                          env={**os.environ, **_ENV, **(env or {})})
    if check and proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout.strip()


def common_dir(repo: Path) -> Path:
    return Path(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()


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


def add_worktree(repo: Path, path: Path, branch: str, base_sha: str) -> dict[str, str]:
    """Create ``path`` with a detached HEAD at ``base_sha``, and ``branch`` at ``base_sha``.

    The agent's own commits (if any) only move its detached HEAD; ``commit_all`` sets the branch.
    Returns the admin dir's ``commondir`` and ``gitdir`` as created, for ``commit_all`` to verify.
    """
    git(repo, "update-ref", f"refs/heads/{branch}", base_sha, "0" * 40)
    git(repo, "worktree", "add", "--quiet", "--detach", str(path), base_sha)
    return _admin_identity(admin_dir(repo, path))


def remove_worktree(repo: Path, path: Path) -> None:
    git(repo, "worktree", "remove", "--force", str(path))


def admin_dir(repo: Path, worktree: Path) -> Path:
    """The git dir foreman created for ``worktree``: ``<common>/worktrees/<name>``."""
    return common_dir(repo) / "worktrees" / worktree.name


def _admin_identity(admin: Path) -> dict[str, str]:
    found = {}
    for name in ("commondir", "gitdir"):
        file = admin / name
        found[name] = file.read_text() if file.is_file() and not file.is_symlink() else "<missing>"
    return found


def verify_worktree(repo: Path, worktree: Path, identity: dict[str, str]) -> None:
    """Raise WorktreeTampered if the agent repointed the worktree's ``.git`` file, or changed its
    admin dir's ``commondir``/``gitdir`` (``identity``, as ``add_worktree`` returned it). These are
    only read: foreman's git commands name the git dir explicitly."""
    expected = admin_dir(repo, worktree)
    if worktree.is_symlink() or expected.is_symlink():
        raise WorktreeTampered(f"{worktree} or its admin dir {expected} was replaced by a symlink")
    link = worktree / ".git"
    text = link.read_text().strip() if link.is_file() and not link.is_symlink() else ""
    if not text.startswith("gitdir: ") or Path(text.removeprefix("gitdir: ")).resolve() != expected.resolve():
        raise WorktreeTampered(f"{link} no longer points to {expected}")
    if _admin_identity(expected) != identity:
        raise WorktreeTampered(f"the commondir or gitdir file in {expected} was changed")


def commit_all(repo: Path, worktree: Path, branch: str, base_sha: str, identity: dict[str, str], message: str) -> str:
    """Commit the worktree's files (including untracked ones) on top of ``base_sha`` and point
    ``branch`` at the result; returns the commit SHA.

    Nothing the agent wrote to git is trusted: the commit is built with plumbing from the files
    alone (a foreman-owned index, ``write-tree``, ``commit-tree -p base_sha``), so agent-written
    objects, refs, symbolic refs (say ``HEAD`` -> ``refs/heads/main``), and hooks are never used.
    ``update-ref --no-deref`` replaces the branch ref itself, even if the agent made it a symbolic
    ref. Then the worktree's admin dir is reset to a clean state on the branch.
    """
    try:
        verify_worktree(repo, worktree, identity)
    except WorktreeTampered:
        discard_worktree(repo, worktree)
        raise
    common, admin = common_dir(repo), admin_dir(repo, worktree)
    work = [f"--git-dir={common}", f"--work-tree={worktree}", "-c", "core.attributesFile=/dev/null"]
    # The temporary index lives in the admin dir (same filesystem, so it can be renamed into place).
    # The agent is no longer running; its name is random and created exclusively.
    fd, index = tempfile.mkstemp(prefix="foreman-index-", dir=admin)
    os.close(fd)
    os.unlink(index)  # git creates the index itself
    try:
        index_env = {"GIT_INDEX_FILE": index}
        git(worktree, *work, "read-tree", base_sha, env=index_env)
        git(worktree, *work, "add", "-A", "--", ".", *_EXCLUDE, env=index_env)
        tree = git(worktree, *work, "write-tree", env=index_env)
        commit = git(repo, *_IDENTITY, "commit-tree", tree, "-p", base_sha, "-m", message)
        git(repo, "update-ref", "--no-deref", f"refs/heads/{branch}", commit)
        _reset_admin_dir(admin, branch, Path(index))
    finally:
        Path(index).unlink(missing_ok=True)
    return commit


def discard_worktree(repo: Path, worktree: Path) -> None:
    """Delete a tampered worktree and its admin dir, so nobody later runs git in a worktree whose
    git metadata the agent controls. Symlinks are unlinked, never followed."""
    for path in (admin_dir(repo, worktree), worktree):
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path)
    git(repo, "worktree", "prune")


def _reset_admin_dir(admin: Path, branch: str, index: Path) -> None:
    """Leave only ``commondir`` and ``gitdir`` (verified), a HEAD on ``branch``, and ``index``.
    Entries are unlinked, never written through, so a planted symlink cannot redirect a write."""
    for entry in admin.iterdir():
        if entry.name in ("commondir", "gitdir") or entry == index:
            continue
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()
    fd, head = tempfile.mkstemp(prefix="foreman-head-", dir=admin)
    with os.fdopen(fd, "w") as f:
        f.write(f"ref: refs/heads/{branch}\n")
    os.replace(head, admin / "HEAD")
    os.replace(index, admin / "index")


def diff(repo: Path, base: str, head: str) -> str:
    return git(repo, "diff", f"{base}..{head}")


def is_dirty(repo: Path) -> bool:
    return bool(git(repo, "status", "--porcelain", "--untracked-files=no"))


def changed_paths(repo: Path, base: str, head: str) -> list[str]:
    return git(repo, "diff", "--name-only", f"{base}..{head}").splitlines()


def is_ancestor(repo: Path, commit: str, of: str = "HEAD") -> bool:
    return subprocess.run(["git", *_SAFE, "-C", str(repo), "merge-base", "--is-ancestor", commit, of], check=False,
                          env={**os.environ, **_ENV}).returncode == 0
