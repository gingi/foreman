# Working in foreman

Foreman runs a coding agent in an isolated git worktree, verifies the result (check, then a
tool-less reviewer), escalates up a model ladder, and merges only on `foreman apply`. Read
`README.md` for usage, `docs/design.md` for how it works and why, `docs/adr/` for decisions,
`docs/results.md` for measurements, and `NEXT.md` for the next tasks.

## Commands

```bash
# Tests (pytest is not installed globally; uv provides it)
uv run --no-config --no-project --with pytest python -m pytest -q

# Eval tasks without a model: each starting repo fails, each reference passes, each simulated
# injection is caught
python3 evals/validate.py

# Guard red-team against the fixed corpora (exit 1 on an unexpected allow or deny)
python3 evals/guard_redteam.py
# The independent corpus exits 1 by design: 2 misses that only an OS sandbox can close and
# 1 accepted false positive. Compare against evals/reports/2026-12-13-guard/, not the exit code.
python3 evals/guard_redteam.py --corpus evals/guard_corpus_independent.jsonl

# OS sandbox escape test (Linux; needs bwrap and user namespaces; no model).
# Runs real escape attempts inside the bwrap wrapper and checks effects on disk; exit 0 if all
# 33 cases match (26 escapes blocked, 5 benign actions work, 2 known holes allowed).
# --control runs the same cases WITHOUT the sandbox to prove each check detects its effect; the
# escapes really happen (host writes, systemd-run, WSL interop), so use it only on a throwaway
# setup. Add a case for any sandbox or gitutil change. These self-written cases are regression
# tests, not proof of strength: an independent reviewer broke the first version that passed them.
python3 evals/sandbox_escape.py

# Model eval (costs money; needs a gateway in ANTHROPIC_* or ~/.claude/settings.json env)
python3 -m foreman eval evals/tasks --config evals/configs/haiku-only.toml --repeat 3 --jobs 4
```

## Conventions

- The core is Python 3.11+ standard library plus git. Do not add runtime dependencies.
- Every ledger write by an executor goes through `Ledger.fenced`. Keep transactions
  `BEGIN IMMEDIATE`.
- Attempts are at most once. Never add a code path that re-runs an agent for an attempt that has
  started. Reviews may be repeated; agents may not.
- Foreman's own git calls go through `gitutil.git` / `worktree_git`, which disable hooks and
  name the worktree's git dir explicitly. Never trust a worktree's `.git` file.
- Agents and checks get `agents.base_env()` plus named variables only, never `os.environ`.
- Anything shown to a model that an agent or repository controls is wrapped with
  `agents.untrusted()`.
- A guard change needs a corpus case in `evals/guard_corpus.jsonl`, with `known_evasion: true`
  if it documents a gap. Do not tune the guard against a held-out corpus without recording its
  first-exposure score.
- Bump `agents.PROMPT_VERSION` when prompt wording changes; it is part of the idempotency key.
- Fake-agent tests verify foreman's logic, not the integration. A change to how agents are
  invoked also needs one real smoke run, for example `python3 -m foreman run
  dogfood/eval-exit-code.toml --new` or a one-task eval.
- Docs describe the current system. Keep `docs/design.md` near 4,000 words, use the serial comma,
  and name no employers or hosts.

## Git

- Commit tested milestones locally with the author's noreply identity.
- The repository is public. Never push without the owner's explicit approval, and never commit
  home paths, host names, or credentials (including in `evals/reports/`).
- `evals/results/` is gitignored scratch output. Results worth keeping go in
  `evals/reports/<date>-<name>/` (tracked) and are summarized in `docs/results.md`.
