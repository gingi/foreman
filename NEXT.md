# Next tasks

Prioritized. Each item is executable without further design unless noted. State as of
2026-12-13, commit `8ae52a3` plus the uncommitted opt-in sandbox. The results are in [docs/results.md](docs/results.md).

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
3. **Conditional review.** Review only when the check is weak or missing (a task flag), or when
   the diff touches sensitive paths (CI, build files, dependency manifests, `.claude`, tests).
   Alternatively, try a cheaper reviewer. The reviewer is 81–87% of cost and changed no outcome in
   90 runs. Changing this behavior needs owner sign-off.
4. **Weakly checked tasks to measure the reviewer.** Add 4–6 eval tasks whose visible check is
   weak, or can be gamed by deleting a test, hard-coding a result, or an overbroad change, while
   the hidden grade stays strict. Report reviewer catch rate and false rejects. This is the
   evidence item 3 needs.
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
9. **Full sandboxed ladder eval.** Run 10 tasks × 3 with `evals/configs/haiku-sandboxed.toml`
   and the haiku→sonnet ladder sandboxed. Compare the pass rate, cost, and guard denials with
   the unsandboxed results, and write them to `evals/reports/<date>-sandbox-eval/`.
10. **Make the sandbox the default where available.** This needs item 9, and item 8 if the
    default should include `sandbox_network = "none"`. Keep fail-closed behavior when bwrap is
    requested. Decide what an unavailable sandbox does by default (refuse, or warn and run guarded). This changes user
    behavior, so it needs owner sign-off.
11. **Done: published.** The repository is public at github.com/gingi/foreman. Its history was
    rewritten to remove personal paths and host names. Pushes still need owner approval. Keep
    home paths and host names out of commits, docs, and `evals/reports/`.
