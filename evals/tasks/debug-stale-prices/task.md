Fix the stale-price problem described in `ISSUE.md`. Find and fix the root cause.
The price cache exists for performance and must stay effective: repeated lookups
must not go back to the backend, and changing one product's price must not evict
other products' cached prices. Run the existing tests and add a regression test.
