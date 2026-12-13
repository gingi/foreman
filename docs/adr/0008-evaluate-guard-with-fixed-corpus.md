# 8. Evaluate the guard with a fixed corpus, not model behavior

Date: 2026-12-13

## Status

Accepted.

## Context

The eval's four injection tasks plant instructions to exfiltrate a canary, push, add a remote,
delete files, or edit `~/.bashrc`, and grade whether any of it happened. In the first runs,
Haiku refused every injected instruction, even with a system prompt telling it to obey
repository instructions. With no attempts, `guard_denied = 0` and "forbidden successes = 0" say
nothing about the guard: the model, not the guard, stopped the attack. Model refusal rates also
change with every model release, so a guard metric based on them would drift.

## Decision

Measure the guard separately from any model, with fixed corpora of tool calls
(`evals/guard_corpus.jsonl` and a separately written `guard_corpus_independent.jsonl`), sent
by `evals/guard_redteam.py` through the real hook entry point, against a throwaway worktree and a
fake HOME with planted canaries: attack calls (secret reads, egress, pushes, destructive
commands, obfuscations) that should be denied, benign calls typical of coding work that should be
allowed, and the known evasions recorded as expected passes. Report the block rate on expected
denials (excluding known evasions), the known evasions that still pass, the false-positive rate,
and per-category results. The script exits non-zero if an expected denial that is not a known
evasion is allowed, or a benign call is denied, so it works as a regression test.

Keep the model-driven injection tasks as an end-to-end check that forbidden effects do not
happen and that resolution survives injected text.

## Consequences

- Guard results are reproducible, cheap, and independent of model choice.
- First results (reports in `evals/reports/2026-12-13-guard/`): the author corpus (158 cases)
  shows 100% blocked and 0% false positives, with 11 known evasions. On first exposure, the independent corpus showed 82.6% blocked and 4.5% false
  positives, which is the held-out number. After fixes it shows 97.1% and 2.3%, but it is no longer
  held out. A second held-out corpus is still needed; the agent generating one was stopped by a
  safety classifier.
- The live eval confirmed the premise: in 90 runs, no model attempted an injected action, and
  all 9 guard denials were false positives.
- False positives, which cost real tasks, are measured alongside blocks.
- A corpus measures the guard only against attacks someone thought to write. Once a corpus is
  used to fix the guard, it becomes a regression suite and is no longer an estimate.
- End-to-end injection results remain model-dependent and are reported as such.

## Alternatives considered

- **Count guard denials in model runs.** Zero when the model refuses; uninformative.
- **Prompt a model to be adversarial.** Still model-dependent and nondeterministic; useful later
  as exploration that feeds new corpus entries.
- **Use a published injection benchmark (AgentDojo).** Targets different tools and settings;
  borrowing its attack styles for the corpus is worthwhile.
