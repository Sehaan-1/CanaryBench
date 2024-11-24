"""Snapshot and audit records with shared gate outcome invariants. No numeric or DB imports."""

from collections.abc import Iterable
from datetime import timedelta
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from .policy import METRICS, Direction, GatePolicy, Metric, MetricSpec, Statistic
from .v1 import Build, Label, Measurement, Ring, StrictRecord, UtcTimestamp

MAX_OBSERVATIONS = 1_000_000
MAX_MEMBERSHIPS = 50_000
MAX_COHORTS = 128

Verdict = Literal["PASS", "WARN", "BLOCK"]
GateReason = Literal["no_observations", "incomplete_coverage", "regression", "clear"]
MetricStatus = Verdict | Literal["SKIP"]
MetricReason = Literal[
    "battery_unobserved",
    "insufficient_devices",
    "no_adverse_shift",
    "below_threshold",
    "not_significant",
    "warn_threshold",
    "block_threshold",
]
Method = Literal["mann_whitney_u", "fisher_exact", "constant"]
Probability = Annotated[float, Field(ge=0, le=1)]


class GateCapacityError(ValueError):
    """The whole snapshot must fit; never evaluate a truncated population."""


class GateRequest(StrictRecord):
    ring: Ring
    source_ring: Ring = Field(default_factory=lambda data: data["ring"])
    baseline_build: Build
    candidate_build: Build
    start: UtcTimestamp
    end: UtcTimestamp
    evaluated_at: UtcTimestamp = Field(default_factory=lambda data: data["end"])

    @model_validator(mode="after")
    def comparable(self) -> Self:
        if self.baseline_build == self.candidate_build:
            raise ValueError("baseline and candidate must be different builds")
        if not timedelta(0) < self.end - self.start <= timedelta(days=7):
            raise ValueError("expected a nonempty window of at most seven days")
        if self.evaluated_at < self.end:
            raise ValueError("evaluation cannot precede the end of the evidence window")
        return self


class DeviceSummary(StrictRecord):
    """One membership. Counts here are per-observation means, not raw event totals."""

    os_build: Build
    oem_model: Label
    gpu_driver_version: Label | None
    excluded: bool
    samples: int = Field(ge=1, le=MAX_OBSERVATIONS)
    boot_samples: int = Field(ge=0)
    battery_samples: int = Field(ge=0)
    boot_duration_ms: Measurement | None
    battery_drain_mw_hr: Measurement | None
    app_hang_count: Measurement
    app_crash_count: Measurement
    idle_cpu_pct: float = Field(ge=0, le=100)
    working_set_mb: Measurement

    @model_validator(mode="after")
    def valid_coverage(self) -> Self:
        for count, mean in (
            (self.boot_samples, self.boot_duration_ms),
            (self.battery_samples, self.battery_drain_mw_hr),
        ):
            if count > self.samples or (count == 0) != (mean is None):
                raise ValueError("invalid measurement coverage")
        return self


class Distribution(StrictRecord):
    mean: Measurement
    p05: Measurement
    p50: Measurement
    p95: Measurement
    p99: Measurement


class SideSummary(StrictRecord):
    devices: int = Field(ge=0, le=MAX_MEMBERSHIPS)
    observations: int = Field(ge=0, le=MAX_OBSERVATIONS)
    distribution: Distribution | None

    @model_validator(mode="after")
    def valid_coverage(self) -> Self:
        if (self.devices == 0) != (self.distribution is None):
            raise ValueError("only empty populations have a null distribution")
        if self.observations < self.devices or (not self.devices and self.observations):
            raise ValueError("invalid observation count")
        return self


class Evidence(StrictRecord):
    method: Method
    u_statistic: float = Field(ge=0)
    cliffs_delta: float = Field(ge=-1, le=1)
    p_value: Probability
    adjusted_p: Probability
    delta: float
    delta_pct: float | None
    warn_at: float = Field(gt=0)
    block_at: float = Field(gt=0)


class MetricResult(StrictRecord):
    metric: Metric
    statistic: Statistic
    worse_when: Direction
    baseline: SideSummary
    candidate: SideSummary
    evidence: Evidence | None
    status: MetricStatus
    reason: MetricReason


def metric_outcome(
    spec: MetricSpec, counts: tuple[int, int], evidence: Evidence | None, policy: GatePolicy
) -> tuple[MetricStatus, MetricReason]:
    """Use the same rules to issue a decision and to verify a restored report."""
    if (evidence is None) != (min(counts) < policy.min_devices):
        raise ValueError("test evidence does not match the coverage policy")
    if evidence is None:
        if spec.name == "battery_drain_mw_hr" and not policy.require_battery and not any(counts):
            return "SKIP", "battery_unobserved"
        return "WARN", "insufficient_devices"
    harm = evidence.delta if spec.worse_when == "higher" else -evidence.delta
    if harm <= 0 or evidence.cliffs_delta <= 0:
        return "PASS", "no_adverse_shift"
    if harm < evidence.warn_at:
        return "PASS", "below_threshold"
    if evidence.adjusted_p > policy.alpha:
        return "PASS", "not_significant"
    if harm >= evidence.block_at:
        return "BLOCK", "block_threshold"
    return "WARN", "warn_threshold"


def worst_verdict(statuses: Iterable[MetricStatus], *, incomplete: bool = False) -> Verdict:
    worst: Verdict = "WARN" if incomplete else "PASS"
    for status in statuses:
        if status == "BLOCK":
            return "BLOCK"
        if status == "WARN":
            worst = "WARN"
    return worst


class CohortResult(StrictRecord):
    oem_model: Label
    gpu_driver_version: Label | None
    baseline_excluded: int = Field(ge=0, le=MAX_MEMBERSHIPS)
    candidate_excluded: int = Field(ge=0, le=MAX_MEMBERSHIPS)
    metrics: tuple[MetricResult, ...] = Field(min_length=len(METRICS), max_length=len(METRICS))
    verdict: Verdict

    @model_validator(mode="after")
    def complete(self) -> Self:
        if tuple((m.metric, m.statistic, m.worse_when) for m in self.metrics) != METRICS:
            raise ValueError("incomplete or inconsistent metric definitions")
        if self.verdict != worst_verdict(
            (m.status for m in self.metrics),
            incomplete=self.baseline_excluded + self.candidate_excluded > 0,
        ):
            raise ValueError("cohort verdict does not match the metric outcomes")
        return self


def gate_outcome(cohorts: tuple[CohortResult, ...]) -> tuple[Verdict, GateReason]:
    if not cohorts:
        return "WARN", "no_observations"
    verdict = worst_verdict(c.verdict for c in cohorts)
    if any(m.reason in {"warn_threshold", "block_threshold"} for c in cohorts for m in c.metrics):
        return verdict, "regression"
    if verdict == "WARN":
        return verdict, "incomplete_coverage"
    return verdict, "clear"


class GateReport(StrictRecord):
    schema_version: Literal["gate.v1"] = "gate.v1"
    request: GateRequest
    policy: GatePolicy
    family_size: int = Field(ge=0, le=MAX_COHORTS * len(METRICS))
    cohorts: tuple[CohortResult, ...] = Field(max_length=MAX_COHORTS)
    verdict: Verdict
    reason: GateReason

    @model_validator(mode="after")
    def consistent(self) -> Self:
        keys = {(c.oem_model, c.gpu_driver_version) for c in self.cohorts}
        if len(keys) != len(self.cohorts) or self.family_size != len(keys) * len(METRICS):
            raise ValueError("invalid comparison family")
        if (self.verdict, self.reason) != gate_outcome(self.cohorts):
            raise ValueError("gate verdict does not match the cohort outcomes")
        for cohort in self.cohorts:
            for spec, result in zip(METRICS, cohort.metrics, strict=True):
                counts = result.baseline.devices, result.candidate.devices
                test = result.evidence
                if test and test.adjusted_p != min(1.0, test.p_value * self.family_size):
                    raise ValueError("incorrect multiplicity adjustment")
                if (result.status, result.reason) != metric_outcome(
                    spec, counts, test, self.policy
                ):
                    raise ValueError("metric outcome is inconsistent with its evidence")
        return self
