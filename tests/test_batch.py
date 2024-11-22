import pytest
from pydantic import ValidationError

from canarybench.contracts.batch import (
    MAX_BATCH_ROWS,
    Acknowledgement,
    TelemetryBatch,
    decode_json,
)
from canarybench.contracts.v1 import TelemetryV1


def test_freezes_the_validated_snapshot(payload: dict[str, object], sample: TelemetryV1) -> None:
    rows = [payload] * MAX_BATCH_ROWS
    batch = TelemetryBatch.model_validate({"records": rows})
    rows.clear()
    payload["ring"] = "unknown"
    assert batch.records == (sample,) * MAX_BATCH_ROWS
    assert TelemetryBatch.model_validate_json(batch.model_dump_json()) == batch


@pytest.mark.parametrize("count", [0, MAX_BATCH_ROWS + 1])
def test_batch_bounds(sample: TelemetryV1, count: int) -> None:
    with pytest.raises(ValidationError):
        TelemetryBatch(records=(sample,) * count)


@pytest.mark.parametrize("count", [True, "1", 1.0, 0, -1, 65])
def test_acknowledgement_is_a_positive_bounded_integer(count: object) -> None:
    with pytest.raises(ValidationError):
        Acknowledgement.model_validate({"accepted": count})


@pytest.mark.parametrize(
    "data",
    [
        b'{"accepted":1,"accepted":2}',
        b'{"records":[{"ring":"canary","ring":"beta"}]}',
        b'{"x":NaN}',
        b'{"x":Infinity}',
        b'"\xff"',
        b"[" * 2000,
    ],
)
def test_ambiguous_or_invalid_json(data: bytes) -> None:
    with pytest.raises(ValueError):
        decode_json(data)
