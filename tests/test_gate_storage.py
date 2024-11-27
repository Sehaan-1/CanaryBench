from datetime import timedelta
from functools import partial
from pathlib import Path

import pytest
from duckdb import DuckDBPyConnection

from canarybench.contracts.v1 import TelemetryV1
from canarybench.regression import GatePolicy, GateReport, GateRequest, evaluate
from canarybench.storage import AnalyticsStore, GateVerdict, VerdictConflictError, connect


def _row(
    sample: TelemetryV1,
    gate: GateRequest,
    device: int,
    seconds: int,
    **changes: object,
) -> TelemetryV1:
    return sample.model_copy(
        update={
            "device_id_hash": f"{device:064x}",
            "captured_at": gate.start + timedelta(seconds=seconds),
            "os_build": gate.baseline_build,
            "gpu_driver_version": None,
            "oem_model": "O'Malley 14",
            **changes,
        }
    )


def test_raw_half_open_window_equal_device_weights_and_destination(
    db: DuckDBPyConnection, store: AnalyticsStore, gate_request: GateRequest, sample: TelemetryV1
) -> None:
    gate = gate_request.model_copy(update={"ring": "beta"})
    row = partial(_row, sample, gate)
    assert store.refresh_hourly(gate.start, gate.start + timedelta(hours=1)) == 0
    rows = [
        row(1, 0, boot_duration_ms=10_000, battery_drain_mw_hr=None, app_hang_count=0),
        row(
            1,
            60,
            boot_duration_ms=None,
            battery_drain_mw_hr=20,
            app_hang_count=4,
            bios_version=None,
        ),
        row(2, 599, boot_duration_ms=20_000, battery_drain_mw_hr=0, app_hang_count=0),
        row(3, 0, os_build=gate.candidate_build),
        row(1, -1, os_build=gate.candidate_build),
        row(1, 600, os_build=gate.candidate_build),
        row(1, 0, ring="beta", os_build=gate.candidate_build),
        row(1, 180, os_build="99999"),
    ]
    assert store.insert_telemetry(rows) == 8
    assert store.insert_telemetry(rows) == 0
    report = store.run_gate(gate, evaluate)
    assert report.verdict == "WARN"
    (cohort,) = report.cohorts
    assert cohort.gpu_driver_version is None and cohort.oem_model == "O'Malley 14"
    assert cohort.baseline_excluded == cohort.candidate_excluded == 0
    results = {m.metric: m for m in cohort.metrics}
    boot = results["boot_duration_ms"]
    assert (boot.baseline.observations, boot.baseline.devices, boot.candidate.devices) == (2, 2, 1)
    stats = boot.baseline.distribution
    assert stats is not None and (stats.p50, stats.p95, stats.p99) == (15_000, 19_500, 19_900)
    battery = results["battery_drain_mw_hr"].baseline
    assert battery.distribution and battery.distribution.mean == 10 and battery.observations == 2
    hangs = results["app_hang_count"].baseline
    assert hangs.distribution and hangs.distribution.mean == 1 and hangs.observations == 3
    assert db.execute("SELECT count(*) FROM hourly_cohort_rollups").fetchone() == (0,)
    (stored,) = db.execute("""
        SELECT ring, baseline_build, candidate_build, evaluated_at, verdict, report_json
        FROM build_gate_verdicts
    """).fetchall()
    assert stored[:5] == ("beta", "26100.1", "26100.2", gate.end, "WARN")
    assert GateReport.model_validate_json(stored[5]) == report
    assert "device_id_hash" not in stored[5] and rows[0].device_id_hash not in stored[5]


def test_repeated_samples_never_satisfy_device_minimum(
    store: AnalyticsStore, gate_request: GateRequest, sample: TelemetryV1
) -> None:
    store.insert_telemetry(
        [
            _row(sample, gate_request, side, second, os_build=build)
            for side, build in enumerate(
                (gate_request.baseline_build, gate_request.candidate_build)
            )
            for second in range(100)
        ]
    )
    report = store.run_gate(gate_request, evaluate, dry_run=True)
    for result in report.cohorts[0].metrics:
        assert result.baseline.devices == result.candidate.devices == 1
        assert result.baseline.observations == result.candidate.observations == 100
        assert result.status == "WARN" and result.evidence is None


def test_switching_devices_excluded_from_both_builds_and_driver_buckets(
    store: AnalyticsStore, gate_request: GateRequest, sample: TelemetryV1
) -> None:
    row = partial(_row, sample, gate_request)
    store.insert_telemetry(
        [
            row(1, 0),
            row(1, 60, os_build=gate_request.candidate_build),
            row(2, 0),
            row(2, 60, gpu_driver_version="unknown"),
            row(3, 0),
            row(4, 0, os_build=gate_request.candidate_build),
        ]
    )
    report = store.run_gate(gate_request, evaluate)
    null_driver, literal_driver = report.cohorts
    assert null_driver.gpu_driver_version is None and literal_driver.gpu_driver_version == "unknown"
    assert (null_driver.baseline_excluded, null_driver.candidate_excluded) == (2, 1)
    assert (literal_driver.baseline_excluded, literal_driver.candidate_excluded) == (1, 0)
    assert null_driver.metrics[0].baseline.devices == null_driver.metrics[0].candidate.devices == 1
    assert literal_driver.metrics[0].baseline.devices == 0
    assert report.verdict == "WARN"


def test_late_data_or_a_new_policy_cannot_replace_the_same_key(
    tmp_path: Path, gate_request: GateRequest, sample: TelemetryV1
) -> None:
    path = tmp_path / "history.duckdb"
    with connect(path) as db:
        store = AnalyticsStore(db)
        store.migrate()
        store.insert_telemetry([_row(sample, gate_request, 1, 0)])
        original = store.run_gate(gate_request, evaluate)
    with connect(path) as db:
        store = AnalyticsStore(db)
        assert store.run_gate(gate_request, evaluate) == original
        stricter = partial(evaluate, policy=GatePolicy(alpha=0.001))
        with pytest.raises(VerdictConflictError):
            store.run_gate(gate_request, stricter)
        store.insert_telemetry([_row(sample, gate_request, 2, 60)])
        with pytest.raises(VerdictConflictError):
            store.run_gate(gate_request, evaluate)
        assert db.execute("SELECT report_json FROM build_gate_verdicts").fetchall() == [
            (original.model_dump_json(),)
        ]
        future = gate_request.model_copy(update={"evaluated_at": gate_request.end + timedelta(1)})
        updated = store.run_gate(future, evaluate)
        assert updated.verdict == original.verdict == "WARN"
    with connect(path, read_only=True) as db:
        assert AnalyticsStore(db).run_gate(gate_request, evaluate, dry_run=True) != original
        assert db.execute("SELECT count(*) FROM build_gate_verdicts").fetchone() == (2,)


def test_externally_recorded_verdict_is_not_an_exact_gate_retry(
    db: DuckDBPyConnection, store: AnalyticsStore, gate_request: GateRequest
) -> None:
    previous = GateVerdict(
        ring=gate_request.ring,
        baseline_build=gate_request.baseline_build,
        candidate_build=gate_request.candidate_build,
        evaluated_at=gate_request.evaluated_at,
        verdict="WARN",
    )
    assert store.record_verdict(previous)
    with pytest.raises(VerdictConflictError):
        store.run_gate(gate_request, evaluate)
    assert db.execute("SELECT verdict, report_json FROM build_gate_verdicts").fetchall() == [
        ("WARN", None)
    ]
