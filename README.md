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
worktree plus a short summary of the failure. Every step is recorded in a SQLite ledger
and a JSONL trace, so an interrupted run can be resumed without repeating finished attempts.

Requirements: Python 3.11+, git, and the agent CLIs you configure (by default `claude`).
No other dependencies.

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

[ladder]
implement = ["claude-haiku", "claude-sonnet"]
review = "claude-opus-review"
```

Any CLI agent works: `cmd` placeholders are `{prompt}`, `{prompt_file}`, `{worktree}`,
`{guard_settings}`, and `{foreman}`. Use `parse = "none"` for agents without Claude's JSON
output. `env_passthrough` names variables to forward, read from the environment or else
from the `env` block of `~/.claude/settings.json`; their values are never recorded.

The ledger (`state.db`) and `runs/<run>/` (trace and per-attempt output) live in
`<git common dir>/foreman/`, so nothing appears in your working tree. Attempt worktrees live
in `${XDG_STATE_HOME:-~/.local/state}/foreman/worktrees/<repo-id>/`, outside `.git`, because
agents such as Claude Code refuse to edit files under a `.git` directory.

## Tests

```bash
python3 -m pytest -q
```
