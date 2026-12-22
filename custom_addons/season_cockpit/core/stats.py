"""Small numeric helpers (pure Python, no numpy)."""
import math


def clip(value, low, high):
    return max(low, min(high, value))


def percentile_linear(values, q):
    """Percentile with linear interpolation, computed exactly like numpy's
    default ``np.percentile(values, q)`` (same float operations), so that a
    following ``ceil`` gives the same result as the reference scripts.
    """
    if not values:
        raise ValueError("percentile of an empty list")
    xs = sorted(float(v) for v in values)
    n = len(xs)
    quantile = q / 100
    # numpy "linear" method: virtual index = (n - 1) * q
    virtual = (n - 1) * quantile
    previous = math.floor(virtual)
    gamma = virtual - previous
    lo_i = int(min(max(previous, 0), n - 1))
    hi_i = int(min(max(previous + 1, 0), n - 1))
    if virtual < 0:
        lo_i = hi_i = 0
    a, b = xs[lo_i], xs[hi_i]
    diff = b - a
    if gamma >= 0.5:
        return b - diff * (1 - gamma)
    return a + diff * gamma
