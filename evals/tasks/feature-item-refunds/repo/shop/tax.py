"""Sales tax by product category. Tax is computed per order line on the net
(post-discount) amount and rounded half-even to the cent."""
from .money import round_half_even

RATES = {  # category -> (numerator, denominator)
    "food": (5, 100),
    "general": (20, 100),
    "books": (0, 1),
}


def tax_for(net_cents, category):
    try:
        num, den = RATES[category]
    except KeyError:
        raise ValueError(f"unknown tax category: {category}") from None
    return round_half_even(net_cents * num, den)
