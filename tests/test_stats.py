"""Known-value and property tests for churnbench.stats.

Reference constants were computed once on the dev machine (scipy 1.18.1, statsmodels 0.15.0),
outside this project's environment, with:

    uv run --no-project --with scipy --with statsmodels python -I ref.py

where ref.py calls, for each case below,
    scipy.stats.fisher_exact([[a, b], [c, d]], alternative="greater").pvalue
    statsmodels.stats.proportion.proportion_confint(k, n, alpha=0.05, method="wilson")
    statsmodels.stats.multitest.multipletests(pvalues, method="holm")[1]
Neither library is a runtime or test dependency.
"""

import math

import pytest

from churnbench.stats import Z95, fisher_one_sided, holm, wilson

FISHER_REFERENCE = [
    ((8, 2, 1, 5), 0.024475524475524483),
    ((7, 17, 15, 5), 0.9996660651955468),
    ((10, 0, 0, 10), 5.412544112234515e-06),
    ((3, 7, 6, 4), 0.9651107406525363),
    ((0, 10, 10, 0), 1.0),
    ((5, 5, 5, 5), 0.6718591006516703),
    ((1, 9, 0, 10), 0.5),
    ((20, 10, 12, 18), 0.03460290315615854),
]

WILSON_REFERENCE = [
    ((7, 10), (0.39677814746114537, 0.8922087325936989)),
    ((0, 10), (0.0, 0.27753279986288926)),
    ((10, 10), (0.7224672001371106, 1.0)),
    ((45, 50), (0.7863976856252034, 0.9565242350681095)),
]


@pytest.mark.parametrize(("table", "expected"), FISHER_REFERENCE)
def test_fisher_matches_scipy_greater(table, expected):
    assert fisher_one_sided(*table) == pytest.approx(expected, abs=1e-9)


def test_fisher_empty_table_is_one():
    assert fisher_one_sided(0, 0, 0, 0) == 1.0


def test_fisher_rejects_negative_counts():
    with pytest.raises(ValueError):
        fisher_one_sided(-1, 2, 3, 4)


def test_fisher_p_falls_as_first_cell_grows_with_margins_fixed():
    # Moving one success from row 2 to row 1 (row and column totals unchanged) strengthens
    # the "row 1 does better" evidence, so the one-sided p-value cannot rise.
    ps = [fisher_one_sided(a, 10 - a, 10 - a, a) for a in range(11)]
    assert all(x >= y for x, y in zip(ps, ps[1:], strict=False))


@pytest.mark.parametrize(("kn", "expected"), WILSON_REFERENCE)
def test_wilson_matches_statsmodels(kn, expected):
    lo, hi = wilson(*kn)
    assert lo == pytest.approx(expected[0], abs=1e-9)
    assert hi == pytest.approx(expected[1], abs=1e-9)


@pytest.mark.parametrize("k", [0, 10])
def test_wilson_extremes_stay_in_unit_interval(k):
    lo, hi = wilson(k, 10)
    assert 0.0 <= lo <= hi <= 1.0


def test_wilson_n_zero_is_uninformative():
    assert wilson(0, 0) == (0.0, 1.0)


def test_wilson_rejects_k_outside_zero_to_n():
    with pytest.raises(ValueError):
        wilson(11, 10)


def test_wilson_bounds_rise_with_k_and_wider_z_widens():
    bounds = [wilson(k, 20) for k in range(21)]
    assert all(a[0] <= b[0] and a[1] <= b[1] for a, b in zip(bounds, bounds[1:], strict=False))
    narrow, wide = wilson(7, 10, 1.0), wilson(7, 10, Z95)
    assert wide[0] < narrow[0] and narrow[1] < wide[1]


def test_z95_is_the_975_normal_quantile():
    assert Z95 == pytest.approx(1.959963984540054, abs=1e-12)


def test_holm_matches_statsmodels():
    assert holm([0.01, 0.04, 0.03, 0.005]) == pytest.approx([0.03, 0.06, 0.06, 0.02], abs=1e-12)


def test_holm_caps_at_one_and_preserves_order():
    raw = [0.5, 0.01, 0.9, 0.3, 0.02]
    adj = holm(raw)
    assert max(adj) == 1.0
    assert all(a >= p for a, p in zip(adj, raw, strict=True))
    by_raw = sorted(range(len(raw)), key=raw.__getitem__)
    ordered = [adj[i] for i in by_raw]
    assert ordered == sorted(ordered)


def test_holm_empty_and_single():
    assert holm([]) == []
    assert holm([0.2]) == [0.2]


def test_holm_rejects_values_outside_unit_interval():
    for bad in ([1.5], [-0.1], [math.nan]):
        with pytest.raises(ValueError):
            holm(bad)
