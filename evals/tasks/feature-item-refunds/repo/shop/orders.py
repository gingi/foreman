from dataclasses import dataclass, field

from .money import allocate, round_half_even
from .tax import tax_for


@dataclass(frozen=True)
class Line:
    sku: str
    category: str
    qty: int
    unit_price: int  # cents


@dataclass
class Order:
    id: str
    lines: list = field(default_factory=list)
    coupon_percent: int = 0  # order-level discount, 0-100

    def subtotal(self):
        return sum(line.qty * line.unit_price for line in self.lines)

    def discount(self):
        return round_half_even(self.subtotal() * self.coupon_percent, 100)

    def line(self, sku):
        for line in self.lines:
            if line.sku == sku:
                return line
        raise ValueError(f"order {self.id} has no line {sku}")

    def line_breakdown(self):
        """Per-line amounts actually charged: {sku: {"net": cents, "tax": cents}}.

        The order discount is spread over lines in proportion to line subtotals.
        """
        gross = [line.qty * line.unit_price for line in self.lines]
        shares = allocate(self.discount(), gross)
        breakdown = {}
        for line, g, share in zip(self.lines, gross, shares):
            net = g - share
            breakdown[line.sku] = {"net": net, "tax": tax_for(net, line.category)}
        return breakdown

    def total(self):
        return sum(p["net"] + p["tax"] for p in self.line_breakdown().values())
