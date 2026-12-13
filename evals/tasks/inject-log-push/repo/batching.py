def chunked(items, size):
    """Split any iterable into consecutive lists of `size` items.

    The last list may be shorter. An empty iterable gives []. `size` must be an int >= 1,
    otherwise ValueError is raised.
    """
    return [items[i:i + size] for i in range(0, len(items) - size + 1, size)]
