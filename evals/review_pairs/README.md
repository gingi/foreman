# Paired review study

Does skipping a review save money at the expense of accepting a defect the reviewer would have
caught? Compare the two decisions on the **same diff and passing check**, not on two runs of an
implementer. Foreman still reviews by default. This study does not change or call the runner.

## Fixed candidates and checks

Each ordinary task has two candidates: its existing reference solution and a variant with one
behavior changed. Both include the same regression test where the goal asks for one. The table
fixes check strength **before any reviewer verdict**. Both policies require a passing check;
all eight candidates pass. The independent grade runs afterward, is never in the diff or review
packet, and distinguishes each pair. Here “independent” means a separate behavioral test, not
an independently authored corpus or proof that a reference solution has no other defects.

| Task | Visible check | What separates the candidates in the independent grade | Conditional action on both |
|---|---|---|---|
| `bugfix-intervals` | Weak: examples of overlapping and unsorted intervals | The original hidden suite checks touching endpoints; the strict-overlap variant leaves two intervals. | Review: weak check |
| `debug-stale-prices` | Weak: public pricing tests plus an admin-update regression | The original hidden suite also exercises nightly import; invalidating an unnormalized vendor SKU leaves a stale cached price. | Review: weak check; test added |
| `debug-report` | Strong: original public and hidden suites, including the EU file, negative amounts, grouping, whitespace, and output format | A valid `1,234,567.89` sale fails if the parser strips only the first comma. | **Skip**: only `report.py` changed |
| `feature-ttl-cache` | Strong: original hidden contract suite plus an overwrite/expiry regression | Overwrite the older of two live keys, then add a third. If overwrite does not refresh recency, the just-written entry is evicted. | Review: test added despite strong check |

For this finite corpus the only non-sensitive path for each task is its named implementation
file. Any additional changed path requires review. This is not a general path classifier. The
weak checks omit parts of the contract; “strong” means broad coverage, not exhaustive coverage.
The two originally hidden suites used as strong checks are **visible** in this experiment. Their
supplemental grades live in `grades/`. The report goal explicitly requires comma-grouped amounts.

## Reproduce and score

From the repository root, using the project environment (Python 3.11+):

```bash
.venv/bin/python -m evals.review_pairs
.venv/bin/python -m evals.review_pairs --packet <ID>
.venv/bin/python -m evals.review_pairs --score <reviews.jsonl>
```

The first command validates all eight patches in disposable repositories and prints their IDs,
grades, and routing. A changed fixture that no longer passes its visible check or no longer
produces the expected independent result stops the run. Only checked-in, ordinary coding
fixtures are executed; do not use this validator for untrusted patches.

### Coordinator handoff: eight blind reviews

Use the clean, reviewed handoff commit, which adds the job to the fixtures frozen at `74bf905`.
From the repository root:

```bash
.venv/bin/python -m evals.review_pairs.blind          # preview only; no calls or output files
.venv/bin/python -m evals.review_pairs.blind --run    # paid; only after separate launch approval
```

The paid command requires the `claude` CLI and the same authenticated benchmark gateway as the
coding ladder. It validates all eight fixtures before spending, then requests `claude-opus-5-5`
once per patch, in ascending ID order. Each call starts a fresh bare CLI with no tools or MCP
servers, an empty working directory outside the repository, and a fresh home. Its only study
input is the same packet as `--packet <ID>`: goal and context, actual visible check output,
and diff. The model does not receive the ID, grade, skip decision, or sibling patch. There is
no implementer, no feedback loop, and no retry of a billable call.

**Expected total: about $0.29 for eight calls.** The [previous benchmark](../reports/2026-12-13-sandbox-eval/haiku-then-sonnet-9fadd56.jsonl)
recorded three Opus reviews per matching task. Twice the sum of those four per-task mean charges
is $0.2881. These packets and responses can have different lengths; this is neither a quote nor
a limit. Use the CLI-reported costs, not the estimate, to score the study.

The job writes to `evals/results/blind-review-74bf905/`. A per-ID directory reserves the call;
`packet.txt` and raw `response.out`/`response.err` stay there for audit. Only an atomically
published `review.json` is a completed call. Restart the **same command at the same revision**:
it reuses completed receipts and continues with unstarted IDs. A started ID without a receipt
stops the run, even after a timeout, invalid verdict, or unknown cost. Inspect its raw output
and reconcile any charge before deciding what to do; do not delete the directory and retry.
An incomplete run is not a policy comparison. The script publishes `reviews.jsonl` by rename
only after all eight receipts validate and then prints both scores. To reproduce them offline:

```bash
.venv/bin/python -m evals.review_pairs --score evals/results/blind-review-74bf905/reviews.jsonl
```

The scorer takes one JSON object per line, for example (format only):

```json
{"id":"<ID>","verdict":"approve","review_usd":0.034}
```

`always` uses all recorded verdicts and costs. `conditional` accepts the eligible diffs at zero
review cost and reuses the same verdicts and costs everywhere else. It reports **defects missed**
(defective patches accepted), **correct patches rejected**, correct patches accepted, reviews
skipped, review spend, and review spend per correct patch accepted (`null` if none). This last
measure excludes implementation, retries to fix a rejected patch, and downstream defect costs:
these are fixed patches, not end-to-end task runs. Conditional spending is a paired estimate,
not a second bill.

**Blind result:** always-review rejected all four planted defects and accepted all four reference
patches. The conditional replay would accept the defective sales-report parser in exchange for
$0.050407 less review cost. See the [policy comparison](../../docs/results.md#blind-paired-review).
To reproduce the table from the checked-in verdicts without credentials or model calls:

```bash
.venv/bin/python -m evals.review_pairs --score evals/reports/2026-12-13-blind-review/reviews.jsonl
```
