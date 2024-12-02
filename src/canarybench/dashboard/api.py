"""Same-origin read-only dashboard routes and packaged static assets."""

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from canarybench.contracts.dashboard import (
    DashboardProblem,
    DashboardProblemCode,
    DashboardRequest,
    DashboardSnapshot,
    GateReportLookup,
)
from canarybench.contracts.gate import GateReport
from canarybench.ingest.writer import BatchWriter, WriterBusy, WriterUnavailable
from canarybench.storage.dashboard import (
    DashboardBuildNotFound,
    DashboardCapacityError,
    StoredReportInvalid,
)

Clock = Callable[[], datetime]
WriterProvider = Callable[[], BatchWriter | None]
_ALLOWED_SNAPSHOT_QUERY = frozenset({"ring", "hours", "build"})
_ALLOWED_REPORT_QUERY = frozenset({"ring", "baseline_build", "candidate_build", "evaluated_at"})


def _problem(status: int, error: DashboardProblemCode) -> JSONResponse:
    headers = {"Cache-Control": "no-store"}
    if status in (429, 503):
        headers["Retry-After"] = "1"
    return JSONResponse(
        status_code=status,
        content=DashboardProblem(error=error).model_dump(mode="json"),
        headers=headers,
    )


def _query_is_unambiguous(request: Request, allowed: frozenset[str]) -> bool:
    query = request.query_params
    return set(query.keys()) <= allowed and all(len(query.getlist(key)) == 1 for key in query)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def create_router(*, writer: WriterProvider, clock: Clock = _utc_now) -> APIRouter:
    """Inject only the app-owned writer and clock; route code never opens storage itself."""
    router = APIRouter()

    @router.get(
        "/v1/dashboard/snapshot",
        response_model=DashboardSnapshot,
        responses={
            404: {"model": DashboardProblem},
            422: {"model": DashboardProblem},
            429: {"model": DashboardProblem},
            500: {"model": DashboardProblem},
            503: {"model": DashboardProblem},
        },
    )
    async def snapshot(request: Request, response: Response) -> DashboardSnapshot | JSONResponse:
        if not _query_is_unambiguous(request, _ALLOWED_SNAPSHOT_QUERY):
            return _problem(422, "invalid_query")
        query = request.query_params
        raw_hours = query.get("hours", "24")
        if raw_hours not in {"1", "6", "24", "168"}:
            return _problem(422, "invalid_query")
        now = clock()
        if not isinstance(now, datetime) or now.utcoffset() is None:
            raise RuntimeError("dashboard clock must return an aware timestamp")
        try:
            params: dict[str, object] = {
                "ring": query.get("ring", "canary"),
                "hours": int(raw_hours),
                "build": query.get("build"),
                "generated_at": now,
            }
            dashboard_request = DashboardRequest.model_validate(params)
        except ValidationError:
            return _problem(422, "invalid_query")
        active = writer()
        if active is None:
            return _problem(503, "unavailable")
        try:
            result = await active.dashboard_snapshot(dashboard_request)
        except WriterBusy:
            return _problem(429, "busy")
        except (WriterUnavailable, TimeoutError):
            return _problem(503, "unavailable")
        except DashboardCapacityError:
            return _problem(422, "capacity_exceeded")
        except DashboardBuildNotFound:
            return _problem(404, "build_not_found")
        except StoredReportInvalid:
            return _problem(500, "stored_report_invalid")
        response.headers["Cache-Control"] = "no-store"
        return result

    @router.get(
        "/v1/dashboard/gate-report",
        response_model=GateReport,
        responses={
            404: {"model": DashboardProblem},
            422: {"model": DashboardProblem},
            429: {"model": DashboardProblem},
            500: {"model": DashboardProblem},
            503: {"model": DashboardProblem},
        },
    )
    async def gate_report(request: Request, response: Response) -> GateReport | JSONResponse:
        if not _query_is_unambiguous(request, _ALLOWED_REPORT_QUERY):
            return _problem(422, "invalid_query")
        query = request.query_params
        if set(query.keys()) != _ALLOWED_REPORT_QUERY:
            return _problem(422, "invalid_query")
        try:
            lookup = GateReportLookup.model_validate(
                {
                    "ring": query["ring"],
                    "baseline_build": query["baseline_build"],
                    "candidate_build": query["candidate_build"],
                    "evaluated_at": query["evaluated_at"],
                }
            )
        except ValidationError:
            return _problem(422, "invalid_query")
        active = writer()
        if active is None:
            return _problem(503, "unavailable")
        try:
            report = await active.dashboard_gate_report(lookup)
        except WriterBusy:
            return _problem(429, "busy")
        except StoredReportInvalid:
            return _problem(500, "stored_report_invalid")
        except (WriterUnavailable, TimeoutError):
            return _problem(503, "unavailable")
        if report is None:
            return _problem(404, "report_not_found")
        response.headers["Cache-Control"] = "no-store"
        return report

    return router


def mount_dashboard(app: FastAPI) -> None:
    """Mount only the packaged static directory; never resolve files from request paths."""
    static = Path(__file__).with_name("static")
    if not (static / "index.html").is_file():
        raise RuntimeError("dashboard assets are missing; run `npm --prefix web run build`")

    @app.get("/dashboard", include_in_schema=False)
    async def dashboard_root() -> RedirectResponse:
        return RedirectResponse(url="/dashboard/", status_code=307)

    app.mount("/dashboard", StaticFiles(directory=static, html=True), name="dashboard")
