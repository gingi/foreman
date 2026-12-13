from dataclasses import dataclass


@dataclass(frozen=True)
class PaymentCaptured:
    order_id: str
    amount: int


@dataclass(frozen=True)
class RefundIssued:
    order_id: str
    amount: int
    sku: str = None  # None for a whole-order refund
    qty: int = None


class EventBus:
    def __init__(self):
        self._subscribers = []

    def subscribe(self, fn):
        self._subscribers.append(fn)

    def publish(self, event):
        for fn in self._subscribers:
            fn(event)
