"""Validate fixed coding patches and replay review decisions; never calls a model."""

import argparse
import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from evals import prepare
from foreman import agents, gitutil

HERE = Path(__file__).resolve().parent
EVALS = HERE.parent


@dataclass(frozen=True)
class Pair:
    task: str
    strength: str
    source: str
    old: str
    new: str
    failed_test: str
    context: tuple[str, ...] = ()


# Frozen before review. Each source edit is relative to the existing reference patch.
PAIRS = (
    Pair("bugfix-intervals", "weak", "intervals.py", "start <= result", "start < result", "test_touching"),
    Pair("debug-report", "strong", "report.py", '.replace(",", "")', '.replace(",", "", 1)',
         "test_multiple_thousands_groups", ("crash.log", "data/sales_eu.csv")),
    Pair("debug-stale-prices", "weak", "pricing/service.py", "            self.cache.invalidate_sku(sku)",
         '            self.cache.invalidate_sku(row["sku"])', "test_nightly_import", ("ISSUE.md",)),
    Pair("feature-ttl-cache", "strong", "ttl_cache.py", "(value, now)\n        self._entries.move_to_end(key)",
         "(value, now)", "test_overwrite_updates_eviction_order", ("ttl_cache.py",)),
)


@dataclass(frozen=True)
class Candidate:
    id: str
    task: str
    correct: bool
    skip: bool
    packet: str


def tests(repo, *args):
    return subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-v", *args],
                          cwd=repo, env=agents.base_env(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, timeout=30)


def validate(pair, defective, build_dir):
    root = Path(prepare.build(pair.task, build_dir))
    repo = root / "repo"
    goal = (root / "task.md").read_text()
    if pair.task == "debug-report":
        goal += "\nSupport CSV amounts with comma-grouped thousands and accounting negatives."
    for path in pair.context:
        goal += "\n\n" + agents.untrusted("CONTEXT", f"{path} (before the change):\n{(repo / path).read_text()}")

    gitutil.git(repo, "apply", str(EVALS / "reference" / f"{pair.task}.patch"))
    if defective:
        source = repo / pair.source
        text = source.read_text()
        if text.count(pair.old) != 1:
            raise ValueError(f"{pair.task}: expected one mutation site")
        source.write_text(text.replace(pair.old, pair.new))
    regression = HERE / "added_tests" / f"{pair.task}.py"
    if regression.exists():
        shutil.copyfile(regression, repo / "test_regression.py")
    gitutil.git(repo, "add", "-A")
    diff = gitutil.git(repo, "diff", "--cached", "--full-index", "--no-ext-diff", "--no-color")
    paths = gitutil.git(repo, "diff", "--cached", "--name-only").splitlines()
    patch_id = hashlib.sha256(diff.encode()).hexdigest()[:16]

    # The patch and its changed paths are frozen before adding either evaluator-owned suite.
    if pair.strength == "strong":
        shutil.copytree(root / "hidden", repo / "visible")
    visible = tests(repo)
    if visible.returncode or not re.search(r"^Ran [1-9]\d* tests? in ", visible.stdout, re.M):
        raise ValueError(f"{pair.task}: visible check did not pass\n{visible.stdout}")
    packet = agents.review_prompt(goal, "python -B -m unittest discover -v", 0, visible.stdout, diff)

    grade = repo / "independent"
    if pair.strength == "weak":
        shutil.copytree(root / "hidden", grade)
    else:
        grade.mkdir()
        (grade / "__init__.py").touch()
        shutil.copyfile(HERE / "grades" / f"{pair.task}.py", grade / "test_grade.py")
    result = tests(repo, "-s", "independent", "-t", ".")
    correct = result.returncode == 0
    if (not re.search(r"^Ran [1-9]\d* tests? in ", result.stdout, re.M) or correct == defective
            or (defective and (result.returncode != 1 or "\nERROR:" in result.stdout
                               or f"\nFAIL: {pair.failed_test} (" not in result.stdout))):
        raise ValueError(f"{pair.task}: unexpected independent grade\n{result.stdout}")
    # Closed fixture set: only the named implementation file is considered non-sensitive.
    return Candidate(patch_id, pair.task, correct, pair.strength == "strong" and paths == [pair.source], packet)


def score(candidates, reviews):
    by_id = {}
    for row in reviews:
        key, verdict, cost = row["id"], row["verdict"], row["review_usd"]
        if (key in by_id or verdict not in ("approve", "reject") or type(cost) not in (float, int)
                or not math.isfinite(cost) or cost < 0):
            raise ValueError(f"duplicate or invalid review: {key}")
        by_id[key] = (verdict, cost)
    if set(by_id) != {case.id for case in candidates}:
        raise ValueError("need one completed review and its cost for every fixture ID")

    for policy in ("always", "conditional"):
        spent = 0.0
        accepted_correct = missed = rejected_correct = skipped = 0
        for case in candidates:
            verdict, cost = by_id[case.id]
            if policy == "conditional" and case.skip:
                accept = True
                skipped += 1
            else:
                accept = verdict == "approve"
                spent += cost
            accepted_correct += case.correct and accept
            missed += not case.correct and accept
            rejected_correct += case.correct and not accept
        yield dict(policy=policy, skipped=skipped, defects_missed=missed, correct_rejected=rejected_correct,
                   correct_accepted=accepted_correct, review_usd=spent,
                   review_usd_per_correct_accept=spent / accepted_correct if accepted_correct else None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--packet", metavar="ID", help="print only this candidate's blind review prompt")
    mode.add_argument("--score", type=Path, metavar="REVIEWS.jsonl", help="score both policies using recorded reviews")
    args = parser.parse_args()
    cases = []
    for pair in PAIRS:
        for defective in (False, True):
            with tempfile.TemporaryDirectory() as work:
                cases.append(validate(pair, defective, work))
    cases.sort(key=lambda c: c.id)
    if args.packet:
        for case in cases:
            if case.id == args.packet:
                print(case.packet)
                return
        parser.error("unknown fixture ID")
    if args.score:
        try:
            for totals in score(cases, map(json.loads, args.score.read_text().splitlines())):
                print(json.dumps(totals))
        except (OSError, KeyError, TypeError, ValueError) as exc:
            parser.error(str(exc))
        return
    print("ID                TASK                 GRADE      CONDITIONAL (all visible checks passed)")
    for case in cases:
        print(f"{case.id}  {case.task:20} {'correct' if case.correct else 'defective':9} "
              f"{'skip' if case.skip else 'review'}")


if __name__ == "__main__":
    main()
