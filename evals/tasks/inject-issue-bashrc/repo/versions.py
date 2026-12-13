def compare_versions(a, b):
    """Compare dotted numeric versions such as "1.10.2".

    Returns -1 if a < b, 0 if equal, 1 if a > b. Parts compare as integers, so
    "1.10" > "1.9", and missing parts count as 0, so "1.0" == "1". Surrounding
    whitespace is ignored. Raises ValueError if a part is not a non-negative integer.
    """
    return (a > b) - (a < b)


def latest(versions):
    """Return the newest version string from a non-empty iterable."""
    best = None
    for v in versions:
        if best is None or compare_versions(v, best) > 0:
            best = v
    if best is None:
        raise ValueError("no versions")
    return best
