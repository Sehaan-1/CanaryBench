"""Dashboard reads share admission and thread ownership with ingestion writes."""

import asyncio
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, get_ident

import pytest

from canarybench.contracts.batch import TelemetryBatch
from canarybench.contracts.dashboard import DashboardRequest, DashboardSnapshot, GateReportLookup
from canarybench.contracts.gate import GateReport
from canarybench.contracts.v1 import TelemetryV1
from canarybench.ingest.writer import Sink, WriterBusy, WriterLimits, open_writer


class BlockedDashboardSink:
    def __init__(self) -> None:
        self.entered = Event()
        self.release = Event()
        self.finished = Event()
        self.threads: list[int] = []

    @contextmanager
    def open(self, _: Path) -> Iterator[Sink]:
        self.threads.append(get_ident())
        try:
            yield self
        finally:
            self.threads.append(get_ident())

    def insert_telemetry(self, rows: Sequence[TelemetryV1]) -> int:
        return len(rows)

    def dashboard_snapshot(
        self, request: DashboardRequest, *, timeout_s: float = 1.75
    ) -> DashboardSnapshot:
        self.threads.append(get_ident())
        self.entered.set()
        try:
            assert self.release.wait(timeout=5)
            path = (
                Path(__file__).parents[1] / "schemas/dashboard/v1/examples/dashboard-snapshot.json"
            )
            return DashboardSnapshot.model_validate_json(path.read_text(encoding="utf-8"))
        finally:
            self.finished.set()

    def dashboard_gate_report(
        self, lookup: GateReportLookup, *, timeout_s: float = 1.75
    ) -> GateReport | None:
        return None


@pytest.mark.anyio
async def test_cancelled_read_keeps_shared_capacity_until_the_owner_finishes(
    tmp_path: Path, sample: TelemetryV1
) -> None:
    sink = BlockedDashboardSink()
    batch = TelemetryBatch(records=(sample,))
    request = DashboardRequest(
        ring="canary", generated_at=datetime(2026, 4, 1, tzinfo=UTC), hours=1
    )
    async with open_writer(tmp_path, factory=sink.open, limits=WriterLimits(capacity=1)) as writer:
        read = asyncio.create_task(writer.dashboard_snapshot(request))
        try:
            assert await asyncio.to_thread(sink.entered.wait, 2)
            read.cancel()
            with pytest.raises(asyncio.CancelledError):
                await read
            assert not writer.ready
            with pytest.raises(WriterBusy):
                await writer.commit(batch)
            with pytest.raises(WriterBusy):
                await writer.dashboard_snapshot(request)
        finally:
            sink.release.set()
        assert await asyncio.to_thread(sink.finished.wait, 2)
        await asyncio.sleep(0)
        assert writer.ready

    assert len(sink.threads) == 3
    assert len(set(sink.threads)) == 1
    assert get_ident() not in sink.threads
