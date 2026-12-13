"""Append-only JSONL trace, shared with the guard hook process."""

from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any


def append(path: Path, run: str, attempt: int | None, event: str, **fields: Any) -> None:
    """Append one event. One O_APPEND write per line keeps concurrent writers intact."""
    record = {"ts": round(time.time(), 3), "run": run, "attempt": attempt, "event": event, **fields}
    line = (json.dumps(record, default=str) + "\n").encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)


def read(path: Path) -> list[dict[str, Any]]:
    """All events in file order. Events written by the guard hook may carry an ISO
    timestamp and no attempt; those are normalized to epoch seconds and attributed to
    the most recently started attempt."""
    if not path.exists():
        return []
    events: list[dict[str, Any]] = []
    attempt = None
    for line in path.read_text().splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue  # a torn line from a killed writer; skip it
        if isinstance(event.get("ts"), str):
            try:
                event["ts"] = datetime.fromisoformat(event["ts"]).timestamp()
            except ValueError:
                event["ts"] = 0.0
        if event.get("event") == "attempt_started":
            attempt = event.get("attempt")
        event.setdefault("attempt", attempt)
        events.append(event)
    return events
