"""Pure-stdlib statistics for the upgrade gate: Wilson interval, one-sided Fisher, Holm.

- wilson(k, n, z): score interval for a pass rate of k passes in n runs. With n = 0 nothing
  is known, so it returns (0.0, 1.0).
- fisher_one_sided(a, b, c, d): exact p-value for the 2x2 table [[a, b], [c, d]] against the
  alternative that row 1 has the higher rate of column 1 (same as scipy's
  fisher_exact(..., alternative="greater")). With rows = baseline, candidate and columns =
  pass, fail, a small p-value says the baseline passes more often than the candidate.
- holm(pvalues): Holm step-down adjusted p-values, returned in input order, capped at 1.

Fisher sums hypergeometric terms with exact integers from math.comb and divides once, so the
only rounding is the final float division.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from statistics import NormalDist

Z95 = NormalDist().inv_cdf(0.975)


def wilson(k: int, n: int, z: float = Z95) -> tuple[float, float]:
    if n < 0 or not 0 <= k <= max(n, 0):
        raise ValueError(f"need 0 <= k <= n, got k={k}, n={n}")
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    z2 = z * z
    denom = 1 + z2 / n
    centre = (p + z2 / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def fisher_one_sided(a: int, b: int, c: int, d: int) -> float:
    if min(a, b, c, d) < 0:
        raise ValueError(f"table counts must be non-negative, got {(a, b, c, d)}")
    row1, row2, col1 = a + b, c + d, a + c
    total = math.comb(row1 + row2, col1)
    if total == 0:
        return 1.0
    upper = min(row1, col1)
    tail = sum(math.comb(row1, x) * math.comb(row2, col1 - x) for x in range(a, upper + 1))
    return tail / total


def holm(pvalues: Sequence[float]) -> list[float]:
    for p in pvalues:
        if not 0.0 <= p <= 1.0:  # also rejects NaN
            raise ValueError(f"p-values must be in [0, 1], got {p}")
    m = len(pvalues)
    adjusted = [0.0] * m
    running = 0.0
    for rank, i in enumerate(sorted(range(m), key=lambda j: pvalues[j])):
        running = max(running, min(1.0, (m - rank) * pvalues[i]))
        adjusted[i] = running
    return adjusted
