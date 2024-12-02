"""Bounded aggregate reads never leak row identities or cross ring/window boundaries."""

from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest
from duckdb import DuckDBPyConnection

from canarybench.contracts.dashboard import DashboardRequest, GateReportLookup
from canarybench.contracts.gate import MAX_OBSERVATIONS, GateReport
from canarybench.contracts.v1 import TelemetryV1
from canarybench.storage import AnalyticsStore, GateVerdict
from canarybench.storage.dashboard import (
    DashboardBuildNotFound,
    DashboardCapacityError,
    StoredReportInvalid,
    load_snapshot,
)


def _observation(
    sample: TelemetryV1,
    *,
    device: int,
    captured_at: datetime,
    **changes: object,
) -> TelemetryV1:
    payload = cast(dict[str, object], sample.model_dump())
    payload.update(
        {
            "device_id_hash": f"{device:064x}",
            "ring": "canary",
            "os_build": "26100.1",
            "oem_model": "O'Malley 14",
            "gpu_driver_version": None,
            "captured_at": captured_at,
            **changes,
        }
    )
    return TelemetryV1.model_validate(payload)


def test_snapshot_uses_half_open_window_and_bounded_all_build_cohorts(
    store: AnalyticsStore, sample: TelemetryV1
) -> None:
    start = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    end = datetime(2026, 4, 1, 1, 0, tzinfo=UTC)
    rows = [
        _observation(
            sample,
            device=1,
            captured_at=start,
            boot_duration_ms=100,
            battery_drain_mw_hr=None,
            app_hang_count=1,
            idle_cpu_pct=20,
            working_set_mb=400,
        ),
        _observation(
            sample,
            device=1,
            captured_at=datetime(2026, 4, 1, 0, 30, tzinfo=UTC),
            boot_duration_ms=None,
            battery_drain_mw_hr=0,
            app_hang_count=0,
            app_crash_count=0,
            idle_cpu_pct=30,
            working_set_mb=600,
        ),
        _observation(
            sample,
            device=2,
            captured_at=datetime(2026, 4, 1, 0, 45, tzinfo=UTC),
            boot_duration_ms=300,
            battery_drain_mw_hr=None,
            app_hang_count=2,
            app_crash_count=1,
            idle_cpu_pct=10,
            working_set_mb=800,
        ),
        _observation(
            sample,
            device=3,
            captured_at=datetime(2026, 4, 1, 0, 59, tzinfo=UTC),
            os_build="26100.2",
            boot_duration_ms=0,
            battery_drain_mw_hr=0,
            app_hang_count=0,
            app_crash_count=0,
            idle_cpu_pct=0,
            working_set_mb=0,
        ),
        _observation(
            sample,
            device=1,
            captured_at=datetime(2026, 4, 1, 0, 58, tzinfo=UTC),
            ring="beta",
            os_build="26100.9",
        ),
        _observation(
            sample,
            device=4,
            captured_at=end,
            os_build="26100.3",
        ),
    ]
    assert store.insert_telemetry(rows) == len(rows)

    latest = store.dashboard_snapshot(DashboardRequest(ring="canary", hours=1, generated_at=end))
    assert latest.totals.observations == 4
    assert latest.totals.devices == 3
    assert latest.totals.latest_sample_at == datetime(2026, 4, 1, 0, 59, tzinfo=UTC)
    assert [build.os_build for build in latest.builds] == ["26100.2", "26100.1"]
    assert latest.selected_build == "26100.2"
    assert {cohort.os_build for cohort in latest.cohorts} == {"26100.1", "26100.2"}
    by_build = {cohort.os_build: cohort for cohort in latest.cohorts}
    candidate = by_build["26100.2"]
    assert (candidate.observations, candidate.devices) == (1, 1)
    assert candidate.boot_samples == candidate.battery_samples == 1
    assert candidate.boot_p95_ms == candidate.battery_p95_mwh == 0
    assert by_build["26100.1"].observations == 3

    baseline = store.dashboard_snapshot(
        DashboardRequest(ring="canary", hours=1, build="26100.1", generated_at=end)
    )
    (cohort,) = baseline.cohorts
    assert (cohort.observations, cohort.devices) == (3, 2)
    assert cohort.boot_samples == 2 and cohort.boot_p95_ms == pytest.approx(290)
    assert cohort.battery_samples == 1 and cohort.battery_p95_mwh == 0
    assert cohort.hang_events == 3 and cohort.crash_events == 1
    serialized = baseline.model_dump_json()
    assert "device_id_hash" not in serialized
    assert all(row.device_id_hash not in serialized for row in rows)

    beta = store.dashboard_snapshot(DashboardRequest(ring="beta", hours=1, generated_at=end))
    assert beta.totals.observations == beta.totals.devices == 1
    assert beta.builds[0].os_build == "26100.9"


def test_unfiltered_cohorts_are_limited_to_visible_build_choices(
    store: AnalyticsStore, sample: TelemetryV1
) -> None:
    end = datetime(2026, 4, 1, 1, 0, tzinfo=UTC)
    rows = [
        _observation(
            sample,
            device=index + 1,
            captured_at=datetime(2026, 4, 1, 0, index, tzinfo=UTC),
            os_build=f"26100.{index}",
            oem_model=f"OEM {index}",
            gpu_driver_version=f"{index}.0",
        )
        for index in range(13)
    ]
    assert store.insert_telemetry(rows) == len(rows)

    snapshot = store.dashboard_snapshot(DashboardRequest(ring="canary", hours=1, generated_at=end))
    visible_builds = {build.os_build for build in snapshot.builds}
    assert snapshot.builds_truncated and len(visible_builds) == 12
    assert {cohort.os_build for cohort in snapshot.cohorts} == visible_builds


def test_empty_window_and_build_not_found_are_explicit(
    store: AnalyticsStore,
) -> None:
    request = DashboardRequest(
        ring="canary", generated_at=datetime(2026, 4, 1, tzinfo=UTC), hours=6
    )
    empty = store.dashboard_snapshot(request)
    assert empty.totals.observations == empty.totals.devices == 0
    assert empty.totals.latest_sample_at is None
    assert empty.builds == ()
    assert empty.cohorts == ()
    assert empty.selected_build is None

    with pytest.raises(DashboardBuildNotFound):
        store.dashboard_snapshot(request.model_copy(update={"build": "26100.1"}))


def test_capacity_rejects_the_whole_snapshot_before_follow_on_queries() -> None:
    class Cursor:
        def fetchone(self) -> tuple[int]:
            return (MAX_OBSERVATIONS + 1,)

    class CountOnlyDb:
        def __init__(self) -> None:
            self.statements: list[str] = []

        def execute(self, statement: str, params: object) -> Cursor:
            self.statements.append(statement)
            assert "LIMIT $sample_limit" in statement
            return Cursor()

    request = DashboardRequest(
        ring="canary", generated_at=datetime(2026, 4, 1, tzinfo=UTC), hours=1
    )
    database = CountOnlyDb()
    with pytest.raises(DashboardCapacityError):
        load_snapshot(database, request)  # type: ignore[arg-type]
    assert len(database.statements) == 1


def test_invalid_scan_timeout_is_rejected(store: AnalyticsStore) -> None:
    request = DashboardRequest(
        ring="canary", generated_at=datetime(2026, 4, 1, tzinfo=UTC), hours=1
    )
    with pytest.raises(ValueError, match="timeout"):
        store.dashboard_snapshot(request, timeout_s=True)


def test_saved_report_is_revalidated_and_legacy_verdict_has_no_report(
    db: DuckDBPyConnection, store: AnalyticsStore
) -> None:
    fixture_path = Path(__file__).parents[1] / "schemas/dashboard/v1/examples/gate-report.json"
    report = GateReport.model_validate_json(fixture_path.read_text(encoding="utf-8"))
    request = report.request
    stored = store.run_gate(request, lambda _request, _devices: report)
    assert stored == report
    lookup = GateReportLookup(
        ring=request.ring,
        baseline_build=request.baseline_build,
        candidate_build=request.candidate_build,
        evaluated_at=request.evaluated_at,
    )
    assert store.dashboard_gate_report(lookup) == report

    snapshot = store.dashboard_snapshot(
        DashboardRequest(ring=request.ring, hours=1, generated_at=request.evaluated_at)
    )
    history = next(
        entry for entry in snapshot.gates if entry.candidate_build == request.candidate_build
    )
    assert history.report_available and len(history.cohorts) == len(report.cohorts)
    boot = history.cohorts[0].metrics[0]
    assert (boot.metric, boot.statistic, boot.status) == ("boot_duration_ms", "p95", "PASS")
    assert (boot.baseline_value, boot.candidate_value, boot.delta) == (500, 490, -10)

    mismatched_request = request.model_copy(update={"candidate_build": "22621.9"})
    mismatched_report = report.model_copy(update={"request": mismatched_request})
    db.execute(
        """
        UPDATE ring_canary.build_gate_verdicts SET report_json = $report_json
        WHERE baseline_build = $baseline AND candidate_build = $candidate
          AND evaluated_at = $evaluated_at
        """,
        {
            "report_json": mismatched_report.model_dump_json(),
            "baseline": lookup.baseline_build,
            "candidate": lookup.candidate_build,
            "evaluated_at": lookup.evaluated_at,
        },
    )
    with pytest.raises(StoredReportInvalid):
        store.dashboard_gate_report(lookup)
    with pytest.raises(StoredReportInvalid):
        store.dashboard_snapshot(
            DashboardRequest(ring=request.ring, hours=1, generated_at=request.evaluated_at)
        )
    db.execute(
        """
        UPDATE ring_canary.build_gate_verdicts SET report_json = $report_json
        WHERE baseline_build = $baseline AND candidate_build = $candidate
          AND evaluated_at = $evaluated_at
        """,
        {
            "report_json": report.model_dump_json(),
            "baseline": lookup.baseline_build,
            "candidate": lookup.candidate_build,
            "evaluated_at": lookup.evaluated_at,
        },
    )

    legacy = GateVerdict(
        ring="canary",
        baseline_build="22621.0",
        candidate_build="22621.2",
        evaluated_at=request.evaluated_at,
        verdict="PASS",
    )
    assert store.record_verdict(legacy)
    legacy_lookup = GateReportLookup(
        ring=legacy.ring,
        baseline_build=legacy.baseline_build,
        candidate_build=legacy.candidate_build,
        evaluated_at=legacy.evaluated_at,
    )
    assert store.dashboard_gate_report(legacy_lookup) is None
    snapshot = store.dashboard_snapshot(
        DashboardRequest(ring=request.ring, hours=1, generated_at=request.evaluated_at)
    )
    legacy_entry = next(
        entry for entry in snapshot.gates if entry.candidate_build == legacy.candidate_build
    )
    assert not legacy_entry.report_available and legacy_entry.cohorts == ()
