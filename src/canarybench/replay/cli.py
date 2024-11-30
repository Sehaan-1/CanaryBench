"""Replay operator-provided captures or an explicit synthetic population over HTTP."""

import asyncio
import logging
from collections.abc import Sequence
from pathlib import Path

import httpx
from pydantic import ValidationError

from canarybench.cli import ArgumentParser, configuration_error
from canarybench.contracts.batch import MAX_BATCH_ROWS
from canarybench.observability import configure_logging

from .client import DeliveryError, Destination, replay
from .sources import CaptureError, Fleet, read_capture

_LOG = logging.getLogger(__name__)


def main(argv: Sequence[str] | None = None) -> int:
    parser = ArgumentParser(
        description="Replay Windows JSONL or a synthetic fleet through v1 HTTP."
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--input", type=Path, help="UTF-8 agent dry-run capture (one JSON per line)"
    )
    source.add_argument("--devices", type=int, help="Generate 1-1,000,000 synthetic devices")
    fleet = parser.add_argument_group("Synthetic fleet only")
    fleet.add_argument("--minutes", type=int, help="Sample every minute for 1-10,080 minutes")
    fleet.add_argument("--seed", type=int, help="Reproducible uint32 seed (default 0)")
    fleet.add_argument("--start", help="RFC 3339 start (default 2026-04-01T00:00:00Z)")
    fleet.add_argument(
        "--boot-delay-ms", type=int, help="Delay all canary candidate notebook boots"
    )
    fleet.add_argument(
        "--driver-regression-ms",
        type=int,
        help="Inject a boot delay only for canary driver 32.0.2 candidates",
    )
    parser.add_argument("--endpoint", required=True, help="Full URL ending in /v1/telemetry/batch")
    parser.add_argument("--batch-size", type=int, default=MAX_BATCH_ROWS, help="1-64 (default 64)")
    parser.add_argument("--interval-ms", type=int, default=0, help="Pause 0-60,000 ms per batch")
    args = parser.parse_args(argv)
    configure_logging()
    try:
        destination = Destination(
            endpoint=args.endpoint, batch_size=args.batch_size, interval_ms=args.interval_ms
        )
        settings = {
            k: v for k, v in vars(args).items() if k in Fleet.model_fields and v is not None
        }
        if args.input is not None:
            if settings:
                parser.error("fleet options cannot modify a real capture")
            samples = read_capture(args.input)
        else:
            samples = Fleet.model_validate(settings).samples()
        summary = asyncio.run(replay(samples, destination))
    except ValidationError as exc:
        _LOG.error("replay.invalid_configuration", extra=configuration_error(exc, args))
        return 2
    except CaptureError as exc:
        _LOG.error("replay.invalid_capture", extra={"line_number": exc.line_number})
        return 1
    except DeliveryError as exc:
        _LOG.error(
            "replay.unconfirmed",
            extra={"trace_id": exc.trace_id, "status": exc.status, "error_type": str(exc)},
        )
        return 1
    except (OSError, httpx.HTTPError) as exc:
        _LOG.error("replay.io_failure", extra={"error_type": type(exc).__name__})
        return 1
    except KeyboardInterrupt:
        _LOG.warning("replay.interrupted")
        return 130
    print(summary.model_dump_json())
    return 0
