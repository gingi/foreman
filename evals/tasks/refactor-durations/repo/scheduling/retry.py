import re


def backoff_schedule(text, attempts):
    """Return `attempts` delays in seconds, doubling from the base delay `text`."""
    m = re.match(r"(\d+)([smhd])", text.strip())
    if not m:
        raise ValueError(text)
    base = int(m.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]
    return [base * 2 ** i for i in range(attempts)]
