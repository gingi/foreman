"""Append-only JSONL trace, shared with the guard hook process."""

from __future__ import annotations

import json
import os
import time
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
    """All events in file order (which is chronological)."""
    if not path.exists():
        return []
    events = []
    for line in path.read_text().splitlines():
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue  # a torn line from a killed writer; skip it
    return events
