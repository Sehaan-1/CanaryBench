"""HTTP contract and persistence across the real FastAPI lifespan."""

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest

from canarybench.contracts.batch import BATCH_PATH, MAX_BATCH_ROWS, MAX_BODY_BYTES, TRACE_HEADER
from canarybench.ingest.api import create_app
from canarybench.storage import AnalyticsStore, connect

pytestmark = pytest.mark.anyio
JSON = {"Content-Type": "application/json"}


@asynccontextmanager
async def receiver(database: Path) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(database)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        yield client


async def test_commit_then_ack_and_replay_across_restart(
    tmp_path: Path, payload: dict[str, object], caplog: pytest.LogCaptureFixture
) -> None:
    database = tmp_path / "fleet.duckdb"
    caplog.set_level(logging.INFO, logger="canarybench")
    payload.pop("battery_drain_mw_hr")
    duplicate = {**payload, "captured_at": "2026-03-31T19:15:09.123456Z", "app_crash_count": 11}
    batch = {
        "records": [payload, duplicate, {**payload, "ring": "beta"}, {**payload, "ring": "release"}]
    }
    for n, inserted in enumerate((3, 0)):
        async with receiver(database) as client:
            identifier = f"{n:016x}"
            assert (await client.get("/health")).json() == {"status": "ok"}
            response = await client.post(BATCH_PATH, json=batch, headers={TRACE_HEADER: identifier})
            assert response.status_code == 200 and response.json() == {"accepted": 4}
            assert response.headers[TRACE_HEADER] == identifier
            context = [
                r.__dict__ for r in caplog.records if r.__dict__.get("trace_id") == identifier
            ]
            assert [c["msg"] for c in context] == [
                "storage.committed",
                "ingest.committed",
                "ingest.response",
            ]
            assert context[1]["inserted"] == inserted
            assert context[1]["duplicates"] == 4 - inserted
        with connect(database) as db:
            assert db.execute("""
                SELECT ring, app_crash_count, battery_drain_mw_hr FROM raw_telemetry ORDER BY ring
            """).fetchall() == [("beta", 0, None), ("canary", 0, None), ("release", 0, None)]


async def test_openapi_advertises_the_batch_shape_and_no_redirect(
    tmp_path: Path, payload: dict[str, object]
) -> None:
    async with receiver(tmp_path / "fleet.duckdb") as client:
        schema = (await client.get("/openapi.json")).json()
        assert set(schema["paths"]) == {
            BATCH_PATH,
            "/health",
            "/v1/dashboard/snapshot",
            "/v1/dashboard/gate-report",
        }
        assert set(schema["paths"]["/v1/dashboard/snapshot"]) == {"get"}
        assert set(schema["paths"]["/v1/dashboard/gate-report"]) == {"get"}
        contracts = schema["components"]["schemas"]
        records = contracts["TelemetryBatch"]["properties"]["records"]
        assert records["items"]["$ref"] == "#/components/schemas/TelemetryV1"
        assert records["minItems"] == 1 and records["maxItems"] == MAX_BATCH_ROWS
        response = await client.post(BATCH_PATH + "/", json={"records": [payload]})
        assert response.status_code == 404
        response = await client.post(BATCH_PATH, json={"records": [payload] * MAX_BATCH_ROWS})
        assert response.json() == {"accepted": MAX_BATCH_ROWS}


async def test_invalid_batch_never_writes_or_echoes_untrusted_values(
    tmp_path: Path, payload: dict[str, object], caplog: pytest.LogCaptureFixture
) -> None:
    database = tmp_path / "fleet.duckdb"
    caplog.set_level(logging.INFO, logger="canarybench")
    untrusted_label = "sensitive-device-name"
    async with receiver(database) as client:
        invalid: tuple[dict[str, object], ...] = (
            payload,
            {"records": []},
            {"records": [payload] * (MAX_BATCH_ROWS + 1)},
            {"records": [payload], untrusted_label: "extra"},
            {"records": [payload, {**payload, "schema_version": "v2"}]},
            {"records": [payload, {**payload, untrusted_label: "extra"}]},
        )
        for body in invalid:
            reply = await client.post(
                BATCH_PATH, json=body, headers={TRACE_HEADER: untrusted_label}
            )
            assert reply.status_code == 422 and reply.json()["error"] == "invalid_batch"
            assert re.fullmatch("[a-f0-9]{32}", reply.headers[TRACE_HEADER])
            assert (
                untrusted_label not in reply.text
                and str(payload["device_id_hash"]) not in reply.text
            )
        reply = await client.post(
            BATCH_PATH, json={"records": [payload, {**payload, "app_hang_count": "1"}]}
        )
        assert reply.status_code == 422
        assert reply.json() == {"error": "invalid_batch", "record": 1, "field": "app_hang_count"}
    with connect(database) as db:
        assert db.execute("SELECT count(*) FROM raw_telemetry").fetchone() == (0,)
    logs = str([record.__dict__ for record in caplog.records])
    assert untrusted_label not in logs and str(payload["device_id_hash"]) not in logs


async def test_encoding_and_parse_failures_are_not_acknowledged(
    tmp_path: Path, payload: dict[str, object]
) -> None:
    body = json.dumps({"records": [payload]}).encode()
    async with receiver(tmp_path / "fleet.duckdb") as client:
        for headers in ({}, {"Content-Type": "text/plain"}, {**JSON, "Content-Encoding": "gzip"}):
            response = await client.post(BATCH_PATH, content=body, headers=headers)
            assert response.status_code == 415
        for malformed in (b'{"records":', b"\xff", b"NaN", b'{"records":[], ' + body[1:]):
            response = await client.post(BATCH_PATH, content=malformed, headers=JSON)
            assert response.status_code == 400
            assert response.json() == {"error": "malformed_json"}
        result = await client.post(
            BATCH_PATH, content=body, headers={"Content-Type": "application/json; charset=utf-8"}
        )
        assert result.json() == {"accepted": 1}


async def test_byte_budget_covers_declared_and_streamed_bodies(
    tmp_path: Path, payload: dict[str, object]
) -> None:
    valid = json.dumps({"records": [payload]}).encode().ljust(MAX_BODY_BYTES)

    async def oversized() -> AsyncIterator[bytes]:
        yield valid
        yield b" "

    database = tmp_path / "fleet.duckdb"
    async with receiver(database) as client:
        for data in (valid + b" ", oversized()):
            response = await client.post(BATCH_PATH, content=data, headers=JSON)
            assert response.status_code == 413
            assert response.json() == {"error": "body_too_large"}
            assert TRACE_HEADER in response.headers
    with connect(database) as db:
        assert db.execute("SELECT count(*) FROM raw_telemetry").fetchone() == (0,)
    async with receiver(database) as client:
        accepted = await client.post(BATCH_PATH, content=valid, headers=JSON)
        assert accepted.json() == {"accepted": 1}


async def test_body_timeout_does_not_poison_the_next_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, payload: dict[str, object]
) -> None:
    async def slow() -> AsyncIterator[bytes]:
        yield b"{"
        await asyncio.Event().wait()

    monkeypatch.setattr("canarybench.ingest.api.BODY_TIMEOUT_S", 0.05)
    async with receiver(tmp_path / "fleet.duckdb") as client, asyncio.timeout(2):
        response = await client.post(BATCH_PATH, content=slow(), headers=JSON)
        assert response.status_code == 408
        assert response.json() == {"error": "body_timeout"}
        assert (await client.post(BATCH_PATH, json={"records": [payload]})).status_code == 200


async def test_last_partition_failure_rolls_back_and_suppresses_driver_details(
    tmp_path: Path, payload: dict[str, object], caplog: pytest.LogCaptureFixture
) -> None:
    database = tmp_path / "fleet.duckdb"
    with connect(database) as db:
        AnalyticsStore(db).migrate()
        db.execute("DROP TABLE ring_release.raw_telemetry")
    async with receiver(database) as client:
        body = {"records": [payload, {**payload, "ring": "release"}]}
        result = await client.post(BATCH_PATH, json=body)
        assert result.status_code == 503
        assert result.headers["retry-after"] == "1"
        assert result.json() == {"error": "write_unconfirmed"}
        assert "ring_release" not in caplog.text
        assert any(r.__dict__.get("error_type") == "CatalogException" for r in caplog.records)
    with connect(database) as db:
        assert db.execute("SELECT count(*) FROM ring_canary.raw_telemetry").fetchone() == (0,)


async def test_migration_failure_refuses_startup_and_closes_the_file(tmp_path: Path) -> None:
    database = tmp_path / "fleet.duckdb"
    with connect(database) as db:
        AnalyticsStore(db).migrate()
        db.execute("UPDATE schema_migrations SET checksum = 'tampered'")
    app = create_app(database)
    with pytest.raises(RuntimeError, match="migration history"):
        async with app.router.lifespan_context(app):
            pytest.fail("started despite incompatible storage")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        assert (await c.get("/health")).status_code == 503
    with connect(database) as db:
        assert db.execute("SELECT DISTINCT checksum FROM schema_migrations").fetchall() == [
            ("tampered",)
        ]
