import asyncio
import json
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from canarybench.contracts.batch import BATCH_PATH, TRACE_HEADER, TelemetryBatch
from canarybench.contracts.v1 import TelemetryV1
from canarybench.ingest.api import create_app
from canarybench.replay.client import DeliveryError, Destination, ReplaySummary, replay
from canarybench.replay.sources import CaptureError, Fleet, read_capture
from canarybench.storage import AnalyticsStore, connect

URL = "http://127.0.0.1:8000" + BATCH_PATH


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://example.org" + BATCH_PATH,
        "http://other-service:8000" + BATCH_PATH,
        "http://api:9000" + BATCH_PATH,
        "http://localhost.example.org" + BATCH_PATH,
        "http://127.0.0.1@untrusted.example" + BATCH_PATH,
        "https://user:private@example.org" + BATCH_PATH,
        "http://localhost:0" + BATCH_PATH,
        "https://example.org:65536" + BATCH_PATH,
        "https://example.org/x/.." + BATCH_PATH,
        "file:///tmp" + BATCH_PATH,
        URL + "?key=value",
        URL + "#anchor",
        URL + "/",
        URL + "\r\n",
        "https://example.org/v1/telemetry",
    ],
)
def test_untrusted_destinations_are_refused(endpoint: str) -> None:
    with pytest.raises(ValidationError) as exc:
        Destination(endpoint=endpoint)
    assert "private" not in str(exc.value)


@pytest.mark.parametrize(
    "host",
    ["https://example.org", "http://localhost", "http://[::1]", "http://api:8000"],
)
def test_trusted_https_and_local_http_destinations_are_allowed(host: str) -> None:
    assert Destination(endpoint=host + BATCH_PATH).endpoint == host + BATCH_PATH


@pytest.mark.anyio
async def test_transient_retries_reuse_bytes_and_trace_then_advance() -> None:
    requests: list[httpx.Request] = []
    delays: list[float] = []
    rows = list(Fleet(devices=3).samples())

    def post(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.method == "POST" and request.url.path == BATCH_PATH
        assert request.headers["Content-Type"] == "application/json"
        if len(requests) == 1:
            raise httpx.ConnectError("offline")
        if len(requests) == 2:
            return httpx.Response(429)
        if len(requests) == 3:
            return httpx.Response(200, json={"accepted": 2})
        return httpx.Response(204)

    async def wait(seconds: float) -> None:
        delays.append(seconds)

    result = await replay(
        rows,
        Destination(endpoint=URL, batch_size=2, interval_ms=100),
        transport=httpx.MockTransport(post),
        sleep=wait,
    )
    assert result == ReplaySummary(accepted=3, batches=2, retries=2)
    assert len(requests) == 4
    assert len({r.content for r in requests[:3]}) == 1
    assert len({r.headers[TRACE_HEADER] for r in requests[:3]}) == 1
    assert requests[2].headers[TRACE_HEADER] != requests[3].headers[TRACE_HEADER]
    assert TelemetryBatch.model_validate_json(requests[2].content).records == tuple(rows[:2])
    assert TelemetryBatch.model_validate_json(requests[3].content).records == (rows[2],)
    assert 0.5 <= delays[0] <= 1 and 1 <= delays[1] <= 2 and delays[2:] == [0.1]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("status", "reply"),
    [
        (200, b'{"accepted":1}'),
        (200, b'{"accepted":1,"accepted":2}'),
        (200, b'{"accepted":2.0}'),
        (200, b'{"accepted":2}'.ljust(4097)),
        (200, b"not JSON"),
        (202, b'{"accepted":2}'),
        (302, b""),
        (422, b""),
    ],
)
async def test_permanent_failure_never_consumes_the_next_batch(
    sample: TelemetryV1, status: int, reply: bytes
) -> None:
    requests: list[httpx.Request] = []

    def samples() -> Iterator[TelemetryV1]:
        yield sample
        yield sample
        pytest.fail("consumed a later batch before a valid acknowledgement")

    def post(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(status, content=reply, headers={"Location": URL})

    with pytest.raises(DeliveryError) as exc:
        await replay(
            samples(), Destination(endpoint=URL, batch_size=2), transport=httpx.MockTransport(post)
        )
    assert exc.value.status == status
    assert len(requests) == 1 and exc.value.trace_id == requests[0].headers[TRACE_HEADER]


@pytest.mark.anyio
async def test_timeout_and_transient_failures_stop_after_three_attempts(
    sample: TelemetryV1, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("canarybench.replay.client.ATTEMPT_TIMEOUT_S", 0.02)
    attempts = 0

    async def post(_: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            await asyncio.Event().wait()
        return httpx.Response(408 if attempts == 2 else 503)

    async def skip(_: float) -> None:
        pass

    async with asyncio.timeout(2):
        with pytest.raises(DeliveryError, match="retries_exhausted") as exc:
            await replay(
                [sample], Destination(endpoint=URL), transport=httpx.MockTransport(post), sleep=skip
            )
    assert attempts == 3 and exc.value.status == 503
    assert len([r for r in caplog.records if r.msg == "replay.retry"]) == 2
    assert sample.device_id_hash not in caplog.text


@pytest.mark.anyio
async def test_capture_fails_at_bad_line_without_sending_partial_batch(
    tmp_path: Path, sample: TelemetryV1
) -> None:
    capture = tmp_path / "private.jsonl"
    capture.write_bytes((sample.model_dump_json().encode() + b"\n") * 3 + b"{}\n")
    requests: list[httpx.Request] = []

    def post(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(204)

    with pytest.raises(CaptureError, match="line 4"):
        await replay(
            read_capture(capture),
            Destination(endpoint=URL, batch_size=2),
            transport=httpx.MockTransport(post),
        )
    assert len(requests) == 1 and len(json.loads(requests[0].content)["records"]) == 2


@pytest.mark.anyio
async def test_reply_lost_after_a_real_commit_is_safe_to_retry(
    tmp_path: Path, sample: TelemetryV1
) -> None:
    database = tmp_path / "lost-reply.duckdb"
    app = create_app(database)
    server = httpx.ASGITransport(app=app)
    replies: list[bytes] = []

    async def lose_first_reply(request: httpx.Request) -> httpx.Response:
        response = await server.handle_async_request(request)
        replies.append(await response.aread())
        if len(replies) == 1:
            raise httpx.ReadTimeout("reply lost")
        return response

    async def skip(_: float) -> None:
        pass

    async with app.router.lifespan_context(app), server:
        result = await replay(
            [sample],
            Destination(endpoint=URL),
            transport=httpx.MockTransport(lose_first_reply),
            sleep=skip,
        )
    assert result == ReplaySummary(accepted=1, batches=1, retries=1)
    assert [json.loads(reply) for reply in replies] == [{"accepted": 1}, {"accepted": 1}]
    with connect(database) as db:
        assert db.execute("SELECT count(*) FROM raw_telemetry").fetchone() == (1,)


@pytest.mark.anyio
async def test_two_replays_across_utc_hour_boundary_feed_existing_rollups(tmp_path: Path) -> None:
    fleet = Fleet.model_validate(
        {"devices": 48, "minutes": 2, "start": "2026-04-01T00:29:00+05:30"}
    )
    database = tmp_path / "simulation.duckdb"
    app = create_app(database)
    async with app.router.lifespan_context(app):
        for _ in range(2):
            result = await replay(
                fleet.samples(), Destination(endpoint=URL), transport=httpx.ASGITransport(app=app)
            )
            assert result == ReplaySummary(accepted=96, batches=2, retries=0)
    with connect(database) as db:
        start = fleet.start.replace(minute=0)
        store = AnalyticsStore(db)
        assert store.refresh_hourly(start, start + timedelta(hours=2)) == 48
        assert db.execute("""
            SELECT hour_start, sum(sample_count), sum(boot_sample_count), sum(battery_sample_count)
            FROM hourly_cohort_rollups GROUP BY hour_start ORDER BY hour_start
        """).fetchall() == [(start, 48, 48, 24), (start + timedelta(hours=1), 48, 0, 24)]
        assert db.execute("SELECT count(*) FROM build_gate_verdicts").fetchone() == (0,)
