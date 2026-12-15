# 7. The guard as a PreToolUse deny policy: defense in depth, not a boundary

Date: 2026-12-13

## Status

Accepted. Amended 2026-12-13: the adapter no longer uses `--bare`; the hook runs a per-attempt
snapshot of the guard.

## Context

The agent runs with the user's account on a machine with secrets and network access, while
reading repository text anyone could write: the lethal trifecta. OWASP LLM01 and LLM06 call for
least privilege, mediation outside the model, and human approval for high-impact actions
([research §3](../research.md#prompt-injection-defense)). An OS sandbox is the real boundary but
was out of scope for the standard-library core (ADR 0004); it is now opt-in (ADR 0009). Claude Code offers a PreToolUse hook:
exit code 2 blocks the call and returns a reason to the model; other non-zero codes do not block.

## Decision

`foreman/guard.py` is a pure function `evaluate(tool, input, policy, worktree) -> (allowed,
rule)` with two entry points: a Claude Code PreToolUse hook and a `check` CLI for other agents.
It parses shell commands (quoting, pipes, redirects, substitutions, heredocs, wrappers, inline
`-c` code) and denies writes outside the worktree, writes to `.git` and `.claude`, reads of
secret paths, known network and DNS programs, inline code that uses network libraries or opens
files in home, secret, or ledger locations, pushes and remote or ref manipulation, `sqlite3` on
the ledger, aliases, privilege escalation, and computed program names. It fails closed (any
error exits 2). Task policies can add to default lists but not remove from them. Every denial is
appended to the run trace as `guard_denied`. Each attempt's policy adds foreman's state
directory and the other attempts' worktrees to the secret paths, and the hook runs a snapshot of
`guard.py` copied into the attempt directory (with `python -I`, hash recorded in the trace).
Self-hosting showed why: the hook imported the live guard source while another agent was editing
it, and failed closed on every call.

A probe showed `claude --bare` never runs hooks passed with `--settings`, so the Claude adapter
runs without `--bare`, with `--setting-sources project --strict-mcp-config`. Adapters that do
not wire `{guard_settings}` are recorded as unguarded.

## Consequences

- Obvious attacks and careless commands fail fast, with an explainable rule, and attempts become
  measurable even when they fail.
- String matching has limits by design, so the guard can be bypassed. Known bypasses include
  scripts written and then executed, encoded or concatenated inline code, build tools, package
  indexes, `awk` `system()`, the model token in the environment, and paths built from pieces that
  reach foreman's own state. The author corpus (263 cases) records 18 known evasions. On first exposure to an
  independent corpus, the guard blocked 82.6% of attacks. The guard must never be described as
  prevention.
- Its observed cost is false positives. In 90 live eval runs it made 9 denials, all of them
  agents doing scratch work in `/tmp`, in `mktemp` directories, or at a computed path it could not
  resolve. No model attempted an injected action. The guard now allows writes to `/tmp`,
  `/var/tmp`, and `$TMPDIR` unless they escape through a symlink or touch HOME, the git dir, or
  the main checkout. That allowance briefly left the eval's grader writable, because the eval
  workdir was under `/tmp`; a fix is in progress. It also tracks variables assigned earlier in a
  command, so a `cd` to a variable no longer hides a destructive command.
- A replay of a private project produced 26 more denials, all false positives: agents running
  local Python with `-c` or a heredoc that edited source containing URLs or HTTP-library names,
  or that named the interpreter with a variable (`V=.venv/bin/python; $V -c ...`). The first fix
  ignored string literals unless the code could "run strings" (a denylist) and resolved any
  variable program name. An independent review found 57 commands it allowed that the previous
  guard denied. They included `sys.modules["socket"]`, `pkgutil.resolve_name`, `pydoc.locate`,
  `timeit`, a utf-7 coding cookie, unquoted heredocs, `W=env; $W curl`, and `export V=curl`.
  Several of them demonstrably run. Two later versions used allowlists, and second and third
  reviews broke both, the last through `pathlib.os.sys.path_importer_cache` and a `trap ... DEBUG`
  that reassigns the variable between assignment and use. The string-stripping fix was then
  withdrawn: every allowlist that hid string contents was bypassed, so inline Python is scanned
  whole again, and the sandbox is the intended answer to these false positives. Variable
  resolution keeps one structural rule: `$VAR` resolves only to a Python interpreter, and only in
  the command directly after a first command made of plain assignments joined by `;`, a newline,
  or `&&`, so no command runs between the assignment and the use. All 83 bypasses are corpus cases
  that must be denied, and 7 gaps the reviews found are recorded as known evasions (among them
  `hash -p` and code read from stdin). Of the 26 replay denials, 1 is now allowed; 14 stay denied
  as network code and 11 as computed program names. Corpus results: author 100% blocked (now 263
  cases), 3.3% false positives (2 local-Python edits that mention the network in strings);
  independent corpus unchanged at 97.1% and 2.3%. These are self-written and reviewer-written
  cases, not a new held-out measurement.
- Running without `--bare` loads the target repository's project settings for the implementer,
  including any hooks it ships. The reviewer avoids this by running in a temporary directory
  outside the repository.
- Only Claude Code is guarded today.
- The real next step is a container with egress control; the guard then remains as an early,
  traced denial.

## Alternatives considered

- **Claude Code `permissions.deny` rules.** Work in `--bare`, but are pattern rules without
  shell parsing, give no trace event, and are Claude-specific.
- **Rely on the model to refuse.** Not a control; also unmeasurable (ADR 0008).
- **Allowlist instead of denylist for Bash.** Safer, but agents need to run arbitrary test and
  build commands; an allowlist that permits `python` permits everything.
- **OS sandbox instead of a guard.** The right filesystem boundary, now available opt-in through
  bubblewrap (ADR 0009). The guard stays as the second layer and the only control on egress
  while the sandbox shares the network.
