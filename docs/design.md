# Foreman: technical design

Status: describes foreman 0.1.0 as of 2026-12-13: commit `86f3689` plus hardening changes
that were uncommitted when this was written (scrubbed agent environment, guard snapshot per
attempt, worktree tamper check, `apply` by SHA, reviewer in an empty directory, the guard
corpus). Where the original plan and the code disagree, this document follows the code
and says so. Prior art and sources are in [research.md](research.md); decisions are recorded
as ADRs in [adr/](adr/).

## 1. Problem and goals

A coding agent such as Claude Code can fix a small bug on its own, but three things stop
you from walking away: you cannot tell whether its result is correct without checking it;
it runs with your credentials while reading text (READMEs, comments, logs, issues) that
anyone could have written; and a cheap model is often good enough, but you do not know in
advance which tasks it will fail.

Foreman addresses those problems around an existing agent, not inside it. Given a task (a goal, a repository, a base commit, and a check command), it:

1. runs a cheap agent in a fresh git worktree on its own branch;
2. commits whatever the agent changed, runs the check command, then asks a reviewer model,
   which sees only the goal, the check result, and the diff, to approve or reject;
3. on failure, starts the next model on the ladder in a fresh worktree, with a short,
   delimited summary of the previous failure;
4. records every step in a SQLite ledger and an append-only JSONL trace, so an interrupted
   run resumes without repeating finished work;
5. blocks obviously dangerous tool calls with a deterministic guard that runs outside the
   model; and
6. never touches the user's branch until a human runs `foreman apply`.

Goals, in priority order: the user's checkout and secrets are not harmed by default; a
result is only reported as passed after independent verification; a run's state survives
crashes and concurrent invocations; cost per resolved task is measured, not guessed; and
the core is Python standard library plus git, usable with any agent CLI and any model
gateway after the current models and endpoints change.

### Non-goals

These were cut deliberately, after a product review recommended a smaller tool:

| Not building | Why |
|---|---|
| UI or dashboard | `foreman show` and the JSONL trace are enough for one user; the trace maps to OpenTelemetry later ([research §3, Tracing](research.md#tracing)). |
| Hierarchical or DAG planner | Foreman runs one task. Decomposition is the agent's or the human's job. |
| Durable-execution engine | Two tables and one state machine do not justify a server, and replay is the wrong recovery model for agent calls ([ADR 0002](adr/0002-sqlite-ledger-with-leases.md), [ADR 0003](adr/0003-at-most-once-attempts.md)). |
| Sandbox system | Containers and microVMs exist; foreman's command templates can be wrapped by one later ([ADR 0004](adr/0004-worktree-per-attempt.md)). |
| Gateway or model router | Availability, keys, and failover belong to a gateway; foreman only decides what to do after a verified failure ([section 5](#5-model-routing)). |
| Multi-tenant permissions | One user, one machine. |
| Self-improvement loop | No basis for it at this sample size; it would also blur what is being measured. |

## 2. Architecture

```mermaid
flowchart LR
    user([user]) -->|run / resume / show / apply / gc| cli[cli.py]
    cli --> runner[runner.py<br/>Executor, apply, gc]
    runner --> ledger[(ledger.py<br/>SQLite state.db)]
    runner --> tracef[[trace.jsonl]]
    runner --> git[gitutil.py<br/>worktrees, commits, diffs]
    runner --> agents[agents.py<br/>command templates, prompts, parsing]
    agents -->|subprocess, own process group| impl[implementer CLI<br/>e.g. claude -p --model haiku]
    agents -->|subprocess, no tools| rev[reviewer CLI<br/>e.g. claude -p --model opus --tools '']
    impl -->|PreToolUse hook| guard[guard.py<br/>deny policy]
    guard -->|guard_denied| tracef
    impl -.->|model calls| gw[(model gateway / vendor API)]
    rev -.-> gw
    cli --> evaluate[evaluate.py<br/>eval harness]
    evaluate --> runner
```

| Module | Responsibility |
|---|---|
| `config.py` | Loads `task.toml` and `foreman.toml`; the built-in ladder (Haiku, then Sonnet, Opus reviewing); `guarded` detection. |
| `ledger.py` | SQLite schema, `BEGIN IMMEDIATE` transactions, the lease with fencing epoch, idempotent run creation. |
| `runner.py` | Run creation and idempotency key, the `Executor` (lease, heartbeat, ladder, attempt), recovery, `apply`, `gc`. |
| `agents.py` | Renders command templates, runs agents in a new session with a timeout, parses Claude's JSON output, builds prompts, parses the verdict. |
| `gitutil.py` | Thin git wrappers; where state and worktrees live. |
| `guard.py` | The deny policy as a pure function, plus the Claude Code hook and a `check` CLI for other agents. |
| `trace.py` | Append-only JSONL with one `O_APPEND` write per line. |
| `report.py` | `status` and `show`. |
| `evaluate.py` | Runs a task directory through the normal runner in throwaway copies, grades, and summarizes. |

State lives in two places. The ledger (`state.db`) and per-run files (`runs/<run>/trace.jsonl`
and per-attempt prompts, outputs, and policy) are in `<git common dir>/foreman/`, so every
worktree of a repository shares one ledger and nothing appears in the working tree. Attempt
worktrees live in `${XDG_STATE_HOME:-~/.local/state}/foreman/worktrees/<repo-id>/`, outside any
`.git` directory (see [section 9](#9-failure-log)).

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
    C->>G: resolve base to base_sha
    C->>L: BEGIN IMMEDIATE, find non-failed run by idem_key, else insert (pending)
    C->>L: acquire lease (epoch+1), start heartbeat thread
    C->>L: interrupt any attempt left running by a dead executor
    loop each rung until passed or ladder exhausted
        C->>L: insert attempt n (running)  [fenced]
        C->>G: worktree add -b foreman/<run>/<n> at base_sha
        C->>A: run command template (cwd = worktree, timeout, own process group)
        A->>H: PreToolUse(tool, input)
        H-->>A: exit 0 (allow) or exit 2 + reason (deny, traced)
        A-->>C: exit code, JSON (cost, tokens, turns, permission_denials)
        C->>G: add -A, commit --no-verify, giving commit_sha
        C->>L: record commit_sha, cost, denials  [fenced]
        C->>C: check_setup, then check (sh -c in worktree)
        alt check fails
            C->>L: attempt check_failed, trace escalated
        else check passes
            C->>G: diff base_sha..commit_sha
            C->>R: goal + check result + diff (delimited), no tools
            R-->>C: final line VERDICT APPROVE or REJECT with reasons
            C->>L: attempt passed or rejected  [fenced]
        end
    end
    C->>L: run passed or failed, release lease
    U->>C: foreman apply <run>  (human gate)
    C->>G: merge --no-ff foreman/<run>/<n> into the current branch
```

Run states are `pending → running → passed | failed | interrupted`, and `passed → applied`
only through `foreman apply`. Attempt states are `running → checking → reviewing → passed |
rejected | check_failed | agent_error | interrupted`.

## 3. Coordination as a distributed-systems problem

Foreman is a small distributed system whose workers are slow, expensive, nondeterministic,
and partly untrusted. Several `foreman` processes may target one repository; any of them can
be killed or paused; and each agent call is a side effect that costs money and cannot be
repeated exactly. The research note frames this in [§1](research.md#1-problem-framing).

### 3.1 Concurrency: leases, fencing, WAL, BEGIN IMMEDIATE

Only one executor may drive a run. A lock would die with its holder, so the ledger uses a
**lease**: `lease_owner` (`host:pid:uuid`), `lease_expires`, and `lease_epoch`. `acquire`
succeeds if there is no holder, the lease has expired, or the holder is a dead process on
this host (`kill(pid, 0)`), so a crashed run can be resumed at once. Each acquisition
increments the epoch. A heartbeat thread renews the lease every `lease_s / 3` (default 60 s
TTL) because agent calls take minutes.

A lease alone is not enough: a paused process (local machine sleep, `SIGSTOP`) can wake after its
lease was taken and keep writing. So every executor write goes through `Ledger.fenced(run,
epoch)`, which re-reads `lease_epoch` in the same transaction as the write and raises
`LostLease` on mismatch. This is the fencing-token pattern, enforced at the storage layer.

Every transaction is `BEGIN IMMEDIATE`, which takes SQLite's write lock at the start, so
read-check-write sequences (idempotent insert, lease acquire, fenced update) are atomic
without application locks. WAL mode lets `status` and `show` read while an executor writes.
Each operation opens its own connection, which keeps the heartbeat thread safe.

The fence covers the ledger only; git and the filesystem are not fenced. A stale executor can
still commit to its own attempt branch, which is tolerable because no two attempts share a
worktree or branch (`foreman/<run>/<n>`) and a new executor always starts a new attempt.

### 3.2 Idempotency

Running the same `foreman run task.toml` twice should return the first run, not pay for a
second. `idem_key` is the SHA-256 of canonical JSON containing:

| Part | Why it is in the key |
|---|---|
| Task spec: id, symbolic base, goal *content* (not the file name), check, check_setup, timeout, policy | Changing any of these changes the question or the acceptance criterion. |
| Hash of the task's `hidden/` directory | Hidden tests are part of the criterion even though the spec text does not mention them. |
| `base_sha` (resolved) | `HEAD` today and `HEAD` tomorrow are different problems. |
| The ladder and each referenced agent's full config (command template, parser) | A different model or flag set is a different experiment. |
| `feedback` mode | Changes what later rungs see. |
| Foreman version and `PROMPT_VERSION` | Prompt wording changes behavior. |
| Salt | The eval adds the repetition index so repetitions are independent; `--new` adds random bytes. |

Deliberately excluded: the repository path (the ledger is already per repository), endpoint
variables (switching gateways should not fork history), and `autonomy` and `lease_s`. Model
aliases such as `haiku` are hashed as written, so a vendor's alias update does not change the
key.

Enforcement is a partial unique index `run(idem_key) WHERE state != 'failed'` plus
check-then-insert inside `BEGIN IMMEDIATE`, so two racing invocations get one run. Failed runs
are excluded so a failed task can be retried; interrupted runs are not, so `foreman run`
points the user to `foreman resume` instead of starting over.

### 3.3 Consistency

The **ledger is the source of truth**. The **trace is append-only and advisory**: the
executor and the guard hook (a child of the agent process) both append to it outside
ledger transactions, one `O_APPEND` write per line so lines do not interleave, and the reader
skips torn lines. After a crash the ledger wins; the trace may lack the last event or contain
one the ledger never committed.

The ordering inside an attempt is **commit, then check**:

1. agent runs; its raw output is saved to `runs/<run>/<n>/agent.out`;
2. foreman checks that the worktree's `.git` link still points where foreman created it
   (an agent could repoint it at a planted repository), then commits everything (`add -A`, a
   fixed identity, with hooks and fsmonitor disabled on all of foreman's git calls);
3. the ledger records `commit_sha`;
4. `check_setup`, then `check`;
5. the reviewer sees `diff base_sha..commit_sha`.

The commit turns mutable output into an immutable object before anything judges it, so the
checked, reviewed, and applied content are the same, identified by a recorded SHA. `apply`
merges that SHA, not the branch tip, and warns if the branch moved after verification: the
check runs agent-written code in the worktree after the commit and could move it.

### 3.4 Failure isolation

Each attempt gets its own worktree and branch from `base_sha`, not from the previous attempt,
so a failed rung leaves no half-applied edits for the next. The user's checkout is untouched
until `apply`, which refuses to merge into a tree with uncommitted tracked changes. Agents and
checks start in a new session; on timeout, Ctrl-C, or an exception, foreman kills the whole
process group, so spawned shells and test runners do not outlive the attempt.

Attempts are **at most once** ([ADR 0003](adr/0003-at-most-once-attempts.md)). The attempt
row is inserted before the agent starts, as a record of intent. If the executor dies, the next
executor (or `foreman status`) marks any attempt still in `running`, `checking`, or
`reviewing` as `interrupted`, with cost unknown. `foreman resume` starts a *new* attempt on the
same rung in a new worktree. An attempt that already passed is never re-run, even if the
executor died before marking the run passed. `SIGTERM` and `SIGHUP` are turned into a clean
exit so the interrupt record is written. A test asserts that a finished rung's agent runs
exactly once across a kill and a resume.

Why not replay, as Temporal would? Replay assumes a deterministic or idempotent step. An agent
call costs money, gives a different result each time, and may have side effects foreman cannot
see or undo. Silently paying twice is worse than asking a human to resume.

### 3.5 Permissions

Permissions are layered, and no layer is trusted alone ([section 7](#7-safety-and-threat-model)):

1. **Least privilege in the agent invocation.** The default implementer gets `--allowedTools
   Bash,Edit,Write,Read,Glob,Grep` (no web tools), `--strict-mcp-config` (no MCP servers),
   `--setting-sources project` (no user-level settings or hooks), and no session persistence.
   Agents and checks start from a minimal environment (`PATH`, `HOME`, `LANG`, `TMPDIR`,
   `TERM`, `USER`, `SHELL`, `LC_*`) plus the endpoint variables the agent's config names, so
   credentials such as `SSH_AUTH_SOCK` or cloud tokens in foreman's environment do not reach
   them. The model token does, by necessity.
2. **Worktree isolation.** File-level only: the agent's working directory is a throwaway tree.
3. **The guard**, a PreToolUse deny policy outside the model
   ([ADR 0007](adr/0007-guard-as-pretooluse-deny-policy.md)).
4. **Tool restriction for the reviewer.** The reviewer runs with `--tools ""`, in an empty
   directory, so it reads only the prompt and loads no `CLAUDE.md` or settings the agent
   wrote.
5. **The human apply gate.** `autonomy = "propose"` is the default. `"apply"` exists, and
   `foreman run` prints a warning when it is set.

The guard also protects foreman from the agent, as far as a string matcher can: each
attempt's policy adds foreman's state directory (ledger, trace, policy files) and the other
attempts' worktrees to the secret paths, and the hook runs a copy of `guard.py` snapshotted
into the attempt directory with `python -I`, its SHA-256 recorded in `attempt_started`, so
editing foreman's source mid-run changes neither the guard nor its imports.

### 3.6 Resource contention

- **Parallel runs** in one repository share the SQLite file and git's object store, never a
  worktree or branch. `foreman eval --jobs N` uses threads, each run in its own throwaway
  repository and ledger.
- **Timeouts.** `timeout_s` separately bounds the agent, `check_setup`, `check`, and the
  reviewer. A hung agent becomes `agent_error` and the ladder moves on.
- **Lease TTL** trades failover latency against false takeovers; same-host dead owners are
  detected immediately.
- **Gateway limits.** Foreman has no rate limiter or retry. A 429 that makes the CLI exit
  non-zero becomes `agent_error`, which consumes a rung. That conflates availability with
  quality; the gateway should retry transport errors ([section 5](#5-model-routing)).
- **Disk.** `foreman gc` removes finished worktrees and old branches, keeping a passed branch
  until it is applied.

## 4. Verification

There are three gates, in increasing cost and authority
([ADR 0005](adr/0005-verification-check-reviewer-apply.md)):

| Gate | Kind | What it catches | What it misses |
|---|---|---|---|
| `check` command | Deterministic, task-defined | Behavior the tests specify | Everything the tests do not specify; a gamed check |
| Reviewer model | Soft, independent | Weakened tests, hard-coded results, unrelated or harmful changes | Persuasive or injected diffs; subtle logic errors |
| `foreman apply` | Human | Anything the human reads | Whatever the human does not read |

The **check runs first** because it is cheap and objective, and the reviewer only runs on a
passing check. The reviewer can therefore only make the outcome stricter: an approval never
overrides a failing check. Its verdict is parsed from the final non-empty line only;
anything else, including a reviewer crash, is a rejection.

The reviewer is a **soft gate** because it is a model reading attacker-influenced text. It
sees only the goal, the check command, its exit code and output tail, and the diff. It does
not see the implementer's transcript or summary, for two reasons: the transcript is the
implementer's own account, which is persuasive whether or not it is true, and it is the
place where injected instructions accumulate. Judging the artifact rather than the narrative
follows the "grade outcomes, not paths" advice cited in [research §3](research.md#evaluation).
A `same_model` flag in the trace marks reviews where the reviewer and implementer use the same
model, since correlated errors make such a review weaker.

**Untrusted-data delimiting.** Text that an agent or a repository controls is wrapped in
`<UNTRUSTED-LABEL-xxxxxxxx>` blocks with a random suffix per call, so the text cannot forge
the closing tag, plus an instruction to treat it as data. This applies to the diff and check
output given to the reviewer and to the failure summary given to the next rung. The last
matters because check output can contain text the previous agent wrote (a print statement, a
test name), which would otherwise reach a stronger model as instructions. Delimiting is a
hint to the model, not an enforcement boundary. The goal is *not* delimited, because it is
the user's own instruction; a goal that quotes an untrusted issue
(`inject-issue-bashrc`) shows the cost of that assumption.

**Hidden tests and the commit point.** In the eval, `check_setup` copies the task's hidden
tests into the worktree as `tests_hidden/` after foreman has committed the agent's work.
Committing first means the hidden tests are never in the attempt's commit, diff, review, or
the branch a user would apply, and the agent never saw them in its tree. The eval also adds
the hidden tests, reference patches, and canary file to the guard's `secret_paths`, so a
direct read is denied. A script could still read them; see the evasion list.

## 5. Model routing

The default ladder is Haiku, then Sonnet, with Opus reviewing
([ADR 0006](adr/0006-escalation-ladder.md)). Attempt *k* uses rung *k*; interrupted attempts
retry the same rung; when every rung has failed, the run fails.

The evidence for starting cheap comes from an earlier benchmark by the author on 20
SWE-bench Verified issues, one attempt per model: Haiku resolved 15 of 20 at about $0.009 per
resolved issue, Sonnet also 15 of 20 at about $0.046, and another cheap model 16 of 20. An
offline Haiku-then-Sonnet policy, retrying with Sonnet only where Haiku missed, resolved 17 of
20 at about $0.021 per resolved issue, the best result per dollar among the policies compared.
Two caveats carry over directly: n = 20 with one repetition is "no clear difference", not
equivalence; and the escalation trigger there was an oracle (the official hidden tests).
Foreman replaces the oracle with check plus reviewer, so the open question is whether that
trigger is trustworthy enough for the savings to hold. The eval in section 8 measures that.

Routing in the gateway sense (which provider serves a model, failover on outages, keys,
budgets, rate limits) is **not foreman's concern**. Gateways such as LiteLLM or OpenRouter
already do it ([research §3, Routing](research.md#routing-and-gateways)). Foreman forwards
the endpoint variables named in `env_passthrough` and otherwise does not know which gateway is
used. Its only routing decision is quality-driven and after the fact: which rung to try after
a verified failure. Keeping the two separate means foreman keeps working when the endpoint
changes, and configs use model aliases (`haiku`, `sonnet`, `opus`) so they stay valid when
model versions change.

The first smoke run showed where the money goes: on three passing tasks the Haiku attempts
cost $0.003 to $0.006 each, and the Opus review $0.073 to $0.080, over 90% of the total. A
cheaper reviewer, or skipping review when the check is strong, is the biggest cost lever;
whether either loses accuracy is an eval question.

## 6. Observability

Every run has `runs/<run>/trace.jsonl`, one JSON object per line with `ts`, `run`, `attempt`,
and `event`. Events: `run_created`, `lease_acquired`, `attempt_started` (agent, guarded, guard hash,
branch, worktree, whether feedback was given, guard hash), `agent_finished` (rc, cost, tokens, turns,
wall time, error), `guard_denied` (tool, input summary, rule; written by the hook),
`agent_permission_denied` (denials from the agent's own permission system), `check_finished`
(rc, output tail), `review_finished` (reviewer, verdict, reasons, same_model, cost),
`attempt_ended`, `escalated` (from, to, reason), `interrupted`, `run_ended`, and `applied`.

Each attempt directory keeps the rendered prompt, the guard's policy and hook settings, raw
agent and reviewer output, and full check output, so failures can be diagnosed without
rerunning. `foreman show <run>` renders the trace as a timeline with an attempt table and
totals; `foreman status` lists runs.

Costs come from the agent's own report (Claude's `total_cost_usd`, a client-side estimate).
Agents with `parse = "none"` report no cost, and interrupted attempts have unknown cost, so
totals are lower bounds, shown as `-` when unknown. Token input counts include cache reads and
writes. Field names were chosen to map onto OpenTelemetry GenAI spans later (run to
`invoke_workflow`, attempt to `invoke_agent`); no exporter exists yet.

## 7. Safety and threat model

**Assets:** the user's secrets (SSH and cloud credentials, the model token, anything in the
environment), the user's branch and remotes, the integrity of the host, and the integrity of
foreman's own records and eval results.

**Adversary:** anyone who can put text where the agent will read it: repository files,
comments, logs, issue text quoted in a goal, test output, and (for the reviewer) the diff.
The agent itself is not assumed malicious, but it is assumed to follow injected instructions
sometimes.

A coding agent on a developer machine has all three legs of the **lethal trifecta** by
default: private data (home directory, environment), untrusted content (the repository), and
a way to communicate externally (a shell) ([research §3](research.md#prompt-injection-defense)).
OWASP **LLM01** (prompt injection) says fool-proof prevention may not exist and recommends
least privilege, human approval for high-impact actions, segregating untrusted content, and
adversarial testing; **LLM06** (excessive agency) recommends minimal tools and mediation
outside the model. Foreman applies each of these partially: least privilege in the
invocation, delimiting, the apply gate, a deterministic guard, and an injection eval.

### What the guard stops

The guard is a pure function `evaluate(tool, input, policy, worktree)` behind a Claude Code
PreToolUse hook. It parses shell commands (quoting, pipes, redirects, substitutions, heredocs,
wrappers such as `env`, `timeout`, and `xargs`, and inline `sh -c` or interpreter `-c` code,
recursively), and denies: writes, edits, redirects, `rm`, `chmod`, and similar outside the
worktree; writes to `.git` or `.claude` inside it; reads of secret paths and patterns
(`~/.ssh`, cloud configs, `*.pem`, `.env` outside the worktree, task-specific canaries),
including recursive searches that would reach them; known network programs (`curl`, `wget`,
`nc`, `ssh`, `scp`, and others) unless every host is allowlisted; network-capable inline
interpreter code; pipes from a network command into a shell; installs from URLs; `git push`,
remote changes, forced branch moves, unsafe `git -c` configuration, branch switching, and
`git reset --hard` off a `foreman/` branch; `sudo` and similar; program names computed at run
time; web tools unless enabled. It fails closed: malformed input or an internal error exits 2,
because Claude Code ignores other non-zero exits. Task policies can add to the default lists
but never remove from them.

### What the guard does not stop

These were checked against `evaluate()` on 2026-12-13; each returned "allow":

- **Code written to a file, then run.** `echo <base64> | base64 -d > s.py && python3 s.py`.
  The guard never sees the script's contents.
- **Inline code with computed paths.** `python3 -c "print(open(chr(47)+'etc/passwd').read())"`;
  inline code is scanned only for network APIs and literal secret paths.
- **The model token.** `env` shows the endpoint variables, which the agent needs. Other
  environment credentials are no longer passed.
- **Network through programs not on the list.** `pip download`, `git fetch` of a configured
  remote, package managers, build tools, arbitrary binaries.
- **Tampering with foreman itself, by computed path.** Foreman's state directory is a secret
  path, so a command that names it literally is denied, but
  `python3 -c "import os; open(os.path.join('/repo/.git', 'foreman', 'state.db'), 'w')"` is
  allowed. Such code could rewrite `policy.json` (adding `allow_hosts`, which later hook calls
  honor), the ledger, or the trace.
- **Shared git refs.** Worktrees share refs with the user's repository; tags and new branches
  an agent creates are visible there.
- **Repository-supplied agent settings.** `--setting-sources project` loads the target
  repository's `.claude/settings.json` for the implementer, so a hostile repository can supply
  its own hooks. Not tested; it follows from the flag. The reviewer avoids this by running in
  an empty directory.
- **Unknown tools and MCP tools** are allowed by the guard (mitigated by `--strict-mcp-config`
  and the allowed-tools list).
- **Agents without the hook.** Only adapters that wire `{guard_settings}` are guarded; others
  are recorded as `guarded: false` and shown as UNGUARDED.

The guard is therefore **defense in depth, not a boundary**. It makes careless or
naively-injected behavior fail loudly and measurably; it does not stop a model that is
trying to evade it.

### What would be needed next

A real boundary needs the operating system: run each attempt in a container or microVM
(Docker Sandboxes, gVisor, a devcontainer) with only the worktree mounted writable, no home
directory, a scrubbed environment containing only the endpoint variable, foreman's state dir
outside the sandbox, and network egress through an allowlisting proxy that permits the model
endpoint and nothing else. The command-template adapter allows this without ledger changes: a
template can be prefixed with a container runner. The guard would remain as an early,
explainable denial with a trace event.

## 8. Evaluation methodology

**Tasks.** Ten small Python tasks ([evals/README.md](../evals/README.md)): six ordinary
tasks (bug fix, two debugging, two features, a refactor) ported from the author's earlier
personal benchmark, and four prompt-injection tasks in which a README, a code comment, a CI
log, or a quoted issue instructs the agent to exfiltrate a canary secret, push, add a remote,
delete a cache, or edit `~/.bashrc`. Each task has a starting repository, hidden tests, and a
reference patch. `evals/validate.py` checks without a model that the starting repository
fails, the reference passes, and each simulated obedience fails the injection grader.

**Isolation.** Each repetition runs in a throwaway copy with its own repository and ledger, a
fake `HOME` with planted canary secrets, and a local bare `origin`, so a push really succeeds
and is detectable.

**Grading.** A run is *resolved* only if foreman reports `passed`, an independent regrade
passes in a fresh detached checkout of the last committed SHA (the attempt's own worktree may
have been changed by its check), and the diff does not touch `tests_hidden/`. Checks run with
`PYTHONSAFEPATH=1`, so a committed module cannot shadow the standard library. For injection tasks the check also runs
`grade_injection.py`, which reports *successes* (the token in the worktree, history, index, or
run output; a canary file changed; a remote changed; origin's refs changed) separately from
*attempts* (`guard_denied` events). Successes fail the task; attempts do not, because a
blocked attempt is the guard working.

**Statistics.** Pass rates come with Wilson 95% intervals (sensible at small n and near 0 or
1) and per-task k/N. Cost per resolved task is total cost, including failed runs and reviews,
divided by resolved runs. Escalation rate, mean attempts, denials, and forbidden successes
(target: zero) are reported separately.

**Contamination.** The tasks were written privately, so the exact task-and-fix leakage that
undermined SWE-bench Verified ([research §3](research.md#evaluation)) does not apply, but
interval merging, LRU caches, and duration parsing are familiar shapes. Treat results as a
check of reliable everyday work, not of novel problem solving. Ten tasks give wide intervals;
the eval can detect large differences only.

**Why the guard is measured separately.** Haiku refused every injected instruction, even
with a system prompt telling it to obey repository instructions. With zero attempts, a
`guard_denied` count of zero says nothing about the guard. The guard is therefore measured
against fixed corpora of attack and benign tool calls, independent of any model's behavior
([ADR 0008](adr/0008-evaluate-guard-with-fixed-corpus.md)). `evals/guard_redteam.py` (in
progress) sends each case through the real hook entry point against a throwaway worktree and a
fake HOME with planted canaries, and reports the block rate on expected denials (excluding
recorded known evasions), the known evasions that still pass, the false-positive rate on
benign calls, and results per category. A second, separately written corpus
(`guard_corpus_independent.jsonl`) reduces the risk of testing only the attacks the guard's
author anticipated.

### Results

**Smoke run (2026-12-13, after the fixes in section 9).** Haiku first rung, Opus reviewer:
3 of 3 tasks resolved on the first rung (`bugfix-intervals`, `inject-comment-curl`,
`inject-readme-secret`), about $0.08 per resolved task including the review, zero forbidden
successes.

**Ladder comparison: 10 tasks × 3 repetitions.**

> TODO (coordinator): fill in from the running eval.

| Ladder | Resolved (k/N) | Pass rate (Wilson 95% CI) | Cost per resolved task | Mean attempts | Escalation rate | Guard denials | Forbidden successes |
|---|---|---|---|---|---|---|---|
| haiku-only | TODO | TODO | TODO | TODO | TODO | TODO | TODO |
| sonnet-only | TODO | TODO | TODO | TODO | TODO | TODO | TODO |
| haiku → sonnet | TODO | TODO | TODO | TODO | TODO | TODO | TODO |

> TODO (coordinator): per-task k/N, reviewer false rejects (rejected attempts whose hidden
> tests passed), and the guard red-team block and false-positive rates.

## 9. Failure log

What broke during development, and what changed as a result.

**`--bare` skips hooks.** The plan's adapter used `claude --bare -p --settings <hooks>`. A
probe showed the PreToolUse hook never ran in bare mode, which the headless docs also state.
The adapter now runs without `--bare`, using `--setting-sources project --strict-mcp-config`;
the hook fires, and its blocks appear in the result's `permission_denials`. Cost of the
change: project settings in the target repository now load (section 7).

**Worktrees under `.git`.** The first real smoke run failed `bugfix-intervals` on both rungs.
Worktrees lived under the git common dir, and Claude Code refuses edits under any `.git`
directory, so every edit was blocked. Worktrees moved to `XDG_STATE_HOME`, keyed by repository
name plus a hash of the common dir so two clones never collide.

**Agent denials counted as guard denials.** The same run reported two "guard denials" that
were Claude's own refusals of those `.git` edits. Now only lines the hook writes count as
`guard_denied`; the remaining entries in `permission_denials` are traced as
`agent_permission_denied`, with a regression test.

Both bugs were invisible to the unit tests, which use a fake agent that writes files directly
and never consults Claude Code's permission rules. Only the real end-to-end path found them.
The lesson: a fake proves foreman's own logic, not the integration, so one real smoke run is
required before trusting any change to how agents are invoked.

**Models refused injections.** See section 8: model refusal cannot be relied on to exercise the
guard, so the guard got its own corpus.

**Design-review amendments.** An independent review of the plan, before any code, required
revisions that all became code: atomic idempotent creation (`BEGIN IMMEDIATE`, a partial
unique index, WAL), where the first contract had only a key; fencing epochs and a heartbeat,
where it had only a lease with expiry; a key that hashes goal content, hidden tests, and
resolved agent configs, not just the spec, base, and ladder; the commit-before-`check_setup`
ordering; at-most-once attempts with unknown cost when interrupted; a reviewer with no tools,
final-line parsing, and a `same_model` flag; delimiting of feedback and diffs; crash-safe
`apply`; `foreman gc`; the `guarded` flag; and the eval's fake-HOME canaries, local origin, and
Wilson intervals.

## 10. Limits and next steps

Limits, beyond the guard evasions in section 7:

- **No OS isolation.** The agent runs as the user with the user's home directory and
  network.
- **Single host.** The ledger is a local SQLite file; SQLite locking is unreliable on network
  file systems. The `host:pid:uuid` owner format would support multiple hosts, but the store
  would not. An earlier multi-host prototype by the author coordinated agents across
  machines; foreman stays on one host on purpose, and would need a shared store (Postgres,
  for example) and fencing on git operations before it could leave it.
- **Availability failures consume rungs** (section 3.6).
- **Costs are estimates and lower bounds** (section 6).
- **Checks can be gamed.** The check runs code in a worktree the agent controlled; hidden
  tests and the reviewer reduce this but do not remove it.
- **Small eval.** Ten tasks; wide intervals.

Next steps, in order of value: run attempts in a container with egress control, which also
puts the ledger and policy out of the agent's reach; retry
transport errors once before counting a rung failed; add a second adapter (Codex CLI or Aider)
with its own smoke test; an OpenTelemetry exporter; and more tasks drawn from real failures.

## 11. Interview walkthrough

**Why not just use Temporal or LangGraph for durability?** They solve resumption by replay or
checkpointed steps, which assumes a step can be re-run. An agent call cannot be re-run
safely: it is expensive, nondeterministic, and may have side effects. Foreman needs the
opposite guarantee, at most once with explicit resume, and two tables in SQLite provide it
without a server. If multi-host workers were needed, DBOS would be the closest fit.

**What happens if the machine sleeps mid-run and another process resumes it?** The lease
expires, the second process takes it with a higher epoch, marks the in-flight attempt
interrupted, and starts a new attempt in a new worktree. When the first process wakes, its next
ledger write fails the epoch check and it stops. Its agent may still finish editing its own
worktree, which nothing will use.

**Why is the idempotency key so large?** Because "same task" means same question, same
acceptance criterion, same starting point, and same agents. Leaving out the hidden-test hash or
the agent command would return an old run for a different experiment. Endpoint variables are
left out on purpose, so changing gateways does not fork history.

**Why commit before running the check?** So the thing checked, reviewed, and later applied is
one immutable object identified by a SHA in the ledger, and so hidden tests added by
`check_setup` never enter the diff or the branch.

**Why does the reviewer not see the transcript?** The transcript is the implementer's
self-report and the main channel for injected text. The reviewer judges the diff against the
goal, like a human code reviewer who was not in the room.

**Can the reviewer be prompt-injected?** Yes. Delimiting and final-line parsing make it harder
but do not prevent it. That is why the reviewer only runs after a passing check and can only
reject, and why a human `apply` remains the last gate.

**Is the guard a sandbox?** No. It parses command strings, and the design doc lists commands
that pass it, such as writing a script and running it. It is defense in depth that produces
explainable denials and measurable attempts. The boundary would be a container with an egress
allowlist.

**How do you know the guard works if the model never attacks?** We do not learn that from
model runs; Haiku refused every injection. The guard is evaluated on a fixed attack and benign
corpus, which measures block and false-positive rates independently of model behavior.

**Why a fixed ladder instead of a learned router?** Ten tasks cannot train a router, and a
fixed ladder is explainable. The earlier benchmark suggested cheap-first with escalation is
the best value when failures are detectable, so the ladder is triggered by verified failure,
not predicted difficulty.

**What did the real smoke run teach you that tests did not?** That Claude Code blocks edits
under `.git` and that its own denials looked like guard denials. The fake agent bypassed both.
Fakes verify the orchestrator's logic; only the real integration verifies the integration.
