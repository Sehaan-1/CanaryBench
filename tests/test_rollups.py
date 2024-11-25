from datetime import UTC, datetime, timedelta

import duckdb
import pytest
from duckdb import DuckDBPyConnection

from canarybench.contracts.v1 import TelemetryV1
from canarybench.storage import AnalyticsStore

START = datetime(2026, 3, 31, 19, tzinfo=UTC)
HOUR = timedelta(hours=1)
END = START + HOUR


def test_sample_weighted_summary_with_null_and_zero_observations(
    db: DuckDBPyConnection, store: AnalyticsStore, sample: TelemetryV1
) -> None:
    first = sample.model_copy(
        update={
            "captured_at": START,
            "boot_duration_ms": 1000,
            "battery_drain_mw_hr": 0,
            "idle_cpu_pct": 60,
            "working_set_mb": 1000,
        }
    )
    second = first.model_copy(
        update={
            "captured_at": START + timedelta(minutes=30),
            "boot_duration_ms": 3000,
            "battery_drain_mw_hr": 200,
            "app_hang_count": 2,
            "app_crash_count": 2,
            "idle_cpu_pct": 90,
            "working_set_mb": 2500,
        }
    )
    third = first.model_copy(
        update={
            "captured_at": END - timedelta(microseconds=1),
            "device_id_hash": "b" * 64,
            "bios_version": None,
            "boot_duration_ms": None,
            "battery_drain_mw_hr": None,
        }
    )
    store.insert_telemetry([third, first, second])
    assert store.refresh_hourly(START, END) == 1
    (summary,) = db.execute("""
        SELECT sample_count, device_count,
               boot_sample_count, boot_duration_ms_avg,
               boot_duration_ms_p50, boot_duration_ms_p95, boot_duration_ms_p99,
               battery_sample_count, battery_drain_mw_hr_avg,
               battery_drain_mw_hr_p50, battery_drain_mw_hr_p95, battery_drain_mw_hr_p99,
               app_hang_total, app_crash_total, idle_cpu_pct_avg, working_set_mb_avg
        FROM hourly_cohort_rollups
    """).fetchall()
    assert summary == pytest.approx(
        (3, 2, 2, 2000, 2000, 2900, 2980, 2, 100, 100, 190, 198, 4, 2, 70, 1500)
    )


def test_partition_and_cohort_dimensions_are_isolated(
    db: DuckDBPyConnection, store: AnalyticsStore, sample: TelemetryV1
) -> None:
    variants = [
        {},
        {"ring": "beta"},
        {"ring": "release"},
        {"os_build": "26100.1"},
        {"oem_model": "Other OEM"},
        {"gpu_driver_version": "different"},
    ]
    rows = [
        sample.model_copy(update={**fields, "device_id_hash": f"{index:064x}"})
        for index, fields in enumerate(variants)
    ]
    store.insert_telemetry(rows)
    assert store.refresh_hourly(START, END) == len(variants)
    groups = db.execute("""
        SELECT ring, os_build, oem_model, gpu_driver_version, sample_count
        FROM hourly_cohort_rollups
    """).fetchall()
    assert set(groups) == {
        (row.ring, row.os_build, row.oem_model, row.gpu_driver_version, 1) for row in rows
    }


def test_unknown_driver_is_one_group_and_no_measurements_stay_null(
    db: DuckDBPyConnection, store: AnalyticsStore, sample: TelemetryV1
) -> None:
    missing = sample.model_copy(
        update={"gpu_driver_version": None, "boot_duration_ms": None, "battery_drain_mw_hr": None}
    )
    store.insert_telemetry([missing, missing.model_copy(update={"captured_at": START})])
    assert store.refresh_hourly(START, END) == 1
    assert store.refresh_hourly(START, END) == 1
    assert db.execute("""
        SELECT gpu_driver_version, sample_count, boot_sample_count, battery_sample_count,
               boot_duration_ms_avg, boot_duration_ms_p95,
               battery_drain_mw_hr_avg, battery_drain_mw_hr_p99
        FROM hourly_cohort_rollups
    """).fetchall() == [(None, 2, 0, 0, None, None, None, None)]


def test_refresh_is_half_open_idempotent_and_local_to_requested_hours(
    db: DuckDBPyConnection, store: AnalyticsStore, sample: TelemetryV1
) -> None:
    assert store.refresh_hourly(START, END) == 0
    instants = [START - timedelta(microseconds=1), START, END]
    store.insert_telemetry([sample.model_copy(update={"captured_at": t}) for t in instants])
    assert store.refresh_hourly(START - HOUR, END + HOUR) == 3
    store.insert_telemetry([sample, sample.model_copy(update={"captured_at": END + HOUR / 2})])
    assert store.refresh_hourly(START, END) == 1
    assert store.refresh_hourly(START, END) == 1
    assert db.execute("""
        SELECT hour_start, sample_count FROM hourly_cohort_rollups ORDER BY hour_start
    """).fetchall() == [(START - HOUR, 1), (START, 2), (END, 1)]
    assert store.refresh_hourly(END, END + HOUR) == 1
    assert db.execute(
        "SELECT sample_count FROM hourly_cohort_rollups WHERE hour_start = ?", [END]
    ).fetchone() == (2,)


def test_session_and_input_time_zones_do_not_change_hour_keys(
    db: DuckDBPyConnection, store: AnalyticsStore, sample: TelemetryV1
) -> None:
    db.execute("SET TimeZone = 'Asia/Kolkata'")
    store.insert_telemetry([sample])
    start = datetime.fromisoformat("2026-04-01T00:30:00+05:30")
    assert store.refresh_hourly(start, start + HOUR) == 1
    assert db.execute("SELECT hour_start FROM hourly_cohort_rollups").fetchone() == (START,)


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (START.replace(tzinfo=None), END),
        (START, END.replace(tzinfo=None)),
        (START + timedelta(minutes=1), END),
        (START, END + timedelta(microseconds=1)),
        (START, START),
        (END, START),
        (START, START + 25 * HOUR),
    ],
)
def test_rejects_invalid_windows(store: AnalyticsStore, start: datetime, end: datetime) -> None:
    with pytest.raises(ValueError):
        store.refresh_hourly(start, end)


def test_failure_in_last_partition_preserves_all_previous_rollups(
    db: DuckDBPyConnection, store: AnalyticsStore, sample: TelemetryV1
) -> None:
    store.insert_telemetry([sample])
    store.refresh_hourly(START, END)
    store.insert_telemetry([sample.model_copy(update={"captured_at": START})])
    db.execute("DROP TABLE ring_release.raw_telemetry")
    with pytest.raises(duckdb.CatalogException):
        store.refresh_hourly(START, END)
    assert db.execute("SELECT sample_count FROM hourly_cohort_rollups").fetchall() == [(1,)]
