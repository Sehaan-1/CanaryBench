"""Admission to one DuckDB owner. HTTP cancellation must not release a busy slot."""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager, ExitStack, asynccontextmanager, contextmanager
from contextvars import copy_context
from functools import partial
from pathlib import Path
from time import monotonic
from typing import Protocol, runtime_checkable

from pydantic import Field, ValidationError

from canarybench.contracts.batch import TelemetryBatch
from canarybench.contracts.dashboard import DashboardRequest, DashboardSnapshot, GateReportLookup
from canarybench.contracts.gate import (
    DeviceSummary,
    GateCapacityError,
    GateReport,
    GateRequest,
)
from canarybench.contracts.policy import DEFAULT_POLICY
from canarybench.contracts.v1 import StrictRecord, TelemetryV1
from canarybench.observability import trace_id
from canarybench.regression.engine import evaluate
from canarybench.storage import AnalyticsStore, connect
from canarybench.storage.dashboard import (
    DashboardBuildNotFound,
    DashboardCapacityError,
    StoredReportInvalid,
)
from canarybench.storage.gates import VerdictConflictError

_LOG = logging.getLogger(__name__)
_GATE_TIMEOUT_S = 35.0


class Sink(Protocol):
    def insert_telemetry(self, rows: Sequence[TelemetryV1]) -> int: ...


@runtime_checkable
class GateSink(Protocol):
    """A sink that owns gate evaluation and immutable report persistence."""

    def run_gate(
        self,
        request: GateRequest,
        evaluate: Callable[[GateRequest, Sequence[DeviceSummary]], GateReport],
        *,
        dry_run: bool = False,
    ) -> GateReport: ...


@runtime_checkable
class DashboardSink(Protocol):
    """The storage adapter's only browser-facing reads; never accept caller SQL."""

    def insert_telemetry(self, rows: Sequence[TelemetryV1]) -> int: ...

    def dashboard_snapshot(
        self, request: DashboardRequest, *, timeout_s: float = 1.75
    ) -> DashboardSnapshot: ...

    def dashboard_gate_report(
        self, lookup: GateReportLookup, *, timeout_s: float = 1.75
    ) -> GateReport | None: ...


type SinkFactory = Callable[[Path], AbstractContextManager[Sink]]


@contextmanager
def duckdb_sink(database: Path) -> Iterator[Sink]:
    # The storage library permits an in-memory database; a durable receiver never does.
    if not isinstance(database, Path):
        raise TypeError("ingestion requires a database file")
    with connect(database) as connection:
        store = AnalyticsStore(connection)
        store.migrate()
        yield store


class WriterLimits(StrictRecord):
    capacity: int = Field(default=16, ge=1, le=64)
    timeout_s: float = Field(default=2.0, gt=0, le=2)


class WriterBusy(RuntimeError):
    """No admission slot; the operation was not submitted."""


class WriterUnavailable(RuntimeError):
    """No confirmed outcome; a telemetry batch remains safe to retry."""


class BatchWriter:
    """All admission and retirement runs on the event loop, never the database thread."""

    def __init__(self, executor: ThreadPoolExecutor, sink: Sink, limits: WriterLimits) -> None:
        self._executor = executor
        self._sink = sink
        self._gate_sink = sink if isinstance(sink, GateSink) else None
        self._dashboard_sink = sink if isinstance(sink, DashboardSink) else None
        self._limits = limits
        self._pending: set[asyncio.Future[int]] = set()
        self._pending_reads: set[asyncio.Future[object]] = set()
        self._pending_gates: set[asyncio.Future[GateReport]] = set()
        self._closed = False

    @property
    def ready(self) -> bool:
        pending = len(self._pending) + len(self._pending_reads) + len(self._pending_gates)
        return not self._closed and pending < self._limits.capacity

    def stop(self) -> None:
        self._closed = True

    async def commit(self, batch: TelemetryBatch) -> int:
        if self._closed:
            raise WriterUnavailable
        if not self.ready:
            raise WriterBusy

        # No await between checking capacity and reserving the slot. Waiting on a semaphore
        # here would just move the backlog to an unbounded queue of suspended requests.
        deadline = monotonic() + self._limits.timeout_s
        job = asyncio.get_running_loop().run_in_executor(
            self._executor, copy_context().run, self._insert, batch, deadline
        )
        self._pending.add(job)
        job.add_done_callback(self._retire)
        try:
            async with asyncio.timeout(self._limits.timeout_s):
                return await asyncio.shield(job)
        except Exception as exc:
            raise WriterUnavailable from exc

    async def run_gate(self, request: GateRequest) -> GateReport:
        sink = self._gate_sink
        if sink is None:
            raise WriterUnavailable
        if self._closed:
            raise WriterUnavailable
        if not self.ready:
            raise WriterBusy

        deadline = monotonic() + _GATE_TIMEOUT_S
        job = asyncio.get_running_loop().run_in_executor(
            self._executor,
            copy_context().run,
            self._execute_gate,
            sink,
            request,
            deadline,
        )
        self._pending_gates.add(job)
        job.add_done_callback(self._retire_gate)
        try:
            async with asyncio.timeout(_GATE_TIMEOUT_S):
                return await asyncio.shield(job)
        except (GateCapacityError, VerdictConflictError):
            raise
        except Exception as exc:
            raise WriterUnavailable from exc

    async def dashboard_snapshot(self, request: DashboardRequest) -> DashboardSnapshot:
        sink = self._dashboard_sink
        if sink is None:
            raise WriterUnavailable
        result = await self._read_dashboard(
            lambda timeout_s: sink.dashboard_snapshot(request, timeout_s=timeout_s)
        )
        try:
            return DashboardSnapshot.model_validate(result)
        except ValidationError as exc:
            raise WriterUnavailable from exc

    async def dashboard_gate_report(self, lookup: GateReportLookup) -> GateReport | None:
        sink = self._dashboard_sink
        if sink is None:
            raise WriterUnavailable
        result = await self._read_dashboard(
            lambda timeout_s: sink.dashboard_gate_report(lookup, timeout_s=timeout_s)
        )
        if result is None:
            return None
        try:
            return GateReport.model_validate(result)
        except ValidationError as exc:
            raise WriterUnavailable from exc

    async def _read_dashboard(self, operation: Callable[[float], object]) -> object:
        if self._closed:
            raise WriterUnavailable
        if not self.ready:
            raise WriterBusy

        deadline = monotonic() + self._limits.timeout_s
        job = asyncio.get_running_loop().run_in_executor(
            self._executor,
            copy_context().run,
            self._execute_dashboard,
            operation,
            deadline,
        )
        self._pending_reads.add(job)
        job.add_done_callback(self._retire_dashboard)
        try:
            async with asyncio.timeout(self._limits.timeout_s):
                return await asyncio.shield(job)
        except (DashboardBuildNotFound, DashboardCapacityError, StoredReportInvalid):
            raise
        except Exception as exc:
            raise WriterUnavailable from exc

    def _execute_dashboard(self, operation: Callable[[float], object], deadline: float) -> object:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("dashboard read expired before execution")
        return operation(remaining)

    def _execute_gate(self, sink: GateSink, request: GateRequest, deadline: float) -> GateReport:
        if monotonic() >= deadline:
            raise TimeoutError("gate expired before execution")
        report = sink.run_gate(request, partial(evaluate, policy=DEFAULT_POLICY))
        return GateReport.model_validate(report)

    def _insert(self, batch: TelemetryBatch, deadline: float) -> int:
        if monotonic() >= deadline:
            raise TimeoutError("batch expired before execution")
        inserted = self._sink.insert_telemetry(batch.records)
        count = len(batch.records)
        if type(inserted) is not int or not 0 <= inserted <= count:
            raise RuntimeError("invalid insert count")
        _LOG.info(
            "ingest.committed",
            extra={
                "trace_id": trace_id(),
                "accepted": count,
                "inserted": inserted,
                "duplicates": count - inserted,
            },
        )
        return inserted

    def _retire(self, job: asyncio.Future[int]) -> None:
        self._pending.remove(job)
        # Observe failures even if the HTTP caller timed out or disconnected first.
        if not job.cancelled() and (error := job.exception()) is not None:
            _LOG.error(
                "ingest.write_failed",
                extra={"trace_id": trace_id(), "error_type": type(error).__name__},
            )

    def _retire_gate(self, job: asyncio.Future[GateReport]) -> None:
        self._pending_gates.remove(job)
        if not job.cancelled() and (error := job.exception()) is not None:
            _LOG.error(
                "ingest.gate_failed",
                extra={"trace_id": trace_id(), "error_type": type(error).__name__},
            )

    def _retire_dashboard(self, job: asyncio.Future[object]) -> None:
        self._pending_reads.remove(job)
        # A timed-out browser can disconnect while the bounded native query is finishing.
        if not job.cancelled() and (error := job.exception()) is not None:
            _LOG.error(
                "ingest.dashboard_read_failed",
                extra={"trace_id": trace_id(), "error_type": type(error).__name__},
            )


@asynccontextmanager
async def open_writer(
    database: Path,
    *,
    factory: SinkFactory = duckdb_sink,
    limits: WriterLimits | None = None,
) -> AsyncIterator[BatchWriter]:
    policy = WriterLimits() if limits is None else WriterLimits.model_validate(limits)
    loop = asyncio.get_running_loop()
    resources = ExitStack()

    def acquire() -> Sink:
        return resources.enter_context(factory(database))

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="canarybench-writer") as pool:
        try:
            sink = await loop.run_in_executor(pool, acquire)
            writer = BatchWriter(pool, sink, policy)
            try:
                yield writer
            finally:
                writer.stop()
        finally:
            # Queue close on the same worker, behind any committed-but-unobserved requests.
            await loop.run_in_executor(pool, resources.close)
