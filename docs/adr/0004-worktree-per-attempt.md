# 4. A git worktree per attempt, outside .git, as the isolation unit (containers later)

Date: 2026-12-13

## Status

Accepted. Amended 2026-12-13: worktrees moved from the git common dir to `XDG_STATE_HOME`;
foreman no longer trusts the worktree's `.git` file.

## Context

Attempts must not touch the user's checkout, must not see each other's edits, and must be
cheap to create, since an escalating run creates several. Parallel runs in one repository need
separate trees. Real isolation of the filesystem, network, and processes needs containers or
microVMs, which are not standard library and add setup ([research §3, Sandboxing](../research.md#sandboxing)).

## Decision

Each attempt gets `git worktree add -b foreman/<run>/<n> <path> <base_sha>`: a new working tree
and branch from the run's base commit, never from the previous attempt. Worktrees live in
`${XDG_STATE_HOME:-~/.local/state}/foreman/worktrees/<repo-name>-<hash of common dir>/`.

They were first placed under `<git common dir>/foreman/worktrees/`. The first real smoke run
failed because Claude Code refuses to edit files under any `.git` directory, so the location
moved. The ledger and run files stay in the git common dir, where agents should not write.

## Consequences

- Creation is fast and shares the object store; the user's checkout is untouched until `apply`.
- Each rung starts clean; the next rung gets only a delimited failure summary.
- An agent, or a background process it left running, can repoint the worktree's `.git` file
  at a planted repository. Foreman kills the agent's whole process group when it exits. It
  reports a changed link as tampering, and it never reads the link for its own commands: they
  pass `--git-dir` and `--work-tree` explicitly, with hooks and fsmonitor disabled.
- Isolation is file-level only. The agent still has the user's home directory, network,
  environment, and processes; refs are shared with the user's repository.
- Disk grows with attempts; `foreman gc` removes finished worktrees and old branches.
- The opt-in bubblewrap sandbox (ADR 0009) wraps the agent command, as planned. It makes the
  worktree the main writable mount and hides the home directory and other attempts.

## Alternatives considered

- **Run in the user's checkout.** No isolation; conflicts with the user's work.
- **Full clone per attempt.** Isolated, but slow and disk-heavy, and branches would need to be
  fetched back for `apply`.
- **Container per attempt now.** The right boundary, but adds a runtime dependency and setup
  to a tool meant to run anywhere; deferred, with the adapter designed so it can be added.
- **Reuse one worktree across rungs.** Cheaper, but leaks a failed attempt's edits into the next.
