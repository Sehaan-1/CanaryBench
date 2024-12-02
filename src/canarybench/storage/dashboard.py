"""Fixed, bounded read queries for telemetry snapshots and saved gate evidence."""

from datetime import timedelta
from math import isfinite
from typing import cast

from duckdb import DuckDBPyConnection
from pydantic import BaseModel, ValidationError

from canarybench.contracts.dashboard import (
    MAX_DASHBOARD_BUILDS,
    MAX_DASHBOARD_GATES,
    TRIAGE_METRICS,
    DashboardBuildSummary,
    DashboardCohort,
    DashboardRequest,
    DashboardSnapshot,
    DashboardTotals,
    GateCohortSummary,
    GateHistoryEntry,
    GateMetricDelta,
    GateReportLookup,
    validate_stored_report,
)
from canarybench.contracts.gate import MAX_COHORTS, MAX_OBSERVATIONS, GateReport

from .gates import _scan_deadline
from .migrations import for_ring, read_sql

_DASHBOARD_SCAN_TIMEOUT_S = 1.75
_SAMPLE_LIMIT = MAX_OBSERVATIONS + 1
_BUILD_LIMIT = MAX_DASHBOARD_BUILDS + 1
_COHORT_LIMIT = MAX_COHORTS + 1


class DashboardCapacityError(ValueError):
    """The requested data exceeds a dashboard bound and must not be truncated."""


class DashboardBuildNotFound(LookupError):
    """The requested build is outside the current window or visible build choices."""


class StoredReportInvalid(RuntimeError):
    """A stored evidence payload failed validation or did not match its immutable key."""


def _records(db: DuckDBPyConnection, statement: str, params: object) -> list[dict[str, object]]:
    cursor = db.execute(statement, params)
    if cursor.description is None:
        raise RuntimeError("dashboard query did not return named columns")
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def _validate_rows(model: type[BaseModel], rows: list[dict[str, object]]) -> tuple[object, ...]:
    return tuple(model.model_validate(row) for row in rows)


def _headline_cohorts(report: GateReport) -> tuple[GateCohortSummary, ...]:
    summaries: list[GateCohortSummary] = []
    for cohort in report.cohorts:
        by_metric = {result.metric: result for result in cohort.metrics}
        metrics: list[GateMetricDelta] = []
        for name in TRIAGE_METRICS:
            result = by_metric[name]
            baseline_distribution = result.baseline.distribution
            candidate_distribution = result.candidate.distribution
            baseline_value = (
                None
                if baseline_distribution is None
                else getattr(baseline_distribution, result.statistic)
            )
            candidate_value = (
                None
                if candidate_distribution is None
                else getattr(candidate_distribution, result.statistic)
            )
            delta = (
                None
                if baseline_value is None or candidate_value is None
                else (
                    result.evidence.delta
                    if result.evidence is not None
                    else candidate_value - baseline_value
                )
            )
            if delta is None or baseline_value in (None, 0):
                delta_pct = None
            elif result.evidence is not None:
                delta_pct = result.evidence.delta_pct
            else:
                percentage = delta / baseline_value * 100
                delta_pct = percentage if isfinite(percentage) else None
            metrics.append(
                GateMetricDelta(
                    metric=name,
                    statistic=result.statistic,
                    baseline_value=baseline_value,
                    candidate_value=candidate_value,
                    delta=delta,
                    delta_pct=delta_pct,
                    status=result.status,
                    reason=result.reason,
                )
            )
        summaries.append(
            GateCohortSummary(
                oem_model=cohort.oem_model,
                gpu_driver_version=cohort.gpu_driver_version,
                verdict=cohort.verdict,
                metrics=tuple(metrics),
            )
        )
    return tuple(summaries)


def _restore_report(value: object, lookup: GateReportLookup) -> GateReport | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise StoredReportInvalid("stored report is not UTF-8 JSON")
    try:
        report = GateReport.model_validate_json(value)
        return validate_stored_report(report, lookup)
    except (ValidationError, ValueError, TypeError) as exc:
        raise StoredReportInvalid("stored report failed validation") from exc


def load_snapshot(db: DuckDBPyConnection, request: DashboardRequest) -> DashboardSnapshot:
    """Read one complete window; the caller owns the surrounding transaction/deadline."""
    request = DashboardRequest.model_validate(request)
    end_at = request.generated_at
    start_at = end_at - timedelta(hours=request.hours)
    params = {"start_at": start_at, "end_at": end_at}
    ring = request.ring

    sample_count = db.execute(
        for_ring(read_sql("dashboard_count.sql"), ring),
        {**params, "sample_limit": _SAMPLE_LIMIT},
    ).fetchone()
    if sample_count is None or type(sample_count[0]) is not int:
        raise RuntimeError("dashboard sample count is unavailable")
    if sample_count[0] > MAX_OBSERVATIONS:
        raise DashboardCapacityError("narrow the time window to at most one million observations")

    totals_rows = _records(db, for_ring(read_sql("dashboard_totals.sql"), ring), params)
    if len(totals_rows) != 1:
        raise RuntimeError("dashboard totals query returned an unexpected row count")
    totals = DashboardTotals.model_validate(totals_rows[0])

    build_rows = _records(
        db,
        for_ring(read_sql("dashboard_builds.sql"), ring),
        {**params, "build_limit": _BUILD_LIMIT},
    )
    builds_truncated = len(build_rows) > MAX_DASHBOARD_BUILDS
    builds = cast(
        tuple[DashboardBuildSummary, ...],
        _validate_rows(DashboardBuildSummary, build_rows[:MAX_DASHBOARD_BUILDS]),
    )
    visible_builds = {row.os_build for row in builds}
    if request.build is not None and request.build not in visible_builds:
        raise DashboardBuildNotFound("select a build in the current window")
    selected_build = request.build or (builds[0].os_build if builds else None)

    cohorts: tuple[DashboardCohort, ...] = ()
    if selected_build is not None:
        cohort_params: dict[str, object] = {**params, "cohort_limit": _COHORT_LIMIT}
        cohort_query = "dashboard_cohorts.sql"
        if request.build is not None:
            cohort_query = "dashboard_cohorts_for_build.sql"
            cohort_params["selected_build"] = request.build
        else:
            cohort_params["build_limit"] = MAX_DASHBOARD_BUILDS
        cohort_rows = _records(db, for_ring(read_sql(cohort_query), ring), cohort_params)
        if len(cohort_rows) > MAX_COHORTS:
            raise DashboardCapacityError("current window has more than 128 hardware cohorts")
        cohorts = cast(tuple[DashboardCohort, ...], _validate_rows(DashboardCohort, cohort_rows))

    gate_rows = _records(
        db,
        for_ring(read_sql("dashboard_gates.sql"), ring),
        {"gate_limit": MAX_DASHBOARD_GATES},
    )
    gates: list[GateHistoryEntry] = []
    for row in gate_rows:
        lookup = GateReportLookup.model_validate(
            {
                "ring": ring,
                "baseline_build": row["baseline_build"],
                "candidate_build": row["candidate_build"],
                "evaluated_at": row["evaluated_at"],
            }
        )
        report = _restore_report(row["report_json"], lookup)
        gates.append(
            GateHistoryEntry.model_validate(
                {
                    "baseline_build": lookup.baseline_build,
                    "candidate_build": lookup.candidate_build,
                    "evaluated_at": lookup.evaluated_at,
                    "verdict": row["verdict"],
                    "report_available": report is not None,
                    "cohorts": () if report is None else _headline_cohorts(report),
                }
            )
        )
    gate_summaries = tuple(gates)

    return DashboardSnapshot.model_validate(
        {
            "generated_at": end_at,
            "ring": ring,
            "window": {"start": start_at, "end": end_at, "hours": request.hours},
            "totals": totals,
            "builds": builds,
            "builds_truncated": builds_truncated,
            "selected_build": selected_build,
            "cohorts": cohorts,
            "gates": gate_summaries,
        }
    )


def read_gate_report(db: DuckDBPyConnection, lookup: GateReportLookup) -> GateReport | None:
    """Restore one report and re-check both its schema and its immutable storage identity."""
    lookup = GateReportLookup.model_validate(lookup)
    row = db.execute(
        for_ring(read_sql("dashboard_gate_report.sql"), lookup.ring),
        {
            "baseline_build": lookup.baseline_build,
            "candidate_build": lookup.candidate_build,
            "evaluated_at": lookup.evaluated_at,
        },
    ).fetchone()
    if row is None:
        return None
    return _restore_report(row[0], lookup)


def bounded_snapshot(
    db: DuckDBPyConnection,
    request: DashboardRequest,
    *,
    timeout_s: float = _DASHBOARD_SCAN_TIMEOUT_S,
) -> DashboardSnapshot:
    """Run a snapshot under a cooperative deadline on the connection's owner thread."""
    with _scan_deadline(db, timeout_s=min(timeout_s, _DASHBOARD_SCAN_TIMEOUT_S)):
        return load_snapshot(db, request)


def bounded_gate_report(
    db: DuckDBPyConnection,
    lookup: GateReportLookup,
    *,
    timeout_s: float = _DASHBOARD_SCAN_TIMEOUT_S,
) -> GateReport | None:
    """Bound report restoration using the same interrupt-safe connection discipline."""
    with _scan_deadline(db, timeout_s=min(timeout_s, _DASHBOARD_SCAN_TIMEOUT_S)):
        return read_gate_report(db, lookup)
