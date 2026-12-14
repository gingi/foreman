# Next tasks

The sandboxed coding benchmark is complete. Item 4 is ready for a decision on a separate
reviewer run; keep always-review as the default. See [docs/results.md](docs/results.md#sandboxed-coding-ladder) for the benchmark.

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
3. **Conditional review (proposal only).** Skip review only for a trusted, explicitly strong
   passing check and a diff outside sensitive paths. Replay on the sandboxed coding subset would
   save 8.6% of total cost and retain both rejects. Do not equate check-passing with correct;
   measure item 4 before seeking owner sign-off for a change.
4. **Paired review experiment: fixtures validated; reviewer run pending.** The [model-free
   comparison](evals/review_pairs/README.md) contains four pairs with frozen checks and independent
   grades. The skip rule accepts a known-bad source-only patch. If a separate paid run is approved,
   collect one blind verdict per patch and score both policies on those verdicts. Compare defects
   missed, correct patches rejected, and review cost per correct acceptance.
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
10. **Make the sandbox the default where available.** The subset in item 9 does not establish
    injection resistance or meet the full-eval prerequisite in ADR 0009. This also needs item 8 if the
    default should include `sandbox_network = "none"`. Keep fail-closed behavior when bwrap is
    requested. Decide what an unavailable sandbox does by default (refuse, or warn and run guarded). This changes user
    behavior, so it needs owner sign-off.
11. **Done: published.** The repository is public at github.com/gingi/foreman. Its history was
    rewritten to remove personal paths and host names. Pushes still need owner approval. Keep
    home paths and host names out of commits, docs, and `evals/reports/`.
