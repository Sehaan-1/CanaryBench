"""Synthetic contract examples only; these are not measurements from a Windows machine."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from duckdb import DuckDBPyConnection

from canarybench.contracts.gate import GateRequest
from canarybench.contracts.v1 import TelemetryV1
from canarybench.storage import AnalyticsStore, connect


@pytest.fixture
def gate_request() -> GateRequest:
    start = datetime(2026, 4, 1, tzinfo=UTC)
    return GateRequest(
        ring="canary",
        baseline_build="26100.1",
        candidate_build="26100.2",
        start=start,
        end=start + timedelta(minutes=10),
    )


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def db() -> Iterator[DuckDBPyConnection]:
    with connect() as connection:
        yield connection


@pytest.fixture
def store(db: DuckDBPyConnection) -> AnalyticsStore:
    writer = AnalyticsStore(db)
    writer.migrate()
    return writer


@pytest.fixture
def sample(payload: dict[str, object]) -> TelemetryV1:
    return TelemetryV1.model_validate(payload)


@pytest.fixture
def payload() -> dict[str, object]:
    return {
        "schema_version": "v1",
        "device_id_hash": "a1" * 32,
        "ring": "canary",
        "os_build": "26100.2",
        "oem_model": "Test Notebook 14",
        "bios_version": "1.8.7",
        "gpu_driver_version": "32.0.15.6603",
        "boot_duration_ms": 12300,
        "battery_drain_mw_hr": 145.25,
        "app_hang_count": 1,
        "app_crash_count": 0,
        "idle_cpu_pct": 87.5,
        "working_set_mb": 2048.75,
        "captured_at": "2026-04-01T00:45:09.123456+05:30",
    }
