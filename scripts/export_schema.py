"""Regenerate the portable contract from the Python model."""

import json
from pathlib import Path

from canarybench.contracts.v1 import TelemetryV1

if __name__ == "__main__":
    output = Path(__file__).resolve().parents[1] / "schemas/v1/telemetry.schema.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    schema = json.dumps(TelemetryV1.model_json_schema(), indent=2, sort_keys=True)
    output.write_text(schema + "\n", encoding="utf-8", newline="\n")
