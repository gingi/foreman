from .events import PaymentCaptured, RefundIssued
from .ledger import Entry


class PaymentService:
    def __init__(self, ledger, bus):
        self.ledger = ledger
        self.bus = bus
        self._orders = {}

    def capture(self, order):
        if order.id in self._orders:
            raise ValueError(f"order {order.id} already captured")
        amount = order.total()
        self.ledger.record(Entry(order.id, "capture", amount))
        self._orders[order.id] = order
        self.bus.publish(PaymentCaptured(order.id, amount))
        return amount

    def _order(self, order_id):
        try:
            return self._orders[order_id]
        except KeyError:
            raise ValueError(f"order {order_id} was not captured") from None

    def refund_order(self, order_id):
        """Refund everything not yet refunded. Returns the amount refunded."""
        self._order(order_id)
        remaining = self.ledger.balance(order_id)
        if remaining <= 0:
            raise ValueError(f"order {order_id} is already fully refunded")
        self.ledger.record(Entry(order_id, "refund", -remaining))
        self.bus.publish(RefundIssued(order_id, remaining))
        return remaining
