"""The authoritative v1 wire types. No storage or transport dependencies."""

import re
from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

UINT32_MAX = 2**32 - 1
_TIMESTAMP = (
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])$"
)


def as_utc(value: datetime) -> datetime:
    """Never implicitly interpret a device's local time in the server's time zone."""
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("an explicit UTC offset is required")
    try:
        return value.astimezone(UTC)
    except OverflowError as exc:
        raise ValueError("timestamp is outside the supported UTC range") from exc


def _parse_timestamp(value: object) -> datetime:
    if isinstance(value, datetime):
        return as_utc(value)
    # Truncating sub-microsecond timestamps could merge distinct samples at the storage key.
    if not isinstance(value, str) or not re.fullmatch(_TIMESTAMP, value):
        raise ValueError("expected RFC 3339 with an offset and at most six fractional digits")
    return as_utc(datetime.fromisoformat(value))


Ring = Literal["canary", "beta", "release"]
Build = Annotated[str, Field(pattern=r"^[0-9]{1,10}(?:\.[0-9]{1,10}){0,3}$")]
Label = Annotated[
    str,
    Field(
        min_length=1,
        max_length=128,
        pattern=r"^[^\s\x00-\x1f\x7f](?:[^\x00-\x1f\x7f]*[^\s\x00-\x1f\x7f])?$",
    ),
]
UInt32 = Annotated[int, Field(ge=0, le=UINT32_MAX)]
Measurement = Annotated[float, Field(ge=0, le=UINT32_MAX)]
UtcTimestamp = Annotated[
    datetime,
    BeforeValidator(_parse_timestamp),
    Field(json_schema_extra={"pattern": _TIMESTAMP}),
]


class StrictRecord(BaseModel):
    model_config = ConfigDict(
        strict=True,
        extra="forbid",
        frozen=True,
        revalidate_instances="always",
        allow_inf_nan=False,
        hide_input_in_errors=True,
    )


class TelemetryV1(StrictRecord):
    """One device observation. Omitted or null measurements are unknown, not zero."""

    model_config = ConfigDict(
        json_schema_extra={
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$id": "urn:canarybench:telemetry:v1",
        }
    )

    schema_version: Literal["v1"] = "v1"
    device_id_hash: str = Field(
        repr=False,
        min_length=64,
        max_length=64,
        pattern=r"^[0-9a-f]{64}$",
        description="Pseudonymous 256-bit device digest, lowercase hex. Never a raw device ID.",
    )
    ring: Ring
    os_build: Build
    oem_model: Label
    bios_version: Label | None = None
    gpu_driver_version: Label | None = None
    boot_duration_ms: UInt32 | None = None
    battery_drain_mw_hr: Measurement | None = Field(
        default=None, description="Energy drained during the observation window, in mWh."
    )
    app_hang_count: UInt32
    app_crash_count: UInt32
    idle_cpu_pct: float = Field(ge=0, le=100)
    working_set_mb: Measurement
    captured_at: UtcTimestamp = Field(
        description="Event time with explicit offset, not arrival time."
    )
