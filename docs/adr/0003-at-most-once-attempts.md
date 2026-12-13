# 3. At-most-once attempts: interrupted means not replayed

Date: 2026-12-13

## Status

Accepted. Amended 2026-12-13: `status` is read-only; reviewer failures pause the run.

## Context

An executor can die mid-attempt: Ctrl-C, a crash, a reboot, or a lost lease. Replay-based
recovery would re-run the in-flight step. An agent call is not a step that tolerates that: it
costs real money, produces a different result each time, and may have side effects outside
the worktree (files, processes, network) that foreman cannot observe or undo. Its cost is also
unknown if it was killed before reporting.

## Decision

Each attempt executes at most once.

- The attempt row is inserted (state `running`) before the agent starts, as a record of intent.
- When an executor acquires a run, any attempt still in `running`, `checking`, or `reviewing`
  is marked `interrupted`, with `cost_usd = NULL` and the tail of its output in the trace.
  Recovery happens only when a run is resumed; `foreman status` only reads.
- `foreman resume <run>` starts a *new* attempt on the same rung, in a new worktree. Interrupted
  attempts do not count as failed rungs.
- Completed attempts are never re-executed, and a run with a passed attempt is never re-run,
  even if the executor died before marking the run passed. Side effects of interrupted attempts
  are not undone.
- If the reviewer gives no verdict after one retry, the attempt ends as `review_error` and the
  run stops as `interrupted`. Resuming re-reviews the recorded commit; the agent is not re-run.
- `SIGTERM` and `SIGHUP` become a clean exit, so the interrupt record is written.

## Consequences

- A crash never silently doubles spend or side effects; a human decides to resume.
- Cost totals are lower bounds when a run has interrupted attempts.
- An interrupted attempt's worktree and branch remain for inspection until `foreman gc`.
- Recovery is visible: the trace and `foreman show` mark interrupted attempts explicitly.
- A test asserts the property: across a kill and a resume, the agent from a finished rung runs
  exactly once.

## Alternatives considered

- **Replay the in-flight attempt automatically.** Simplest for the user, but double-charges and
  double-executes side effects, and hides that a crash happened.
- **Exactly-once via an idempotency key passed to the agent.** Agent CLIs and model APIs offer
  no such key for a whole agent session.
- **Resume the same worktree where it stopped.** The partial state is of unknown quality and the
  agent session is gone; a clean start from the base commit is easier to reason about.
