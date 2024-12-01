"""Strict browser API records for the local, read-only dashboard."""

from datetime import timedelta
from typing import Literal, Self

from pydantic import Field, model_validator

from .gate import MAX_COHORTS, MAX_OBSERVATIONS, GateReport, MetricReason, MetricStatus, Verdict
from .policy import Statistic
from .v1 import Build, Label, Measurement, Ring, StrictRecord, UtcTimestamp

DashboardHours = Literal[1, 6, 24, 168]
MAX_DASHBOARD_BUILDS = 12
MAX_DASHBOARD_GATES = 12


class DashboardRequest(StrictRecord):
    ring: Ring
    hours: DashboardHours = 24
    build: Build | None = None
    generated_at: UtcTimestamp


class GateReportLookup(StrictRecord):
    ring: Ring
    baseline_build: Build
    candidate_build: Build
    evaluated_at: UtcTimestamp

    @model_validator(mode="after")
    def distinct_builds(self) -> Self:
        if self.baseline_build == self.candidate_build:
            raise ValueError("baseline and candidate must be different builds")
        return self


class DashboardWindow(StrictRecord):
    start: UtcTimestamp
    end: UtcTimestamp
    hours: DashboardHours

    @model_validator(mode="after")
    def exact_window(self) -> Self:
        if self.end - self.start != timedelta(hours=self.hours):
            raise ValueError("dashboard window must match its selected duration")
        return self


class DashboardTotals(StrictRecord):
    observations: int = Field(ge=0, le=MAX_OBSERVATIONS)
    devices: int = Field(ge=0, le=MAX_OBSERVATIONS)
    latest_sample_at: UtcTimestamp | None

    @model_validator(mode="after")
    def consistent_counts(self) -> Self:
        if self.devices > self.observations:
            raise ValueError("device count cannot exceed the observation count")
        if (self.observations == 0) != (self.latest_sample_at is None):
            raise ValueError("latest sample must be absent only for an empty window")
        return self


class DashboardBuildSummary(StrictRecord):
    os_build: Build
    observations: int = Field(ge=1, le=MAX_OBSERVATIONS)
    devices: int = Field(ge=1, le=MAX_OBSERVATIONS)
    latest_sample_at: UtcTimestamp

    @model_validator(mode="after")
    def consistent_counts(self) -> Self:
        if self.devices > self.observations:
            raise ValueError("device count cannot exceed the observation count")
        return self


class DashboardCohort(StrictRecord):
    os_build: Build
    oem_model: Label
    gpu_driver_version: Label | None
    observations: int = Field(ge=1, le=MAX_OBSERVATIONS)
    devices: int = Field(ge=1, le=MAX_OBSERVATIONS)
    boot_samples: int = Field(ge=0, le=MAX_OBSERVATIONS)
    boot_p95_ms: Measurement | None
    battery_samples: int = Field(ge=0, le=MAX_OBSERVATIONS)
    battery_p95_mwh: Measurement | None
    hang_events: int = Field(ge=0)
    crash_events: int = Field(ge=0)
    idle_cpu_p05_pct: float = Field(ge=0, le=100)
    working_set_mean_mb: Measurement

    @model_validator(mode="after")
    def valid_coverage(self) -> Self:
        if self.devices > self.observations:
            raise ValueError("device count cannot exceed the observation count")
        for count, measurement in (
            (self.boot_samples, self.boot_p95_ms),
            (self.battery_samples, self.battery_p95_mwh),
        ):
            if count > self.observations or (count == 0) != (measurement is None):
                raise ValueError("measurement count and percentile must agree")
        return self


TriageMetric = Literal[
    "boot_duration_ms",
    "battery_drain_mw_hr",
    "app_hang_count",
    "app_crash_count",
]
TRIAGE_METRICS: tuple[TriageMetric, ...] = (
    "boot_duration_ms",
    "battery_drain_mw_hr",
    "app_hang_count",
    "app_crash_count",
)


class GateMetricDelta(StrictRecord):
    metric: TriageMetric
    statistic: Statistic
    baseline_value: Measurement | None
    candidate_value: Measurement | None
    delta: float | None
    delta_pct: float | None
    status: MetricStatus
    reason: MetricReason

    @model_validator(mode="after")
    def paired_values(self) -> Self:
        if (self.baseline_value is None) != (self.candidate_value is None):
            raise ValueError("baseline and candidate values must have matching coverage")
        if (self.baseline_value is None) != (self.delta is None):
            raise ValueError("delta coverage must match the comparison values")
        if self.baseline_value is None and self.delta_pct is not None:
            raise ValueError("percentage delta requires both metric values")
        return self


class GateCohortSummary(StrictRecord):
    oem_model: Label
    gpu_driver_version: Label | None
    verdict: Verdict
    metrics: tuple[GateMetricDelta, ...] = Field(
        min_length=len(TRIAGE_METRICS), max_length=len(TRIAGE_METRICS)
    )

    @model_validator(mode="after")
    def complete_headlines(self) -> Self:
        if tuple(metric.metric for metric in self.metrics) != TRIAGE_METRICS:
            raise ValueError("cohort headline metrics are missing or out of order")
        return self


class GateHistoryEntry(StrictRecord):
    baseline_build: Build
    candidate_build: Build
    evaluated_at: UtcTimestamp
    verdict: Verdict
    report_available: bool
    cohorts: tuple[GateCohortSummary, ...] = Field(default=(), max_length=MAX_COHORTS)

    @model_validator(mode="after")
    def distinct_builds(self) -> Self:
        if self.baseline_build == self.candidate_build:
            raise ValueError("baseline and candidate must be different builds")
        if not self.report_available and self.cohorts:
            raise ValueError("legacy verdicts cannot contain report cohorts")
        cohort_keys = {(cohort.oem_model, cohort.gpu_driver_version) for cohort in self.cohorts}
        if len(cohort_keys) != len(self.cohorts):
            raise ValueError("gate cohort keys must be unique")
        return self


class DashboardSnapshot(StrictRecord):
    schema_version: Literal["dashboard.v1"] = "dashboard.v1"
    generated_at: UtcTimestamp
    ring: Ring
    window: DashboardWindow
    totals: DashboardTotals
    builds: tuple[DashboardBuildSummary, ...] = Field(max_length=MAX_DASHBOARD_BUILDS)
    builds_truncated: bool
    selected_build: Build | None
    cohorts: tuple[DashboardCohort, ...] = Field(max_length=MAX_COHORTS)
    gates: tuple[GateHistoryEntry, ...] = Field(max_length=MAX_DASHBOARD_GATES)

    @model_validator(mode="after")
    def consistent_snapshot(self) -> Self:
        if self.window.end != self.generated_at:
            raise ValueError("dashboard window must end at its generation time")
        build_names = {row.os_build for row in self.builds}
        if len(build_names) != len(self.builds):
            raise ValueError("build choices must be unique")
        if self.selected_build is None:
            if self.builds or self.cohorts:
                raise ValueError("an empty selection cannot contain builds or cohorts")
        elif self.selected_build not in build_names:
            raise ValueError("selected build must be present in the build choices")
        cohort_keys = {
            (row.os_build, row.oem_model, row.gpu_driver_version) for row in self.cohorts
        }
        if len(cohort_keys) != len(self.cohorts):
            raise ValueError("dashboard cohort keys must be unique")
        if any(row.os_build not in build_names for row in self.cohorts):
            raise ValueError("cohorts must belong to visible build choices")
        gate_keys = {
            (row.baseline_build, row.candidate_build, row.evaluated_at) for row in self.gates
        }
        if len(gate_keys) != len(self.gates):
            raise ValueError("gate history keys must be unique")
        return self


DashboardProblemCode = Literal[
    "invalid_query",
    "busy",
    "unavailable",
    "capacity_exceeded",
    "build_not_found",
    "report_not_found",
    "stored_report_invalid",
]


class DashboardProblem(StrictRecord):
    error: DashboardProblemCode


def validate_stored_report(report: GateReport, lookup: GateReportLookup) -> GateReport:
    """Bind restored evidence to its immutable storage key before it leaves the API."""
    request = report.request
    if (
        request.ring != lookup.ring
        or request.baseline_build != lookup.baseline_build
        or request.candidate_build != lookup.candidate_build
        or request.evaluated_at != lookup.evaluated_at
    ):
        raise ValueError("stored report does not match its lookup key")
    return report
