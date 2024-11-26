import logging
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from duckdb import DuckDBPyConnection
from pydantic import ValidationError

from canarybench.contracts.gate import DeviceSummary
from canarybench.contracts.v1 import TelemetryV1
from canarybench.regression import GateCapacityError, GateReport, GateRequest, evaluate
from canarybench.storage import AnalyticsStore, GateVerdict, MigrationError, gates


def _no_evaluation(request: GateRequest, rows: Sequence[DeviceSummary]) -> GateReport:
    pytest.fail("invalid snapshots must not reach the evaluator")


@pytest.mark.parametrize(
    ("limit", "cap"),
    [("MAX_OBSERVATIONS", 2), ("MAX_MEMBERSHIPS", 2), ("MAX_COHORTS", 1)],
)
def test_sql_budgets_fail_closed(
    limit: str,
    cap: int,
    store: AnalyticsStore,
    db: DuckDBPyConnection,
    sample: TelemetryV1,
    gate_request: GateRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store.insert_telemetry(
        [
            sample.model_copy(
                update={
                    "device_id_hash": f"{n:064x}",
                    "captured_at": gate_request.start,
                    "oem_model": f"Model {n}",
                }
            )
            for n in range(4)
        ]
    )
    monkeypatch.setattr(gates, limit, cap)
    with pytest.raises(GateCapacityError):
        store.run_gate(gate_request, _no_evaluation)
    assert db.execute("SELECT count(*) FROM build_gate_verdicts").fetchone() == (0,)


def test_scan_timeout_releases_connection_without_a_decision(
    store: AnalyticsStore,
    db: DuckDBPyConnection,
    gate_request: GateRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Interrupt a real DuckDB query, not a simulated sleep or a lock timeout.
    slow_scan = """
        SELECT sum(sqrt(i)) AS samples FROM range(2000000000) t(i)
        WHERE $start_at < $end_at AND $baseline <> $candidate
          AND $observation_limit > 0 AND $membership_limit > 0
    """
    with monkeypatch.context() as patch:
        patch.setattr(gates, "read_sql", lambda _: slow_scan)
        patch.setattr(gates, "_SCAN_TIMEOUT_S", 0.04)
        with pytest.raises(TimeoutError, match="scan"):
            store.run_gate(gate_request, _no_evaluation)
    assert db.execute("SELECT count(*) FROM build_gate_verdicts").fetchone() == (0,)
    assert store.run_gate(gate_request, evaluate).reason == "no_observations"


def test_read_only_still_checks_history_and_snapshot_values(
    store: AnalyticsStore, db: DuckDBPyConnection, sample: TelemetryV1, gate_request: GateRequest
) -> None:
    store.insert_telemetry([sample.model_copy(update={"captured_at": gate_request.start})])
    db.execute("UPDATE ring_canary.raw_telemetry SET oem_model = ?", ["bad\nlabel"])
    with pytest.raises(ValidationError):
        store.run_gate(gate_request, _no_evaluation, dry_run=True)
    db.execute("UPDATE schema_migrations SET checksum = 'changed' WHERE version = 3")
    with pytest.raises(MigrationError):
        store.run_gate(gate_request, _no_evaluation, dry_run=True)
    assert db.execute("SELECT count(*) FROM build_gate_verdicts").fetchone() == (0,)


def test_invalid_evaluator_or_wrong_key_fails_before_write(
    store: AnalyticsStore, db: DuckDBPyConnection, gate_request: GateRequest
) -> None:
    def wrong_key(request: GateRequest, rows: Sequence[DeviceSummary]) -> GateReport:
        return evaluate(request.model_copy(update={"ring": "release"}), rows)

    def false_pass(request: GateRequest, rows: Sequence[DeviceSummary]) -> GateReport:
        return evaluate(request, rows).model_copy(update={"verdict": "PASS"})

    def failed(request: GateRequest, rows: Sequence[DeviceSummary]) -> GateReport:
        raise ArithmeticError("calculation failed")

    with pytest.raises(ValueError, match="requested comparison"):
        store.run_gate(gate_request, wrong_key)
    with pytest.raises(ValidationError, match="gate verdict"):
        store.run_gate(gate_request, false_pass)
    with pytest.raises(ArithmeticError):
        store.run_gate(gate_request, failed)
    with pytest.raises(ValidationError):
        store.run_gate(gate_request.model_copy(update={"source_ring": "wrong"}), _no_evaluation)
    assert db.execute("SELECT count(*) FROM build_gate_verdicts").fetchone() == (0,)


def test_failure_after_append_rolls_back_and_redacts_diagnostics(
    store: AnalyticsStore,
    db: DuckDBPyConnection,
    gate_request: GateRequest,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def fail_after_insert(connection: DuckDBPyConnection, record: GateReport | GateVerdict) -> bool:
        assert gates.append_verdict(connection, record)
        raise OSError("private fleet path")

    with monkeypatch.context() as patch:
        patch.setattr("canarybench.storage.store.append_verdict", fail_after_insert)
        with caplog.at_level(logging.ERROR), pytest.raises(OSError):
            store.run_gate(gate_request, evaluate)
    assert db.execute("SELECT count(*) FROM build_gate_verdicts").fetchone() == (0,)
    assert caplog.records[-1].__dict__["operation"] == "run_gate"
    assert caplog.records[-1].__dict__["error_type"] == "OSError"
    assert "private fleet path" not in str([r.__dict__ for r in caplog.records])
    assert store.run_gate(gate_request, evaluate).verdict == "WARN"


def test_lock_covers_evaluation_and_rejects_waiters_without_cancelling_owner(
    db: DuckDBPyConnection, gate_request: GateRequest, sample: TelemetryV1
) -> None:
    entered, release = Event(), Event()
    store = AnalyticsStore(db, lock_timeout_s=0.05)
    store.migrate()

    def pause(request: GateRequest, rows: Sequence[DeviceSummary]) -> GateReport:
        entered.set()
        assert release.wait(timeout=5)
        return evaluate(request, rows)

    with ThreadPoolExecutor(max_workers=2) as pool:
        owner = pool.submit(store.run_gate, gate_request, pause)
        try:
            assert entered.wait(timeout=5)
            with pytest.raises(TimeoutError, match="insert_telemetry"):
                store.insert_telemetry([sample])
            with pytest.raises(TimeoutError, match="run_gate"):
                store.run_gate(gate_request, _no_evaluation)
        finally:
            release.set()
        assert owner.result(timeout=5).reason == "no_observations"
    assert db.execute("SELECT count(*) FROM build_gate_verdicts").fetchone() == (1,)
    assert db.execute("SELECT count(*) FROM raw_telemetry").fetchone() == (0,)


def test_concurrent_gate_retries_append_once(
    store: AnalyticsStore, db: DuckDBPyConnection, gate_request: GateRequest
) -> None:
    with ThreadPoolExecutor(max_workers=4) as pool:
        pending = [pool.submit(store.run_gate, gate_request, evaluate) for _ in range(4)]
        results = [task.result(timeout=10) for task in pending]
    assert all(report == results[0] for report in results)
    assert db.execute("SELECT count(*) FROM build_gate_verdicts").fetchone() == (1,)
