"""SQLite run ledger: runs, attempts, and the fenced execution lease."""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import time
import uuid
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS run (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    idem_key TEXT NOT NULL,
    base_sha TEXT NOT NULL,
    state TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    lease_owner TEXT,
    lease_expires REAL,
    lease_epoch INTEGER NOT NULL DEFAULT 0,
    spec_json TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS run_idem ON run(idem_key) WHERE state != 'failed';
CREATE TABLE IF NOT EXISTS attempt (
    run_id TEXT NOT NULL REFERENCES run(id),
    n INTEGER NOT NULL,
    agent TEXT NOT NULL,
    state TEXT NOT NULL,
    worktree TEXT,
    branch TEXT,
    commit_sha TEXT,
    guarded INTEGER,
    started_at REAL,
    ended_at REAL,
    cost_usd REAL,
    tokens_in INTEGER,
    tokens_out INTEGER,
    turns INTEGER,
    check_rc INTEGER,
    review_verdict TEXT,
    review_notes TEXT,
    guard_denials INTEGER,
    permission_denials INTEGER,
    failure TEXT,
    PRIMARY KEY (run_id, n)
);
CREATE TABLE IF NOT EXISTS plan (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    base_sha TEXT NOT NULL,
    state TEXT NOT NULL,
    planner TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    cost_usd REAL,
    tokens_in INTEGER,
    tokens_out INTEGER,
    wall_s REAL,
    steps_json TEXT,
    run_ids_json TEXT NOT NULL DEFAULT '[]',
    final_commit TEXT,
    final_check_rc INTEGER,
    failure TEXT,
    spec_json TEXT NOT NULL
);
"""

ACTIVE_ATTEMPT_STATES = ("running", "checking", "reviewing")


class LeaseHeld(Exception):
    def __init__(self, run_id: str, owner: str, expires: float):
        super().__init__(f"run {run_id} is being executed by {owner} (lease expires in {max(0, expires - time.time()):.0f}s)")


class LostLease(Exception):
    """Another executor took over this run; the caller must stop writing."""


def new_owner() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


def _owner_is_dead(owner: str) -> bool:
    """True if ``owner`` is a process on this host that no longer exists."""
    host, _, rest = owner.partition(":")
    pid = rest.partition(":")[0]
    if host != socket.gethostname() or not pid.isdigit():
        return False
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


class Ledger:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn:
            conn.executescript(SCHEMA)
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(attempt)")}
            if "review_notes" not in columns:  # ledgers created before APPROVE_WITH_NOTES
                try:
                    conn.execute("ALTER TABLE attempt ADD COLUMN review_notes TEXT")
                except sqlite3.OperationalError as exc:  # another process added it first
                    if "duplicate column" not in str(exc):
                        raise

    def _connect(self) -> sqlite3.Connection:
        # A connection per operation keeps the ledger safe to use from the heartbeat thread.
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    @contextmanager
    def fenced(self, run_id: str, epoch: int) -> Iterator[sqlite3.Connection]:
        """A write transaction that only commits while ``epoch`` still holds the lease."""
        with self._tx() as conn:
            row = conn.execute("SELECT lease_epoch FROM run WHERE id=?", (run_id,)).fetchone()
            if row is None or row["lease_epoch"] != epoch:
                raise LostLease(f"lost the lease on run {run_id}")
            yield conn

    # -- runs -----------------------------------------------------------------

    def create_run(self, run_id: str, task_id: str, idem_key: str, base_sha: str,
                   spec: dict[str, Any]) -> tuple[sqlite3.Row, bool]:
        """Insert a pending run unless a non-failed run has the same key. Returns (run, created)."""
        now = time.time()
        with self._tx() as conn:
            existing = conn.execute("SELECT * FROM run WHERE idem_key=? AND state != 'failed'", (idem_key,)).fetchone()
            if existing is not None:
                return existing, False
            conn.execute(
                "INSERT INTO run (id, task_id, idem_key, base_sha, state, created_at, updated_at, spec_json)"
                " VALUES (?, ?, ?, ?, 'pending', ?, ?, ?)",
                (run_id, task_id, idem_key, base_sha, now, now, json.dumps(spec)),
            )
            return conn.execute("SELECT * FROM run WHERE id=?", (run_id,)).fetchone(), True

    def run(self, run_id: str) -> sqlite3.Row | None:
        with closing(self._connect()) as conn:
            return conn.execute("SELECT * FROM run WHERE id=?", (run_id,)).fetchone()

    def runs(self) -> list[sqlite3.Row]:
        with closing(self._connect()) as conn:
            return conn.execute("SELECT * FROM run ORDER BY created_at").fetchall()

    def attempts(self, run_id: str) -> list[sqlite3.Row]:
        with closing(self._connect()) as conn:
            return conn.execute("SELECT * FROM attempt WHERE run_id=? ORDER BY n", (run_id,)).fetchall()

    def update_run(self, run_id: str, epoch: int, **fields: Any) -> None:
        fields["updated_at"] = time.time()
        with self.fenced(run_id, epoch) as conn:
            _update(conn, "run", "id=?", (run_id,), fields)

    def mark_applied(self, run_id: str) -> None:
        """The human approval gate; not fenced because a passed run has no executor."""
        with self._tx() as conn:
            conn.execute("UPDATE run SET state='applied', updated_at=? WHERE id=? AND state='passed'", (time.time(), run_id))

    # -- plans --------------------------------------------------------------
    # A plan is executed by one process at a time; its writes are not fenced. Each step is a run
    # with its own lease.

    def create_plan(self, plan_id: str, task_id: str, base_sha: str, planner: str, spec: dict[str, Any]) -> None:
        now = time.time()
        with self._tx() as conn:
            conn.execute("INSERT INTO plan (id, task_id, base_sha, state, planner, created_at, updated_at, spec_json)"
                         " VALUES (?, ?, ?, 'pending', ?, ?, ?, ?)",
                         (plan_id, task_id, base_sha, planner, now, now, json.dumps(spec)))

    def plan(self, plan_id: str) -> sqlite3.Row | None:
        with closing(self._connect()) as conn:
            return conn.execute("SELECT * FROM plan WHERE id=?", (plan_id,)).fetchone()

    def update_plan(self, plan_id: str, **fields: Any) -> None:
        fields["updated_at"] = time.time()
        with self._tx() as conn:
            _update(conn, "plan", "id=?", (plan_id,), fields)

    # -- attempts -------------------------------------------------------------

    def insert_attempt(self, run_id: str, epoch: int, **fields: Any) -> None:
        with self.fenced(run_id, epoch) as conn:
            cols = ", ".join(["run_id", *fields])
            marks = ", ".join("?" * (len(fields) + 1))
            conn.execute(f"INSERT INTO attempt ({cols}) VALUES ({marks})", (run_id, *fields.values()))

    def update_attempt(self, run_id: str, epoch: int, n: int, **fields: Any) -> None:
        with self.fenced(run_id, epoch) as conn:
            _update(conn, "attempt", "run_id=? AND n=?", (run_id, n), fields)

    # -- lease ----------------------------------------------------------------

    def acquire(self, run_id: str, owner: str, ttl_s: float) -> int:
        """Take the execution lease; returns the new fencing epoch or raises LeaseHeld."""
        with self._tx() as conn:
            row = conn.execute("SELECT lease_owner, lease_expires, lease_epoch FROM run WHERE id=?", (run_id,)).fetchone()
            if row is None:
                raise KeyError(run_id)
            holder, expires = row["lease_owner"], row["lease_expires"] or 0
            if holder and holder != owner and expires > time.time() and not _owner_is_dead(holder):
                raise LeaseHeld(run_id, holder, expires)
            epoch = row["lease_epoch"] + 1
            conn.execute("UPDATE run SET lease_owner=?, lease_expires=?, lease_epoch=? WHERE id=?",
                         (owner, time.time() + ttl_s, epoch, run_id))
            return epoch

    def heartbeat(self, run_id: str, epoch: int, ttl_s: float) -> bool:
        with self._tx() as conn:
            cur = conn.execute("UPDATE run SET lease_expires=? WHERE id=? AND lease_epoch=?",
                               (time.time() + ttl_s, run_id, epoch))
            return cur.rowcount == 1

    def release(self, run_id: str, epoch: int) -> None:
        with self._tx() as conn:
            conn.execute("UPDATE run SET lease_owner=NULL, lease_expires=NULL WHERE id=? AND lease_epoch=?", (run_id, epoch))


def _update(conn: sqlite3.Connection, table: str, where: str, args: tuple[Any, ...], fields: dict[str, Any]) -> None:
    sets = ", ".join(f"{name}=?" for name in fields)
    conn.execute(f"UPDATE {table} SET {sets} WHERE {where}", (*fields.values(), *args))
