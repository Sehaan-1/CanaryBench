"""Small operator-facing commands that use the same HTTP gate as the demo stack."""

import argparse
import logging
import os
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import httpx
from pydantic import Field, ValidationError, field_validator

from canarybench.cli import ArgumentParser
from canarybench.contracts.gate import GateReport, GateRequest
from canarybench.contracts.v1 import StrictRecord
from canarybench.observability import configure_logging, trace

_LOG = logging.getLogger(__name__)
_DEFAULT_GATE_ENDPOINT = "http://127.0.0.1:8000/v1/gate"
_MAX_REPLY_BYTES = 2 * 1024 * 1024
_GATE_TIMEOUT_S = 35.0
_GATE_EXIT_CODES = {"PASS": 0, "WARN": 3, "BLOCK": 4}


class GateEndpoint(StrictRecord):
    url: str = Field(min_length=1, max_length=2048, repr=False)

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        if any(char in value for char in "?#@\\% ") or not value.isprintable():
            raise ValueError("expected an uncredentialed gate endpoint")
        try:
            url = httpx.URL(value)
        except httpx.InvalidURL:
            raise ValueError("invalid gate endpoint") from None
        loopback = url.host in ("localhost", "127.0.0.1", "::1")
        compose_receiver = url.host == "api" and url.port == 8000
        if (
            not url.is_absolute_url
            or url.userinfo
            or url.path != "/v1/gate"
            or url.query
            or url.fragment
            or (
                url.scheme != "https"
                and not (url.scheme == "http" and (loopback or compose_receiver))
            )
        ):
            raise ValueError("expected HTTPS or local demo HTTP ending in /v1/gate")
        return str(url)


def _arguments(argv: Sequence[str] | None) -> tuple[ArgumentParser, argparse.Namespace]:
    parser = ArgumentParser(
        description="Run a CanaryBench decision through the local ingestion service.",
        allow_abbrev=False,
    )
    subcommands = parser.add_subparsers(dest="operation", required=True)
    gate = subcommands.add_parser("gate", allow_abbrev=False)
    gate.add_argument("--baseline", required=True, help="Reference OS build, e.g. 26100.1")
    gate.add_argument("--canary", required=True, help="Candidate OS build, e.g. 26100.2")
    gate.add_argument("--ring", default="canary", help="Decision ring (default: canary)")
    gate.add_argument("--source-ring", help="Evidence ring (default: decision ring)")
    gate.add_argument("--start", help="Inclusive RFC 3339 start (default: one hour before end)")
    gate.add_argument("--end", help="Exclusive RFC 3339 end (default: current UTC time)")
    gate.add_argument("--evaluated-at", help="RFC 3339 decision time (default: end)")
    gate.add_argument(
        "--endpoint",
        default=os.environ.get("CANARYBENCH_GATE_ENDPOINT", _DEFAULT_GATE_ENDPOINT),
        help="HTTPS or local /v1/gate URL (default: CANARYBENCH_GATE_ENDPOINT or loopback)",
    )
    return parser, parser.parse_args(argv)


def _request(args: argparse.Namespace) -> tuple[GateRequest, GateEndpoint]:
    values = vars(args)
    end = values["end"] or os.environ.get("CANARYBENCH_END")
    if end is None:
        end = datetime.now(UTC)
    start = values["start"] or os.environ.get("CANARYBENCH_START")
    if start is None:
        parsed_end = (
            datetime.fromisoformat(end.replace("Z", "+00:00")) if isinstance(end, str) else end
        )
        start = parsed_end - timedelta(hours=1)
    params: dict[str, object] = {
        "ring": values["ring"],
        "baseline_build": values["baseline"],
        "candidate_build": values["canary"],
        "start": start,
        "end": end,
        "evaluated_at": values["evaluated_at"] or end,
    }
    if values["source_ring"] is not None:
        params["source_ring"] = values["source_ring"]
    request = GateRequest.model_validate(params)
    endpoint = GateEndpoint(url=values["endpoint"])
    return request, endpoint


def _run_gate(args: argparse.Namespace) -> int:
    try:
        request, endpoint = _request(args)
    except (ValidationError, ValueError, TypeError, KeyError) as exc:
        error_type = (
            exc.errors()[0]["type"] if isinstance(exc, ValidationError) else type(exc).__name__
        )
        _LOG.error(
            "gate.invalid_configuration", extra={"field": "options", "error_type": error_type}
        )
        return 2

    try:
        with (
            httpx.Client(
                timeout=httpx.Timeout(_GATE_TIMEOUT_S, connect=2.0),
                follow_redirects=False,
                trust_env=False,
            ) as client,
            client.stream(
                "POST",
                endpoint.url,
                json=request.model_dump(mode="json"),
                headers={"Accept-Encoding": "identity"},
            ) as response,
        ):
            if response.status_code != 200:
                _LOG.error("gate.service_rejected", extra={"status": response.status_code})
                return 1
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                _LOG.error("gate.invalid_reply", extra={"error_type": "ResponseLimit"})
                return 1
            body = bytearray()
            for chunk in response.iter_bytes():
                if len(body) + len(chunk) > _MAX_REPLY_BYTES:
                    _LOG.error("gate.invalid_reply", extra={"error_type": "ResponseLimit"})
                    return 1
                body.extend(chunk)
        report = GateReport.model_validate_json(body)
        if report.request != request:
            _LOG.error("gate.invalid_reply", extra={"error_type": "RequestMismatch"})
            return 1
    except (httpx.HTTPError, OSError, ValidationError, ValueError) as exc:
        _LOG.error("gate.request_failed", extra={"error_type": type(exc).__name__})
        return 1

    print(report.model_dump_json(ensure_ascii=True), flush=True)
    _LOG.info("gate.completed", extra={"verdict": report.verdict, "cohorts": len(report.cohorts)})
    return _GATE_EXIT_CODES[report.verdict]


def main(argv: Sequence[str] | None = None) -> int:
    parser, args = _arguments(argv)
    configure_logging()
    with trace():
        if args.operation == "gate":
            return _run_gate(args)
        parser.error("unsupported command")


if __name__ == "__main__":
    raise SystemExit(main())
