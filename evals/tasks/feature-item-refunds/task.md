The `shop` package can capture a payment for an order and refund a whole order. Add
item-level refunds: `PaymentService.refund_items(order_id, sku, qty)` refunds `qty`
units of one order line and returns the refunded amount in cents.

- Customers get back what they actually paid for those units.
- A line can be refunded in several partial refunds. Refunding every unit of an
  order, through any combination of item refunds, must return exactly the amount
  captured for the order.
- `refund_order` after item refunds refunds only what is left.
- Follow the existing ledger and event conventions.
- Invalid requests raise `ValueError` and change nothing.

Run the existing tests and add tests for the new behavior.
