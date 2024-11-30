"""Offline operator boundary for a single build gate. Only PASS exits zero."""

import argparse
import logging
import tomllib
from collections.abc import Sequence
from functools import partial
from pathlib import Path

import duckdb
from pydantic import ValidationError, ValidationInfo, field_validator

from canarybench.cli import ArgumentParser, configuration_error
from canarybench.contracts.gate import GateCapacityError, GateRequest
from canarybench.contracts.policy import DEFAULT_POLICY, GatePolicy
from canarybench.contracts.v1 import StrictRecord
from canarybench.observability import configure_logging, trace
from canarybench.storage import AnalyticsStore, MigrationError, VerdictConflictError, connect

from .engine import evaluate

_LOG = logging.getLogger(__name__)
_MAX_POLICY_BYTES = 16 * 1024
_EXIT_CODES = {"PASS": 0, "WARN": 3, "BLOCK": 4}


class GateFiles(StrictRecord):
    database: Path
    policy: Path | None

    @field_validator("database", "policy")
    @classmethod
    def existing_file(cls, path: Path | None, info: ValidationInfo) -> Path | None:
        suffix = ".duckdb" if info.field_name == "database" else ".toml"
        if path is not None and (
            path.suffix.lower() != suffix or path.is_symlink() or not path.is_file()
        ):
            raise ValueError("expected an existing local file")
        return path


def _load_policy(path: Path | None) -> GatePolicy:
    if path is None:
        return DEFAULT_POLICY
    with path.open("rb") as source:
        data = source.read(_MAX_POLICY_BYTES + 1)
    if len(data) > _MAX_POLICY_BYTES:
        raise ValueError("policy exceeds size limit")
    return GatePolicy.model_validate(tomllib.loads(data.decode("utf-8")))


def _arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = ArgumentParser(
        description="Compare two builds in an offline telemetry database and emit gate.v1 JSON.",
        epilog="Exit: 0 PASS, 3 WARN, 4 BLOCK, 1 operation failed, 2 invalid configuration.",
        allow_abbrev=False,
    )
    parser.add_argument(
        "--database", required=True, type=Path, help="Existing private .duckdb file"
    )
    parser.add_argument("--ring", required=True, help="Decision ring: canary, beta or release")
    parser.add_argument("--source-ring", help="Evidence ring for BOTH builds (default: --ring)")
    parser.add_argument("--baseline-build", required=True, help="Reference OS build, e.g. 26100.1")
    parser.add_argument("--candidate-build", required=True, help="New OS build, e.g. 26100.2")
    parser.add_argument("--start", required=True, help="Inclusive RFC 3339 window start")
    parser.add_argument("--end", required=True, help="Exclusive RFC 3339 end; at most seven days")
    parser.add_argument(
        "--evaluated-at", help="Immutable decision instant (RFC 3339, default: end)"
    )
    parser.add_argument("--policy", type=Path, help="Optional UTF-8 .toml limits, at most 16 KiB")
    parser.add_argument("--dry-run", action="store_true", help="Read only; require current schema")
    return parser.parse_args(argv)


def _run(args: argparse.Namespace) -> int:
    try:
        files = GateFiles(database=args.database, policy=args.policy)
        request = GateRequest.model_validate(
            {k: v for k, v in vars(args).items() if k in GateRequest.model_fields and v is not None}
        )
    except ValidationError as exc:
        _LOG.error("gate.invalid_configuration", extra=configuration_error(exc, args))
        return 2
    try:
        policy = _load_policy(files.policy)
    except (ValueError, RecursionError) as exc:
        _LOG.error(
            "gate.invalid_policy", extra={"field": "policy", "error_type": type(exc).__name__}
        )
        return 2

    with connect(files.database, read_only=args.dry_run) as db:
        store = AnalyticsStore(db)
        if not args.dry_run:
            store.migrate()
        report = store.run_gate(request, partial(evaluate, policy=policy), dry_run=args.dry_run)

    # Keep even non-ASCII hardware labels portable to redirected Windows consoles.
    print(report.model_dump_json(ensure_ascii=True), flush=True)
    _LOG.info(
        "gate.completed",
        extra={
            "operation": "preview_gate" if args.dry_run else "run_gate",
            "verdict": report.verdict,
            "cohorts": len(report.cohorts),
        },
    )
    return _EXIT_CODES[report.verdict]


def main(argv: Sequence[str] | None = None) -> int:
    args = _arguments(argv)
    configure_logging()
    with trace():
        try:
            return _run(args)
        except KeyboardInterrupt:
            _LOG.warning("gate.interrupted")
            return 130
        except Exception as exc:
            # The library propagates original errors. Only this boundary sanitizes driver,
            # filesystem and numeric exceptions, which can contain private rows and paths.
            match exc:
                case VerdictConflictError():
                    event = "gate.key_conflict"
                case GateCapacityError():
                    event = "gate.capacity_exceeded"
                case MigrationError():
                    event = "gate.incompatible_schema"
                case TimeoutError():
                    event = "gate.timeout"
                case duckdb.Error() | OSError():
                    event = "gate.io_failure"
                case ValidationError():
                    event = "gate.invalid_snapshot"
                case _:
                    event = "gate.failed"
            _LOG.error(event, extra={"error_type": type(exc).__name__})
            return 1
