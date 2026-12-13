import unittest

from shop.events import EventBus, PaymentCaptured, RefundIssued
from shop.ledger import Ledger
from shop.money import allocate, round_half_even
from shop.orders import Line, Order
from shop.payments import PaymentService


def sample_order():
    return Order("o1", [Line("tea", "food", 2, 450), Line("mug", "general", 1, 1200)],
                 coupon_percent=10)


class MoneyTest(unittest.TestCase):
    def test_round_half_even(self):
        self.assertEqual(round_half_even(5, 2), 2)
        self.assertEqual(round_half_even(7, 2), 4)
        self.assertEqual(round_half_even(10, 3), 3)

    def test_allocate_sums_to_total(self):
        self.assertEqual(allocate(10, [1, 1, 1]), [4, 3, 3])
        self.assertEqual(sum(allocate(101, [3, 7, 11])), 101)


class OrderTest(unittest.TestCase):
    def test_breakdown(self):
        order = sample_order()
        self.assertEqual(order.discount(), 210)
        self.assertEqual(order.line_breakdown(), {"tea": {"net": 810, "tax": 40},
                                                  "mug": {"net": 1080, "tax": 216}})
        self.assertEqual(order.total(), 2146)


class PaymentTest(unittest.TestCase):
    def setUp(self):
        self.ledger, self.bus, self.events = Ledger(), EventBus(), []
        self.bus.subscribe(self.events.append)
        self.payments = PaymentService(self.ledger, self.bus)

    def test_capture_and_full_refund(self):
        order = sample_order()
        self.assertEqual(self.payments.capture(order), 2146)
        self.assertEqual(self.payments.refund_order("o1"), 2146)
        self.assertEqual(self.ledger.balance("o1"), 0)
        self.assertEqual(self.events, [PaymentCaptured("o1", 2146), RefundIssued("o1", 2146)])

    def test_refund_twice_rejected(self):
        self.payments.capture(sample_order())
        self.payments.refund_order("o1")
        with self.assertRaises(ValueError):
            self.payments.refund_order("o1")


if __name__ == "__main__":
    unittest.main()
