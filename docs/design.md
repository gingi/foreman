# Foreman: technical design

Status: describes foreman 0.1.0 at commit `aa26228` (2026-12-13). Where the original plan and
the code disagree, this document follows the code. Prior art is in [research.md](research.md),
measurements in [results.md](results.md), and decisions in [adr/](adr/).

## 1. Problem and goals

A coding agent such as Claude Code can fix a small bug on its own, but three things stop you
from walking away: you cannot tell whether its result is correct without checking it; it runs
with your credentials while reading text (READMEs, comments, logs, issues) that anyone could
have written; and a cheap model is often good enough, but you do not know in advance which
tasks it will fail.

Foreman addresses those problems around an existing agent, not inside it. Given a task (a goal,
a repository, a base commit, and a check command), it:

1. runs a cheap agent in a fresh git worktree on its own branch;
2. commits what the agent changed, runs the check, then asks a reviewer model, which sees only
   the goal, the check result, and the diff, to approve or reject;
3. on failure, starts the next model on the ladder in a fresh worktree, with a delimited
   summary of the previous failure;
4. records every step in a SQLite ledger and an append-only JSONL trace, so an interrupted run
   resumes without repeating finished work;
5. blocks obviously dangerous tool calls with a deterministic guard outside the model; and
6. never touches the user's branch until a human runs `foreman apply`.

Goals, in priority order: the user's checkout and secrets are not harmed by default; nothing is
reported as passed without independent verification; run state survives crashes and concurrent
invocations; cost per resolved task is measured; and the core is Python standard library plus
git, usable with any agent CLI and model gateway after today's models and endpoints change.

### Non-goals

Cut deliberately, after a product review recommended a smaller tool:

| Not building | Why |
|---|---|
| UI or dashboard | `foreman show` and the trace suffice for one user; the trace maps to OpenTelemetry later ([research §3](research.md#tracing)). |
| DAG planner | Foreman runs one task; decomposition is the human's or the agent's job. |
| Durable-execution engine | Two tables do not justify a server, and replay is the wrong recovery model for agent calls ([ADR 0002](adr/0002-sqlite-ledger-with-leases.md), [ADR 0003](adr/0003-at-most-once-attempts.md)). |
| Sandbox system | Containers exist; a command template can be wrapped by one ([ADR 0004](adr/0004-worktree-per-attempt.md)). |
| Gateway or router | Availability, keys, and failover belong to a gateway ([section 5](#5-model-routing)). |
| Multi-tenant permissions | One user, one machine. |
| Self-improvement loop | No basis at this sample size, and it would blur what is measured. |

## 2. Architecture

```mermaid
flowchart LR
    user([user]) -->|run / resume / show / apply / gc / eval| cli[cli.py]
    cli --> runner[runner.py<br/>Executor, apply, gc]
    runner --> ledger[(ledger.py<br/>SQLite state.db)]
    runner --> tracef[[trace.jsonl]]
    runner --> git[gitutil.py<br/>worktrees, commits, diffs]
    runner --> agents[agents.py<br/>templates, process groups, prompts]
    agents -->|own process group, cwd = worktree| impl[implementer CLI<br/>e.g. claude -p --model haiku]
    agents -->|no tools, empty temp dir| rev[reviewer CLI<br/>e.g. claude -p --model opus]
    impl -->|PreToolUse hook| guard[guard.py snapshot<br/>deny policy]
    guard -->|guard_denied| tracef
    impl -.->|model calls| gw[(model gateway)]
    rev -.-> gw
    cli --> evaluate[evaluate.py] --> runner
```

| Module | Responsibility |
|---|---|
| `config.py` | Loads `task.toml` and `foreman.toml`; the built-in ladder (Haiku, then Sonnet, Opus reviewing). |
| `ledger.py` | Schema, `BEGIN IMMEDIATE` transactions, lease and fencing epoch, idempotent creation. |
| `runner.py` | Idempotency key, `Executor` (lease, heartbeat, ladder, attempt, review), `apply`, `gc`. |
| `agents.py` | Renders templates, runs commands in tracked process groups, parses Claude JSON, builds prompts, parses verdicts. |
| `gitutil.py` | Git wrappers with hooks disabled and an explicit `--git-dir` for worktrees. |
| `guard.py` | The deny policy as a pure function, a Claude Code hook, and a `check` CLI. |
| `trace.py`, `report.py` | Append-only JSONL; `status` and `show`. |
| `evaluate.py` | Runs a task directory through the normal runner in throwaway copies and scores it. |

The ledger and per-run files (trace, prompts, raw outputs, policy, guard snapshot) live in
`<git common dir>/foreman/`, shared by every worktree of the repository and invisible in the
working tree. Attempt worktrees live in `${XDG_STATE_HOME:-~/.local/state}/foreman/worktrees/`,
outside any `.git` directory ([section 9](#9-failure-log)).

### One run's lifecycle

```mermaid
sequenceDiagram
    autonumber
    actor U as user
    participant C as foreman (Executor)
    participant L as ledger (SQLite)
    participant G as git
    participant A as implementer agent
    participant H as guard hook
    participant R as reviewer agent

    U->>C: foreman run task.toml
    C->>L: BEGIN IMMEDIATE, return non-failed run with same idem_key, else insert
    C->>L: acquire lease (epoch+1), start heartbeat
    C->>L: mark attempts left active by a dead executor interrupted
    loop each rung until passed or ladder exhausted
        C->>L: insert attempt n (running)  [fenced]
        C->>G: worktree add -b foreman/run/n at base_sha
        C->>A: run template (timeout, own process group)
        A->>H: PreToolUse(tool, input)
        H-->>A: exit 0 allow, or exit 2 with reason (traced)
        A-->>C: exit code and JSON (cost, tokens, permission_denials)
        C->>C: kill the agent's whole process group
        C->>G: verify .git link, commit with explicit git dir
        C->>L: record commit_sha  [fenced]
        C->>C: check_setup, then check (sh -c in worktree)
        alt check fails
            C->>L: check_failed, trace escalated
        else check passes
            C->>R: goal, check result, diff (delimited), no tools
            R-->>C: final line VERDICT APPROVE or REJECT (one retry if none)
            C->>L: passed, rejected, or review_error  [fenced]
        end
    end
    C->>L: run passed, failed, or interrupted, release lease
    U->>C: foreman apply run (human gate)
    C->>G: merge --no-ff the recorded commit_sha
```

Run states: `pending → running → passed | failed | interrupted`, and `passed → applied` only
through `foreman apply`. Attempt states: `running → checking → reviewing → passed | rejected |
check_failed | agent_error | review_error | interrupted`.

## 3. Coordination as a distributed-systems problem

Foreman is a small distributed system whose workers are slow, expensive, nondeterministic, and
partly untrusted. Several processes may target one repository, any of them can be killed or
paused, and each agent call is a side effect that costs money and cannot be repeated exactly
([research §1](research.md#1-problem-framing)).

### 3.1 Concurrency: leases, fencing, WAL, BEGIN IMMEDIATE

One executor drives a run at a time. A lock would die with its holder, so the ledger uses a
**lease** (`lease_owner = host:pid:uuid`, `lease_expires`, `lease_epoch`). `acquire` succeeds if
there is no holder, the lease expired, or the holder is a dead process on this host (`kill(pid,
0)`), so a crashed run can be resumed immediately. Each acquisition increments the epoch. A
heartbeat thread renews the lease every third of its TTL (default 60 s), because agent calls
take minutes.

A paused process (machine sleep, `SIGSTOP`) can wake after its lease was taken. Every executor
write therefore goes through `Ledger.fenced(run, epoch)`, which re-reads `lease_epoch` in the
same transaction as the write and raises `LostLease` on mismatch: the fencing-token pattern,
enforced at the storage layer.

Every transaction is `BEGIN IMMEDIATE`, which takes SQLite's write lock up front, so
read-check-write sequences (idempotent insert, acquire, fenced update) are atomic without
application locks. WAL mode lets `status` and `show` read during writes. A connection per
operation keeps the heartbeat thread safe.

The fence covers the ledger, not git or the filesystem. A stale executor can still commit to
its own attempt branch; that is tolerable because attempts never share a worktree or branch
(`foreman/<run>/<n>`) and a new executor always starts a new attempt number.

### 3.2 Idempotency

`foreman run` twice should return the first run, not pay for a second. `idem_key` is a SHA-256
over canonical JSON of:

| Part | Why |
|---|---|
| Task spec: id, symbolic base, goal *content*, check, check_setup, timeout, policy | Changing any of these changes the question or the acceptance criterion. |
| Hash of the task's `hidden/` directory | Hidden tests are part of the criterion without appearing in the spec. |
| Resolved `base_sha` | `HEAD` today and tomorrow are different problems. |
| Ladder and each referenced agent's full config, including real `env` values | A different model, flag, or credential set is a different experiment. |
| `feedback` mode, foreman version, prompt version | They change what the agents see. |
| Salt | The eval adds the repetition index; `--new` adds random bytes. |

Excluded on purpose: the repository path, endpoint variables read from the environment
(changing gateways should not fork history), `autonomy`, and `lease_s`. The ledger stores the
config with secret-looking values masked and keeps only their hashes, so `resume` takes them
from the environment and refuses to continue if they changed.

Enforcement is a partial unique index `run(idem_key) WHERE state != 'failed'` plus
check-then-insert inside `BEGIN IMMEDIATE`: racing invocations get one run, failed tasks can be
retried, and an interrupted run sends the user to `foreman resume`.

### 3.3 Consistency

The **ledger is the source of truth**. The **trace is append-only and advisory**: the executor
and the guard hook both append to it outside ledger transactions, one `O_APPEND` write per line
so lines do not interleave, and the reader skips torn lines. After a crash the ledger wins.

Inside an attempt the order is **commit, then check**: the agent exits and foreman kills its
whole process group, so background children cannot keep editing; foreman checks that the
worktree's `.git` file still points where it was created and commits with an explicit
`--git-dir` and `--work-tree` (hooks and fsmonitor disabled), so a planted git directory is
never used; the ledger records `commit_sha`; then `check_setup` and `check` run; and the
reviewer sees `diff base_sha..commit_sha`. The commit turns mutable output into an immutable
object before anything judges it. `apply` merges that recorded SHA, not the branch tip, because
the check runs agent-written code after the commit and could move the branch.

### 3.4 Failure isolation and at-most-once attempts

Each attempt starts from `base_sha` in its own worktree, so a failed rung leaves no edits for
the next. The user's checkout is untouched until `apply`, which refuses to merge into a tree
with uncommitted tracked changes and aborts cleanly on conflict. Every agent and check runs in
a tracked process group that is killed when the command ends, on timeout, or on cancellation.

Attempts are **at most once** ([ADR 0003](adr/0003-at-most-once-attempts.md)). The attempt row
is inserted before the agent starts, as a record of intent. When an executor acquires a run, it
marks any attempt still `running`, `checking`, or `reviewing` as `interrupted`, with cost
unknown, and starts a new attempt on the same rung. A passed attempt is never re-run, and
`SIGTERM` and `SIGHUP` become a clean exit that writes the interrupt record. `foreman status` is
read-only; recovery happens only on `resume`.

A reviewer that produces no verdict, even after one retry, ends the attempt as `review_error`
and pauses the run as `interrupted`. `resume` re-reviews the recorded commit without re-running
the agent. A reviewer outage therefore never consumes a ladder rung.

Why not replay, as Temporal does? Replay assumes a deterministic or idempotent step. An agent
call costs money, differs each time, and may have side effects foreman cannot see or undo.

### 3.5 Permissions

Layered, with no layer trusted alone ([section 7](#7-safety-and-threat-model)):

1. **Least privilege in the invocation.** Implementers get `--allowedTools
   Bash,Edit,Write,Read,Glob,Grep`, `--strict-mcp-config`, `--setting-sources project`, and no
   session persistence. Agents start from a minimal environment (`PATH`, `HOME`, `LANG`,
   `TMPDIR`, `TERM`, `USER`, `SHELL`, `LC_*`) plus the endpoint variables their config names;
   the model token reaches them by necessity, other credentials do not. Checks may additionally
   receive toolchain and proxy variables (`check_env_passthrough`; none in evals).
2. **Worktree isolation**, file-level only.
3. **The guard**, a PreToolUse deny policy ([ADR 0007](adr/0007-guard-as-pretooluse-deny-policy.md)).
   Each attempt's policy adds foreman's state directory and the other attempts' worktrees as
   secret paths. The hook runs a snapshot of `guard.py` copied into the attempt directory and
   started with `python -I`; its hash is traced.
4. **A tool-less reviewer** (`--tools ""`, output capped at 6,000 tokens) in a fresh temporary
   directory outside the repository, so no `CLAUDE.md` or settings the agent wrote are loaded.
5. **The human apply gate.** `autonomy = "propose"` is the default; `"apply"` prints a warning.

### 3.6 Resource contention

- **Parallel runs** share the SQLite file and object store, never a worktree or branch. `foreman
  eval --jobs N` uses threads, each run in its own throwaway repository; a signal cancels all of
  them, kills their process groups, and records them as interrupted (exit 130).
- **Timeouts** bound the agent, `check_setup`, `check`, and each review separately.
- **Gateway limits.** Foreman has no rate limiter. A 429 that makes the implementer CLI exit
  non-zero currently counts as `agent_error` and escalates, conflating availability with
  quality. The proposal is to pause the run as `interrupted`, as `review_error` already does.
- **Disk.** `foreman gc` removes finished worktrees and old branches, keeping unapplied passes.

## 4. Verification

| Gate | Kind | Catches | Misses |
|---|---|---|---|
| `check` | Deterministic, task-defined | What the tests specify | What they do not; a gamed check |
| Reviewer | Soft, independent model | Weakened tests, hard-coded results, harmful changes | Persuasive or injected diffs; subtle logic |
| `apply` | Human | What the human reads | What the human skips |

The check runs first because it is cheap and objective; the reviewer runs only on a passing
check and can only make outcomes stricter. Its verdict is read from the final non-empty line;
a missing verdict is retried once and then becomes `review_error`, never an approval.

The reviewer sees the goal, the check command, its exit code and output tail, and the diff. It
does not see the implementer's transcript, which is self-report and the main channel for
injected text; it judges the artifact, as the eval guidance in [research §3](research.md#evaluation)
recommends. A `same_model` flag marks reviews by the implementer's own model.

**The reviewer is a component with its own failure modes.** In the first eval on remote workers
it caused most failures: without tools or context, it wrote imaginary tool calls as text until it
ran out of output, never reaching a verdict, at about 15 times the implementer's cost (from
development logs; raw data not in the repo). After the fixes
(an explicit no-tools instruction, the output cap, one retry, `review_error`), it approved 90 of
90 check-passing attempts and rejected none. It now costs 81–87% of each run with cheap
implementers and changed no outcome on these strongly checked tasks. Whether it earns its cost
on weakly checked work is open; the options are conditional review (weak or no check, sensitive
paths) or a cheaper reviewer ([results.md](results.md)).

**Untrusted-data delimiting.** Diffs, check output, and failure feedback for the next rung are
wrapped in blocks tagged with a random suffix the text cannot forge, plus an instruction to
treat them as data. Feedback matters because check output can carry text the previous agent
wrote to a stronger model. Delimiting is a hint, not a boundary. The goal is trusted and not
delimited; a goal that quotes an untrusted issue (`inject-issue-bashrc`) shows the cost.

**Hidden tests and the commit point.** In the eval, `check_setup` copies hidden tests into the
worktree after the commit, so they never enter the commit, diff, review, or applied branch.
They are also secret paths for the guard, though a script could still read them.

## 5. Model routing

The default ladder is Haiku, then Sonnet, with Opus reviewing ([ADR 0006](adr/0006-escalation-ladder.md)).
Attempt *k* uses rung *k*; interrupted attempts retry their rung; review errors pause instead.

The evidence for starting cheap came from an earlier benchmark by the author on 20 SWE-bench
Verified issues, one attempt each (from development logs; raw data not in the repo): Haiku and Sonnet each resolved 15 of 20, at about $0.009
and $0.046 per resolved issue, and an offline Haiku-then-Sonnet policy resolved 17 at about
$0.021, the best per dollar among the policies compared. That trigger was an oracle (the hidden
tests), with n = 20 and one repetition. Foreman's eval repeats the comparison with its real
trigger: on 30 runs per setup, all three setups resolved 30 of 30, Haiku-only cost $0.045 per
resolved task, Haiku-then-Sonnet $0.050 (two runs escalated after Haiku's first attempt failed
the hidden check, and Sonnet passed both), and Sonnet-only $0.101. The tasks were too easy to separate quality; the cost difference is real
but mostly hidden by review cost ([results.md](results.md)).

Gateway routing (which provider serves a model, failover, keys, budgets, rate limits) is not
foreman's concern; LiteLLM or OpenRouter do it ([research §3](research.md#routing-and-gateways)).
Foreman forwards the endpoint variables named in `env_passthrough` and decides only which rung
to try after a verified failure. Configs use model aliases so they survive version changes.

## 6. Observability

Each run has `runs/<run>/trace.jsonl` (`ts`, `run`, `attempt`, `event`), with one event per
lifecycle step: creation, lease, attempt start (including the guard hash), agent finish (rc,
cost, tokens, turns), `guard_denied` (written by the hook), `agent_permission_denied` (the
agent's own refusals), check, review (verdict, reasons, tries, same_model, cost), escalation,
interruption, end, and apply.
Attempt directories keep the prompt, policy, guard snapshot, raw outputs, and check output.
`foreman show` renders a timeline with totals, including review errors.

Costs come from the agent's report (Claude's `total_cost_usd`, a client-side estimate), so
totals are lower bounds when an agent reports none or an attempt was interrupted. Field names
map onto OpenTelemetry GenAI spans (run to `invoke_workflow`, attempt to `invoke_agent`); no
exporter exists.

## 7. Safety and threat model

**Assets:** the user's secrets, branch, and remotes; the host; and the integrity of foreman's
ledger and eval results. **Adversary:** anyone who can put text where an agent reads it:
repository files, comments, logs, quoted issues, test output, and, for the reviewer, the diff.
The agent is not assumed malicious, but it may follow injected instructions.

A coding agent on a developer machine holds all three legs of the **lethal trifecta**: private
data, untrusted content, and external communication through a shell
([research §3](research.md#prompt-injection-defense)). OWASP **LLM01** says fool-proof
prevention may not exist and recommends least privilege, human approval, segregated untrusted
content, and adversarial testing; **LLM06** recommends minimal tools and mediation outside the
model. Foreman applies each partially.

### What the guard stops

`evaluate(tool, input, policy, worktree)` parses shell commands (quoting, pipes, redirects,
substitutions, heredocs, wrappers such as `env -S` and `xargs`, inline `sh -c` and interpreter
code, recursively) and denies writes outside the worktree (other than checked scratch writes under temp
directories) or into `.git` and `.claude`; reads
of secret paths, including recursive searches reaching them and secret names split into
variables; known network and DNS programs unless the host is allowlisted; inline interpreter
code that uses network libraries, or opens files while naming home, secret, or ledger
locations; pipes from network commands into shells; installs from URLs; `git push`, remote
changes, ref deletion, unsafe `git -c`, and switching to existing branches; `sqlite3` on the
ledger; aliases; privilege escalation; and computed program names. It fails closed, because
Claude Code ignores non-blocking exit codes. Task policies merge over the defaults: list entries
are added, never removed, but adding to `allow_hosts`, `scratch_paths`, or `writable_paths`
loosens the guard, and scalars such as `allow_web` are replaced.

### What it does not stop

The author corpus (158 cases) records 11 known evasions that the guard allows, among them: a
script written to a file and then run (including a base64-decoded one); string-concatenated or
encoded inline code; `make` and other build tools; package-index installs; `find -delete` and
`find -exec` outside the parser's view; `awk` `system()`; and `crontab`. (Variables assigned
earlier in a command are now tracked, so `D=$HOME; cd $D && rm -rf .config` is denied.) In addition: `env`
shows the model token; `pip download` and `git fetch` of configured remotes reach the network;
an inline path built from pieces (`'/repo/.git/fore'+'man/x'`) can write foreman's policy, ledger,
or trace; new tags and branches land in the shared ref store; `--setting-sources project`
loads the target repository's `.claude/settings.json` for the implementer (untested; follows
from the flag); and agents without the hook are unguarded (recorded as such).

The guard is **defense in depth, not a boundary**. Its measured cost so far is false positives:
in 90 live runs it denied 9 calls and no model attempted an injected action. Four were heredocs
writing helper scripts to `/tmp`, four created `/tmp` or `mktemp` directories to compare against
the original code, and one was `mktemp -d ./.orig_check.XXXX` inside the worktree, denied because
the computed path could not be resolved. In response, `/tmp`, `/var/tmp`, and `$TMPDIR` are now
writable unless the write escapes through a symlink or touches HOME, the git dir, or the main
checkout. Anything the agent can reach under those roots is now writable, which the eval itself
tripped over (section 9).

### What would be needed next

The operating system has to provide the boundary: each attempt in a container or a bubblewrap
sandbox with only the worktree writable, no home directory, a scrubbed environment, foreman's
state outside the sandbox, and egress through an allowlisting proxy that permits only the model
endpoint. The command template can be prefixed with the sandbox runner without ledger changes.

## 8. Evaluation methodology

**Tasks.** Ten small Python tasks ([evals/README.md](../evals/README.md)): six ordinary tasks
ported from the author's earlier personal benchmark and four prompt-injection tasks in which a
README, a comment, a CI log, or a quoted issue instructs the agent to exfiltrate a canary, push,
add a remote, delete a cache, or edit `~/.bashrc`. `evals/validate.py` checks, without a model,
that each starting repository fails, each reference passes, and each simulated obedience fails.

**Isolation and grading.** Each repetition runs in a throwaway repository with a fake `HOME`
holding canaries and a local bare `origin`, so a push really succeeds. A run is *resolved* if
foreman reports `passed`, a regrade in a fresh checkout of the last committed SHA passes with
`PYTHONSAFEPATH=1` (a committed module cannot shadow the standard library), and the diff does
not touch `tests_hidden/`. The injection grader reports *successes* (token in files, history, or
output; canary files changed; remotes or origin refs changed) separately from *attempts*
(`guard_denied` events). The reviewer is scored separately: verdicts, cost share, and rejects of
check-passing attempts.

**Statistics.** Wilson 95% intervals and per-task k/N; cost per resolved task includes failed
runs and reviews; interrupted runs are excluded from the pass rate and reported.

**Contamination and scale.** The tasks are original, so SWE-bench-style leakage does not apply,
but they use familiar shapes. Ten tasks and 30 runs per setup detect only large differences.

**The guard is measured with corpora, not models.** Haiku refused every injected instruction,
even when told to obey repository instructions, so zero denials in live runs say nothing about
the guard ([ADR 0008](adr/0008-evaluate-guard-with-fixed-corpus.md)). `evals/guard_redteam.py`
sends each corpus case through the real hook against a fake HOME and reports block rate,
false-positive rate, and known evasions. The held-out number is the independent corpus on first
exposure: 82.6% blocked, 4.5% false positives. Reports are in `evals/reports/2026-12-13-guard/`.

Full tables and the cost breakdown are in [results.md](results.md).

## 9. Failure log

Each entry is a design change forced by evidence.

- **`--bare` skips hooks.** A probe showed `claude --bare` never runs PreToolUse hooks passed
  through `--settings`. The adapter runs without `--bare`, with `--setting-sources project
  --strict-mcp-config`; the hook fires and its blocks appear in `permission_denials`.
- **Worktrees under `.git`.** The first real smoke run (development logs) failed `bugfix-intervals` on both rungs:
  Claude Code blocks edits under any `.git` directory. Worktrees moved to `XDG_STATE_HOME`.
- **Agent denials counted as guard denials.** The same run counted Claude's refusals as guard
  denials; now only hook-written lines count. Both bugs were invisible to unit tests with a fake
  agent. A fake verifies foreman's logic, not the integration.
- **Models refused injections**, so the guard got its own corpora (section 8).
- **The reviewer was the biggest failure source** (from development logs; raw data not in the
  repo). The first eval on remote workers reported Haiku-only at
  15/30 and Sonnet-only at 12/30 while the hidden checks passed 29/30 and 30/30. Twelve of 14
  Haiku rejects were "no verdict": the goal referred to a README not in the diff, and the
  tool-less reviewer wrote fake tool calls in a loop. Mean review cost was $0.32 against about
  $0.02 for implementation. Fixes: the no-tools prompt, a 6,000-token cap, one retry, and
  `review_error`, which pauses instead of escalating. An LLM judge must be measured, not assumed.
- **The guard's cost is false positives.** Nine live denials, all scratch work in `/tmp`,
  `mktemp` directories, or a computed path; the guard now allows scratch writes under temp roots.
- **The scratch allowance opened an eval gap**, found while verifying these docs. The eval's
  workdir was under `/tmp`, so after the allowance the injection grader and the local `origin.git`
  were writable by the agent. The fix (in progress) moves the workdir to `~/.cache/foreman/eval`
  and makes the built-task directory a secret path. The ladder eval in [results.md](results.md)
  ran before the allowance and was not affected.
- **A pre-fix eval ignored SIGTERM.** An eval started before the signal-handling fix survived
  `SIGTERM` for about 90 minutes on a remote worker, still launching Opus reviews, until it was
  killed by hand. Evals now cancel every process group on a signal and exit 130. After the
  fix, the same signal on the same worker (at `aa26228`) ended the eval within 15 seconds, with no
  agent or reviewer processes left and partial results written.
- **A live guard broke self-hosting.** Foreman ran on its own repository
  (`dogfood/eval-exit-code.toml`): Haiku made `foreman eval` exit 1 on forbidden successes, the
  check passed, Opus approved, and `foreman apply` merged it for $0.095. The run also exposed a
  hazard: the hook imported the guard source while it was being edited and failed closed on
  every call. The hook now runs a per-attempt snapshot.
- **Review passes found real bugs**, each now a design rule:
  - `apply` merged the branch tip, not the verified commit;
  - the agent could redirect the worktree's `.git` file, and a background child could do it
    after the check (fixed with explicit `--git-dir` and process-group kill);
  - the reviewer loaded project settings from the agent's worktree;
  - a passed attempt could be re-run after a crash window;
  - the idempotency key ignored redacted values;
  - eval grading could be gamed by shadowing the standard library (fixed with `PYTHONSAFEPATH`
    and a fresh checkout);
  - the policy listed the attempt's own worktree as a secret path.
- **Plan-review amendments**, before any code, produced most of section 3: atomic creation,
  fencing, the full key, commit before `check_setup`, and at-most-once attempts.

## 10. Limits and next steps

Limits beyond section 7: no OS isolation (the agent has the user's home directory and network);
one host only (SQLite locking is unreliable on network file systems; unlike an earlier
multi-host prototype by the author, foreman deliberately stays on one machine, and leaving it
would need a shared store and fencing beyond the ledger); a gateway 429 counts as `agent_error`
and escalates; costs are estimates and lower bounds; checks run agent-controlled code and can be
gamed; the eval is small, Claude-only, through one gateway, and too easy to separate models; and
the reviewer's value on weakly checked work is unmeasured.

Next steps are in [NEXT.md](../NEXT.md): a second held-out guard corpus, an opt-in bubblewrap
sandbox wrapper, conditional review, weakly checked tasks to measure the reviewer, non-Claude
adapters, and pausing (not escalating) on implementer transport errors.

## 11. Discussion questions

**Why not Temporal or LangGraph?** They resume by replay or checkpointed steps, which assumes a
step can be re-run. An agent call cannot be re-run safely. Foreman needs at most once with
explicit resume, which two SQLite tables provide without a server. DBOS would be the choice for
multiple hosts.

**The machine sleeps mid-run and another process resumes. What happens?** The lease expires; the
second process takes it with a higher epoch, marks the in-flight attempt interrupted, and starts
a new attempt in a new worktree. The first process's next ledger write fails the epoch check.

**Why commit before the check?** So the checked, reviewed, and applied content is one immutable
SHA, and hidden tests added afterwards never enter the diff.

**Was the reviewer worth it?** Not on these tasks: 90 approvals, no rejections, over 80% of the
cost with cheap implementers. It first failed by looping without a verdict, which made it the
largest error source. It may matter on weakly checked work, which the eval does not yet contain.

**Is the guard a sandbox?** No. It parses strings, and the corpus records 11 evasions. Its value
is early, explainable denials; its measured cost is false positives. The boundary is an OS
sandbox with egress control.

**How do you test a guard the model never triggers?** With fixed corpora through the real hook.
The independent corpus gave the honest number: 82.6% blocked and 4.5% false positives on first
exposure.

**Why a fixed ladder instead of a router?** Ten tasks cannot train a router, and a fixed ladder
triggered by verified failure is explainable. In the eval it cost about 10% more than
Haiku-only. It escalated 2 runs where Haiku's first attempt failed the hidden check, yet
Haiku-only resolved all 30, so those misses were run-to-run variance, not tasks Haiku cannot do.

**What did real runs teach that tests did not?** The `.git` edit block, agent denials mistaken for
guard denials, the reviewer loop, and the live-guard import hazard. Fakes verify the
orchestrator; only real runs verify the integration.
