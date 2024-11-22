"""Request correlation and allowlisted JSON logs for command-line entry points."""

import json
import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from uuid import uuid4

_TRACE = ContextVar[str | None]("canarybench_trace", default=None)
_FIELDS = (
    "operation",
    "field",
    "status",
    "error_type",
    "elapsed_ms",
    "accepted",
    "inserted",
    "duplicates",
    "attempt",
    "batches",
    "retries",
    "line_number",
    "verdict",
    "cohorts",
)


def trace_id() -> str:
    """Standalone operations outside a request get an independent identifier."""
    return _TRACE.get() or uuid4().hex


@contextmanager
def trace(candidate: str | None = None) -> Iterator[str]:
    # Do not reflect arbitrary request header bytes into logs or response headers.
    if candidate is None or not re.fullmatch(r"(?:[0-9a-f]{16}){1,2}", candidate):
        candidate = uuid4().hex
    token = _TRACE.set(candidate)
    try:
        yield candidate
    finally:
        _TRACE.reset(token)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        # Uvicorn may include a request target, database path or traceback in its message.
        event = record.msg if record.name.startswith("canarybench.") else "server.diagnostic"
        fields = {name: record.__dict__[name] for name in _FIELDS if name in record.__dict__}
        return json.dumps(
            {
                "at": datetime.fromtimestamp(record.created, UTC).isoformat(),
                "level": record.levelname,
                "event": event,
                "trace_id": record.__dict__.get("trace_id") or trace_id(),
                **fields,
            },
            allow_nan=False,
        )


def configure_logging(*, server: bool = False) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    for name in ("canarybench", "uvicorn") if server else ("canarybench",):
        logger = logging.getLogger(name)
        logger.handlers = [handler]
        logger.propagate = False
        logger.setLevel(logging.WARNING if name == "uvicorn" else logging.INFO)
