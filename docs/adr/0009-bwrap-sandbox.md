# 9. An opt-in bubblewrap sandbox as the filesystem boundary

Date: 2026-12-13

## Status

Accepted (opt-in). Amended 2026-12-13 after an independent security review broke the first
version. An independent re-review found the fixes acceptable. [ADR 0011](0011-linux-sandbox-default.md)
changes the Linux default locally. Releasing that default still requires a full sandboxed eval
and owner sign-off.

## Context

The guard (ADR 0007) reads command strings, so code can evade it. Examples include a Python
script that appends to `~/.bashrc`, a secret path built with `printf` escapes or base64, and
`sqlite3` writing the ledger. The guard's author corpus records 11 such evasions, and the guard
blocked 82.6% of a held-out corpus. Only the operating system can enforce a filesystem policy
whatever the agent's code does. ADR 0004 deferred containers for dependency and portability
reasons.

Constraints:

- the core stays standard-library Python;
- no daemon or root;
- the agent must still commit to its own branch, run tests, use `/tmp`, reach its model
  endpoint, and run the guard hook.

## Decision

`sandbox = "bwrap"` on an agent wraps its command in bubblewrap. `sandbox_network` is
`"shared"` (the default) or `"none"`. `sandbox_ro_paths` adds read-only paths.

**Scope.** The sandbox wraps the agent, and also the check and eval grading, which run
agent-written code such as tests and `conftest.py`.

**Mounts and namespaces.**

- `/` is read-only and `/tmp` is private.
- `/run` and `/mnt` are empty tmpfs, which hides host Unix sockets: systemd, D-Bus, Docker, and
  WSL interop. `resolv.conf` is re-bound read-only so DNS works.
- HOME is an empty tmpfs; an eval's fake HOME is bound instead (read-only for checks). A tmpfs
  hides other attempts' worktrees, and the attempt's worktree is read-write.
- The **git common dir is read-only**, and `<common>/foreman` is hidden. Two things are writable:
  the attempt's admin dir, created with a detached `HEAD`, and a **private object directory**.
  `GIT_OBJECT_DIRECTORY` points at that directory, with the shared objects as an alternate, and it
  is deleted after the attempt.
- The guard snapshot and policy are read-only; the trace file is read-write.
- Flags: `--unshare-pid --unshare-ipc --unshare-uts --unshare-cgroup-try --cap-drop ALL
  --new-session --die-with-parent`, plus `--unshare-net` when the network is `none`.

**Why git is read-only except for a private object dir.** The agent may run `git add` and
`git commit`, so it needs an index, a `HEAD`, and somewhere to write objects. Everything shared
stays read-only, because the user's next git command trusts it:

- objects: a replaced loose object changes content with no ref moving;
- refs, `packed-refs`, and replace refs;
- `shallow`, merge and sequencer state;
- hooks and config.

**Foreman never trusts agent git state, sandboxed or not.** It builds the attempt's commit from
the worktree's files with plumbing:

1. a private index and `read-tree base_sha`;
2. `add -A` and `write-tree`;
3. `commit-tree -p base_sha`;
4. `update-ref --no-deref` on the attempt branch.

It then verifies and resets the admin dir. A symbolic `HEAD` or branch pointing at `main` cannot
make foreman move `main`.

**Why the network stays shared by default.** A hosted model must be reachable from inside the
sandbox, and bubblewrap has no per-host filtering. `none` is available for agents that call no
remote model. Network exfiltration stays covered only by the guard until an egress proxy exists.

**Fail closed.** If bwrap is missing or user namespaces are unavailable, the attempt stops
before the agent starts. The run is interrupted with exit 2. Foreman never falls back to running
unsandboxed.

**Hook pre-check.** Claude Code treats a PreToolUse hook that crashes, rather than denying, as
no objection. Inside the sandbox, the hook's Python was first reached through a virtualenv
symlink chain under a hidden directory, so it could not start, and the guard would have been
silently disabled. Foreman now names the interpreter by its real path, mounts it read-only, and
runs the real hook inside the sandbox before every sandboxed, guarded attempt. Any failure stops
the attempt.

## Consequences

- **The first version was broken by review.** It had a writable git dir and only
  `--ro-bind / /` over the host. It passed all 21 cases in its author's escape harness, yet an
  independent reviewer had working exploits within minutes:
  - `systemd-run --user` over the user D-Bus, and `cmd.exe` and `wsl.exe` through WSL interop,
    ran processes on the host;
  - an agent-written symbolic `HEAD` made foreman's commit step advance `main`;
  - a replaced loose object changed `main:README`;
  - files planted in the common dir would affect the user's next git command;
  - the check ran agent code outside the sandbox.

  Self-written tests measure regressions, not adversarial strength. A read-only filesystem is
  not isolation while sockets stay reachable and git trusts on-disk state.
- **After the fixes,** the harness has 33 cases and all 33 come out as expected. A `--control`
  mode runs the same cases unsandboxed, to show that each escape check detects its effect
  ([results](../results.md#os-sandbox)).
- **An independent re-review found the fixes acceptable.** It reran the original exploits, and
  its probes for new holes (filter drivers, nested-repo config, gitlinks, symlinks, the admin-dir
  reset, and the private object dir) were clean. Three small follow-ups were fixed in the same
  change. The sandboxed implementer prompt notes the detached `HEAD`. A tampered worktree is
  deleted by unlinking its admin dir without following links and then running
  `git worktree prune`, because `git worktree remove` trusts the tampered metadata. The sandboxed
  check sees the run dir read-only, but never the ledger.
- **Real runs after the fixes:**
  - a sandboxed eval resolved 2 of 2, with the injection grader inside the sandboxed check;
  - a normal sandboxed run passed with `main` unchanged;
  - after the follow-ups, a sandboxed smoke run resolved 2 of 2 for $0.0861, with 0 guard
    denials;
  - DNS resolves inside the sandbox;
  - in an earlier sandboxed run, the guard still denied `curl`.
- **Remaining holes:**
  - the network is shared by default, and host abstract-namespace Unix sockets are reachable;
    `none` closes both;
  - the trace can be rewritten, though the ledger stays authoritative;
  - filter drivers in repo config can run, though that config is read-only inside the sandbox;
  - tools under HOME are hidden unless listed in `sandbox_ro_paths`;
  - Linux only.
- **Unsandboxed runs also benefit** from the plumbing commit.

## Alternatives considered

- **Docker or Podman containers.** These need a daemon or rootless setup and an image per
  toolchain, and they are heavier per attempt. They remain the route for macOS and for stronger
  isolation.
- **gVisor or microVMs (Firecracker, E2B, Docker Sandboxes).** These give a stronger kernel
  boundary and network policy, but are far more setup than a single-user tool justifies today.
- **The agent CLI's own sandbox (Codex's bubblewrap/Seatbelt).** It is good where it exists, but
  it is per-vendor. Foreman needs one boundary for every adapter, and the guard hook must run
  inside it.
- **Fully read-only git dir.** Agents commonly run `git add` and `git commit` and fail loudly
  when they cannot. A private object dir and admin dir give them a working git, without trusting
  anything they write.
- **Writable shared git dir, with only metadata read-only (the first version).** Broken in
  review by object replacement and by planted common-dir files.
