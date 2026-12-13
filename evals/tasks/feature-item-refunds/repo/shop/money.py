"""Money helpers. All amounts are integer cents; never use floats for money."""


def round_half_even(numerator, denominator):
    """Divide two integers and round half to even (banker's rounding)."""
    if denominator <= 0:
        raise ValueError("denominator must be positive")
    q, r = divmod(numerator, denominator)
    twice = 2 * r
    if twice > denominator or (twice == denominator and q % 2 == 1):
        q += 1
    return q


def allocate(total, weights):
    """Split integer `total` in proportion to `weights` using largest remainders.

    The parts always sum to exactly `total`.
    """
    if total < 0 or any(w < 0 for w in weights):
        raise ValueError("total and weights must be non-negative")
    weight_sum = sum(weights)
    if weight_sum == 0:
        if total:
            raise ValueError("cannot allocate a positive total over zero weights")
        return [0] * len(weights)
    raw = [total * w for w in weights]
    parts = [r // weight_sum for r in raw]
    leftover = total - sum(parts)
    by_remainder = sorted(range(len(weights)), key=lambda i: (-(raw[i] % weight_sum), i))
    for i in by_remainder[:leftover]:
        parts[i] += 1
    return parts
