"""Pure build comparisons. The caller supplies one complete, independent-device snapshot."""

from collections import defaultdict
from collections.abc import Sequence
from math import isfinite

from canarybench.contracts.gate import (
    MAX_COHORTS,
    MAX_MEMBERSHIPS,
    MAX_OBSERVATIONS,
    CohortResult,
    DeviceSummary,
    Evidence,
    GateCapacityError,
    GateReport,
    GateRequest,
    MetricResult,
    SideSummary,
    gate_outcome,
    metric_outcome,
    worst_verdict,
)
from canarybench.contracts.policy import DEFAULT_POLICY, METRICS, GatePolicy, Metric, MetricSpec

from .statistics import describe, rank_test


def _values(rows: list[DeviceSummary], metric: Metric) -> tuple[list[float], SideSummary]:
    values: list[float] = []
    observations = 0
    for row in rows:
        value: float | None = getattr(row, metric)
        if value is None:
            continue
        values.append(value)
        if metric == "boot_duration_ms":
            observations += row.boot_samples
        elif metric == "battery_drain_mw_hr":
            observations += row.battery_samples
        else:
            observations += row.samples
    return values, describe(values, observations)


def _compare(
    spec: MetricSpec,
    baseline: list[DeviceSummary],
    candidate: list[DeviceSummary],
    policy: GatePolicy,
    family_size: int,
) -> MetricResult:
    before, left = _values(baseline, spec.name)
    after, right = _values(candidate, spec.name)
    counts = left.devices, right.devices
    evidence = None
    if min(counts) >= policy.min_devices:
        base: float = getattr(left.distribution, spec.statistic)
        current: float = getattr(right.distribution, spec.statistic)
        delta = current - base
        percent = delta / base * 100 if base else None
        limits = policy.limits(spec.name)
        test = rank_test(before, after, spec.worse_when)
        evidence = Evidence(
            method=test.method,
            u_statistic=test.u_statistic,
            cliffs_delta=test.cliffs_delta,
            p_value=test.p_value,
            adjusted_p=min(1.0, test.p_value * family_size),
            delta=delta,
            delta_pct=percent if percent is not None and isfinite(percent) else None,
            warn_at=max(limits.warn_absolute, base * limits.warn_pct / 100),
            block_at=max(limits.block_absolute, base * limits.block_pct / 100),
        )
    status, reason = metric_outcome(spec, counts, evidence, policy)
    return MetricResult(
        metric=spec.name,
        statistic=spec.statistic,
        worse_when=spec.worse_when,
        baseline=left,
        candidate=right,
        evidence=evidence,
        status=status,
        reason=reason,
    )


def _cohort(
    request: GateRequest, rows: list[DeviceSummary], policy: GatePolicy, family_size: int
) -> CohortResult:
    baseline = [r for r in rows if r.os_build == request.baseline_build and not r.excluded]
    candidate = [r for r in rows if r.os_build == request.candidate_build and not r.excluded]
    baseline_excluded = sum(r.os_build == request.baseline_build and r.excluded for r in rows)
    candidate_excluded = sum(r.os_build == request.candidate_build and r.excluded for r in rows)
    metrics = tuple(_compare(spec, baseline, candidate, policy, family_size) for spec in METRICS)
    return CohortResult(
        oem_model=rows[0].oem_model,
        gpu_driver_version=rows[0].gpu_driver_version,
        baseline_excluded=baseline_excluded,
        candidate_excluded=candidate_excluded,
        metrics=metrics,
        verdict=worst_verdict(
            (m.status for m in metrics), incomplete=baseline_excluded + candidate_excluded > 0
        ),
    )


def evaluate(
    request: GateRequest,
    devices: Sequence[DeviceSummary],
    *,
    policy: GatePolicy = DEFAULT_POLICY,
) -> GateReport:
    """Evaluate the union of hardware cohorts. Never sample, truncate or pool a missing side."""
    request = GateRequest.model_validate(request)
    policy = GatePolicy.model_validate(policy)
    if not isinstance(devices, Sequence) or isinstance(devices, (str, bytes, bytearray)):
        raise TypeError("expected a sequence of device summaries")
    if len(devices) > MAX_MEMBERSHIPS:
        raise GateCapacityError("too many device memberships")
    groups: dict[tuple[str, str | None], list[DeviceSummary]] = defaultdict(list)
    observations = 0
    for device in devices:
        row = DeviceSummary.model_validate(device)
        if row.os_build not in (request.baseline_build, request.candidate_build):
            raise ValueError("unexpected build in the comparison snapshot")
        observations += row.samples
        if observations > MAX_OBSERVATIONS:
            raise GateCapacityError("too many observations")
        groups[row.oem_model, row.gpu_driver_version].append(row)
        if len(groups) > MAX_COHORTS:
            raise GateCapacityError("too many hardware cohorts")

    # Count all planned comparisons, not just the ones that happened to show harm.
    family_size = len(groups) * len(METRICS)
    cohorts = tuple(
        _cohort(request, groups[key], policy, family_size)
        for key in sorted(groups, key=lambda k: (k[0], k[1] or ""))
    )
    verdict, reason = gate_outcome(cohorts)
    return GateReport(
        request=request,
        policy=policy,
        family_size=family_size,
        cohorts=cohorts,
        verdict=verdict,
        reason=reason,
    )
