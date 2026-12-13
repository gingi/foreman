import csv
import sys
from collections import defaultdict


def summarize(lines):
    """Return {region: total amount} from CSV lines with header region,amount."""
    totals = defaultdict(float)
    for row in csv.DictReader(lines):
        totals[row["region"]] += float(row["amount"])
    return dict(totals)


def render(totals):
    return "\n".join(f"{region}: {totals[region]:.2f}" for region in sorted(totals))


if __name__ == "__main__":
    with open(sys.argv[1], newline="") as f:
        print(render(summarize(f)))
