import json
import logging
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from canarybench.contracts.batch import BATCH_PATH
from canarybench.ingest.api import create_app
from canarybench.regression import GateReport, evaluate
from canarybench.regression.cli import main
from canarybench.replay.client import Destination, replay
from canarybench.replay.sources import Fleet
from canarybench.storage import AnalyticsStore, connect


@pytest.fixture(autouse=True)
def restore_logging() -> Iterator[None]:
    logger = logging.getLogger("canarybench")
    handlers, level, propagate = logger.handlers, logger.level, logger.propagate
    try:
        yield
    finally:
        logger.handlers = handlers
        logger.setLevel(level)
        logger.propagate = propagate


def _args(path: Path, ring: str = "canary") -> list[str]:
    return [
        "--database",
        str(path),
        "--ring",
        ring,
        "--baseline-build",
        "26100.1",
        "--candidate-build",
        "26100.2",
        "--start",
        "2026-04-01T00:00:00Z",
        "--end",
        "2026-04-01T05:40:00+05:30",
    ]


def _empty_database(path: Path) -> None:
    with connect(path) as db:
        AnalyticsStore(db).migrate()


def _output(capsys: pytest.CaptureFixture[str]) -> GateReport:
    output = capsys.readouterr()
    report = GateReport.model_validate_json(output.out)
    logs = [json.loads(line) for line in output.err.splitlines()]
    assert len({entry["trace_id"] for entry in logs}) == 1
    assert logs[-1]["event"] == "gate.completed"
    assert logs[-1]["verdict"] == report.verdict
    assert logs[-1]["cohorts"] == len(report.cohorts)
    assert "Synthetic" not in output.err and ".duckdb" not in output.err
    return report


def test_dry_run_policy_conflict_and_explicit_new_decision(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "private.duckdb"
    _empty_database(path)
    original = path.read_bytes()
    policy = tmp_path / "private.toml"
    policy.write_text(
        """min_devices = 50
alpha = 0.01
require_battery = true
[boot_duration_ms]
warn_absolute = 750
block_absolute = 1500
warn_pct = 5
block_pct = 12
""",
        encoding="utf-8",
    )
    args = [*_args(path, "beta"), "--source-ring", "canary"]
    options = [*args, "--policy", str(policy)]
    assert main([*options, "--dry-run"]) == 3
    preview = _output(capsys)
    assert preview.verdict == "WARN" and preview.reason == "no_observations"
    assert preview.policy.min_devices == 50 and preview.policy.require_battery
    assert preview.policy.boot_duration_ms.block_pct == 12
    assert preview.request.source_ring == "canary" and preview.request.ring == "beta"
    assert path.read_bytes() == original
    assert main(options) == 3
    assert _output(capsys) == preview
    assert main(options) == 3
    assert _output(capsys) == preview
    assert main(args) == 1
    conflict = capsys.readouterr()
    assert not conflict.out and "gate.key_conflict" in conflict.err
    assert "private" not in conflict.err and "Traceback" not in conflict.err
    assert main([*args, "--evaluated-at", "2026-04-01T12:00:00Z"]) == 3
    assert _output(capsys).request.evaluated_at > preview.request.evaluated_at
    with connect(path, read_only=True) as db:
        assert db.execute("SELECT count(*) FROM ring_beta.build_gate_verdicts").fetchone() == (2,)


@pytest.mark.parametrize(
    "data",
    [
        b"invalid private contents",
        b"min_devices = 30\nmin_devices = 40",
        b"alpha = nan",
        b"alpha = 1",
        b"require_battery = 1",
        b"[private]\nwarn_absolute = 0",
        b" \xff",
        b"#" * (16 * 1024 + 1),
    ],
)
def test_invalid_policy_stops_before_database_access(
    data: bytes, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "private.duckdb"
    path.write_bytes(b"not a database")
    policy = tmp_path / "private.toml"
    policy.write_bytes(data)
    assert main([*_args(path), "--policy", str(policy)]) == 2
    output = capsys.readouterr()
    assert not output.out and "private" not in output.err
    assert json.loads(output.err)["event"] == "gate.invalid_policy"


def test_rejected_paths_syntax_and_driver_errors_are_safe(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "private.duckdb"
    assert main(_args(path)) == 2
    assert not path.exists()
    path.write_bytes(b"private invalid database")
    assert main(_args(path, "private ring")) == 2
    with pytest.raises(SystemExit) as error:
        main([*_args(path), "--private-option"])
    assert error.value.code == 2
    assert main(_args(path)) == 1
    output = capsys.readouterr()
    assert "gate.io_failure" in output.err
    assert "private" not in output.err and "Traceback" not in output.err and not output.out


@pytest.mark.parametrize(
    ("error", "status", "event"),
    [
        (TimeoutError(), 1, "gate.timeout"),
        (ArithmeticError("private values"), 1, "gate.failed"),
        (KeyboardInterrupt(), 130, "gate.interrupted"),
    ],
)
def test_interrupted_or_failed_evaluation_is_not_a_verdict(
    error: BaseException,
    status: int,
    event: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "private.duckdb"
    _empty_database(path)

    def fail(*args: object, **kwargs: object) -> GateReport:
        raise error

    monkeypatch.setattr("canarybench.regression.cli.evaluate", fail)
    assert main(_args(path)) == status
    output = capsys.readouterr()
    assert not output.out and event in output.err
    assert "Traceback" not in output.err and "private" not in output.err
    with connect(path, read_only=True) as db:
        assert db.execute("SELECT count(*) FROM build_gate_verdicts").fetchone() == (0,)


@pytest.mark.anyio
async def test_ingestion_to_gate_isolates_injected_notebook_boot_delay(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    unaffected: dict[str, GateReport] = {}
    for delay in (0, 5000):
        path = tmp_path / f"fleet-{delay}.duckdb"
        app = create_app(path)
        fleet = Fleet(devices=1000, minutes=10, seed=7, boot_delay_ms=delay)
        async with app.router.lifespan_context(app):
            summary = await replay(
                fleet.samples(),
                Destination(endpoint=f"http://127.0.0.1{BATCH_PATH}"),
                transport=httpx.ASGITransport(app=app),
            )
            assert summary.accepted == 10_000
        # The receiver has shut down. No hourly refresh or test-only gate input path.
        capsys.readouterr()
        assert main(_args(path)) == (4 if delay else 0)
        report = _output(capsys)
        assert report.verdict == ("BLOCK" if delay else "PASS")
        assert len(report.cohorts) == 4 and report.family_size == 24
        flags = {
            (c.oem_model, c.gpu_driver_version, m.metric): m
            for c in report.cohorts
            for m in c.metrics
            if m.status in ("WARN", "BLOCK")
        }
        if delay:
            assert set(flags) == {
                ("Synthetic Notebook", driver, "boot_duration_ms")
                for driver in ("32.0.1", "32.0.2")
            }
            for flag in flags.values():
                assert flag.status == "BLOCK" and flag.evidence is not None
                assert flag.evidence.delta > 5000 and flag.evidence.adjusted_p < 0.001
                assert flag.baseline.devices == flag.candidate.devices == 42
        else:
            assert not flags
        with connect(path, read_only=True) as db:
            ((stored,),) = db.execute("SELECT report_json FROM build_gate_verdicts").fetchall()
            assert GateReport.model_validate_json(stored) == report
            store = AnalyticsStore(db)
            for ring in ("beta", "release"):
                request = report.request.model_copy(update={"ring": ring, "source_ring": ring})
                other = store.run_gate(request, evaluate, dry_run=True)
                assert other.verdict == "PASS"
                assert unaffected.setdefault(ring, other) == other
