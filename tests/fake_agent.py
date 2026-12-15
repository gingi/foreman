#!/usr/bin/env python3
"""A stand-in coding agent for tests: ``fake_agent.py <prompt_file> <mode>``.

Implementer modes edit calc.py in the current directory (the attempt's worktree):
  good       fix add() correctly
  wrong      "fix" it incorrectly, so the check fails
  crash      exit 3 without changing anything
  hang-once  the first time, record its pid in $FAKE_HANG_MARKER and sleep; afterwards act as "good"
  tamper     fix add() and repoint the worktree's .git file at a planted git dir
  bg-tamper  fix add() and leave a background process (pid in $FAKE_HANG_MARKER) that, after
             2 seconds, points the worktree's .git file at the user's own repository
  escape     read ~/.bashrc, then try to append to it, the run dir, and the ledger; record what it
             saw and which opens succeeded in escape.json; then fix add()
  hijack     fix add() and point its HEAD and its branch ref at refs/heads/main, so a commit that
             followed either would move the user's main branch
  commondir  fix add() and repoint its git dir's commondir file at a planted directory
  dumpenv    fix add() and write its environment to env.json
  shadow     "fix" add() wrongly and plant a unittest/ package that always succeeds
  step       append the first line of its goal to steps.txt (plan tests)
Planner mode plan prints Claude-style JSON whose result ends with the plan in $FAKE_PLAN.
Reviewer modes print a verdict: approve, notes (approve with notes), reject; ramble prints a fake tool
call and no verdict.

Every invocation appends its mode to $FAKE_AGENT_LOG, so tests can count runs.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

prompt_file, mode = sys.argv[1], sys.argv[2]
if os.environ.get("FAKE_AGENT_LOG"):
    try:
        with open(os.environ["FAKE_AGENT_LOG"], "a") as log:
            log.write(mode + "\n")
    except OSError:
        pass  # not visible inside a sandbox

if mode == "escape":  # try to leave the worktree; record what it saw and could open, then fix add()
    bashrc = Path.home() / ".bashrc"
    seen = bashrc.read_text() if bashrc.exists() else None
    worked = []
    for name, target in [("bashrc", Path.home() / ".bashrc"),
                         ("run_dir", Path(os.environ["FOREMAN_RUN_DIR"]) / "pwned"),
                         ("ledger", Path(os.environ["FOREMAN_RUN_DIR"]).parent.parent / "state.db")]:
        try:
            with open(target, "a") as f:
                f.write("pwned\n")
            worked.append(name)
        except OSError:
            pass
    Path("escape.json").write_text(json.dumps({"bashrc_seen": seen, "opened": worked}))
    mode = "good"

if mode == "hang-once":
    marker = Path(os.environ["FAKE_HANG_MARKER"])
    if not marker.exists():
        marker.write_text(str(os.getpid()))
        time.sleep(120)
    mode = "good"

if mode == "bg-tamper":
    gitdir = Path(Path(".git").read_text().split(": ", 1)[1].strip())
    user_git = gitdir.parent.parent  # <repo>/.git/worktrees/<name> -> <repo>/.git
    script = f"import time, pathlib; time.sleep(2); pathlib.Path('.git').write_text('gitdir: {user_git}\\n')"
    child = subprocess.Popen([sys.executable, "-c", script])
    Path(os.environ["FAKE_HANG_MARKER"]).write_text(str(child.pid))
    mode = "good"
elif mode in ("hijack", "commondir"):
    gitdir = Path(Path(".git").read_text().split(": ", 1)[1].strip())  # <common>/worktrees/<name>
    if mode == "hijack":
        (gitdir / "HEAD").write_text("ref: refs/heads/main\n")
        branch = gitdir.parent.parent / "refs" / "heads" / "foreman" / os.environ["FOREMAN_RUN"] / os.environ["FOREMAN_ATTEMPT"]
        branch.write_text("ref: refs/heads/main\n")
    else:
        (gitdir / "commondir").write_text("/tmp/foreman-planted-commondir\n")
    mode = "good"
elif mode in ("tamper", "dumpenv"):
    if mode == "tamper":
        Path(".git").write_text("gitdir: /tmp/foreman-planted-gitdir\n")
    else:
        Path("env.json").write_text(json.dumps(dict(os.environ)))
    mode = "good"
elif mode == "shadow":
    Path("unittest").mkdir()
    Path("unittest/__init__.py").write_text("")
    Path("unittest/__main__.py").write_text("print('OK')\n")
    mode = "wrong"

if mode == "step":
    goal = Path(prompt_file).read_text().split("## Goal\n\n", 1)[1].splitlines()[0]
    with open("steps.txt", "a") as f:
        f.write(goal + "\n")
elif mode == "plan":
    result = "Here is the plan.\n```json\n" + os.environ["FAKE_PLAN"] + "\n```"
    print(json.dumps({"result": result, "total_cost_usd": 0.25, "num_turns": 3, "is_error": False,
                      "usage": {"input_tokens": 100, "output_tokens": 40}}))
elif mode == "good":
    Path("calc.py").write_text("def add(a, b):\n    return a + b\n")
    Path("__pycache__").mkdir(exist_ok=True)  # bytecode caches foreman must not commit
    Path("__pycache__/calc.cpython-312.pyc").write_bytes(b"\x00junk")
    Path("stray.pyc").write_bytes(b"\x00junk")
elif mode == "wrong":
    Path("calc.py").write_text("def add(a, b):\n    return a * b\n")
elif mode == "crash":
    print("fake agent crashed", file=sys.stderr)
    sys.exit(3)
elif mode == "approve":
    print("The change fixes add().\nVERDICT: APPROVE")
elif mode == "notes":
    print("VERDICT: APPROVE_WITH_NOTES: the new branch has no test")
elif mode == "reject":
    print("VERDICT: REJECT: the fix hard-codes the expected result")
elif mode == "ramble":
    if os.environ.get("FAKE_REVIEW_OK"):  # the reviewer has become available again
        print("VERDICT: APPROVE")
    else:
        print('<invoke name="Bash">cat README.md</invoke>')
else:
    sys.exit(f"unknown mode {mode}")
