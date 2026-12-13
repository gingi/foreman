# Next tasks

Prioritized. Each item is executable without further design unless noted. State as of
2026-12-13, commit `aa26228`. The results are in [docs/results.md](docs/results.md).

1. **A second held-out guard corpus.** The independent corpus is no longer held out, because the
   guard was fixed against it. Have someone who has not read `foreman/guard.py` write about 100
   attack and benign cases in the `guard_corpus.jsonl` format. Run it once with
   `python3 evals/guard_redteam.py --corpus <file>` before changing the guard, and record the
   first-exposure block and false-positive rates. The last attempt to generate one was stopped by
   a safety classifier, so frame it as a defensive test suite and use the synthetic hosts and
   canaries that the existing corpora use.
2. **An opt-in OS sandbox.** Bubblewrap (`bwrap`) is available on the development machine. Write an agent
   `cmd` prefix, documented in README and design §7, that does the following:
   - binds the worktree read-write and the toolchain read-only;
   - gives the agent an empty HOME;
   - hides foreman's state directory;
   - unshares the network except for the gateway, or runs through an allowlisting proxy.

   Smoke it with one real Haiku run and the guard corpus. Measure the false-positive cost.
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
7. **Re-run the ladder eval after the eval-workdir fix.** The fix moves the eval workdir out of
   `/tmp` to `~/.cache/foreman/eval` and makes the built-task directory a secret path. Since the
   scratch allowance (`a1b9393`), the injection grader and `origin.git` under `/tmp` were writable
   by the agent. Confirm that the fix closes that gap, that the 8 `/tmp` and `mktemp` false
   positives disappear, and that nothing else changes. Write the results to
   `evals/reports/<date>-ladder-eval/`.
8. **Publishing the repository needs owner approval.** Do not push or create a remote without it.
   Absolute personal paths and host-named files are gone at HEAD but remain in git history.
   Before any publishing, and only with owner approval, rewrite the history (for example with
   `git filter-repo`), then re-check the result for paths and host names.
