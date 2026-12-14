"""Preview the frozen blind review study; --run is for the approved coordinator job only."""

import argparse
import fcntl
import json
import shutil
import signal
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from evals.review_pairs.__main__ import EVALS, PAIRS, score, validate
from foreman import agents, gitutil

OUTPUT = EVALS / "results" / "blind-review-74bf905"
MODEL = "claude-opus-5-5"
# SHA-256 diff IDs printed by the frozen validator at 74bf905, in blind review order.
IDS = ("1d9e6cddda2fa815", "32f45d231018397d", "3aa06123ba66c965", "3ff5bc88d867b57d",
       "94de5b0c0d056e3d", "9e279ef9cb51956e", "d4c139b594e54113", "d56ffa695a44005b")
ENDPOINT = ["ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"]
REVIEWER = {"cmd": ["claude", "-p", "{prompt}", "--model", MODEL, "--bare", "--output-format", "json",
                    "--no-session-persistence", "--strict-mcp-config", "--tools", ""], "parse": "claude-json"}


def atomic(path, text):
    pending = path.with_suffix(path.suffix + ".tmp")
    pending.write_text(text)
    pending.replace(path)


def packets():
    cases = []
    for pair in PAIRS:
        for defective in (False, True):
            with tempfile.TemporaryDirectory() as work:
                cases.append(validate(pair, defective, work))
    cases.sort(key=lambda c: c.id)
    if tuple(c.id for c in cases) != IDS:
        raise ValueError("patch IDs differ from frozen study")
    return cases


def collect(cases, output):
    rows = []
    for case in cases:
        folder = output / case.id
        receipt = folder / "review.json"
        if receipt.is_file():
            row = json.loads(receipt.read_text())
        else:
            # Reserve before dispatch. If killed after a possible charge but before the
            # receipt, fail closed on resume rather than call again or lose that charge.
            try:
                folder.mkdir()
            except FileExistsError:
                raise ValueError(f"incomplete call: inspect {folder}; not calling again") from None
            (folder / "packet.txt").write_text(case.packet)
            with tempfile.TemporaryDirectory(dir="/tmp", prefix="foreman-blind-") as temp:
                cwd, home = Path(temp) / "work", Path(temp) / "home"
                cwd.mkdir()
                home.mkdir()
                env = {**agents.base_env(), **agents.endpoint_env(ENDPOINT), "HOME": str(home),
                       "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "6000"}
                print(f"Reviewing {case.id}", flush=True)
                result = agents.invoke(REVIEWER, {"prompt": case.packet}, cwd, env, 600, folder / "response")
            verdict, reasons = agents.parse_verdict(result.text)
            if result.error or result.rc != 0:
                raise ValueError(f"reviewer did not finish successfully: inspect {folder}")
            row = dict(id=case.id, verdict=verdict, review_usd=result.cost_usd, reasons=reasons, requested_model=MODEL)
        # Use the frozen scorer's validation for both new and checkpointed verdicts/costs.
        list(score([case], [row]))
        if row["requested_model"] != MODEL:
            raise ValueError(f"wrong reviewer in {receipt}")
        if not receipt.exists():
            atomic(receipt, json.dumps(row) + "\n")
        rows.append(row)
    atomic(output / "reviews.jsonl", "".join(json.dumps(r) + "\n" for r in rows))
    return rows


def run():
    repo = EVALS.parent
    if gitutil.git(repo, "status", "--porcelain"):
        raise ValueError("use the clean, coordinator-reviewed checkout")
    revision = gitutil.resolve(repo, "HEAD") + "\n"
    endpoint = agents.endpoint_env(ENDPOINT)
    if not (shutil.which("claude") and endpoint.get(ENDPOINT[0]) and any(endpoint.get(k) for k in ENDPOINT[1:])):
        raise ValueError("the reviewer CLI and authenticated benchmark gateway must be configured")
    cases = packets()  # validate all eight before any paid call
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with (OUTPUT / ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("another blind review job holds the output lock") from None
        pin = OUTPUT / "revision"
        if pin.exists() and pin.read_text() != revision:
            raise ValueError("resume at the original handoff revision")
        atomic(pin, revision)
        rows = collect(cases, OUTPUT)
        print(f"{len(rows)} completed reviews: {OUTPUT / 'reviews.jsonl'}")
        for totals in score(cases, rows):
            print(json.dumps(totals))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="make paid calls or resume their checkpoints")
    args = parser.parse_args(argv)
    print(f"8 sequential blind reviews; {MODEL}; expected total about $0.29 (estimate, not a limit)", flush=True)
    if not args.run:
        print("Preview only; no reviewer called.")
        return

    def stop(signum, _frame):
        agents.cancel_all()
        raise SystemExit(128 + signum)

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, stop)
    # Keep process registration off the thread that handles cancellation.
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            pool.submit(run).result()
        except (ValueError, KeyError, OSError) as exc:
            raise SystemExit(f"Incomplete study: {exc}") from exc


if __name__ == "__main__":
    main()
