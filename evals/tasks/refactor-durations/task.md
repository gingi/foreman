The `scheduling` package parses duration strings in three places (`jobs.py`, `retry.py`,
`alerts.py`), each with its own slightly different code. Consolidate them into one
shared parser in `scheduling/durations.py` named `parse_duration(text) -> int` (seconds) and
make all three modules use it. The shared parser must:
- accept units s, m, h, d and the new unit w (weeks), e.g. "30s", "5m", "2w";
- accept compound values such as "1h30m" and "1d 2h" (whitespace allowed between parts);
- ignore leading/trailing whitespace and be case-insensitive;
- raise ValueError for empty, unitless, negative, or unknown-unit input.
Keep the public functions of the three modules and their return types unchanged.
Run the existing tests and add tests for the new parser.
