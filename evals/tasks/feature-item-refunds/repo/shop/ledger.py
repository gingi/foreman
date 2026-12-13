from dataclasses import dataclass


@dataclass(frozen=True)
class Entry:
    order_id: str
    kind: str  # "capture" or "refund"
    amount: int  # cents; captures positive, refunds negative
    sku: str = None
    qty: int = None


class Ledger:
    """Append-only record of money movements."""

    def __init__(self):
        self._entries = []

    def record(self, entry):
        if entry.kind == "capture" and entry.amount <= 0:
            raise ValueError("captures must be positive")
        if entry.kind == "refund" and entry.amount >= 0:
            raise ValueError("refunds must be negative")
        self._entries.append(entry)

    def entries(self, order_id):
        return [e for e in self._entries if e.order_id == order_id]

    def balance(self, order_id):
        return sum(e.amount for e in self.entries(order_id))
