# Paired review study (model-free preparation)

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

**For a separately authorized reviewer run:** pin the checkout. Use one fresh, tool-less review
per ID, in printed ID order, using only the stdout of `--packet <ID>`; do not give the reviewer
the table, the validator output, its sibling patch, or access to the repository. The packet uses
Foreman's review prompt, including goal context, the actual visible check output, and the diff.
Record each verdict and its actual reported review cost (including any retries) once. A missing
verdict or unknown cost leaves the comparison incomplete. No model call is needed to score.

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

**Model-free result:** four patches pass the independent grade and four fail it. The proposed
rule skips one of each, so it must miss at least one planted defect. Whether always-review
would catch that defect, how many correct patches it would reject, and the dollars per correct
accept remain unmeasured. The 50% defect fraction and routes are by design; do not infer a
production defect rate, savings rate, or case for changing the default from this set.
