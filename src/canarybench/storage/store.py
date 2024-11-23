"""Single-writer access to a caller-owned DuckDB connection."""

import logging
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from threading import TIMEOUT_MAX, Lock
from time import monotonic

import duckdb
from duckdb import DuckDBPyConnection

from canarybench.contracts.dashboard import (
    DashboardRequest,
    DashboardSnapshot,
    GateReportLookup,
)
from canarybench.contracts.gate import DeviceSummary, GateReport, GateRequest
from canarybench.contracts.v1 import Ring, TelemetryV1, as_utc
from canarybench.observability import trace_id

from .dashboard import bounded_gate_report, bounded_snapshot
from .gates import append_verdict, load_devices
from .migrations import RINGS, apply_migrations, for_ring, read_sql, require_current_schema
from .models import GateVerdict

_LOG = logging.getLogger(__name__)
MAX_BATCH_SIZE = 4096

_INSERT_RAW = """
    INSERT INTO ring_{ring}.raw_telemetry BY NAME
    SELECT unnest(?, recursive := true)
    ON CONFLICT DO NOTHING
"""
_CLEAR_HOURS = """
    DELETE FROM ring_{ring}.hourly_cohort_rollups
    WHERE hour_start >= $start_at AND hour_start < $end_at
"""


def connect(path: Path | None = None, *, read_only: bool = False) -> DuckDBPyConnection:
    """Open a trusted local file or an isolated in-memory database. Caller must close it."""
    if not isinstance(read_only, bool):
        raise TypeError("read_only must be a boolean")
    if read_only and path is None:
        raise ValueError("read-only access requires an existing database file")
    if path is not None:
        if not isinstance(path, Path):
            raise TypeError("database path must be a pathlib.Path")
        path = path.resolve()
        if path.exists() and not path.is_file():
            raise ValueError("expected a database file path")
        # DuckDB treats the name before the first extension as a competing catalog name.
        catalog = path.name.lstrip(".").partition(".")[0].casefold()
        if catalog in {f"ring_{ring}" for ring in RINGS}:
            raise ValueError(
                "database filename conflicts with a ring schema; use e.g. fleet.duckdb"
            )
    db = duckdb.connect(
        ":memory:" if path is None else path,
        read_only=read_only,
        config={
            "enable_external_access": "false",
            "autoload_known_extensions": "false",
            "autoinstall_known_extensions": "false",
            "threads": "2",
            "memory_limit": "512MB",
        },
    )
    try:
        db.execute("SET TimeZone = 'UTC'")
    except BaseException:
        db.close()
        raise
    return db


def _insert(db: DuckDBPyConnection, statement: str, ring: Ring, params: object) -> int:
    result = db.execute(for_ring(statement, ring), params).fetchone()
    if result is None or not isinstance(result[0], int):
        raise RuntimeError("DuckDB did not return an inserted row count")
    return result[0]


class AnalyticsStore:
    """Share one writer per database; do not interleave other work on its connection."""

    def __init__(self, connection: DuckDBPyConnection, *, lock_timeout_s: float = 5.0) -> None:
        if isinstance(lock_timeout_s, bool) or not 0 < lock_timeout_s <= TIMEOUT_MAX:
            raise ValueError("lock_timeout_s must be a positive, supported timeout")
        self._db = connection
        self._lock = Lock()
        self._lock_timeout_s = lock_timeout_s

    @contextmanager
    def _transaction(self, operation: str) -> Iterator[DuckDBPyConnection]:
        context = {"operation": operation, "trace_id": trace_id()}
        started = monotonic()
        if not self._lock.acquire(timeout=self._lock_timeout_s):
            _LOG.warning("storage.busy", extra=context)
            raise TimeoutError(f"timed out waiting for the DuckDB writer: {operation}")
        try:
            self._db.begin()
            try:
                yield self._db
            except BaseException:
                self._db.rollback()
                raise
            self._db.commit()
        except BaseException as exc:
            # Driver errors can embed an entire row. Expose the class, not the SQL or parameters.
            _LOG.error("storage.failed", extra={**context, "error_type": type(exc).__name__})
            raise
        finally:
            self._lock.release()
        _LOG.info(
            "storage.committed", extra={**context, "elapsed_ms": (monotonic() - started) * 1e3}
        )

    def migrate(self) -> None:
        with self._transaction("migrate") as db:
            apply_migrations(db)

    def insert_telemetry(self, rows: Sequence[TelemetryV1]) -> int:
        """Insert a bounded set of samples atomically, counting only new identities."""
        if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes, bytearray)):
            raise TypeError("expected a sequence of telemetry records")
        if len(rows) > MAX_BATCH_SIZE:
            raise ValueError(f"at most {MAX_BATCH_SIZE} samples per transaction")
        if not rows:
            return 0

        batches: dict[Ring, list[dict[str, object]]] = defaultdict(list)
        for row in rows:
            # Revalidate even frozen records: model_copy(update=...) bypasses Pydantic validation.
            sample = TelemetryV1.model_validate(row)
            batches[sample.ring].append(sample.model_dump(exclude={"ring"}))

        with self._transaction("insert_telemetry") as db:
            return sum(_insert(db, _INSERT_RAW, ring, [batch]) for ring, batch in batches.items())

    def refresh_hourly(self, start: datetime, end: datetime) -> int:
        """Replace complete UTC hours in [start, end), returning the new cohort count."""
        start, end = as_utc(start), as_utc(end)
        if any(t.minute or t.second or t.microsecond for t in (start, end)):
            raise ValueError("refresh boundaries must align to whole UTC hours")
        if not timedelta(0) < end - start <= timedelta(days=1):
            raise ValueError("refresh window must cover 1 to 24 hours")

        params = {"start_at": start, "end_at": end}
        query = read_sql("refresh_hourly.sql")
        with self._transaction("refresh_hourly") as db:
            groups = 0
            for ring in RINGS:
                db.execute(for_ring(_CLEAR_HOURS, ring), params)
                groups += _insert(db, query, ring, params)
            return groups

    def record_verdict(self, row: GateVerdict) -> bool:
        """Append an immutable gate result. Replaying its key leaves the original intact."""
        decision = GateVerdict.model_validate(row)
        with self._transaction("record_verdict") as db:
            return append_verdict(db, decision)

    def run_gate(
        self,
        request: GateRequest,
        evaluate: Callable[[GateRequest, Sequence[DeviceSummary]], GateReport],
        *,
        dry_run: bool = False,
    ) -> GateReport:
        """Read, evaluate and optionally persist one snapshot. The evaluator must not do I/O."""
        request = GateRequest.model_validate(request)
        if not isinstance(dry_run, bool):
            raise TypeError("dry_run must be a boolean")
        with self._transaction("preview_gate" if dry_run else "run_gate") as db:
            require_current_schema(db)
            devices = load_devices(db, request)
            report = GateReport.model_validate(evaluate(request, devices))
            if report.request != request:
                raise ValueError("gate result does not match the requested comparison")
            if not dry_run:
                append_verdict(db, report)
            return report

    def dashboard_snapshot(
        self, request: DashboardRequest, *, timeout_s: float = 1.75
    ) -> DashboardSnapshot:
        """Return a bounded aggregate without exposing hashes or opening a second connection."""
        request = DashboardRequest.model_validate(request)
        with self._transaction("dashboard_snapshot") as db:
            require_current_schema(db)
            return bounded_snapshot(db, request, timeout_s=timeout_s)

    def dashboard_gate_report(
        self, lookup: GateReportLookup, *, timeout_s: float = 1.75
    ) -> GateReport | None:
        """Load one immutable, validated report; legacy verdicts have no evidence."""
        lookup = GateReportLookup.model_validate(lookup)
        with self._transaction("dashboard_gate_report") as db:
            require_current_schema(db)
            return bounded_gate_report(db, lookup, timeout_s=timeout_s)
