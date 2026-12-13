# 5. Verification: check, then a reviewer without tools, then human apply

Date: 2026-12-13

## Status

Accepted

## Context

An agent's own claim of success is not evidence. Escalation also needs a failure signal that
does not come from the agent being judged. Tests are objective but incomplete and can be gamed
(weakened tests, hard-coded results). A model reviewer catches some of that but reads text an
attacker may control. Merging into the user's branch is the highest-impact action.

## Decision

Three gates, in order:

1. **Check.** After foreman commits the agent's work and records the SHA, run `check_setup`
   (for example, copying hidden tests) and `check` in the worktree. Non-zero fails the attempt.
2. **Reviewer.** Only after a passing check. A model (preferably different from the
   implementer's; not enforced), run with `--tools ""` in an empty directory, sees the
   goal, the check command, exit code and output tail, and `diff base..commit`, with check output
   and diff wrapped in randomly tagged untrusted-data blocks. It does not see the implementer's
   transcript. Only the final non-empty line is parsed; anything but `VERDICT: APPROVE`, including
   a reviewer error, rejects. A `same_model` flag is traced.
3. **Human apply.** A passed run leaves its branch; `foreman apply` merges the verified commit
   SHA (not the branch tip, which the check could have moved) with `--no-ff`, or prints the
   patch. `autonomy = "apply"` auto-merges, with a warning.

## Consequences

- The reviewer can only make outcomes stricter; an injected approval is no worse than the check
  is weak.
- Committing before `check_setup` keeps hidden tests out of the diff, the review, and the branch.
- The reviewer dominates cost in practice: in the first smoke run, the Opus review was over 90%
  of each passing task's cost.
- Reviewer false rejects cost an extra rung; they are measurable in the eval by comparing
  rejections with hidden-test results.
- The goal is trusted and not delimited; goals that quote untrusted text weaken that.

## Alternatives considered

- **Check only.** Cheapest; misses gamed or overbroad changes.
- **Reviewer with tools (can run tests, read files).** More thorough, but gives an
  injection-exposed model a shell; the check already runs the tests.
- **Reviewer sees the transcript.** More context, but the transcript is self-report and carries
  injected text.
- **Auto-apply by default.** Removes the human from the highest-impact action.
