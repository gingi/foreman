# Stale prices after price changes

Reported by support, several tickets this week.

Customers sometimes see the old price for a product after merchandising has changed
it. Not every product is affected. Example: merchandising lowered `bk-1042` in `eu`
from 2499 to 1999 in the admin tool at 09:12; the shop still showed 2499 at 09:15.
Another team says the nightly feed's changes also "sometimes don't show up until
later". It seems to fix itself after a few minutes, so someone suggested lowering the
cache TTL.

Notes:
- The admin tool calls `PricingService.update_price`, passing the SKU as typed.
- The nightly feed calls `PricingService.import_prices` with rows from the vendor file.
- Storefront pages call `PricingService.price(sku, region)`.
