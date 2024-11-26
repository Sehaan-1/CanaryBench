import json
from math import comb, sqrt
from statistics import NormalDist

import pytest
from pydantic import ValidationError

from canarybench.contracts.gate import (
    MAX_COHORTS,
    MAX_MEMBERSHIPS,
    MAX_OBSERVATIONS,
    DeviceSummary,
    MetricResult,
)
from canarybench.contracts.policy import Limits
from canarybench.regression import GateCapacityError, GatePolicy, GateReport, GateRequest, evaluate


def _device(build: str, **changes: object) -> DeviceSummary:
    return DeviceSummary.model_validate(
        {
            "os_build": build,
            "oem_model": "Model 1",
            "gpu_driver_version": None,
            "excluded": False,
            "samples": 10,
            "boot_samples": 1,
            "battery_samples": 7,
            "boot_duration_ms": 12_000,
            "battery_drain_mw_hr": 120,
            "app_hang_count": 0,
            "app_crash_count": 0,
            "idle_cpu_pct": 87,
            "working_set_mb": 2048,
            **changes,
        }
    )


def _population(**changes: object) -> list[DeviceSummary]:
    return [_device("26100.1"), _device("26100.2", **changes)] * 30


def _result(report: GateReport, name: str) -> MetricResult:
    return next(m for m in report.cohorts[0].metrics if m.metric == name)


def test_equal_constants_are_neutral_and_auditable(gate_request: GateRequest) -> None:
    report = evaluate(gate_request, _population())
    assert (report.verdict, report.reason, report.family_size) == ("PASS", "clear", 6)
    assert GateReport.model_validate_json(report.model_dump_json()) == report
    for finding in report.cohorts[0].metrics:
        assert finding.status == "PASS"
        assert finding.baseline == finding.candidate
        assert finding.baseline.devices == 30
        test = finding.evidence
        assert test is not None and test.method == "constant"
        assert test.cliffs_delta == test.delta == 0
        assert test.u_statistic == 450
        assert test.adjusted_p == test.p_value == 1
    assert _result(report, "boot_duration_ms").baseline.observations == 30
    assert _result(report, "battery_drain_mw_hr").baseline.observations == 210
    assert _result(report, "app_hang_count").baseline.observations == 300


@pytest.mark.parametrize(
    ("metric", "value", "expected", "reason"),
    [
        ("boot_duration_ms", 12_599, "PASS", "below_threshold"),
        ("boot_duration_ms", 12_600, "WARN", "warn_threshold"),
        ("boot_duration_ms", 13_200, "BLOCK", "block_threshold"),
        ("boot_duration_ms", 11_000, "PASS", "no_adverse_shift"),
        ("battery_drain_mw_hr", 132, "BLOCK", "block_threshold"),
        ("working_set_mb", 2175, "PASS", "below_threshold"),
        ("working_set_mb", 2304, "BLOCK", "block_threshold"),
        ("idle_cpu_pct", 82, "BLOCK", "block_threshold"),
        ("idle_cpu_pct", 100, "PASS", "no_adverse_shift"),
        ("app_hang_count", 0.002, "WARN", "warn_threshold"),
        ("app_crash_count", 0.005, "BLOCK", "block_threshold"),
    ],
)
def test_inclusive_limits_direction_and_effect_size(
    gate_request: GateRequest, metric: str, value: float, expected: str, reason: str
) -> None:
    report = evaluate(gate_request, _population(**{metric: value}))
    result = _result(report, metric)
    assert result.status == report.verdict == expected
    assert result.reason == reason
    test = result.evidence
    assert test is not None and test.method == "fisher_exact"
    assert test.cliffs_delta == (-1 if reason == "no_adverse_shift" else 1)
    if metric == "idle_cpu_pct":
        assert result.worse_when == "lower" and result.statistic == "p05"
        assert test.delta == value - 87
    if metric.startswith("app_"):
        assert test.delta == pytest.approx(value)
        assert test.delta_pct is None
    if metric == "boot_duration_ms":
        assert (test.warn_at, test.block_at) == (600, 1200)
        assert test.delta_pct == pytest.approx((value - 12_000) / 120)


def test_tie_and_continuity_corrected_candidate_u(gate_request: GateRequest) -> None:
    rows = [
        _device("26100.1" if side == 0 else "26100.2", working_set_mb=1000 * (i + side))
        for side in (0, 1)
        for i in (1, 2, 3)
    ] * 10
    report = evaluate(gate_request, rows)
    assert report == evaluate(gate_request, rows[::-1])
    result = _result(report, "working_set_mb")
    test = result.evidence
    assert test is not None and test.method == "mann_whitney_u"
    assert test.u_statistic == 700
    assert test.cliffs_delta == pytest.approx(5 / 9)
    tie_adjustment = sum(t**3 - t for t in (10, 20, 20, 10)) / (60 * 59)
    sd = sqrt(900 / 12 * (61 - tie_adjustment))
    p = NormalDist().cdf(-(700 - 450 - 0.5) / sd)
    assert test.p_value == pytest.approx(p)
    assert test.adjusted_p == pytest.approx(6 * p)
    assert result.status == "BLOCK"


def test_fisher_and_correction_include_all_planned_slots(gate_request: GateRequest) -> None:
    rows = [_device("26100.1")] * 30 + [_device("26100.2")] * 23
    rows.extend([_device("26100.2", app_crash_count=0.1)] * 7)
    report = evaluate(gate_request, rows)
    result = _result(report, "app_crash_count")
    test = result.evidence
    assert test is not None and test.method == "fisher_exact"
    assert test.p_value == pytest.approx(comb(30, 7) / comb(60, 7))
    assert test.adjusted_p < 0.05 < 2 * test.adjusted_p
    assert result.status == report.verdict == "BLOCK"
    # A different driver is another cohort, not part of either side of the first test.
    extra = [r.model_copy(update={"gpu_driver_version": "unknown"}) for r in _population()]
    larger = evaluate(gate_request, rows + extra)
    assert larger.family_size == 12
    assert larger.verdict == "PASS"
    assert _result(larger, "app_crash_count").reason == "not_significant"
    assert evaluate(gate_request, rows, policy=GatePolicy(alpha=0.01)).verdict == "PASS"


def test_limits_and_minimum_coverage_are_configurable(gate_request: GateRequest) -> None:
    rows = _population(boot_duration_ms=14_000)
    limits = Limits(warn_absolute=1500, block_absolute=3000, warn_pct=5, block_pct=10)
    report = evaluate(gate_request, rows, policy=GatePolicy(boot_duration_ms=limits))
    assert report.verdict == "WARN" and report.reason == "regression"
    assert report.policy.boot_duration_ms == limits
    strict = evaluate(gate_request, rows, policy=GatePolicy(min_devices=31))
    assert strict.verdict == "WARN" and strict.reason == "incomplete_coverage"
    assert all(not m.evidence for m in strict.cohorts[0].metrics)


def test_missing_or_sparse_evidence_never_becomes_zero(gate_request: GateRequest) -> None:
    empty = evaluate(gate_request, [])
    assert empty.verdict == "WARN" and empty.reason == "no_observations"
    assert not empty.cohorts and empty.family_size == 0
    rows = _population()
    rows[-1] = _device("26100.2", boot_samples=0, boot_duration_ms=None)
    report = evaluate(gate_request, rows)
    boot = _result(report, "boot_duration_ms")
    assert (boot.candidate.devices, boot.candidate.observations) == (29, 29)
    assert boot.evidence is None and boot.status == report.verdict == "WARN"
    desktop = [
        r.model_copy(update={"battery_samples": 0, "battery_drain_mw_hr": None})
        for r in _population()
    ]
    optional = evaluate(gate_request, desktop)
    assert optional.verdict == "PASS"
    battery = _result(optional, "battery_drain_mw_hr")
    assert battery.candidate.distribution is None and battery.evidence is None
    assert battery.status == "SKIP" and battery.reason == "battery_unobserved"
    assert (
        evaluate(gate_request, desktop, policy=GatePolicy(require_battery=True)).verdict == "WARN"
    )
    desktop[0] = _device("26100.1")
    assert evaluate(gate_request, desktop).verdict == "WARN"
    no_boot = [
        r.model_copy(update={"boot_samples": 0, "boot_duration_ms": None}) for r in _population()
    ]
    assert evaluate(gate_request, no_boot).verdict == "WARN"


def test_union_exclusions_and_worst_cohort_win(gate_request: GateRequest) -> None:
    rows = [*_population(), _device("26100.1", excluded=True)]
    exclusion = evaluate(gate_request, rows)
    assert exclusion.cohorts[0].baseline_excluded == 1
    assert exclusion.verdict == "WARN"
    rows.extend([_device("26100.2", oem_model="New"), _device("26100.1", oem_model="Old")])
    rows.extend(r.model_copy(update={"oem_model": "Slow"}) for r in _population(idle_cpu_pct=75))
    report = evaluate(gate_request, rows[::-1])
    assert [(c.oem_model, c.verdict) for c in report.cohorts] == [
        ("Model 1", "WARN"),
        ("New", "WARN"),
        ("Old", "WARN"),
        ("Slow", "BLOCK"),
    ]
    assert report.verdict == "BLOCK" and report.reason == "regression"


def test_inconsistent_stored_reports_are_rejected(gate_request: GateRequest) -> None:
    report = evaluate(gate_request, _population(boot_duration_ms=15_000))
    data = json.loads(report.model_dump_json())
    cohort = data["cohorts"][0]
    boot = cohort["metrics"][0]
    boot["evidence"]["adjusted_p"] = 0.75
    with pytest.raises(ValidationError, match="multiplicity"):
        GateReport.model_validate_json(json.dumps(data))
    boot["evidence"] = None
    with pytest.raises(ValidationError, match="coverage policy"):
        GateReport.model_validate_json(json.dumps(data))
    cohort["metrics"][0] = cohort["metrics"][1]
    with pytest.raises(ValidationError, match="metric definitions"):
        GateReport.model_validate_json(json.dumps(data))
    with pytest.raises(ValidationError, match="comparison family"):
        GateReport.model_validate(report.model_copy(update={"family_size": 1}))


def test_invalid_or_over_budget_snapshots_fail_whole(gate_request: GateRequest) -> None:
    row = _device("26100.1")
    with pytest.raises(ValidationError):
        evaluate(gate_request, [row.model_copy(update={"working_set_mb": float("inf")})])
    with pytest.raises(ValidationError):
        evaluate(gate_request, [row.model_copy(update={"battery_samples": 0})])
    with pytest.raises(ValueError, match="unexpected build"):
        evaluate(gate_request, [_device("99999")])
    with pytest.raises(GateCapacityError, match="memberships"):
        evaluate(gate_request, [row] * (MAX_MEMBERSHIPS + 1))
    with pytest.raises(GateCapacityError, match="observations"):
        evaluate(gate_request, [row, row.model_copy(update={"samples": MAX_OBSERVATIONS})])
    with pytest.raises(GateCapacityError, match="cohorts"):
        evaluate(
            gate_request, [_device("26100.1", oem_model=str(i)) for i in range(MAX_COHORTS + 1)]
        )
