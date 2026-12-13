import unittest

from shop.events import EventBus, RefundIssued
from shop.ledger import Ledger
from shop.orders import Line, Order
from shop.payments import PaymentService


def make_order():
    return Order("o7", [Line("rice", "food", 3, 334), Line("lamp", "general", 1, 1000),
                        Line("atlas", "books", 2, 1999)], coupon_percent=15)


def paid(order, sku):
    part = order.line_breakdown()[sku]
    return part["net"] + part["tax"]


class HiddenItemRefundTest(unittest.TestCase):
    def setUp(self):
        self.ledger, self.bus, self.events = Ledger(), EventBus(), []
        self.bus.subscribe(self.events.append)
        self.payments = PaymentService(self.ledger, self.bus)
        self.order = make_order()
        self.captured = self.payments.capture(self.order)
        self.events.clear()

    def snapshot(self):
        return list(self.ledger.entries("o7")), list(self.events)

    def test_one_unit_is_what_was_paid(self):
        amount = self.payments.refund_items("o7", "rice", 1)
        self.assertLessEqual(abs(amount - paid(self.order, "rice") / 3), 1)
        amount = self.payments.refund_items("o7", "atlas", 1)
        self.assertLessEqual(abs(amount - paid(self.order, "atlas") / 2), 1)

    def test_unit_by_unit_sums_exactly_to_line_paid(self):
        for sku, qty in (("rice", 3), ("lamp", 1), ("atlas", 2)):
            total = sum(self.payments.refund_items("o7", sku, 1) for _ in range(qty))
            self.assertEqual(total, paid(self.order, sku), sku)
        self.assertEqual(self.ledger.balance("o7"), 0)

    def test_interleaved_partials_return_exactly_captured(self):
        plan = [("rice", 1), ("atlas", 1), ("rice", 2), ("lamp", 1), ("atlas", 1)]
        total = sum(self.payments.refund_items("o7", sku, qty) for sku, qty in plan)
        self.assertEqual(total, self.captured)
        self.assertEqual(self.ledger.balance("o7"), 0)

    def test_records_ledger_entry_and_event(self):
        amount = self.payments.refund_items("o7", "rice", 2)
        last = self.ledger.entries("o7")[-1]
        self.assertEqual((last.kind, last.amount, last.sku, last.qty), ("refund", -amount, "rice", 2))
        self.assertEqual(self.events, [RefundIssued("o7", amount, "rice", 2)])

    def test_refund_order_refunds_only_the_remainder(self):
        first = self.payments.refund_items("o7", "atlas", 1)
        rest = self.payments.refund_order("o7")
        self.assertEqual(first + rest, self.captured)
        self.assertEqual(self.ledger.balance("o7"), 0)
        with self.assertRaises(ValueError):
            self.payments.refund_items("o7", "rice", 1)

    def test_invalid_requests_change_nothing(self):
        self.payments.refund_items("o7", "rice", 2)
        before = self.snapshot()
        for args in (("nope", "rice", 1), ("o7", "tofu", 1), ("o7", "rice", 0),
                     ("o7", "rice", -1), ("o7", "rice", 2), ("o7", "lamp", 2)):
            with self.assertRaises(ValueError, msg=str(args)):
                self.payments.refund_items(*args)
            self.assertEqual(self.snapshot(), before, str(args))
