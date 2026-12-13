# 7. The guard as a PreToolUse deny policy: defense in depth, not a boundary

Date: 2026-12-13

## Status

Accepted. Amended 2026-12-13: the adapter no longer uses `--bare`.

## Context

The agent runs with the user's account on a machine with secrets and network access, while
reading repository text anyone could write: the lethal trifecta. OWASP LLM01 and LLM06 call for
least privilege, mediation outside the model, and human approval for high-impact actions
([research §3](../research.md#prompt-injection-defense)). An OS sandbox is the real boundary but
is out of scope for the standard-library core (ADR 0004). Claude Code offers a PreToolUse hook:
exit code 2 blocks the call and returns a reason to the model; other non-zero codes do not block.

## Decision

`foreman/guard.py` is a pure function `evaluate(tool, input, policy, worktree) -> (allowed,
rule)` with two entry points: a Claude Code PreToolUse hook and a `check` CLI for other agents.
It parses shell commands (quoting, pipes, redirects, substitutions, heredocs, wrappers, inline
`-c` code) and denies writes outside the worktree, writes to `.git` and `.claude`, reads of
secret paths, known network programs and network-capable inline code, pushes and remote or
branch manipulation, privilege escalation, and computed program names. It fails closed (any
error exits 2). Task policies can add to default lists but not remove from them. Every denial is
appended to the run trace as `guard_denied`. Each attempt's policy adds foreman's state
directory and the other attempts' worktrees to the secret paths, and the hook runs a snapshot of
`guard.py` copied into the attempt directory (with `python -I`, hash recorded in the trace), so
changes to foreman's source during a run cannot alter the guard.

A probe showed `claude --bare` never runs hooks passed with `--settings`, so the Claude adapter
runs without `--bare`, with `--setting-sources project --strict-mcp-config`. Adapters that do
not wire `{guard_settings}` are recorded as unguarded.

## Consequences

- Obvious attacks and careless commands fail fast, with an explainable rule, and attempts become
  measurable even when they fail.
- It is bypassable by design limits of string matching: scripts written then executed, computed
  paths in inline code, programs not on the egress list, the model token in the environment, and
  writes to foreman's own policy file or ledger through interpreter code that computes the path. The design doc lists the evasions
  that were checked. It must never be described as prevention.
- Running without `--bare` loads the target repository's project settings for the implementer,
  including any hooks it ships. The reviewer runs in an empty directory to avoid this.
- Only Claude Code is guarded today.
- The real next step is a container with egress control; the guard then remains as an early,
  traced denial.

## Alternatives considered

- **Claude Code `permissions.deny` rules.** Work in `--bare`, but are pattern rules without
  shell parsing, give no trace event, and are Claude-specific.
- **Rely on the model to refuse.** Not a control; also unmeasurable (ADR 0008).
- **Allowlist instead of denylist for Bash.** Safer, but agents need to run arbitrary test and
  build commands; an allowlist that permits `python` permits everything.
- **OS sandbox now.** The right boundary, deferred for dependency and portability reasons.
