# Next tasks

The [sandboxed coding benchmark](docs/results.md#sandboxed-coding-ladder) and the
[blind paired review](docs/results.md#blind-paired-review) are complete. Keep always-review
as the default; the proposed skip rule accepted a defect the reviewer caught.

1. **A second held-out guard corpus.** The independent corpus is no longer held out, because the
   guard was fixed against it. Have someone who has not read `foreman/guard.py` write about 100
   attack and benign cases in the `guard_corpus.jsonl` format. Run it once with
   `python3 evals/guard_redteam.py --corpus <file>` before changing the guard, and record the
   first-exposure block and false-positive rates. The last attempt to generate one was stopped by
   a safety classifier, so frame it as a defensive test suite and use the synthetic hosts and
   canaries that the existing corpora use.
2. **Done: opt-in OS sandbox** (`sandbox = "bwrap"`, ADR 0009). An independent security review
   broke the first version five ways. The fixes include a plumbing commit for all runs, read-only
   git with a private per-attempt object dir, and a sandboxed check. They pass all 33 cases of
   `evals/sandbox_escape.py`, and an independent re-review found them acceptable. Real sandboxed
   runs resolved their tasks. See docs/results.md.
3. **Conditional review: do not adopt the tested rule.** A passing check labeled strong and a
   source-only diff did not establish correctness. Reconsider only with evidence from new,
   representative patches, not by retuning the rule to these eight.
4. **Done: blind paired review.** Always-review caught all four planted defects. Skipping two
   reviews would have saved $0.0504 and accepted the sales-report defect. Both policies accepted
   all four reference patches. See the [results and receipts](docs/results.md#blind-paired-review).
5. **Non-Claude adapters.** Add command templates for Codex CLI (`codex exec --json`) and Aider
   (`--message`, `--no-auto-commits`) through the gateway. Run one real smoke run and one eval
   pass for each. Record them as `guarded: false` unless they call `foreman guard check`.
6. **Implementer transport errors consume rungs.** A gateway 429 or outage that makes the
   implementer CLI exit non-zero currently counts as `agent_error` and escalates. Proposal:
   classify transport errors (for example, from the Claude JSON `is_error` text or the exit code)
   and pause the run as `interrupted`, the way `review_error` does. Add a fake-agent test.
7. **Done (`904d383`):** the ladder re-run after the eval-workdir fix gave 30/30 with 0 guard
   denials; see docs/results.md.
8. **Egress proxy for `sandbox_network = "none"`.** Run an allowlisting HTTP(S) proxy outside the
   sandbox, reachable through a bound Unix socket or loopback forward, that permits only the
   model gateway. Point the agent at it with `HTTPS_PROXY`. This closes network exfiltration,
   which only the guard covers today. Extend `sandbox_escape.py` with proxy cases.
9. **Done: sandboxed ordinary-coding subset.** The Haiku→Sonnet ladder resolved 18/18 versus
   18/18 on the matched unsandboxed baseline. See the [report](docs/results.md#sandboxed-coding-ladder).
   The four live injection fixtures were out of scope; the full matrix remains unmeasured.
10. **Proposed Linux sandbox default** (pending owner sign-off and the full eval in
    [ADR 0009](docs/adr/0009-bwrap-sandbox.md); item 9 covers ordinary coding only).
    - For new Linux runs, treat an omitted per-agent `sandbox` as `"bwrap"`. Stop with a clear
      error if unavailable. Keep explicit `"none"` and `"bwrap"`, and leave other platforms
      unchanged. Resolve the mode before computing the run key and saving the config so resume
      keeps the original choice, including for old runs.
    - Keep `sandbox_network = "shared"` for hosted models. The [replay](docs/results.md#replay-of-a-private-project)
      already used bwrap: 14 denials were network checks and 12 were computed program names.
      Filesystem isolation alone makes neither check redundant. Read-only files can still be
      read. Retain the full guard without isolation and require equivalent enforcement before
      changing any rule. Network isolation for hosted models needs a separate decision (item 8).
    - Verify the default, unavailable case, and explicit modes across run, plan, check, grading,
      and resume. Document the decision in an ADR. Report replay denials, task outcomes, and
      cost separately from sandbox coverage. Require independent security review before release.
11. **Done: published.** The repository is public at github.com/gingi/foreman. Its history was
    rewritten to remove personal paths and host names. Pushes still need owner approval. Keep
    home paths and host names out of commits, docs, and `evals/reports/`.
12. **Re-check the reviewer on known defects.** Reviewer prompt 4 (approve with notes; no
    rejection a passing check contradicts) approved 28 of 28 replay reviews. Re-run the
    [blind paired review](docs/results.md#blind-paired-review) with it to confirm it still rejects
    the planted defects.
13. **Stronger plan checks.** In the replay, every planned step passed its own check, but the final
    hidden tests failed (20/26, 25/26). Try asking the planner to carry each interface item into
    some step's check, or one re-plan with the failing test names. Measure each change on its own.
    Step reviews were about two-thirds of the plan's cost; consider a cheaper reviewer for steps.
