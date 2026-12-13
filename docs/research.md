# Foreman: prior art and build-versus-reuse research

Date: 2026-12-13. Sources were fetched on this date; versions and licenses change, so recheck
the linked pages before relying on a specific fact. "Not verified" marks claims I could not
confirm from a primary source.

## 1. Problem framing

Foreman is a small distributed system whose workers are nondeterministic and partly
untrusted. Several agent processes may run at once against one repository, so each attempt
needs its own working tree and branch (concurrency and contention), and exactly one process
may drive a run at a time (a lease with expiry, not a lock that dies with its holder). A
repeated `foreman run` of the same task must return the existing run instead of paying for a
second one (idempotency key). The ledger must stay consistent across crashes: an agent call
is an expensive, non-repeatable side effect, so a crashed attempt is recorded as
`interrupted` and never silently replayed (at-most-once per attempt, explicit resume). One
attempt's failure, timeout, or hostile output must not corrupt other attempts or the user's
checkout (failure isolation). Finally, the agent acts with the user's credentials on a
machine with secrets and network access, so permissions are enforced outside the model by a
guard and a human `apply` gate, not by asking the model to behave.

## 2. Landscape

| Tool | Category | License | Reuse decision | Reason |
|---|---|---|---|---|
| Claude Code (`claude -p`, hooks, subagents) | Agent CLI | Proprietary (not verified for the CLI) | **Use as adapter** | Mature loop, JSON cost output, PreToolUse hook for the guard |
| Claude Agent SDK | Agent library | Anthropic Commercial Terms | Not now | Same loop as the CLI, but ties foreman to one vendor and a Python dependency |
| OpenAI Codex CLI (`codex exec`) | Agent CLI | Apache-2.0 | **Use as adapter** | JSONL events, OS sandbox, non-interactive mode |
| Aider | Agent CLI | Apache-2.0 | **Use as adapter** | `--message` one-shot mode; must disable auto-commit interplay carefully |
| Goose | Agent CLI/desktop | Apache-2.0 | Adapter possible | `goose run -t` headless mode; ACP backend |
| OpenHands Software Agent SDK and Agent Server | Agent library/server | MIT | Not now; revisit for containers | Good workspace and confirmation-policy ideas; a server is outside scope |
| OpenHands CLI | Agent CLI | MIT (repo-level) | No | Docs say it is no longer actively maintained |
| mini-swe-agent | Minimal agent | MIT | Adapter possible; borrow ideas | ~100-line bash-only loop, any model; good reference design |
| SWE-agent | Agent | MIT | No | Maintainers recommend mini-swe-agent instead |
| OpenAI Agents SDK | Agent framework | MIT | No | Framework for building loops; foreman does not build loops |
| LangGraph | Graph runtime with checkpoints | MIT | No; borrow ideas | Checkpointing model is useful; dependency weight is not |
| Temporal | Durable execution server | MIT | No | Requires a server; foreman's state machine is small |
| DBOS Transact (Python) | Durable execution library | MIT | No; closest fit if needed | Library-only, Postgres-backed, workflow ID as idempotency key |
| Restate | Durable execution server | BSL 1.1 | No | Server plus non-open-source license |
| git worktrees | Isolation | GPL-2.0 (not verified) | **Use now** | Per-attempt tree and branch with a shared object store |
| Docker / Docker Sandboxes, devcontainers, gVisor, E2B | Container/VM sandboxes | Various (gVisor, E2B: Apache-2.0) | Later | Needed for real network and filesystem isolation; not stdlib |
| OpenTelemetry GenAI conventions | Trace schema | Apache-2.0 (spec repo, not verified) | Map to later | Status "Development"; keep JSONL field names mappable |
| Langfuse | LLM observability | MIT except `ee` folders | Optional sink | Accepts OTLP; no need to depend on it |
| LiteLLM, OpenRouter, Vercel AI Gateway | Model gateways | LiteLLM MIT except enterprise dir; others hosted | **Delegate** | Agents reach models through whatever gateway the user configures |
| FrugalGPT, RouteLLM | Cascade/routing research | Papers | Borrow ideas | Justify a cheap-first ladder with an external verifier |
| CaMeL, design-patterns paper, OWASP LLM01/LLM06, lethal trifecta | Injection defense | Papers/guidance | Borrow ideas | Guard outside the model, minimal privilege, human gate |
| SWE-bench Verified, Anthropic eval guidance | Evaluation | Benchmark/guidance | Borrow method only | Own small task suite; graded by outcomes |

## 3. Key ideas by category

### Agent CLIs and SDKs (the loop foreman does not write)

**Claude Code.** `claude -p` runs non-interactively, exits non-zero on failure, and with
`--output-format json` reports `total_cost_usd`, `session_id`, and usage
([headless docs](https://code.claude.com/docs/en/headless)). A PreToolUse hook receives
`tool_name` and `tool_input` as JSON on stdin; exit code 2 blocks the call and stays blocked
even if JSON output says `allow`, while other non-zero exit codes are non-blocking errors
([hooks docs](https://code.claude.com/docs/en/hooks)). This is the right mechanism for
foreman's guard, but see Risk 1: the same headless page states that hooks do not run in
`--bare` mode, including hooks passed with `--settings`. Since v2.1.302, `claude -p` starts in
Manual mode unless a mode is set; `acceptEdits` approves file writes but other shell commands
still need an `--allowedTools` entry ([headless docs](https://code.claude.com/docs/en/headless)).
The Agent SDK is the same loop as a library under Anthropic's Commercial Terms; its overview
suggests running the CLI as a subprocess from other languages, as foreman does
([SDK overview](https://code.claude.com/docs/en/agent-sdk/overview)).

**Codex CLI** (Apache-2.0, [repo](https://github.com/openai/codex)). `codex exec` defaults to a
read-only sandbox, `--sandbox workspace-write` permits edits, `--json` emits a JSONL event
stream, and `-o` writes the final message to a file; `--full-auto` is no longer supported
([non-interactive docs](https://learn.chatgpt.com/docs/non-interactive-mode)). Its sandbox uses
Seatbelt on macOS and bubblewrap on Linux and covers child processes such as `git` and test
runners ([sandboxing docs](https://learn.chatgpt.com/docs/sandboxing)). An OS sandbox per agent process is stronger than a tool-call guard because it also covers
commands the guard cannot parse.

**Aider** (Apache-2.0, [repo](https://github.com/Aider-AI/aider)). `--message` runs one
instruction and exits; `--yes` auto-confirms; auto-commits default to on; the Python scripting
API "is not officially supported" ([scripting docs](https://aider.chat/docs/scripting.html)).
Foreman should call the CLI and pass `--no-auto-commits` or accept commits on the attempt branch.

**Goose** (Apache-2.0, part of the Linux Foundation's Agentic AI Foundation,
[repo](https://github.com/block/goose)). Headless `goose run -t "..."` or `--recipe`, with
`GOOSE_MAX_TURNS` to bound runaway runs ([headless docs](https://goose-docs.ai/docs/tutorials/headless-goose)).

**OpenHands** (MIT, [repo](https://github.com/All-Hands-AI/OpenHands)). The Software Agent SDK
owns agents, tools, conversations, workspaces, and a REST/WebSocket Agent Server, and can run
agents locally or in Docker/Kubernetes workspaces
([SDK repo](https://github.com/OpenHands/software-agent-sdk)). Worth borrowing: a confirmation policy (`AlwaysConfirm`, `NeverConfirm`, `ConfirmRisky`)
kept separate from a risk analyzer, with deterministic regex analyzers available; the guide
also notes `execute_tool()` bypasses both, a reminder that a guard must sit on every path
([security guide](https://docs.openhands.dev/sdk/guides/security)).
The OpenHands CLI "is no longer actively maintained" in favor of Agent Canvas
([CLI quick start](https://docs.openhands.dev/openhands/usage/cli/quick-start)), so foreman
should not build an adapter around it.

**Agent Client Protocol (ACP).** A JSON-RPC-over-stdio protocol between editors and coding
agents, modeled on LSP ([ACP intro](https://agentclientprotocol.com/overview/introduction)).
OpenHands Agent Canvas drives Claude Code, Codex, Gemini CLI, and others through ACP
([OpenHands repo](https://github.com/All-Hands-AI/OpenHands)), and Goose exposes `goose acp`
([Goose repo](https://github.com/block/goose)). ACP is the likely successor to per-agent
command templates; foreman's adapter interface should not preclude an ACP adapter.

**mini-swe-agent** (MIT) is about 100 lines, uses only bash with stateless `subprocess.run`
actions, and claims over 74% on SWE-bench Verified
([repo](https://github.com/SWE-agent/mini-swe-agent)). SWE-agent's maintainers now recommend
mini-swe-agent instead ([repo](https://github.com/SWE-agent/SWE-agent)). Lesson: a simple loop is competitive, so foreman's value is around the loop, not inside it.

**OpenAI Agents SDK** (MIT) is a framework for writing loops (agents, handoffs, guardrails,
sessions, tracing) ([repo](https://github.com/openai/openai-agents-python)); foreman writes none.

### Durable execution and checkpointing

**Temporal** (MIT server, [repo](https://github.com/temporalio/temporal)) replays a workflow's
event history to resume after failure, which requires deterministic workflow code
([workflow execution](https://docs.temporal.io/workflow-execution)). Activities may run more
than once and should use idempotency keys such as run ID plus activity ID
([activity definition](https://docs.temporal.io/activity-definition)). **DBOS Transact**
(MIT) is a library, not a server: it checkpoints workflow steps in Postgres, resumes from the
last completed step, and uses a caller-chosen workflow ID as an idempotency key
([repo](https://github.com/dbos-inc/dbos-transact-py)); SQLite support is not verified.
**Restate** is a durable-execution server under BSL 1.1, converting to Apache-2.0 four years
after each release ([license](https://github.com/restatedev/restate/blob/main/LICENSE)).
**LangGraph** (MIT, [repo](https://github.com/langchain-ai/langgraph)) persists per-thread
checkpoints, with SQLite for development and Postgres for production, and supports time travel
and fault tolerance ([persistence docs](https://docs.langchain.com/oss/python/langgraph/persistence)).

Foreman borrows caller-chosen idempotency keys and a checkpoint per expensive side effect, so
a resumed run never repeats a completed agent call. It rejects replay: an agent call is neither
deterministic nor cheap, so an in-flight attempt becomes `interrupted` and `resume` starts a
new one.

### Sandboxing

**Git worktrees** share the object store and `refs/` with the main repository while keeping
`HEAD` and the index per worktree, and git refuses to check out one branch in two worktrees
unless forced ([git-worktree](https://git-scm.com/docs/git-worktree)). That isolates files and branches cheaply, but not the network, home directory, or processes. Stronger options, roughly in order of weight: **Docker Sandboxes** run coding
agents in microVMs with network policies ([docs](https://docs.docker.com/ai/sandboxes/));
**devcontainers** standardize the environment definition ([containers.dev](https://containers.dev/));
**gVisor** (Apache-2.0) is a user-space application kernel that runs as the OCI runtime `runsc`
under Docker or Kubernetes ([repo](https://github.com/google/gvisor)); **E2B** (Apache-2.0) runs
one Firecracker microVM per sandbox and can be self-hosted
([infra repo](https://github.com/e2b-dev/infra)). Foreman's adapter contract (a command
template run in a directory) lets a later version prefix the command with a container runner
without changing the ledger.

### Tracing

The OpenTelemetry GenAI conventions now live in a separate repository
([semantic-conventions-genai](https://github.com/open-telemetry/semantic-conventions-genai)).
Agent spans are at "Development" stability; `gen_ai.operation.name` is required, with values
including `invoke_agent` and `invoke_workflow`; `gen_ai.usage.input_tokens` and
`gen_ai.request.model` are recommended; and `gen_ai.conversation.id` must not be invented
([agent spans](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/gen-ai-agent-spans.md)).
**Langfuse** (MIT except `ee` folders) accepts OTLP traces and adds evals and cost dashboards
([repo](https://github.com/langfuse/langfuse)). Foreman should keep its JSONL trace but name
fields so a later exporter is a mechanical mapping: run maps to an `invoke_workflow` span,
an attempt to `invoke_agent`, `tokens_in` to `gen_ai.usage.input_tokens`.

### Routing and gateways

**LiteLLM** (MIT except `litellm/enterprise/`, [license](https://github.com/BerriAI/litellm/blob/main/LICENSE))
is a self-hosted proxy with an OpenAI-compatible API, a `/messages` endpoint, fallbacks, and
spend tracking ([repo](https://github.com/BerriAI/litellm)). **OpenRouter** tries a `models`
list in order on errors and bills the model that served the request
([fallbacks](https://openrouter.ai/docs/guides/routing/model-fallbacks)). **Vercel AI Gateway**
offers OpenAI- and Anthropic-compatible endpoints, provider and model fallbacks, budgets, and
says it adds zero markup ([docs](https://vercel.com/docs/ai-gateway)). Gateways fall back on transport
errors such as downtime or rate limits; foreman escalates on verification failure. The layers
compose: the gateway handles availability, foreman handles quality.

### Model cascades

**FrugalGPT** proposes an LLM cascade and reports matching GPT-4 with up to 98% cost reduction
on its benchmarks ([arXiv:2305.05176](https://arxiv.org/abs/2305.05176)). **RouteLLM** trains
routers on preference data and reports more than 2x cost reduction without quality loss in some
cases ([arXiv:2406.18665](https://arxiv.org/abs/2406.18665)). Both need a signal that a cheap
answer is good enough; foreman uses the check command plus an independent reviewer. It uses a
fixed ladder, not a learned router, because a handful of tasks cannot train one. Whether the
cascade saves money for coding agents is for foreman's eval (cost per resolved task) to show.

### Prompt-injection defense

Simon Willison's **lethal trifecta** is private data, untrusted content, and external
communication in one agent; his advice is to avoid combining all three and to distrust
guardrails that detect "95%" of attacks
([post](https://simonwillison.net/2025/Jun/16/the-lethal-trifecta/)). A coding agent reading a
repository has all three by default. **CaMeL** wraps the model in a system layer that derives
control flow from the trusted query and attaches capabilities to data, completing 77% of
AgentDojo tasks with provable security versus 84% undefended
([arXiv:2503.18813](https://arxiv.org/abs/2503.18813)). **Design Patterns for Securing LLM
Agents against Prompt Injections** names six patterns: Action-Selector, Plan-Then-Execute,
LLM Map-Reduce, Dual LLM, Code-Then-Execute, and Context-Minimization
([arXiv:2506.08837](https://arxiv.org/html/2506.08837)). **OWASP LLM01** says fool-proof
prevention may not exist and lists least privilege, human approval for high-risk actions,
segregating untrusted content, and adversarial testing
([LLM01](https://genai.owasp.org/llmrisk/llm01-prompt-injection/)); **LLM06 Excessive Agency**
adds minimal tools, avoiding open-ended tools like a generic shell, and "complete mediation"
in downstream systems instead of the LLM
([LLM06](https://genai.owasp.org/llmrisk/llm062025-excessive-agency/)).

Foreman applies these partially: a deterministic guard outside the model mediates tool calls
and cuts the trifecta's egress leg; the reviewer sees only goal, diff, and check result, with
the diff delimited as untrusted; `apply` keeps a human on the highest-impact action; and
injection tasks with a canary test all of it. It is not CaMeL, since the agent keeps a general
shell. The defensible claim is defense in depth with measured results, not prevention.

### Evaluation

SWE-bench Verified is 500 human-validated tasks released by OpenAI and the SWE-bench authors in
2024 ([OpenAI](https://openai.com/index/introducing-swe-bench-verified/)). On 2026-02-23 OpenAI
stopped reporting it, citing flawed tests in at least 59.4% of audited problems and training
contamination, and recommended SWE-bench Pro
([OpenAI](https://openai.com/index/why-we-no-longer-evaluate-swe-bench-verified/)). Anthropic's
**Demystifying evals for AI agents** (2026-01-09) recommends grading outcomes rather than
paths, deterministic graders where possible, LLM graders calibrated against humans, running
multiple trials and reporting pass@k or pass^k, starting with 20 to 50 tasks drawn from real
failures, isolating trials, and reading transcripts
([post](https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents)). Foreman's hidden tests are the
outcome grader, `--repeat N` gives trials, and reviewer verdicts should be spot-checked
against hidden-test results.

## 4. Build versus reuse, by component

| Foreman component | Decision | Delegated to / borrowed from |
|---|---|---|
| Agent loop (tools, context, editing) | **Delegate** | Claude Code, Codex CLI, Aider, Goose, mini-swe-agent via command templates; ACP adapter later |
| Model access, keys, provider failover | **Delegate** | Whatever endpoint the agent CLI uses (LiteLLM, OpenRouter, Vercel AI Gateway, or a vendor API) |
| Isolation | **Reuse git now; containers later** | `git worktree` per attempt; later wrap the command in Docker Sandboxes, gVisor, or a devcontainer |
| Orchestration and escalation ladder | **Build (thin)** | Cascade idea from FrugalGPT/RouteLLM; fixed ladder, verification-gated |
| Run ledger (leases, idempotency, recovery) | **Build** | SQLite in stdlib; idempotency-key and step-checkpoint ideas from DBOS and Temporal; no replay |
| Verification (check, then independent reviewer) | **Build** | Outcome-first grading from Anthropic's eval guidance; reviewer isolation like a Dual LLM pattern |
| Guard | **Build** | Claude Code PreToolUse hook as the enforcement point; deterministic policy like OpenHands' pattern analyzers; OWASP LLM06 least privilege |
| Trace | **Build JSONL; map to OTel later** | Field names chosen to map to GenAI `invoke_workflow`/`invoke_agent` spans; Langfuse as an optional sink |
| Eval harness | **Build (small)** | Own tasks plus injection canaries, not SWE-bench Verified |
| Human approval | **Build** | `foreman apply`, per OWASP LLM01/LLM06 human approval for high-impact actions |

Foreman builds its ledger because it has two tables and one state machine, needs no service,
and wants "interrupted, do not replay," which replay engines are designed to avoid. If it ever
needs multi-host workers, DBOS is the closest fit.

## 5. Open risks

1. **The guard may not run in the planned Claude Code configuration.** The contract's adapter
   passes `--bare` and `--settings {guard_settings}`, but the headless docs state that "Hooks
   still don't run in bare mode when you pass them with `--settings`"
   ([headless docs](https://code.claude.com/docs/en/headless)). Either drop `--bare` (and accept
   that project `.claude/settings.json` hooks and `.mcp.json` servers in the target repo will
   load, which the same page warns about) or enforce policy another way, such as
   `permissions.deny` rules in settings, which bare mode still reads. The eval's injection tasks
   must prove the guard fires; a `guard_denied` count of zero is otherwise ambiguous.
2. **Bash may be denied outright.** With `acceptEdits` and no `--allowedTools "Bash"`, shell
   commands other than read-only ones need approval and are denied in `-p` runs
   ([headless docs](https://code.claude.com/docs/en/headless)), so the agent may not be able to
   run tests. Allowing Bash broadly widens the injection surface, which the guard must cover.
3. **A tool-call guard is bypassable.** It parses command strings; obfuscated commands,
   interpreters (`python -c`), and scripts written to disk then run can evade pattern rules.
   Only an OS or container sandbox with network policy closes this (Codex sandbox, Docker
   Sandboxes, gVisor). Foreman should document this limit rather than claim prevention.
4. **Reviewer injection.** The diff can carry instructions to the reviewer, and delimiting is
   not a guarantee (OWASP LLM01). A reviewer approval must never override a failed check, so an
   injected approval is only as harmful as the check is weak.
5. **Adapter drift.** CLI flags change quickly (Codex removed `--full-auto`; Claude Code changed
   the default permission mode in v2.1.302; OpenHands CLI is unmaintained). Each adapter needs a
   smoke test, and the cost parser must tolerate missing fields.
6. **Cost accounting is estimated.** Claude Code's `total_cost_usd` is a client-side estimate
   ([headless docs](https://code.claude.com/docs/en/headless)); other adapters may report no
   cost. "Cost per resolved task" should state its source per agent.
7. **Lease correctness.** If the heartbeat stops while the agent still runs, another process
   can mark the attempt interrupted and start a second writer; recovery should check whether
   the recorded process is alive.
8. **Small-sample eval.** Ten or so tasks give wide confidence intervals; report counts and
   pass^k, not just percentages.
9. **Not verified:** DBOS SQLite support, the OTel GenAI spec repository's license, and current
   release numbers for Codex CLI, OpenHands, and LangGraph (release pages were empty when fetched).
