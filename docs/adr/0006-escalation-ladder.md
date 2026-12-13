# 6. A fixed escalation ladder instead of learned routing

Date: 2026-12-13

## Status

Accepted

## Context

Cheap models solve many small coding tasks. In an earlier benchmark by the author on 20
SWE-bench Verified issues, Haiku and Sonnet each resolved 15, with Haiku at about a fifth of
Sonnet's cost per resolved issue, and an offline Haiku-then-Sonnet policy resolved 17 at about
$0.021 per resolved issue, the best per dollar among the policies compared. Its trigger was an
oracle (hidden tests), n was 20, and there was one repetition. That benchmark's figures come
from development logs; its raw data is not in this repo. Learned routers (RouteLLM) and
cascades (FrugalGPT) need training data or a confidence signal
([research §3, Model cascades](../research.md#model-cascades)).

## Decision

`[ladder] implement` is an ordered list of agents. Attempt k uses rung k. A failed check, a
reviewer rejection, or an agent error moves to the next rung, in a fresh worktree, with the
previous failure as delimited feedback (`feedback = "tail"`, or `"none"`). Interrupted attempts
retry the same rung. A reviewer that gives no verdict pauses the run instead of escalating
(ADR 0005). The default ladder is Haiku, then Sonnet, with Opus reviewing, named by
alias so it survives version changes. Provider selection, failover, and rate limiting are left
to whatever gateway the agent CLI uses.

## Consequences

- Escalation is triggered by verified failure, not predicted difficulty, so it is only as good
  as the check and reviewer. Before the reviewer fixes, a looping reviewer produced most
  "failures" and caused needless escalations.
- In the final eval (10 tasks × 3 repetitions), Haiku-then-Sonnet resolved 30/30 at $0.050 per
  resolved task, against $0.045 for Haiku-only and $0.101 for Sonnet-only. Its two escalations
  followed first attempts by Haiku that failed the hidden check, and Sonnet passed both.
  Haiku-only resolved all 30 runs, so those misses were run-to-run variance. All setups hit
  the ceiling, so the eval shows the ladder's cost, not a quality gain ([results](../results.md)).
- Behavior is explainable: the trace records each `escalated` event and its reason.
- Hard tasks pay for a failed cheap attempt first.
- Transport errors that make the CLI exit non-zero also consume a rung; the gateway should
  retry them.
- A learned router can be added later if the eval produces enough labeled outcomes.

## Alternatives considered

- **Always use the strongest model.** Simplest; costs several times more for no measured gain
  on this kind of task.
- **Learned router.** Not trainable from ten tasks; opaque.
- **Gateway-level fallback (OpenRouter, LiteLLM).** Falls back on availability errors, not on
  wrong answers; complementary, not a substitute.
- **Retry the same model.** Cheaper than escalating, but failures were correlated by model in
  the earlier benchmark; possible as an extra rung.
