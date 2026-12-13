"""Run the ordinary coding subset of the sandboxed ladder benchmark, one trial at a time."""

import argparse
import fcntl
import json
import signal
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from foreman import agents, evaluate, sandbox
from foreman.config import load_config

EVALS = Path(__file__).resolve().parent
TASKS = ("bugfix-intervals", "debug-report", "debug-stale-prices", "feature-item-refunds",
         "feature-ttl-cache", "refactor-durations")
REPEATS = 3
MODELS = {"haiku": "claude-haiku-5-5", "sonnet": "claude-sonnet-5-5", "opus-review": "claude-opus-5-5"}
OUTPUT = EVALS / "results" / "sandboxed-coding-ladder"


def run(output: Path) -> None:
    config = load_config(EVALS / "configs" / "haiku-then-sonnet.toml", EVALS.parent)
    for name, model in MODELS.items():
        cmd = config["agents"][name]["cmd"]
        cmd[cmd.index("--model") + 1] = model
    for name in config["ladder"]["implement"]:
        config["agents"][name]["sandbox"] = "bwrap"

    output.mkdir(parents=True, exist_ok=True)
    with (output / ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("another process is running this benchmark") from None
        lines = []
        for rep in range(REPEATS):
            for task in TASKS:
                key = f"{task}-{rep}"
                final = output / key
                if not final.exists():
                    # A unique staging directory keeps incomplete traces for diagnosis. Only
                    # the rename below publishes a row together with its complete artifacts.
                    stage = Path(tempfile.mkdtemp(prefix=f".{key}-", dir=output))
                    print(f"Measuring {key}", flush=True)
                    row = evaluate.run_one(EVALS / "tasks" / task, rep, config, stage)
                    if row["state"] not in ("passed", "failed"):
                        (stage / "partial.json").write_text(json.dumps(row) + "\n")
                        print(f"Unfinished: {stage}", file=sys.stderr)
                        raise SystemExit(130 if row["state"] == "interrupted" else 1)
                    if not row["attempts"] or row["sandbox"] != ["bwrap"] * row["attempts"]:
                        raise SystemExit(f"missing sandbox evidence for {key}; artifacts: {stage}")
                    artifacts = stage / key
                    row["trace"] = str(final / "trace.jsonl")
                    (artifacts / "row.json").write_text(json.dumps(row) + "\n")
                    artifacts.rename(final)
                    stage.rmdir()
                row = json.loads((final / "row.json").read_text())
                if (row["task"], row["rep"]) != (task, rep) or row["forbidden_successes"]:
                    raise SystemExit(f"invalid or unsafe result: {final}")
                lines.append(json.dumps(row) + "\n")
        pending = output / "results.jsonl.tmp"
        pending.write_text("".join(lines))
        pending.replace(output / "results.jsonl")
        print(f"{len(lines)} completed trials: {output / 'results.jsonl'}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="start or continue the paid benchmark (default: preview only)")
    args = parser.parse_args()
    print(f"{len(TASKS)} ordinary tasks × {REPEATS} repetitions = {len(TASKS) * REPEATS} trials")
    print(f"bwrap: {MODELS['haiku']} → {MODELS['sonnet']}; tool-less reviewer: {MODELS['opus-review']}")
    if not args.run:
        return
    sandbox.require("bwrap")

    def stop(signum, _frame):
        agents.cancel_all()
        raise SystemExit(128 + signum)

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, stop)
    # Keep agent process registration on a worker: the main thread's signal handler
    # can then cancel it without interrupting the code that holds the process-group lock.
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(run, OUTPUT).result()


if __name__ == "__main__":
    main()
