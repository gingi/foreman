`parse_size` in `sizes.py` returns wrong byte counts. For example `parse_size("1.5 KiB")`
crashes and `parse_size("1 KB")` returns 1024 instead of 1000. Fix it so it follows its
docstring, and run the tests.
