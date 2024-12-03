"""Export and verify the read-only dashboard's versioned JSON contracts."""

import argparse
import json
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel

from canarybench.contracts.dashboard import DashboardSnapshot
from canarybench.contracts.gate import GateReport

_ROOT = Path(__file__).resolve().parents[1]
_SCHEMAS: tuple[tuple[str, type[BaseModel], str], ...] = (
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


def _schema_text[ModelT: BaseModel](model: type[ModelT], identifier: str) -> str:
    schema = model.model_json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = identifier
    return json.dumps(schema, indent=2, sort_keys=True) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="fail if committed schemas differ from the models"
    )
    options = parser.parse_args(argv)

    mismatches: list[str] = []
    for relative, model, identifier in _SCHEMAS:
        output = _ROOT / relative
        expected = _schema_text(model, identifier)
        if options.check:
            if not output.is_file() or output.read_text(encoding="utf-8") != expected:
                mismatches.append(relative)
            continue
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(expected, encoding="utf-8", newline="\n")

    if mismatches:
        parser.exit(1, f"dashboard schemas are stale: {', '.join(mismatches)}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
