from datetime import timedelta

import pytest
from pydantic import ValidationError

from canarybench.contracts.policy import METRICS
from canarybench.regression import GatePolicy, GateRequest, evaluate


def test_request_defaults_use_normalized_destination_and_cutoff(gate_request: GateRequest) -> None:
    fields = gate_request.model_dump(exclude={"source_ring", "evaluated_at", "end"})
    request = GateRequest.model_validate({**fields, "end": "2026-04-01T05:40:00+05:30"})
    assert request == gate_request
    assert request.source_ring == request.ring == "canary"
    assert request.evaluated_at == request.end
    full = GateRequest.model_validate(
        {**fields, "end": request.start + timedelta(days=7), "source_ring": "release"}
    )
    assert full.end == full.evaluated_at
    assert full.source_ring == "release"


@pytest.mark.parametrize(
    "change",
    [
        {"ring": "testing"},
        {"source_ring": "canary; DROP TABLE raw_telemetry"},
        {"candidate_build": "26100.1"},
        {"baseline_build": 26100.1},
        {"baseline_build": "1' OR '1' = '1"},
        {"start": "2026-04-01T00:10:00Z"},
        {"start": "2026-04-01T00:11:00Z"},
        {"start": "2026-03-25T00:09:59Z"},
        {"end": "2026-04-01T00:10:00"},
        {"evaluated_at": "2026-04-01T00:09:59Z"},
        {"extra": "not supported"},
    ],
)
def test_invalid_request(gate_request: GateRequest, change: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        GateRequest.model_validate({**gate_request.model_dump(), **change})


@pytest.mark.parametrize(
    "option",
    [
        {"min_devices": True},
        {"min_devices": 29},
        {"min_devices": 25_001},
        {"alpha": 0},
        {"alpha": 0.051},
        {"alpha": float("nan")},
        {"require_battery": 1},
        {"boot_duration_ms": {"block_absolute": 10}},
        {"boot_duartion_ms": {}},
    ],
)
def test_reject_unsafe_policy(option: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        GatePolicy.model_validate(option)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("warn_absolute", 0),
        ("block_absolute", 500),
        ("warn_pct", 11),
        ("block_pct", float("inf")),
        ("warn_pct", -1),
        ("pct", 10),
    ],
)
def test_reject_invalid_thresholds(field: str, value: float) -> None:
    limits = GatePolicy().boot_duration_ms.model_dump()
    with pytest.raises(ValidationError):
        GatePolicy.model_validate({"boot_duration_ms": {**limits, field: value}})


def test_copies_are_revalidated(gate_request: GateRequest) -> None:
    policy = GatePolicy()
    assert {metric.name for metric in METRICS} == set(GatePolicy.model_fields) - {
        "alpha",
        "min_devices",
        "require_battery",
    }
    corrupt = policy.boot_duration_ms.model_copy(update={"block_absolute": 0})
    with pytest.raises(ValidationError):
        evaluate(gate_request, [], policy=policy.model_copy(update={"boot_duration_ms": corrupt}))
    with pytest.raises(ValidationError):
        evaluate(gate_request.model_copy(update={"source_ring": "other"}), [])
