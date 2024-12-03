"""Same-origin HTTP contract, security headers, and packaged production assets."""

import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from canarybench.contracts.dashboard import DashboardSnapshot
from canarybench.contracts.gate import GateReport, GateRequest
from canarybench.contracts.v1 import TelemetryV1
from canarybench.ingest.api import create_app
from canarybench.replay.client import Destination, replay
from canarybench.storage import AnalyticsStore, connect

_ROOT = Path(__file__).parents[1]


def _gate_report() -> GateReport:
    payload = json.loads(
        (_ROOT / "schemas/dashboard/v1/examples/gate-report.json").read_text(encoding="utf-8")
    )
    return GateReport.model_validate_json(json.dumps(payload))


def _seed_database(database: Path) -> GateReport:
    report = _gate_report()
    request = GateRequest.model_validate(report.request)
    with connect(database) as connection:
        store = AnalyticsStore(connection)
        store.migrate()
        store.run_gate(request, lambda _requested, _devices: report)
    return report


@pytest.mark.anyio
async def test_dashboard_api_and_static_bundle_share_the_local_receiver(
    tmp_path: Path, sample: TelemetryV1
) -> None:
    database = tmp_path / "fleet.duckdb"
    expected_report = _seed_database(database)
    app = create_app(
        database,
        dashboard_clock=lambda: datetime(2026, 12, 12, 12, 0, tzinfo=UTC),
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client,
    ):
        root = await client.get("/dashboard")
        assert root.status_code == 307 and root.headers["location"] == "/dashboard/"
        page = await client.get("/dashboard/")
        assert page.status_code == 200
        assert "/dashboard/assets/index-" in page.text
        assert page.headers["X-Frame-Options"] == "DENY"
        assert page.headers["X-Content-Type-Options"] == "nosniff"
        assert "connect-src 'self'" in page.headers["Content-Security-Policy"]

        replayed_record = sample.model_copy(
            update={
                "device_id_hash": "b2" * 32,
                "ring": "canary",
                "os_build": "22621.0",
                "oem_model": "Replayed cohort",
                "captured_at": datetime(2026, 12, 12, 11, 20, tzinfo=UTC),
            }
        )
        replay_result = await replay(
            [replayed_record],
            Destination(endpoint="http://127.0.0.1:8000/v1/telemetry/batch"),
            transport=httpx.ASGITransport(app=app),
        )
        assert replay_result.accepted == 1

        live_record = sample.model_copy(
            update={
                "device_id_hash": "c3" * 32,
                "ring": "canary",
                "os_build": "22621.1",
                "oem_model": "Agent ingest sample",
                "captured_at": datetime(2026, 12, 12, 11, 40, tzinfo=UTC),
            }
        )
        live_ack = await client.post(
            "/v1/telemetry/batch", json={"records": [live_record.model_dump(mode="json")]}
        )
        assert live_ack.status_code == 200 and live_ack.json() == {"accepted": 1}

        snapshot_response = await client.get(
            "/v1/dashboard/snapshot", params={"ring": "canary", "hours": "6"}
        )
        assert snapshot_response.status_code == 200
        assert snapshot_response.headers["Cache-Control"] == "no-store"
        snapshot = DashboardSnapshot.model_validate_json(snapshot_response.text)
        assert snapshot.totals.observations == snapshot.totals.devices == 2
        assert snapshot.selected_build == "22621.1"
        assert {build.os_build for build in snapshot.builds} == {"22621.0", "22621.1"}
        assert {(row.os_build, row.oem_model) for row in snapshot.cohorts} == {
            ("22621.0", "Replayed cohort"),
            ("22621.1", "Agent ingest sample"),
        }
        assert snapshot.gates[0].cohorts[0].metrics[0].delta == -10
        assert "device_id_hash" not in snapshot_response.text
        assert "b2" * 32 not in snapshot_response.text
        assert "c3" * 32 not in snapshot_response.text

        report_response = await client.get(
            "/v1/dashboard/gate-report",
            params={
                "ring": "canary",
                "baseline_build": "22621.0",
                "candidate_build": "22621.1",
                "evaluated_at": "2026-12-12T11:00:00Z",
            },
        )
        assert report_response.status_code == 200
        assert report_response.headers["Cache-Control"] == "no-store"
        assert GateReport.model_validate_json(report_response.text) == expected_report

        invalid = await client.get(
            "/v1/dashboard/snapshot", params={"ring": "stable", "hours": "6"}
        )
        assert invalid.status_code == 422 and invalid.json() == {"error": "invalid_query"}
        duplicate = await client.get(
            "/v1/dashboard/snapshot",
            params=[("ring", "canary"), ("hours", "6"), ("hours", "24")],
        )
        assert duplicate.status_code == 422 and duplicate.json() == {"error": "invalid_query"}
        missing_build = await client.get(
            "/v1/dashboard/snapshot",
            params={"ring": "canary", "hours": "6", "build": "22621.9"},
        )
        assert missing_build.status_code == 404
        assert missing_build.json() == {"error": "build_not_found"}
        missing_report = await client.get(
            "/v1/dashboard/gate-report",
            params={
                "ring": "canary",
                "baseline_build": "22621.0",
                "candidate_build": "22621.9",
                "evaluated_at": "2026-12-12T11:00:00Z",
            },
        )
        assert missing_report.status_code == 404
        assert missing_report.json() == {"error": "report_not_found"}
        assert (await client.get("/health")).status_code == 200


@pytest.mark.anyio
async def test_dashboard_is_unavailable_before_the_writer_starts(tmp_path: Path) -> None:
    app = create_app(tmp_path / "not-started.duckdb")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get("/v1/dashboard/snapshot")
    assert response.status_code == 503
    assert response.json() == {"error": "unavailable"}
    assert response.headers["Retry-After"] == "1"
