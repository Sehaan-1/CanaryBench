"""Whole-batch wire contract shared by the receiver and replay client."""

import json
from typing import Never

from pydantic import Field, field_validator

from .v1 import StrictRecord, TelemetryV1

BATCH_PATH = "/v1/telemetry/batch"
TRACE_HEADER = "X-CanaryBench-Trace-Id"
MAX_BATCH_ROWS = 64
MAX_RECORD_BYTES = 4096
MAX_BODY_BYTES = MAX_BATCH_ROWS * MAX_RECORD_BYTES + 256  # Array commas and envelope.


class TelemetryBatch(StrictRecord):
    records: tuple[TelemetryV1, ...] = Field(
        min_length=1, max_length=MAX_BATCH_ROWS, fail_fast=True
    )

    @field_validator("records", mode="before")
    @classmethod
    def freeze_array(cls, value: object) -> object:
        # FastAPI decodes JSON arrays as lists. Keep the submitted snapshot immutable.
        return tuple(value) if isinstance(value, list) else value


class Acknowledgement(StrictRecord):
    accepted: int = Field(ge=1, le=MAX_BATCH_ROWS, description="All committed inputs, even replays")


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def _reject_constant(_: str) -> Never:
    raise ValueError("non-finite JSON constant")


def decode_json(data: bytes) -> object:
    """Decode a size-limited message without ambiguous identities or acknowledgements."""
    try:
        return json.loads(
            data.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_reject_constant
        )
    except RecursionError as exc:
        raise ValueError("excessive JSON nesting") from exc
