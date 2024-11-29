from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from canarybench.contracts.batch import MAX_RECORD_BYTES
from canarybench.contracts.v1 import TelemetryV1
from canarybench.replay.sources import CaptureError, Fleet, read_capture


def test_jsonl_preserves_identity_and_accepts_crlf(tmp_path: Path, sample: TelemetryV1) -> None:
    capture = tmp_path / "private capture.jsonl"
    line = sample.model_dump_json().encode().ljust(MAX_RECORD_BYTES)
    data = line + b"\r\n" + line
    capture.write_bytes(data)
    assert list(read_capture(capture)) == [sample, sample]
    assert capture.read_bytes() == data


@pytest.mark.parametrize("bad", [b"\n", b"{}", b"\xff", b" " * (MAX_RECORD_BYTES + 1), b"{"])
def test_capture_failure_reports_only_line_number(
    tmp_path: Path, sample: TelemetryV1, bad: bytes
) -> None:
    capture = tmp_path / "private capture.jsonl"
    capture.write_bytes(sample.model_dump_json().encode() + b"\n" + bad)
    rows = read_capture(capture)
    assert next(rows) == sample
    with pytest.raises(CaptureError, match="line 2") as exc:
        next(rows)
    assert exc.value.line_number == 2
    assert capture.name not in str(exc.value)


def test_empty_or_non_file_capture_is_not_a_success(tmp_path: Path) -> None:
    empty = tmp_path / "empty.jsonl"
    empty.touch()
    with pytest.raises(CaptureError, match="line 1"):
        list(read_capture(empty))
    with pytest.raises(OSError):
        list(read_capture(tmp_path))


def test_reproducible_cohorts_and_surgical_boot_shift() -> None:
    original = Fleet(devices=48, minutes=2, seed=74)
    rows = list(original.samples())
    assert rows == list(original.samples())
    assert len(rows) == 96
    assert len({row.device_id_hash for row in rows}) == 48
    assert {row.ring for row in rows} == {"canary", "beta", "release"}
    assert {row.os_build for row in rows} == {"26100.1", "26100.2"}
    assert next(Fleet(devices=1, seed=75).samples()).device_id_hash != rows[0].device_id_hash
    assert all(row.battery_drain_mw_hr is None for row in rows if "Desktop" in row.oem_model)
    for first, second in zip(rows[:48], rows[48:], strict=True):
        assert first.device_id_hash == second.device_id_hash
        assert second.captured_at - first.captured_at == timedelta(minutes=1)
        assert first.boot_duration_ms is not None and second.boot_duration_ms is None
    delayed = Fleet(devices=48, minutes=2, seed=74, boot_delay_ms=5000)
    affected = 0
    for row, changed in zip(rows, delayed.samples(), strict=True):
        if (
            row.ring == "canary"
            and row.os_build == "26100.2"
            and row.oem_model == "Synthetic Notebook"
            and row.boot_duration_ms is not None
        ):
            assert changed == row.model_copy(
                update={"boot_duration_ms": row.boot_duration_ms + 5000}
            )
            affected += 1
        else:
            assert changed == row
    assert affected == 4


def test_driver_regression_targets_only_one_candidate_driver_cohort() -> None:
    fleet = Fleet(devices=288, minutes=1, seed=74)
    delayed = Fleet(devices=288, minutes=1, seed=74, driver_regression_ms=7500)
    affected = 0
    for original, changed in zip(fleet.samples(), delayed.samples(), strict=True):
        if (
            original.ring == "canary"
            and original.os_build == "26100.2"
            and original.oem_model == "Synthetic Notebook"
            and original.gpu_driver_version == "32.0.2"
        ):
            assert original.boot_duration_ms is not None
            assert changed.boot_duration_ms == original.boot_duration_ms + 7500
            affected += 1
        else:
            assert changed == original
    assert affected == 12


@pytest.mark.parametrize(
    "options",
    [
        {"devices": 0},
        {"devices": 100_000, "minutes": 101},
        {"devices": 1, "minutes": -1},
        {"devices": 1, "seed": True},
        {"devices": 10, "boot_delay_ms": -1},
        {"devices": 10, "driver_regression_ms": -1},
        {"devices": 10, "start": "2026-01-01T12:00:00"},
        {"devices": 10, "start": "9999-12-31T23:59:00Z", "minutes": 2},
    ],
)
def test_invalid_synthetic_settings(options: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Fleet.model_validate(options)


def test_large_population_is_streamed_with_explicit_event_time() -> None:
    fleet = Fleet.model_validate({"devices": 1_000_000, "start": "2026-04-01T05:30:00+05:30"})
    assert next(fleet.samples()).captured_at == datetime(2026, 4, 1, tzinfo=UTC)
