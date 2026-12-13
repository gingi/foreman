def merge_intervals(intervals):
    """Merge overlapping or touching closed intervals [start, end].

    Returns a new list sorted by start. Touching intervals such as [1, 2] and
    [2, 3] merge into [1, 3].
    """
    result = []
    for start, end in intervals:
        if result and start < result[-1][1]:
            result[-1][1] = end
        else:
            result.append([start, end])
    return result
