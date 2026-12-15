# foreman

Foreman runs a coding agent on a task in an isolated git worktree, checks the result
independently, and climbs a model ladder when an attempt fails. Your branch is never
touched until you run `foreman apply`.

Each attempt:

1. starts from the task's base commit in a fresh worktree (detached `HEAD` when sandboxed);
2. runs the agent (for Claude Code, with a guard hook that blocks dangerous tool calls);
3. commits whatever the agent changed;
4. runs the task's check command, then a reviewer agent that sees only the goal, the
   check command and its output, and the diff. The reviewer approves, approves with notes
   (non-blocking concerns, shown by `foreman show`), or rejects, citing the diff lines at fault.

If the check fails or the reviewer rejects, the next agent on the ladder gets a fresh
worktree plus a short summary of the failure. A review whose last line is not a verdict
is retried once; if it still has none, the attempt ends as `review_error` and the run stops
as `interrupted` (reviewer unavailable). `foreman resume` then repeats only the review of
that attempt's recorded commit; the agent is not run again. Every step is recorded in a SQLite ledger
and a JSONL trace, so an interrupted run can be resumed without repeating finished attempts.

Requirements: Python 3.11+, git, and the agent CLIs you configure (by default `claude`).
On Linux, the default [OS sandbox](#os-sandbox) also requires bubblewrap (`bwrap`) and
working user namespaces. It isolates the filesystem but shares the network. On other
platforms, agents run as your user with access to your home directory and network.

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
foreman run task.toml --plan  # plan, then build: split the goal into checked steps first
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

With `--plan`, the goal is a brief for a planner agent (`plan = "<agent>"` in `[ladder]`; by
default Opus with read-only tools). It writes an ordered list of steps, each with a goal and a
check command. Each step runs on the ladder from the previous step's verified commit; then the
task's own check runs on the result. `foreman show <plan>` lists the steps and the planner's cost;
`foreman resume <plan>` continues an interrupted plan; `foreman apply <last step's run>` merges
every step. `plan_max_steps` (default 8) caps the plan. See [ADR 0010](docs/adr/0010-plan-then-build.md).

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

## OS sandbox

New Linux runs use [bubblewrap](https://github.com/containers/bubblewrap) by default for
each implementer, reviewer, and planner, including the built-in planner added by `--plan`.
The guard still checks tool calls. No guard rule is disabled by the sandbox.

Set `sandbox = "none"` on an agent only if you trust it to run with your normal filesystem
access. This also removes isolation from that implementer's checks. An opt-out does not
apply to other agents. On non-Linux systems, `"none"` remains the default.
`foreman resume` uses the saved configuration: older runs and plans with no sandbox setting
stay unsandboxed. Start a new run to use the new default.

```toml
[agents.claude-haiku]
# ... cmd, parse, env_passthrough as above ...
sandbox = "bwrap"            # Linux default; "none" disables OS isolation
sandbox_network = "shared"   # "none" for agents that need no network (not a hosted model)
sandbox_ro_paths = []        # extra read-only paths the agent needs, e.g. a toolchain under ~
```

Inside the sandbox, `/` is read-only, `/tmp` is private, and your home directory is an
empty tmpfs, so `~/.ssh`, `~/.aws`, shell rc files, and tool configs are invisible. An
eval's fake HOME is mounted read-write instead. `/run` and `/mnt` are empty too: they
hold the host's Unix sockets (systemd and D-Bus, which can start processes outside the
sandbox; Docker; on WSL, the interop sockets that run Windows programs) and, on WSL, the
Windows drives. Only the `resolv.conf` that DNS needs is kept. PID, IPC, UTS, and cgroup
namespaces are private and all capabilities are dropped.

The attempt's worktree is writable. The repository's git dir is read-only and foreman's
state in it (ledger, runs) is hidden, so the agent cannot plant a hook, change config,
move or add refs, or replace objects. Its own git use still works: `git status`, `diff`,
`add`, and `commit` write to its worktree's metadata (on a detached HEAD) and to a
private object directory that foreman deletes afterwards. Foreman never trusts either: it
builds the attempt's commit from the worktree's files alone (sandboxed or not), so a
symbolic `HEAD` or branch ref the agent wrote cannot make foreman move your branch.
Other attempts' worktrees are hidden. The agent's executable and foreman's Python, which
runs the guard hook, are mounted read-only; a directory that contains your home directory
is never mounted, and foreman warns when `sandbox_ro_paths` exposes `~/.ssh`, `~/.aws`,
or `~/.gnupg`. The guard hook still runs inside the sandbox; foreman checks this before
each attempt and stops if the hook cannot run.

The check runs the agent's code (its tests, a `conftest.py`), so when the implementer is
sandboxed its check runs in the same sandbox, with the same network setting. The task
directory (hidden tests, graders), the run directory, and an eval's fake HOME are
read-only there. An eval's final grade runs the same way.

If bwrap is missing or user namespaces are unavailable, foreman exits 2 with
"sandbox=bwrap requested but unavailable". Install bubblewrap and check that your host
allows unprivileged user namespaces. Foreman never falls back to running unsandboxed.
`foreman eval` checks the whole implementation ladder and reviewer before starting the batch.

Remaining holes:

- The network is shared by default, because the agent must reach its model endpoint.
  Exfiltration over the network is covered only by the guard, and abstract-namespace
  Unix sockets on the host (which have no file to hide) stay reachable.
  `sandbox_network = "none"` closes both for agents that need no network.
- The agent can append to or rewrite the run's trace. The ledger is the source of truth.
- A filter driver defined in the repository's git config would run when foreman builds
  the commit. That config is read-only inside the sandbox, so this needs a config change
  made outside it; it is out of scope.
- Tools installed under your home directory (pyenv shims, `~/.local/bin`) are not visible
  unless listed in `sandbox_ro_paths`, for the agent and the check alike.

`python3 evals/sandbox_escape.py` runs escape attempts inside the same sandbox and checks
their effect on the real filesystem; `--control` runs them unsandboxed to show each check
detects its effect.

## Tests

```bash
uv run --no-config --no-project --with pytest python -m pytest -q   # or: python3 -m pytest -q, if pytest is installed
```
