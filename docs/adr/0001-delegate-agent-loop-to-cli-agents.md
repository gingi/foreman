# 1. Delegate the agent loop to existing CLI agents through command templates

Date: 2026-12-13

## Status

Accepted

## Context

Foreman needs an agent that can read a repository, edit files, and run tests. Writing that
loop (tool definitions, context management, editing, model calls) is the bulk of every
agent framework, and mature CLIs already do it: Claude Code, Codex CLI, Aider, Goose, and
mini-swe-agent ([research §3](../research.md#agent-clis-and-sdks-the-loop-foreman-does-not-write)).
A roughly 100-line loop scores competitively on SWE-bench Verified, so the loop is not where
foreman can add value. What these CLIs lack is verification, escalation, durable run state,
and an approval gate around them.

Foreman must also keep working after model names, vendors, and gateways change, and the core
must be standard-library Python.

## Decision

Foreman does not implement an agent loop. Each agent is a command template in `foreman.toml`:

```toml
[agents.claude-haiku]
cmd = ["claude", "-p", "{prompt}", "--model", "haiku", "--output-format", "json", ...,
       "--settings", "{guard_settings}"]
parse = "claude-json"
env_passthrough = ["ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"]
```

Placeholders (`{prompt}`, `{prompt_file}`, `{worktree}`, `{guard_settings}`, `{foreman}`) are
substituted in one pass, so substituted text is never re-expanded. The command runs with the
attempt's worktree as its working directory, in its own process group, with a timeout.
`parse = "claude-json"` extracts cost, tokens, turns, and permission denials; `parse = "none"`
treats stdout as the answer. Endpoint variables are forwarded by name and never recorded.

## Consequences

- Any CLI agent can be an implementer or reviewer with no code change; a test uses a Python
  script as a fake agent.
- Foreman inherits each CLI's behavior, including its flag drift and its own permission
  system. Both bit during development: `--bare` silently disables hooks, and Claude Code
  refuses edits under `.git` ([design §9](../design.md#9-failure-log)). Each adapter needs a
  real smoke run, not only fake-agent tests.
- Cost and token accounting depend on what the CLI reports; agents with `parse = "none"`
  report no cost.
- The guard can only be enforced where the CLI offers a hook. Other adapters run unguarded
  and are recorded as such.
- A later version can wrap the template with a container runner, or add an Agent Client
  Protocol adapter, without changing the ledger.

## Alternatives considered

- **Write a minimal loop over a model API.** Full control and uniform accounting, but
  duplicates mature work, ties foreman to an API shape, and makes foreman's results about its
  loop rather than its verification.
- **Claude Agent SDK or OpenAI Agents SDK.** The same loop as a library; adds a dependency and
  a vendor tie, and the SDK overview itself suggests the CLI as a subprocess for other hosts.
- **Agent Client Protocol (ACP) now.** Likely the long-term interface, but command templates
  are enough for one-shot runs today and do not preclude it.
