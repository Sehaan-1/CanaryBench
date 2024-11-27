"""FastAPI boundary for the collector. Success is a durable whole-batch acknowledgement."""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from typing import Any

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException
from starlette.middleware.base import RequestResponseEndpoint
from starlette.requests import ClientDisconnect

from canarybench.contracts.batch import (
    BATCH_PATH,
    MAX_BODY_BYTES,
    TRACE_HEADER,
    Acknowledgement,
    TelemetryBatch,
    decode_json,
)
from canarybench.contracts.gate import GateCapacityError, GateReport, GateRequest
from canarybench.contracts.v1 import StrictRecord, TelemetryV1
from canarybench.dashboard.api import (
    Clock,
    mount_dashboard,
)
from canarybench.dashboard.api import create_router as create_dashboard_router
from canarybench.observability import trace
from canarybench.storage.gates import VerdictConflictError

from .writer import (
    BatchWriter,
    SinkFactory,
    WriterBusy,
    WriterLimits,
    WriterUnavailable,
    duckdb_sink,
    open_writer,
)

_LOG = logging.getLogger(__name__)
BODY_TIMEOUT_S = 2.0


class Problem(StrictRecord):
    error: str
    record: int | None = None
    field: str | None = None


def _reject(status: int, problem: Problem) -> JSONResponse:
    return JSONResponse(
        problem.model_dump(exclude_none=True),
        status_code=status,
        headers={"Retry-After": "1"} if status in (429, 503) else None,
    )


def _invalid_batch(error: RequestValidationError) -> JSONResponse:
    # Even error locations can be user-supplied extra keys. Only export known v1 field names.
    position = error.errors()[0]["loc"]
    index = field = None
    if len(position) >= 3 and position[1] == "records" and isinstance(position[2], int):
        index = position[2]
        if len(position) >= 4 and position[3] in TelemetryV1.model_fields:
            field = position[3]
    return _reject(422, Problem(error="invalid_batch", record=index, field=field))


class _JsonRequest(Request):
    async def json(self) -> object:
        try:
            return decode_json(await self.body())
        except ValueError:
            raise HTTPException(400) from None


class _BatchRoute(APIRoute):
    """Guard the body before FastAPI's typed parameter validation and OpenAPI handling."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def checked(request: Request) -> Response:
            media = request.headers.getlist("content-type")
            encoding = request.headers.getlist("content-encoding")
            if (
                len(media) != 1
                or media[0].partition(";")[0].strip().lower() != "application/json"
                or (encoding and encoding != ["identity"])
            ):
                return _reject(415, Problem(error="expected_json"))
            message = _JsonRequest(request.scope, request.receive)
            try:
                # Request.body caches the result. The route's byte limit also covers chunked reads.
                async with asyncio.timeout(BODY_TIMEOUT_S):
                    await message.body()
            except (TimeoutError, ClientDisconnect):
                return _reject(408, Problem(error="body_timeout"))
            try:
                return await handler(message)
            except RequestValidationError as exc:
                return _invalid_batch(exc)
            except HTTPException as exc:
                if exc.status_code != 400:
                    raise
                return _reject(400, Problem(error="malformed_json"))

        return checked


async def _correlate(request: Request, call_next: RequestResponseEndpoint) -> Response:
    started = monotonic()
    with trace(request.headers.get(TRACE_HEADER)) as identifier:
        try:
            response = await call_next(request)
            if response.status_code == 413:
                response = _reject(413, Problem(error="body_too_large"))
        except Exception as exc:
            _LOG.error(
                "ingest.unexpected",
                extra={"trace_id": identifier, "error_type": type(exc).__name__},
            )
            response = _reject(500, Problem(error="internal_error"))
        response.headers[TRACE_HEADER] = identifier
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; base-uri 'none'; object-src 'none'; frame-ancestors 'none'; "
            "script-src 'self'; style-src 'self'; img-src 'self' data:; "
            "font-src 'self'; connect-src 'self'"
        )
        _LOG.info(
            "ingest.response",
            extra={
                "trace_id": identifier,
                "status": response.status_code,
                "elapsed_ms": (monotonic() - started) * 1000,
            },
        )
        return response


def _dashboard_clock() -> datetime:
    return datetime.now(UTC)


def create_app(
    database: Path,
    *,
    factory: SinkFactory = duckdb_sink,
    limits: WriterLimits | None = None,
    dashboard_clock: Clock = _dashboard_clock,
) -> FastAPI:
    writer: BatchWriter | None = None

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        nonlocal writer
        owner = open_writer(database, factory=factory, limits=limits)
        try:
            active = await owner.__aenter__()
        except Exception as exc:
            _LOG.error("ingest.lifecycle_failed", extra={"error_type": type(exc).__name__})
            raise RuntimeError("check local storage and migration history") from None
        writer = active
        _LOG.info("ingest.ready")
        try:
            yield
        finally:
            writer = None
            await owner.__aexit__(None, None, None)
        _LOG.info("ingest.stopped")

    app = FastAPI(
        title="CanaryBench ingestion",
        version="1",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        redirect_slashes=False,
        telemetry={"auto_configure": False},
    )
    app.middleware("http")(_correlate)
    router = APIRouter(route_class=_BatchRoute)
    gate_router = APIRouter()

    @router.post(
        BATCH_PATH,
        max_body_size=MAX_BODY_BYTES,
        response_model=Acknowledgement,
        responses={code: {"model": Problem} for code in (400, 408, 413, 415, 422, 429, 500, 503)},
    )
    async def ingest(batch: TelemetryBatch) -> Acknowledgement | JSONResponse:
        """Accept all records, including already committed identities, or acknowledge none."""
        if writer is None:
            return _reject(503, Problem(error="not_ready"))
        try:
            await writer.commit(batch)
        except WriterBusy:
            return _reject(429, Problem(error="writer_busy"))
        except WriterUnavailable:
            return _reject(503, Problem(error="write_unconfirmed"))
        return Acknowledgement(accepted=len(batch.records))

    @gate_router.post(
        "/v1/gate",
        response_model=GateReport,
        include_in_schema=False,
    )
    async def gate(request: GateRequest, response: Response) -> GateReport | JSONResponse:
        if writer is None:
            return _reject(503, Problem(error="not_ready"))
        try:
            report = await writer.run_gate(request)
        except WriterBusy:
            return _reject(429, Problem(error="writer_busy"))
        except GateCapacityError:
            return _reject(422, Problem(error="capacity_exceeded"))
        except VerdictConflictError:
            return _reject(409, Problem(error="decision_conflict"))
        except (WriterUnavailable, TimeoutError):
            return _reject(503, Problem(error="unavailable"))
        response.headers["Cache-Control"] = "no-store"
        return report

    @app.get("/health", responses={503: {"model": Problem}})
    async def health() -> Response:
        if writer is None or not writer.ready:
            return _reject(503, Problem(error="not_ready"))
        return JSONResponse({"status": "ok"})

    app.include_router(router)
    app.include_router(gate_router)
    app.include_router(create_dashboard_router(writer=lambda: writer, clock=dashboard_clock))
    mount_dashboard(app)
    return app
