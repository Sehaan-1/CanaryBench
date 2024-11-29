"""Read real agent JSONL or explicitly generate a deterministic, bounded test population."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from random import Random
from typing import Self, get_args

from pydantic import Field, model_validator

from canarybench.contracts.batch import MAX_RECORD_BYTES, decode_json
from canarybench.contracts.v1 import Ring, StrictRecord, TelemetryV1, UInt32, UtcTimestamp

_RINGS: tuple[Ring, ...] = get_args(Ring)


class CaptureError(ValueError):
    def __init__(self, line_number: int) -> None:
        self.line_number = line_number
        super().__init__(f"invalid capture at line {line_number}")


def read_capture(path: Path) -> Iterator[TelemetryV1]:
    if not path.is_file():
        raise OSError("expected a local capture file")
    with path.open("rb") as source:
        line_number = 0
        # Include CRLF and one byte of overflow, even when the file has no newline.
        while raw := source.readline(MAX_RECORD_BYTES + 3):
            line_number += 1
            data = raw.removesuffix(b"\n").removesuffix(b"\r")
            if len(data) > MAX_RECORD_BYTES:
                raise CaptureError(line_number)
            try:
                sample = TelemetryV1.model_validate(decode_json(data))
            except ValueError:
                raise CaptureError(line_number) from None
            yield sample
        if line_number == 0:
            raise CaptureError(1)


class Fleet(StrictRecord):
    devices: int = Field(ge=1, le=1_000_000)
    minutes: int = Field(default=1, ge=1, le=10_080)
    seed: UInt32 = 0
    start: UtcTimestamp = datetime(2026, 4, 1, tzinfo=UTC)
    boot_delay_ms: int = Field(default=0, ge=0, le=600_000)
    driver_regression_ms: int = Field(default=0, ge=0, le=600_000)

    @model_validator(mode="after")
    def bounded_window(self) -> Self:
        if self.devices * self.minutes > 10_000_000:
            raise ValueError("test fleet exceeds ten million observations")
        if self.start > datetime.max.replace(tzinfo=UTC) - timedelta(minutes=self.minutes - 1):
            raise ValueError("test fleet would exceed the timestamp range")
        return self

    def samples(self) -> Iterator[TelemetryV1]:
        """Time-major order with stable device membership and both builds in each ring."""
        rng = Random(self.seed)  # noqa: S311 - intentional deterministic test data, not a secret.
        for minute in range(self.minutes):
            instant = self.start + timedelta(minutes=minute)
            for index in range(self.devices):
                ring = _RINGS[index % len(_RINGS)]
                group = index // len(_RINGS)
                candidate = group % 2 == 0
                notebook = group % 4 < 2
                boot = None
                if minute == 0:
                    boot = rng.randint(9_000, 15_000)
                    if candidate and notebook and ring == "canary":
                        boot += self.boot_delay_ms
                        if group % 8 == 4:
                            boot += self.driver_regression_ms
                identity = f"canarybench:synthetic:{self.seed}:{index}".encode("ascii")
                yield TelemetryV1(
                    device_id_hash=sha256(identity).hexdigest(),
                    ring=ring,
                    os_build="26100.2" if candidate else "26100.1",
                    oem_model="Synthetic Notebook" if notebook else "Synthetic Desktop",
                    bios_version="1.8" if notebook else "2.2",
                    gpu_driver_version="32.0.1" if group % 8 < 4 else "32.0.2",
                    boot_duration_ms=boot,
                    battery_drain_mw_hr=round(rng.uniform(60, 180), 2) if notebook else None,
                    app_hang_count=int(rng.randrange(500) == 0),
                    app_crash_count=int(rng.randrange(1000) == 0),
                    idle_cpu_pct=round(rng.uniform(75, 99), 2),
                    working_set_mb=round(rng.uniform(1500, 8000), 2),
                    captured_at=instant,
                )
