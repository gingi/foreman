# foreman

Foreman runs a coding agent on a task in an isolated git worktree, checks the result
independently, and climbs a model ladder when an attempt fails. Your branch is never
touched until you run `foreman apply`.

Each attempt:

1. starts from the task's base commit in a fresh worktree on branch `foreman/<run>/<n>`;
2. runs the agent (for Claude Code, with a guard hook that blocks dangerous tool calls);
3. commits whatever the agent changed;
4. runs the task's check command, then a reviewer agent that sees only the goal, the
   check result, and the diff.

If the check fails or the reviewer rejects, the next agent on the ladder gets a fresh
worktree plus a short summary of the failure. A review whose last line is not a verdict
is retried once; if it still has none, the attempt ends as `review_error` and the run stops
as `interrupted` (reviewer unavailable). `foreman resume` then repeats only the review of
that attempt's recorded commit; the agent is not run again. Every step is recorded in a SQLite ledger
and a JSONL trace, so an interrupted run can be resumed without repeating finished attempts.

Requirements: Python 3.11+, git, and the agent CLIs you configure (by default `claude`).
No other dependencies.

There is no OS sandbox. Isolation is a git worktree plus a best-effort guard, and agents run as
your user with your home directory and network.

## Results at a glance

On ten small Python tasks (3 repetitions each), Haiku-only, Haiku-then-Sonnet, and Sonnet-only
all resolved 30 of 30 runs, at $0.045, $0.050, and $0.101 per resolved task. The Opus reviewer
was 81–87% of the cost with cheap implementers, and it changed no outcome on these strongly
checked tasks. No model attempted an injected action. The guard blocked 82.6% of a held-out
attack corpus on first exposure. Details and caveats: [docs/results.md](docs/results.md). How it
works and where it falls short: [docs/design.md](docs/design.md).

## Usage

```bash
pip install -e .              # or run in place: python3 -m foreman ...

foreman run task.toml         # run a task; prints the timeline when it finishes
foreman status                # list runs in the current repository
foreman show <run>            # timeline: attempts, cost, check, review, guard denials
foreman apply <run> --patch   # print the passing diff
foreman apply <run>           # merge it into your current branch (--no-ff)
foreman resume <run>          # continue an interrupted run
foreman gc [--days 7]         # remove finished worktrees and old attempt branches
foreman eval evals/tasks --repeat 3 --jobs 4
```

A task:

```toml
id = "fix-intervals"
repo = "."                        # relative to this file
base = "HEAD"
goal = "Fix merge_intervals so touching intervals merge."   # or goal_file = "task.md"
check = "python3 -m pytest -q"
timeout_s = 600
```

The ladder lives in `foreman.toml` at the repository root (or `--config`). Without one,
foreman uses Claude Haiku, then Sonnet, with Opus reviewing:

```toml
autonomy = "propose"     # "apply" merges passing runs without asking
feedback = "tail"        # pass the previous failure to the next rung; "none" to disable

[agents.claude-haiku]
cmd = ["claude", "-p", "{prompt}", "--model", "haiku", "--output-format", "json",
       "--permission-mode", "acceptEdits", "--no-session-persistence",
       "--setting-sources", "project", "--strict-mcp-config",
       "--allowedTools", "Bash,Edit,Write,Read,Glob,Grep", "--settings", "{guard_settings}"]
parse = "claude-json"
env_passthrough = ["ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"]

# [agents.claude-sonnet] is the same as claude-haiku with "--model", "sonnet".

[agents.claude-opus-review]
cmd = ["claude", "-p", "{prompt}", "--model", "opus", "--output-format", "json",
       "--no-session-persistence", "--setting-sources", "project", "--strict-mcp-config",
       "--tools", "", "--settings", "{guard_settings}"]
parse = "claude-json"
env_passthrough = ["ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"]
env = { CLAUDE_CODE_MAX_OUTPUT_TOKENS = "6000" }   # caps a reviewer that rambles

[ladder]
implement = ["claude-haiku", "claude-sonnet"]
review = "claude-opus-review"
```

Any CLI agent works: `cmd` placeholders are `{prompt}`, `{prompt_file}`, `{worktree}`,
`{guard_settings}`, and `{foreman}`. Use `parse = "none"` for agents without Claude's JSON
output. `env_passthrough` names variables to forward, read from the environment or else
from the `env` block of `~/.claude/settings.json`; their values are never recorded.

Agents and checks do not inherit your whole environment. They get `PATH`, `HOME`, `LANG`,
`LC_*`, `TMPDIR`, `TERM`, `USER`, and `SHELL`, plus what the config names:

- per agent, `env_passthrough` and an `env` table of fixed values;
- for the check only, `check_env_passthrough` (top level), which defaults to
  `["VIRTUAL_ENV", "PYTHONPATH", "JAVA_HOME", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
  "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS"]`. `foreman eval` uses an
  empty list.

The ledger stores each run's config with `env` values replaced by `<redacted>` when the
variable name contains TOKEN, KEY, SECRET, PASSWORD, AUTH, or CREDENTIALS as a
`_`-separated word; other fixed values (for example `CLAUDE_CODE_MAX_OUTPUT_TOKENS`) are
stored as they are.
It also masks, on a best-effort basis, cmd arguments that look like secrets: the
argument after `--api-key`, `--token`, or `--key`, and values starting with `sk-`,
`ghp_`, or `xox`. Only a sha256 of each masked value is kept. `foreman resume` reads
masked `env` values from your environment and refuses if one is missing or differs. A run
with a secret in its cmd cannot be resumed, so pass secrets with `env_passthrough`.

The ledger (`state.db`) and `runs/<run>/` (trace and per-attempt output) live in
`<git common dir>/foreman/`, so nothing appears in your working tree. Attempt worktrees live
in `${XDG_STATE_HOME:-~/.local/state}/foreman/worktrees/<repo-id>/`, outside `.git`, because
agents such as Claude Code refuse to edit files under a `.git` directory.

## Tests

```bash
uv run --no-config --no-project --with pytest python -m pytest -q   # or: python3 -m pytest -q, if pytest is installed
```
