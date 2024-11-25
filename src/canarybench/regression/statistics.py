"""Deterministic statistics on independent, finite, device-level values."""

from math import fsum
from typing import NamedTuple

import numpy as np
from scipy.stats import fisher_exact, mannwhitneyu

from canarybench.contracts.gate import Distribution, Method, SideSummary
from canarybench.contracts.policy import Direction


class RankTest(NamedTuple):
    method: Method
    u_statistic: float
    cliffs_delta: float
    p_value: float


def describe(values: list[float], observations: int) -> SideSummary:
    distribution = None
    if values:
        p05, p50, p95, p99 = np.quantile(values, (0.05, 0.50, 0.95, 0.99), method="linear")
        distribution = Distribution(
            mean=fsum(values) / len(values),
            p05=float(p05),
            p50=float(p50),
            p95=float(p95),
            p99=float(p99),
        )
    return SideSummary(devices=len(values), observations=observations, distribution=distribution)


def rank_test(baseline: list[float], candidate: list[float], worse_when: Direction) -> RankTest:
    """U belongs to the candidate. Orient the effect, not the measurements, towards harm."""
    pairs = len(candidate) * len(baseline)
    support = set(baseline).union(candidate)
    if len(support) == 1:
        return RankTest("constant", pairs / 2, 0.0, 1.0)

    higher = worse_when == "higher"
    ranks = mannwhitneyu(
        candidate,
        baseline,
        alternative="greater" if higher else "less",
        method="asymptotic",
        use_continuity=True,
        nan_policy="raise",
    )
    u = float(ranks.statistic)
    effect = (2 * u / pairs - 1) * (1 if higher else -1)
    if len(support) == 2:
        # With two tied ranks U is monotone in the number at the worse value. Condition on
        # the margins for an exact tail, important for rare failures and unequal group sizes.
        adverse = max(support) if higher else min(support)
        a, b = candidate.count(adverse), baseline.count(adverse)
        table = [[a, len(candidate) - a], [b, len(baseline) - b]]
        exact = fisher_exact(table, alternative="greater")
        return RankTest("fisher_exact", u, effect, float(exact.pvalue))
    return RankTest("mann_whitney_u", u, effect, float(ranks.pvalue))
