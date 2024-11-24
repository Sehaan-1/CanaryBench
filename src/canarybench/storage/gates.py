"""Bounded snapshots and immutable decisions inside the store's transaction."""

from collections.abc import Iterator
from contextlib import contextmanager
from threading import TIMEOUT_MAX, Event, Timer
from time import monotonic

from duckdb import DuckDBPyConnection, InterruptException

from canarybench.contracts.gate import (
    MAX_COHORTS,
    MAX_MEMBERSHIPS,
    MAX_OBSERVATIONS,
    DeviceSummary,
    GateCapacityError,
    GateReport,
    GateRequest,
)

from .migrations import for_ring, read_sql
from .models import GateVerdict

_SCAN_TIMEOUT_S = 30.0
_INSERT_VERDICT = """
    INSERT INTO ring_{ring}.build_gate_verdicts
        (baseline_build, candidate_build, evaluated_at, verdict, report_json)
    VALUES ($baseline_build, $candidate_build, $evaluated_at, $verdict, $report_json)
    ON CONFLICT DO NOTHING
"""
_MATCH_VERDICT = """
    SELECT 1 FROM ring_{ring}.build_gate_verdicts
    WHERE baseline_build = $baseline_build AND candidate_build = $candidate_build
      AND evaluated_at = $evaluated_at AND verdict = $verdict AND report_json = $report_json
"""


class VerdictConflictError(RuntimeError):
    """The immutable key belongs to a different or unexplained decision."""


@contextmanager
def _scan_deadline(db: DuckDBPyConnection, *, timeout_s: float | None = None) -> Iterator[None]:
    if timeout_s is None:
        timeout_s = _SCAN_TIMEOUT_S
    if isinstance(timeout_s, bool) or not 0 < timeout_s <= TIMEOUT_MAX:
        raise ValueError("scan timeout must be positive and supported")
    expired = Event()
    deadline = monotonic() + timeout_s

    def interrupt() -> None:
        expired.set()
        db.interrupt()

    timer = Timer(timeout_s, interrupt)
    timer.start()
    try:
        yield
    except InterruptException as exc:
        if not expired.is_set():
            raise
        raise TimeoutError("gate scan timed out") from exc
    finally:
        # An interrupt must never outlive the scan and hit a later owner of this connection.
        timer.cancel()
        timer.join()
    if expired.is_set() or monotonic() >= deadline:
        raise TimeoutError("gate scan timed out")


def load_devices(db: DuckDBPyConnection, request: GateRequest) -> tuple[DeviceSummary, ...]:
    query = for_ring(read_sql("gate_devices.sql"), request.source_ring)
    params = {
        "start_at": request.start,
        "end_at": request.end,
        "baseline": request.baseline_build,
        "candidate": request.candidate_build,
        "observation_limit": MAX_OBSERVATIONS + 1,
        "membership_limit": MAX_MEMBERSHIPS + 1,
    }
    with _scan_deadline(db):
        result = db.execute(query, params)
        fields = [column[0] for column in result.description]
        rows = result.fetchall()
    if len(rows) > MAX_MEMBERSHIPS:
        raise GateCapacityError("too many device memberships")
    samples = fields.index("samples")
    if sum(row[samples] for row in rows) > MAX_OBSERVATIONS:
        raise GateCapacityError("too many observations")
    devices = tuple(
        DeviceSummary.model_validate(dict(zip(fields, row, strict=True))) for row in rows
    )
    if len({(row.oem_model, row.gpu_driver_version) for row in devices}) > MAX_COHORTS:
        raise GateCapacityError("too many hardware cohorts")
    return devices


def append_verdict(db: DuckDBPyConnection, record: GateVerdict | GateReport) -> bool:
    """Legacy inserts ignore collisions. Only byte-identical gate reports are safe retries."""
    report_json = None
    if isinstance(record, GateReport):
        request = record.request
        decision = GateVerdict(
            ring=request.ring,
            baseline_build=request.baseline_build,
            candidate_build=request.candidate_build,
            evaluated_at=request.evaluated_at,
            verdict=record.verdict,
        )
        report_json = record.model_dump_json()
    else:
        decision = record
    params = decision.model_dump(exclude={"ring"})
    params["report_json"] = report_json
    inserted = db.execute(for_ring(_INSERT_VERDICT, decision.ring), params).fetchone()
    if inserted == (1,):
        return True
    if inserted != (0,):
        raise RuntimeError("unexpected verdict insert count")
    if report_json is not None:
        existing = db.execute(for_ring(_MATCH_VERDICT, decision.ring), params).fetchone()
        if existing is None:
            raise VerdictConflictError("decision key already used; review before re-evaluating")
    return False
