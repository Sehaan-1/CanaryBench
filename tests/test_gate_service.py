from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from canarybench.contracts.batch import BATCH_PATH
from canarybench.contracts.gate import GateReport, GateRequest
from canarybench.ingest.api import create_app
from canarybench.replay.client import Destination, replay
from canarybench.replay.sources import Fleet


@pytest.mark.anyio
async def test_http_gate_commits_verdict_through_the_single_writer(tmp_path: Path) -> None:
    start = datetime(2026, 4, 1, tzinfo=UTC)
    request = GateRequest(
        ring="canary",
        baseline_build="26100.1",
        candidate_build="26100.2",
        start=start,
        end=start + timedelta(minutes=10),
    )

    for delay, expected in ((0, "PASS"), (5000, "BLOCK")):
        app = create_app(tmp_path / f"fleet-{delay}.duckdb")
        transport = httpx.ASGITransport(app=app)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=transport, base_url="http://test") as client,
        ):
            summary = await replay(
                Fleet(
                    devices=1000,
                    minutes=10,
                    seed=7,
                    start=start,
                    driver_regression_ms=delay,
                ).samples(),
                Destination(endpoint=f"http://127.0.0.1:8000{BATCH_PATH}"),
                transport=transport,
            )
            assert summary.accepted == 10_000
            response = await client.post("/v1/gate", json=request.model_dump(mode="json"))
            assert response.status_code == 200
            report = GateReport.model_validate_json(response.content)
            assert report.verdict == expected
            if delay:
                blocked = {
                    (cohort.oem_model, cohort.gpu_driver_version, metric.metric)
                    for cohort in report.cohorts
                    for metric in cohort.metrics
                    if metric.status == "BLOCK"
                }
                assert blocked == {("Synthetic Notebook", "32.0.2", "boot_duration_ms")}

            saved = await client.get(
                "/v1/dashboard/gate-report",
                params={
                    "ring": request.ring,
                    "baseline_build": request.baseline_build,
                    "candidate_build": request.candidate_build,
                    "evaluated_at": request.evaluated_at.isoformat(),
                },
            )
            assert saved.status_code == 200
            assert GateReport.model_validate_json(saved.content) == report
            schema = (await client.get("/openapi.json")).json()
            assert "/v1/gate" not in schema["paths"]
