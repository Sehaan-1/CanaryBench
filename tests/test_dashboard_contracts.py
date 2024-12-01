"""Cross-language dashboard fixtures and immutable lookup identity."""

import json
from pathlib import Path
from typing import cast

import pytest
from jsonschema import Draft202012Validator
from pydantic import BaseModel, ValidationError

from canarybench.contracts.dashboard import (
    DashboardSnapshot,
    GateReportLookup,
    validate_stored_report,
)
from canarybench.contracts.gate import GateReport

_ROOT = Path(__file__).parents[1]
_SCHEMA_FIXTURES: tuple[tuple[str, type[BaseModel], str], ...] = (
    (
        "schemas/dashboard/v1/snapshot.schema.json",
        DashboardSnapshot,
        "urn:canarybench:dashboard-snapshot:v1",
    ),
    (
        "schemas/dashboard/v1/gate-report.schema.json",
        GateReport,
        "urn:canarybench:gate-report:v1",
    ),
)
_EXAMPLES = _ROOT / "schemas/dashboard/v1/examples"


def test_exported_schemas_match_models_and_are_valid_draft_2020() -> None:
    for relative, model, identifier in _SCHEMA_FIXTURES:
        published = json.loads((_ROOT / relative).read_text(encoding="utf-8"))
        expected = model.model_json_schema()
        expected["$schema"] = "https://json-schema.org/draft/2020-12/schema"
        expected["$id"] = identifier
        assert published == expected
        Draft202012Validator.check_schema(published)


def test_shared_python_and_typescript_fixtures_validate_against_both_boundaries() -> None:
    snapshot_paths = ("dashboard-snapshot.json", "dashboard-snapshot-empty.json")
    snapshot_schema = json.loads((_ROOT / _SCHEMA_FIXTURES[0][0]).read_text(encoding="utf-8"))
    snapshot_validator = Draft202012Validator(
        snapshot_schema, format_checker=Draft202012Validator.FORMAT_CHECKER
    )
    for filename in snapshot_paths:
        payload = json.loads((_EXAMPLES / filename).read_text(encoding="utf-8"))
        snapshot_validator.validate(payload)
        DashboardSnapshot.model_validate_json((_EXAMPLES / filename).read_text(encoding="utf-8"))

    report_payload = json.loads((_EXAMPLES / "gate-report.json").read_text(encoding="utf-8"))
    report_schema = json.loads((_ROOT / _SCHEMA_FIXTURES[1][0]).read_text(encoding="utf-8"))
    Draft202012Validator(
        report_schema, format_checker=Draft202012Validator.FORMAT_CHECKER
    ).validate(report_payload)
    GateReport.model_validate_json(json.dumps(report_payload))


def test_saved_gate_report_must_match_its_immutable_key() -> None:
    payload = json.loads((_EXAMPLES / "gate-report.json").read_text(encoding="utf-8"))
    report = GateReport.model_validate_json(json.dumps(payload))
    lookup = GateReportLookup(
        ring="canary",
        baseline_build="22621.0",
        candidate_build="22621.1",
        evaluated_at=report.request.evaluated_at,
    )
    assert validate_stored_report(report, lookup) == report
    with pytest.raises(ValueError, match="does not match"):
        validate_stored_report(report, lookup.model_copy(update={"candidate_build": "22621.9"}))


def test_snapshot_contract_rejects_impossible_window_and_private_fields() -> None:
    payload = json.loads((_EXAMPLES / "dashboard-snapshot.json").read_text(encoding="utf-8"))
    invalid = {**payload, "device_id_hash": "a1" * 32}
    with pytest.raises(ValidationError):
        DashboardSnapshot.model_validate_json(json.dumps(invalid))
    invalid_window = cast(dict[str, object], payload.copy())
    invalid_window["window"] = {**payload["window"], "hours": 6}
    with pytest.raises(ValidationError):
        DashboardSnapshot.model_validate_json(json.dumps(invalid_window))
