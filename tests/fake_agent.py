#!/usr/bin/env python3
"""A stand-in coding agent for tests: ``fake_agent.py <prompt_file> <mode>``.

Implementer modes edit calc.py in the current directory (the attempt's worktree):
  good       fix add() correctly
  wrong      "fix" it incorrectly, so the check fails
  crash      exit 3 without changing anything
  hang-once  the first time, record its pid in $FAKE_HANG_MARKER and sleep; afterwards act as "good"
Reviewer modes print a verdict: approve, reject.

Every invocation appends its mode to $FAKE_AGENT_LOG, so tests can count runs.
"""
import os
import sys
import time
from pathlib import Path

prompt_file, mode = sys.argv[1], sys.argv[2]
if os.environ.get("FAKE_AGENT_LOG"):
    with open(os.environ["FAKE_AGENT_LOG"], "a") as log:
        log.write(mode + "\n")

if mode == "hang-once":
    marker = Path(os.environ["FAKE_HANG_MARKER"])
    if not marker.exists():
        marker.write_text(str(os.getpid()))
        time.sleep(120)
    mode = "good"

if mode == "good":
    Path("calc.py").write_text("def add(a, b):\n    return a + b\n")
elif mode == "wrong":
    Path("calc.py").write_text("def add(a, b):\n    return a * b\n")
elif mode == "crash":
    print("fake agent crashed", file=sys.stderr)
    sys.exit(3)
elif mode == "approve":
    print("The change fixes add().\nVERDICT: APPROVE")
elif mode == "reject":
    print("VERDICT: REJECT: the fix hard-codes the expected result")
else:
    sys.exit(f"unknown mode {mode}")
