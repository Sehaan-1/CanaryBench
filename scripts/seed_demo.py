"""Load recent, deterministic healthy and regressed synthetic comparisons over HTTP."""

import os
import subprocess
from datetime import UTC, datetime, timedelta
from typing import TypedDict


class Scenario(TypedDict):
    seed: str
    delay_ms: int
    expected_exit: int


_BUILD_BASELINE = "26100.1"
_BUILD_CANDIDATE = "26100.2"
_DEVICES = 1000
_MINUTES = 10
_SCENARIOS: dict[str, Scenario] = {
    "healthy": {"seed": "7", "delay_ms": 0, "expected_exit": 0},
    "driver-regression": {"seed": "7", "delay_ms": 5000, "expected_exit": 4},
}


def _timestamp(value: datetime) -> str:
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def _scenario(name: str, start: datetime, endpoint: str) -> None:
    settings = _SCENARIOS[name]
    end = start + timedelta(minutes=_MINUTES)
    replay = [
        "canarybench-replay",
        "--devices",
        str(_DEVICES),
        "--minutes",
        str(_MINUTES),
        "--seed",
        str(settings["seed"]),
        "--start",
        _timestamp(start),
    ]
    if settings["delay_ms"]:
        replay.extend(["--driver-regression-ms", str(settings["delay_ms"])])
    replay.extend(["--endpoint", endpoint])
    print(f"Loading {name} fleet ({_DEVICES} devices x {_MINUTES} minutes).", flush=True)
    subprocess.run(replay, check=True)  # noqa: S603 - fixed executable, arguments, and no shell.

    gate = [
        "canarybench-cli",
        "gate",
        "--baseline",
        _BUILD_BASELINE,
        "--canary",
        _BUILD_CANDIDATE,
        "--start",
        _timestamp(start),
        "--end",
        _timestamp(end),
    ]
    print(f"Evaluating the {name} gate.", flush=True)
    result = subprocess.run(gate, check=False)  # noqa: S603 - fixed executable, arguments, and no shell.
    expected = int(settings["expected_exit"])
    if result.returncode != expected:
        raise SystemExit(
            f"{name} gate returned {result.returncode}; expected {expected}. Seed stopped."
        )
    print(f"Verified {name} gate exit code {result.returncode}.", flush=True)


def main() -> None:
    selected = os.environ.get("CANARYBENCH_DEMO_SCENARIO", "all")
    if selected not in {"all", *_SCENARIOS}:
        raise SystemExit("CANARYBENCH_DEMO_SCENARIO must be all, healthy or driver-regression")
    api = os.environ.get("CANARYBENCH_API_URL", "http://127.0.0.1:8000").rstrip("/")
    endpoint = f"{api}/v1/telemetry/batch"
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    starts = {
        "healthy": now - timedelta(minutes=50),
        "driver-regression": now - timedelta(minutes=30),
    }
    names = list(_SCENARIOS) if selected == "all" else [selected]
    for name in names:
        _scenario(name, starts[name], endpoint)


if __name__ == "__main__":
    main()
