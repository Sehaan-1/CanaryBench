import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from canarybench.contracts.v1 import TelemetryV1

SCHEMA_PATH = Path(__file__).parents[1] / "schemas/v1/telemetry.schema.json"
OPTIONAL = {"bios_version", "gpu_driver_version", "battery_drain_mw_hr", "boot_duration_ms"}


@pytest.fixture(scope="module")
def validator() -> Draft202012Validator:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)


def test_schema_matches_model() -> None:
    published = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    assert published == TelemetryV1.model_json_schema()
    assert published["$id"] == "urn:canarybench:telemetry:v1"
    assert published["additionalProperties"] is False


@pytest.mark.parametrize("ring", ["canary", "beta", "release"])
def test_round_trip_normalizes_event_time(
    payload: dict[str, object], validator: Draft202012Validator, ring: str
) -> None:
    payload["ring"] = ring
    validator.validate(payload)
    observation = TelemetryV1.model_validate_json(json.dumps(payload))
    assert observation == TelemetryV1.model_validate(payload)
    assert observation.captured_at == datetime(2026, 3, 31, 19, 15, 9, 123456, UTC)
    assert observation.captured_at.tzinfo is UTC
    assert observation.os_build == "26100.2"
    assert observation.device_id_hash not in repr(observation)
    validator.validate(observation.model_dump(mode="json"))
    assert TelemetryV1.model_validate_json(observation.model_dump_json()) == observation


def test_absent_or_null_is_not_zero(
    payload: dict[str, object], validator: Draft202012Validator
) -> None:
    for field in OPTIONAL | {"schema_version"}:
        del payload[field]
    validator.validate(payload)
    sample = TelemetryV1.model_validate(payload)
    assert sample.schema_version == "v1"
    assert all(sample.model_dump()[key] is None for key in OPTIONAL)
    payload.update(dict.fromkeys(OPTIONAL))
    validator.validate(payload)
    assert TelemetryV1.model_validate(payload) == sample
    payload["battery_drain_mw_hr"] = 0
    assert TelemetryV1.model_validate(payload).battery_drain_mw_hr == 0


def test_required_fields(payload: dict[str, object], validator: Draft202012Validator) -> None:
    for field in payload.keys() - OPTIONAL - {"schema_version"}:
        incomplete = payload.copy()
        del incomplete[field]
        assert not validator.is_valid(incomplete), field
        with pytest.raises(ValidationError):
            TelemetryV1.model_validate(incomplete)


@pytest.mark.parametrize(
    ("field", "invalid"),
    [
        ("schema_version", "v2"),
        ("device_id_hash", "not-a-device-hash"),
        ("device_id_hash", "A" * 64),
        ("device_id_hash", "f" * 63),
        ("device_id_hash", "0" * 64 + "\n"),
        ("ring", "stable"),
        ("ring", "CANARY"),
        ("os_build", 26100.1),
        ("os_build", "26100..2"),
        ("oem_model", ""),
        ("oem_model", "X\x00Y"),
        ("oem_model", "x" * 129),
        ("bios_version", "  "),
        ("gpu_driver_version", " driver"),
        ("boot_duration_ms", -1),
        ("boot_duration_ms", 0.5),
        ("battery_drain_mw_hr", -0.1),
        ("app_hang_count", 2**32),
        ("app_crash_count", "1"),
        ("app_hang_count", False),
        ("idle_cpu_pct", True),
        ("idle_cpu_pct", 100.01),
        ("idle_cpu_pct", -1),
        ("working_set_mb", -1),
        ("working_set_mb", None),
        ("captured_at", 1774984509),
        ("captured_at", "2026-02-29T19:00:00Z"),
        ("captured_at", "2026-03-31T19:15:00"),
        ("captured_at", "2026-03-31T19:15:00.0000001Z"),
        ("captured_at", "2026-03-31T19:15:00+03:65"),
        ("serial_number", "unrequested field"),
    ],
)
def test_invalid_wire_values(
    payload: dict[str, object], validator: Draft202012Validator, field: str, invalid: object
) -> None:
    payload[field] = invalid
    assert not validator.is_valid(payload)
    with pytest.raises(ValidationError) as exc:
        TelemetryV1.model_validate_json(json.dumps(payload))
    assert exc.value.errors()[0]["loc"] == (field,)
    assert "a1" * 32 not in str(exc.value)


@pytest.mark.parametrize("value", [float("inf"), -float("inf"), float("nan")])
def test_nonfinite_measurements_are_invalid(payload: dict[str, object], value: float) -> None:
    with pytest.raises(ValidationError):
        TelemetryV1.model_validate({**payload, "working_set_mb": value})


def test_rejects_naive_and_unrepresentable_instants(payload: dict[str, object]) -> None:
    for instant in (datetime(2026, 4, 1), "0001-01-01T00:00:00+01:00"):
        with pytest.raises(ValidationError):
            TelemetryV1.model_validate({**payload, "captured_at": instant})


def test_malformed_json() -> None:
    with pytest.raises(ValidationError):
        TelemetryV1.model_validate_json(b'{"ring":')
