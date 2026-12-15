# 10. Plan, then build: one ordered plan of checked steps

Date: 2026-12-15

## Status

Accepted.

## Context

Foreman verifies one task at a time. Given a whole feature as one brief, its agents built most of
it but missed details, and the run failed as a unit. The same work split by a human into six
steps, each with a precise goal and a check, mostly passed at a fraction of the cost. Writing
those steps is the expensive part for the human.

## Decision

`foreman run task.toml --plan` treats the task's goal as a brief.

1. A planner agent (`[ladder] plan`; by default Opus with only Read, Glob, and Grep, run in a
   detached worktree at the base, guarded, and sandboxed if configured) returns an ordered JSON
   list of at most `plan_max_steps` (default 8) steps, each with an id, a self-contained goal, and
   a check command. A plan that does not parse, or a check the guard would deny, fails the plan.
   The planner's cost, tokens, and time are recorded in the `plan` table, separately from steps.
2. Each step is a normal run on the ladder, with review. Its base is the previous step's verified
   commit, its goal is the planned goal plus the brief as background, and its check is the
   planned check.
3. After the last step, the task's own `check_setup` and `check` run on the final commit in a
   fresh worktree. The plan passes only if they pass. `foreman apply <last step's run>` merges
   every step.

`foreman resume <plan>` continues with the first step that has not passed. The planner is never
re-run: a plan interrupted while planning fails.

## Consequences

- The planner's checks are model-written commands that run like the task's own check. Without a
  sandbox, the guard is their only screen, and it is a best-effort deny-list
  ([ADR 0007](0007-guard-as-pretooluse-deny-policy.md)). With a sandboxed implementer, they run
  in its sandbox. Prefer a sandboxed ladder for plan mode.
- Step checks are only as strong as the planner makes them; the task's check is the real gate.
- A wrong plan is not repaired: there is no re-planning after a failed step, and no parallel
  steps. Both can be added if the evidence asks for them.

## Alternatives considered

- **Re-plan once on failure.** Useful only if failures come from bad plans rather than hard steps;
  unmeasured, so left out.
- **A DAG with parallel steps.** More speed, plus merge conflicts and scheduling; a sequential
  chain is enough for one feature.
