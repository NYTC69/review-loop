def sum_ints(values):
    if not all(type(x) is int for x in values):
        raise TypeError("ints only")
    return sum(values)
