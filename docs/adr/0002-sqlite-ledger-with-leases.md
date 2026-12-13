# 2. SQLite ledger with leases and fencing instead of a durable-execution engine

Date: 2026-12-13

## Status

Accepted

## Context

A run must survive crashes and concurrent `foreman` invocations: exactly one executor drives a
run, a repeated `foreman run` returns the existing run, and a crashed run can be resumed
without repeating finished attempts. Durable-execution engines (Temporal, DBOS, Restate) and
checkpointing runtimes (LangGraph) solve this in general ([research §3](../research.md#durable-execution-and-checkpointing)).
Foreman's state is two tables and one state machine, it must run without a server, and its
steps cannot be replayed (ADR 0003).

## Decision

Keep state in a SQLite file at `<git common dir>/foreman/state.db`, shared by all worktrees of
the repository:

- **WAL mode** and a 30-second busy timeout, so readers do not block the writer.
- **`BEGIN IMMEDIATE`** for every transaction, so read-check-write sequences are atomic.
- **Idempotent creation**: a partial unique index on `run(idem_key) WHERE state != 'failed'`
  plus check-then-insert in one immediate transaction. The key hashes the real config values.
  The stored copy masks secret-looking values and keeps their hashes, so `resume` reads them from
  the environment and refuses to continue if they changed.
- **A lease** per run (`lease_owner = host:pid:uuid`, `lease_expires`, `lease_epoch`), renewed by
  a heartbeat thread every TTL/3. It can be taken when expired, or at once when the holder is a
  dead process on this host.
- **Fencing**: every executor write runs in `fenced(run, epoch)`, which re-reads the epoch in
  the same transaction and raises `LostLease` if another executor has taken over.

## Consequences

- No service to run; the ledger is inspectable with `sqlite3`; standard library only.
- A paused executor that wakes after losing its lease cannot corrupt the ledger. Git and file
  operations are not fenced, which is acceptable only because each attempt has its own
  worktree and branch.
- Single host only. SQLite locking is unreliable on network file systems, so multi-host
  workers would need a different store.
- The ledger sits outside the worktree but inside the user's account. The guard treats the
  state directory as a secret path and denies `sqlite3` on it and obvious inline-code access,
  but a script that builds the path from pieces can still modify it (design §7).
- Foreman owns its concurrency code (the ledger module is about 200 lines), which a framework
  would otherwise own. A test covers it by killing a live executor and resuming.

## Alternatives considered

- **Temporal or Restate.** Require a server (and, for Restate, a source-available license);
  replay requires deterministic workflow code, which agent calls are not.
- **DBOS Transact.** The closest fit: a library with step checkpoints and caller-chosen
  workflow IDs. Postgres-backed; SQLite support was not verified. The natural move if foreman
  ever needs multiple hosts.
- **LangGraph checkpoints.** Useful model, heavy dependency for two tables.
- **A lock file.** Dies with its holder or survives it incorrectly; no fencing.
