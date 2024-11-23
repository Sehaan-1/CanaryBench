"""Immutable, ordered DuckDB migrations, executed in the writer's transaction."""

from functools import cache
from hashlib import sha256
from importlib.resources import files
from typing import Final, get_args

from duckdb import DuckDBPyConnection

from canarybench.contracts.v1 import Ring

RINGS: Final[tuple[Ring, ...]] = get_args(Ring)


class MigrationError(RuntimeError):
    """The database was migrated with a different or newer set of scripts."""


@cache
def read_sql(name: str) -> str:
    return files("canarybench.storage").joinpath("sql", name).read_text(encoding="utf-8")


def for_ring(statement: str, ring: Ring) -> str:
    # SQL parameters cannot stand for schema names. Never substitute a caller-supplied identifier.
    if ring not in RINGS:
        raise ValueError("unknown ring")
    return statement.replace("{ring}", ring)


def _per_ring(name: str) -> str:
    return "\n".join(for_ring(read_sql(name), ring) for ring in RINGS)


def _pending(db: DuckDBPyConnection) -> list[tuple[int, str, str]]:
    scripts = (
        _per_ring("001_ring_tables.sql"),
        read_sql("002_views.sql"),
        _per_ring("003_gate_report.sql"),
    )
    expected = [
        (version, sha256(script.encode("utf-8")).hexdigest())
        for version, script in enumerate(scripts, start=1)
    ]
    applied = db.execute(
        "SELECT version, checksum FROM main.schema_migrations ORDER BY version"
    ).fetchall()
    if applied != expected[: len(applied)]:
        raise MigrationError("unknown or modified migration history; check the database version")
    return [(v, checksum, scripts[v - 1]) for v, checksum in expected[len(applied) :]]


def require_current_schema(db: DuckDBPyConnection) -> None:
    """Validate the entire history without attempting DDL on a read-only connection."""
    if _pending(db):
        raise MigrationError("migrate the database before evaluating a gate")


def apply_migrations(db: DuckDBPyConnection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS main.schema_migrations (
            version UINTEGER PRIMARY KEY,
            checksum VARCHAR NOT NULL,
            applied_at TIMESTAMPTZ NOT NULL DEFAULT current_timestamp
        )
    """)
    for version, checksum, script in _pending(db):
        db.execute(script)
        db.execute(
            "INSERT INTO main.schema_migrations (version, checksum) VALUES (?, ?)",
            [version, checksum],
        )
