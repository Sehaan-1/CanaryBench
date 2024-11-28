import asyncio
import logging
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from threading import Event, get_ident

import httpx
import pytest
from pydantic import ValidationError

from canarybench.contracts.batch import BATCH_PATH, TelemetryBatch
from canarybench.contracts.v1 import TelemetryV1
from canarybench.ingest.api import create_app
from canarybench.ingest.writer import (
    Sink,
    WriterBusy,
    WriterLimits,
    WriterUnavailable,
    open_writer,
)
from canarybench.observability import trace
from canarybench.storage import connect


@pytest.fixture
def batch(sample: TelemetryV1) -> TelemetryBatch:
    return TelemetryBatch(records=(sample, sample))


@pytest.mark.anyio
async def test_overlapping_replays_correlate_and_persist_once(
    tmp_path: Path, batch: TelemetryBatch, caplog: pytest.LogCaptureFixture
) -> None:
    database = tmp_path / "fleet.duckdb"
    caplog.set_level(logging.INFO, logger="canarybench")
    async with open_writer(database) as writer:

        async def submit(identifier: str) -> int:
            with trace(identifier):
                return await writer.commit(batch)

        identifiers = {f"{n:016x}" for n in range(10)}
        assert sum(await asyncio.gather(*map(submit, identifiers))) == 1
        assert writer.ready

    assert not writer.ready
    with pytest.raises(WriterUnavailable):
        await writer.commit(batch)
    commits = [record.__dict__ for record in caplog.records if record.msg == "ingest.committed"]
    assert {c["trace_id"] for c in commits} == identifiers
    assert sum(c["duplicates"] for c in commits) == 19
    storage = [r.__dict__ for r in caplog.records if r.msg == "storage.committed"]
    assert {r["trace_id"] for r in storage if r["operation"] == "insert_telemetry"} == identifiers
    assert batch.records[0].device_id_hash not in str(commits)
    with connect(database) as db:
        assert db.execute("SELECT count(*) FROM raw_telemetry").fetchone() == (1,)


class BlockedSink:
    def __init__(self) -> None:
        self.entered = Event()
        self.release = Event()
        self.threads: list[int] = []

    @contextmanager
    def open(self, _: Path) -> Iterator[Sink]:
        self.threads.append(get_ident())
        try:
            yield self
        finally:
            self.threads.append(get_ident())

    def insert_telemetry(self, rows: Sequence[TelemetryV1]) -> int:
        self.threads.append(get_ident())
        self.entered.set()
        assert self.release.wait(timeout=5)
        return len(rows)


@pytest.mark.anyio
async def test_cancelled_waiter_cannot_overbook_or_close_an_active_sink(
    tmp_path: Path, batch: TelemetryBatch
) -> None:
    sink = BlockedSink()
    async with open_writer(tmp_path, factory=sink.open, limits=WriterLimits(capacity=1)) as writer:
        task = asyncio.create_task(writer.commit(batch))
        try:
            assert await asyncio.to_thread(sink.entered.wait, 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert not writer.ready
            with pytest.raises(WriterBusy):
                await writer.commit(batch)
            assert len(sink.threads) == 2
        finally:
            sink.release.set()
    assert len(sink.threads) == 3  # Acquire, use, then close. No second submission.
    assert len(set(sink.threads)) == 1 and get_ident() not in sink.threads


@pytest.mark.anyio
async def test_expired_queue_entry_never_starts_a_second_write(
    tmp_path: Path, batch: TelemetryBatch
) -> None:
    sink = BlockedSink()
    limits = WriterLimits(capacity=2, timeout_s=0.1)
    async with open_writer(tmp_path, factory=sink.open, limits=limits) as writer:
        try:
            with pytest.raises(WriterUnavailable):
                await writer.commit(batch)
            assert sink.entered.is_set()
            with pytest.raises(WriterUnavailable):
                await writer.commit(batch)
            with pytest.raises(WriterBusy):
                await writer.commit(batch)
        finally:
            sink.release.set()
    assert len(sink.threads) == 3


@pytest.mark.anyio
async def test_http_pressure_is_immediate_even_after_the_owner_times_out(
    tmp_path: Path, batch: TelemetryBatch
) -> None:
    sink = BlockedSink()
    limits = WriterLimits(capacity=1, timeout_s=0.2)
    app = create_app(tmp_path, factory=sink.open, limits=limits)
    body = batch.model_dump(mode="json")
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
        asyncio.timeout(3),
    ):
        owner = asyncio.create_task(client.post(BATCH_PATH, json=body))
        try:
            assert await asyncio.to_thread(sink.entered.wait, 2)
            assert (await client.get("/health")).status_code == 503
            rejected = await client.post(BATCH_PATH, json=body)
            assert rejected.status_code == 429 and rejected.headers["Retry-After"] == "1"
            assert rejected.json() == {"error": "writer_busy"}
            expired = await owner
            assert expired.status_code == 503 and "accepted" not in expired.json()
            assert (await client.post(BATCH_PATH, json=body)).status_code == 429
        finally:
            sink.release.set()
    assert len(sink.threads) == 3


@pytest.mark.parametrize(
    "options", [{"capacity": 0}, {"capacity": 65}, {"timeout_s": -1}, {"timeout_s": float("nan")}]
)
def test_reject_unsafe_writer_configuration(options: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        WriterLimits.model_validate(options)
