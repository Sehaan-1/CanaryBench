import duckdb
import pytest
from duckdb import DuckDBPyConnection
from pydantic import ValidationError

from canarybench.contracts.v1 import TelemetryV1
from canarybench.storage import AnalyticsStore, GateVerdict


def test_partition_routing_and_exact_replay(
    db: DuckDBPyConnection, store: AnalyticsStore, sample: TelemetryV1
) -> None:
    rows = [sample.model_copy(update={"ring": ring}) for ring in ("canary", "beta", "release")]
    assert store.insert_telemetry([]) == 0
    assert store.insert_telemetry([*rows, sample]) == 3
    assert store.insert_telemetry(rows) == 0
    assert db.execute("SELECT ring FROM raw_telemetry ORDER BY ring").fetchall() == [
        ("beta",),
        ("canary",),
        ("release",),
    ]
    assert db.execute("SELECT ring FROM ring_release.raw_telemetry").fetchall() == [("release",)]


def test_same_instant_in_another_offset_keeps_first_sample(
    db: DuckDBPyConnection, store: AnalyticsStore, sample: TelemetryV1
) -> None:
    duplicate = TelemetryV1.model_validate(
        {**sample.model_dump(), "captured_at": "2026-03-31T19:15:09.123456Z", "app_crash_count": 2}
    )
    assert store.insert_telemetry([sample]) == 1
    assert store.insert_telemetry([duplicate]) == 0
    assert db.execute("SELECT app_crash_count FROM raw_telemetry").fetchall() == [(0,)]


def test_bound_labels_nullables_and_maximum_counts(
    db: DuckDBPyConnection, store: AnalyticsStore, sample: TelemetryV1
) -> None:
    label = "O'Malley; 14-inch Pro"
    row = sample.model_copy(
        update={
            "oem_model": label,
            "gpu_driver_version": None,
            "bios_version": None,
            "boot_duration_ms": None,
            "battery_drain_mw_hr": None,
            "app_crash_count": 2**32 - 1,
        }
    )
    assert store.insert_telemetry([row]) == 1
    assert db.execute("""
        SELECT oem_model, gpu_driver_version, bios_version, boot_duration_ms,
               battery_drain_mw_hr, app_crash_count FROM raw_telemetry
    """).fetchone() == (label, None, None, None, None, 2**32 - 1)


def test_revalidates_copied_models_and_rejects_oversize_batches(
    db: DuckDBPyConnection, store: AnalyticsStore, sample: TelemetryV1
) -> None:
    with pytest.raises(ValidationError):
        store.insert_telemetry([sample, sample.model_copy(update={"ring": "other"})])
    with pytest.raises(ValueError, match="4096"):
        store.insert_telemetry([sample] * 4097)
    assert db.execute("SELECT count(*) FROM raw_telemetry").fetchone() == (0,)


def test_database_rejects_invalid_measurements(
    db: DuckDBPyConnection, store: AnalyticsStore, sample: TelemetryV1
) -> None:
    store.insert_telemetry([sample])
    with pytest.raises(duckdb.ConstraintException):
        db.execute("UPDATE ring_canary.raw_telemetry SET idle_cpu_pct = 140")
    with pytest.raises(duckdb.ConstraintException):
        db.execute("UPDATE ring_canary.raw_telemetry SET battery_drain_mw_hr = 'NaN'::DOUBLE")


def test_verdict_history_is_partitioned_and_immutable(
    db: DuckDBPyConnection, store: AnalyticsStore, sample: TelemetryV1
) -> None:
    decision = GateVerdict(
        ring="canary",
        baseline_build="26100.1",
        candidate_build="26100.2",
        evaluated_at=sample.captured_at,
        verdict="WARN",
    )
    assert store.record_verdict(decision)
    assert not store.record_verdict(decision.model_copy(update={"verdict": "PASS"}))
    assert store.record_verdict(decision.model_copy(update={"ring": "beta", "verdict": "BLOCK"}))
    assert store.record_verdict(decision.model_copy(update={"ring": "release", "verdict": "PASS"}))
    with pytest.raises(ValidationError):
        store.record_verdict(decision.model_copy(update={"verdict": "UNKNOWN"}))
    with pytest.raises(duckdb.ConstraintException):
        db.execute("UPDATE ring_beta.build_gate_verdicts SET verdict = 'UNKNOWN'")
    assert db.execute("SELECT ring, verdict FROM build_gate_verdicts ORDER BY ring").fetchall() == [
        ("beta", "BLOCK"),
        ("canary", "WARN"),
        ("release", "PASS"),
    ]
