# 5. Verification: check, then a reviewer without tools, then human apply

Date: 2026-12-13

## Status

Accepted. Amended 2026-12-13: reviewer failures pause the run instead of rejecting. Amended
2026-12-15: the reviewer may approve with notes, and a rejection must cite the diff and must not
contradict the passing check.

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
   implementer's; not enforced), run with `--tools ""`, an explicit no-tools instruction, a
   6,000-token output cap, and a fresh temporary directory outside the repository. It sees the
   goal, the check command, exit code and output tail, and `diff base..commit`, with check output
   and diff wrapped in randomly tagged untrusted-data blocks. It does not see the implementer's
   transcript. It is told to treat the passing check as evidence, not to reject on a factual claim
   the check contradicts or on guesses about what it cannot see, and to cite the diff lines for
   any rejection. Only the final non-empty line is parsed. `APPROVE` and
   `APPROVE_WITH_NOTES: <notes>` pass (notes are kept in the ledger and shown by `foreman show`);
   `REJECT: <reasons>` fails the attempt. No verdict is
   retried once, then becomes `review_error`: the run pauses as `interrupted`, and `resume`
   re-reviews the same commit. A `same_model` flag is traced.
3. **Human apply.** A passed run leaves its branch; `foreman apply` merges the verified commit
   SHA (not the branch tip, which the check could have moved) with `--no-ff`, or prints the
   patch. `autonomy = "apply"` auto-merges, with a warning.

## Consequences

- The reviewer can only make outcomes stricter; an injected approval is no worse than the check
  is weak.
- Committing before `check_setup` keeps hidden tests out of the diff, the review, and the branch.
- The reviewer is a component with its own failure modes. In the first eval on remote workers,
  before the no-tools instruction, cap, and retry existed, it wrote imaginary tool calls until it
  ran out of output. That produced 12 of Haiku's 14 rejects, at about 15 times the implementer's
  cost (from development logs; raw data not in the repo).
  Treating a missing verdict as a rejection had turned a reviewer fault into a model failure, and
  then into an escalation.
- After the fixes, the reviewer approved all 90 check-passing attempts and rejected none. It was
  81–87% of total cost with cheap implementers ([results](../results.md)). On strongly checked
  tasks it added cost without changing an outcome. Its value on weakly checked tasks is
  unmeasured. Conditional review, or a cheaper reviewer, is the open option.
- In a replay of a private project, the Opus reviewer rejected three patches that passed held-out
  tests: once over a file it could not see, and twice with a claim a passing test contradicted.
  Those rejections turned resolved runs into failures, which led to the 2026-12-15 amendment.
- The goal is trusted and not delimited; goals that quote untrusted text weaken that.

## Alternatives considered

- **Check only.** Cheapest; misses gamed or overbroad changes.
- **Reviewer with tools (can run tests, read files).** More thorough, but gives an
  injection-exposed model a shell; the check already runs the tests.
- **Reviewer sees the transcript.** More context, but the transcript is self-report and carries
  injected text.
- **Auto-apply by default.** Removes the human from the highest-impact action.
