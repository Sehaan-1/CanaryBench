import logging
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import duckdb
import pytest
from duckdb import DuckDBPyConnection

from canarybench.contracts.v1 import TelemetryV1
from canarybench.storage import AnalyticsStore
from canarybench.storage.migrations import apply_migrations


def test_partial_write_rolled_back_and_log_is_safe(
    db: DuckDBPyConnection,
    store: AnalyticsStore,
    sample: TelemetryV1,
    caplog: pytest.LogCaptureFixture,
) -> None:
    db.execute("DROP TABLE ring_release.raw_telemetry")
    caplog.set_level(logging.INFO, logger="canarybench.storage.store")
    with pytest.raises(duckdb.CatalogException):
        store.insert_telemetry([sample, sample.model_copy(update={"ring": "release"})])
    assert db.execute("SELECT count(*) FROM ring_canary.raw_telemetry").fetchone() == (0,)
    assert store.insert_telemetry([sample]) == 1
    failed, committed = caplog.records
    assert failed.message == "storage.failed"
    assert failed.__dict__["error_type"] == "CatalogException"
    assert committed.message == "storage.committed"
    assert failed.__dict__["operation"] == committed.__dict__["operation"] == "insert_telemetry"
    assert failed.__dict__["trace_id"] != committed.__dict__["trace_id"]
    assert sample.device_id_hash not in str([record.__dict__ for record in caplog.records])


def test_concurrent_replays_insert_once(
    db: DuckDBPyConnection, store: AnalyticsStore, sample: TelemetryV1
) -> None:
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(store.insert_telemetry, [[sample]] * 8, timeout=10))
    assert sum(results) == 1
    assert db.execute("SELECT count(*) FROM raw_telemetry").fetchone() == (1,)


@pytest.mark.parametrize("timeout", [0, -1, float("inf"), float("nan"), True])
def test_unsafe_lock_deadlines_are_rejected(db: DuckDBPyConnection, timeout: float) -> None:
    with pytest.raises(ValueError, match="lock_timeout_s"):
        AnalyticsStore(db, lock_timeout_s=timeout)


def test_lock_timeout_does_not_cancel_owner(
    db: DuckDBPyConnection, monkeypatch: pytest.MonkeyPatch, sample: TelemetryV1
) -> None:
    entered, resume = Event(), Event()

    def pause_migration(connection: DuckDBPyConnection) -> None:
        entered.set()
        assert resume.wait(timeout=5)
        apply_migrations(connection)

    monkeypatch.setattr("canarybench.storage.store.apply_migrations", pause_migration)
    writer = AnalyticsStore(db, lock_timeout_s=0.02)
    with ThreadPoolExecutor(max_workers=1) as pool:
        owner = pool.submit(writer.migrate)
        try:
            assert entered.wait(timeout=5)
            with pytest.raises(TimeoutError, match="insert_telemetry"):
                writer.insert_telemetry([sample])
        finally:
            resume.set()
        owner.result(timeout=5)
    assert writer.insert_telemetry([sample]) == 1
