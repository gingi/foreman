"""Optional OS sandbox for agents and checks (``sandbox = "bwrap"``), using bubblewrap.

The guard approximates a policy by reading commands; the sandbox makes the kernel enforce
the filesystem part of it. Inside the sandbox:

- ``/`` is read-only; ``/tmp`` is a private tmpfs; ``/run`` and ``/mnt`` are empty tmpfs
  (they hold the host's Unix sockets: systemd, D-Bus, Docker, WSL interop, WSLg), except
  the resolv.conf that DNS needs. PID, IPC, UTS, and cgroup namespaces are private, all
  capabilities are dropped, and the agent runs in a new session (no terminal injection)
  that dies with foreman.
- The user's home directory is an empty tmpfs, so ``~/.ssh``, ``~/.aws``, shell rc files,
  and tool configs are invisible. An eval's fake HOME is bound read-write instead (read-only
  for checks).
- The attempt's worktree is read-write. The repository's git dir is read-only and foreman's
  state in it is hidden. The agent's own git use still works: its admin dir
  (``<common>/worktrees/<name>``, with a detached HEAD) is writable, and new objects go to a
  private object dir (``GIT_OBJECT_DIRECTORY``, with the shared objects as an alternate).
  Foreman never trusts either: it builds the attempt's commit from the worktree's files.
- Other attempts' worktrees are hidden (their root is a tmpfs).
- The guard hook still runs inside: the attempt's run dir (guard snapshot, policy, settings)
  is visible read-only, and the run's trace file read-write so the hook can append to it.

Not covered: the network is shared by default (the agent must reach its model endpoint),
so exfiltration over the network is only covered by the guard, and abstract-namespace Unix
sockets on the host stay reachable; ``sandbox_network = "none"`` removes both for agents
that need no network. The agent can append to or rewrite the run's trace; the ledger is the
source of truth.
"""

from __future__ import annotations

import functools
import os
import pwd
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from foreman import gitutil
from foreman.config import ConfigError


class SandboxUnavailable(ConfigError):
    pass


@dataclass(frozen=True)
class Layout:
    """What one sandboxed process may see; see the module docstring."""

    workdir: Path  # read-write; the process's cwd
    repo: Path | None = None  # the user's checkout; its git dir is exposed read-only
    objects: Path | None = None  # the agent's private object dir; makes workdir's git admin dir writable
    hook_dir: Path | None = None  # read-only even inside foreman's hidden state: an attempt dir (guard), a run dir (check)
    trace: Path | None = None  # read-write file
    home: Path | None = None  # read-write HOME (eval); otherwise HOME is an empty tmpfs
    ro_paths: list[Path] = field(default_factory=list)
    network: bool = True


_NAMESPACES = ["--unshare-pid", "--unshare-ipc", "--unshare-uts", "--unshare-cgroup-try", "--cap-drop", "ALL",
               "--new-session", "--die-with-parent"]


@functools.cache
def _probe() -> str | None:
    """None if bwrap works here, else why not."""
    if shutil.which("bwrap") is None:
        return "bwrap is not installed"
    probe = subprocess.run(["bwrap", "--ro-bind", "/", "/", *_NAMESPACES, "true"], capture_output=True, text=True, check=False)
    if probe.returncode != 0:
        return f"bwrap cannot create a sandbox (user namespaces unavailable?): {probe.stderr.strip()[:300]}"
    return None


def require(mode: str) -> None:
    """Fail closed: raise SandboxUnavailable unless ``mode`` can be enforced."""
    if mode == "none":
        return
    if mode != "bwrap":
        raise ConfigError(f"unknown sandbox '{mode}'")
    problem = _probe()
    if problem:
        raise SandboxUnavailable(f"sandbox=bwrap requested but unavailable: {problem}")


def homes() -> list[Path]:
    """The user's home directories to hide: $HOME and the account's home, if they differ
    (outer ones first, so an inner one still exists inside the sandbox as an empty directory)."""
    found = [Path.home(), Path(pwd.getpwuid(os.getuid()).pw_dir)]
    return sorted(dict.fromkeys(p.resolve() for p in found), key=lambda p: len(p.parts))


_SENSITIVE = (".ssh", ".aws", ".gnupg")


def _within(path: Path, parent: Path) -> bool:
    return path == parent or path.is_relative_to(parent)


def _executable_paths(argv0: str) -> tuple[str, list[Path]]:
    """The real path of the command, and what it and foreman's Python (which runs the guard hook)
    need, since they may live under the hidden home directory. A directory that is or contains
    a home directory is never exposed; the executable file alone is, instead."""
    found = shutil.which(argv0)
    real = Path(os.path.realpath(found)) if found else Path(argv0)
    python = Path(os.path.realpath(sys.executable))
    paths = []
    for directory, file in [(real.parent, real), (Path(sys.base_prefix).resolve(), None), (python.parent, python)]:
        if any(_within(home, directory) for home in homes()):
            directory = file
        if directory is not None:
            paths.append(directory)
    return str(real), paths


def _exposable(ro_paths: list[Path]) -> list[Path]:
    """``ro_paths`` without any that is or contains a home directory (that would undo hiding it),
    warning about those and about paths that expose ~/.ssh, ~/.aws, or ~/.gnupg."""
    kept = []
    for path in ro_paths:
        resolved = path.resolve()
        if any(_within(home, resolved) for home in homes()):
            print(f"foreman: warning: not exposing {path} in the sandbox: it contains a home directory", file=sys.stderr)
            continue
        for secret in (home / name for home in homes() for name in _SENSITIVE):
            if secret.exists() and _within(resolved, secret):
                print(f"foreman: warning: sandbox_ro_paths entry {path} exposes {secret} to the agent", file=sys.stderr)
        kept.append(path)
    return kept


def _host_sockets() -> list[str]:
    """Hide the host's socket directories, keeping only the file DNS resolution needs."""
    args = ["--tmpfs", "/run"]
    if Path("/mnt").is_dir():
        args += ["--tmpfs", "/mnt"]  # WSL: Windows drives, interop, WSLg sockets
    resolv = Path(os.path.realpath("/etc/resolv.conf"))
    if resolv.is_file() and any(_within(resolv, Path(d)) for d in ("/run", "/mnt")):
        args += ["--ro-bind", str(resolv), str(resolv)]
    return args


def bwrap_argv(argv: list[str], layout: Layout) -> list[str]:
    command, exe_paths = _executable_paths(argv[0])
    args = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp", *_host_sockets()]
    for home in homes():
        args += ["--tmpfs", str(home)]
    for path in dict.fromkeys([*exe_paths, *_exposable(layout.ro_paths)]):
        if path.exists():
            args += ["--ro-bind", str(path), str(path)]
    if layout.repo is not None:
        args += _git_dir_binds(layout.repo, layout)
    if layout.hook_dir is not None:
        args += ["--ro-bind", str(layout.hook_dir), str(layout.hook_dir)]
    if layout.trace is not None:
        layout.trace.touch()
        args += ["--bind", str(layout.trace), str(layout.trace)]
    if layout.home is not None:
        args += ["--bind", str(layout.home), str(layout.home)]
    args += ["--bind", str(layout.workdir), str(layout.workdir), "--chdir", str(layout.workdir),
             *_NAMESPACES]
    if not layout.network:
        args.append("--unshare-net")
    return [*args, "--", command, *argv[1:]]


def _git_dir_binds(repo: Path, layout: Layout) -> list[str]:
    common, root = gitutil.common_dir(repo), gitutil.worktree_root(repo)
    if layout.home is not None and any(_within(path, layout.home.resolve()) for path in (common, root)):
        raise SandboxUnavailable(f"the writable HOME {layout.home} contains the repository's git dir or worktrees")
    args = ["--tmpfs", str(root)]  # other attempts' worktrees
    args += ["--ro-bind", str(common), str(common), "--tmpfs", str(common / "foreman")]
    if layout.objects is not None:
        admin = gitutil.admin_dir(repo, layout.workdir)
        args += ["--bind", str(admin), str(admin), "--bind", str(layout.objects), str(layout.objects)]
    return args
