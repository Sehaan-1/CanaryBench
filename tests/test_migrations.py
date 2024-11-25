from pathlib import Path

import duckdb
import pytest
from duckdb import DuckDBPyConnection

from canarybench.contracts.v1 import TelemetryV1
from canarybench.storage import AnalyticsStore, MigrationError, connect
from canarybench.storage.migrations import RINGS, for_ring, read_sql, require_current_schema


def test_bootstrap_and_rerun(db: DuckDBPyConnection) -> None:
    writer = AnalyticsStore(db)
    writer.migrate()
    history = db.execute("SELECT * FROM schema_migrations ORDER BY version").fetchall()
    assert [row[0] for row in history] == [1, 2, 3]
    writer.migrate()
    assert db.execute("SELECT * FROM schema_migrations ORDER BY version").fetchall() == history

    tables = {"raw_telemetry", "hourly_cohort_rollups", "build_gate_verdicts"}
    partitions = {"ring_canary", "ring_beta", "ring_release"}
    catalog = db.execute("""
        SELECT table_schema, table_name, table_type FROM information_schema.tables
        WHERE table_name <> 'schema_migrations'
    """).fetchall()
    assert set(catalog) == {
        (schema, table, "BASE TABLE") for schema in partitions for table in tables
    } | {("main", table, "VIEW") for table in tables}
    assert {column[0] for column in db.execute("DESCRIBE raw_telemetry").fetchall()} == set(
        TelemetryV1.model_fields
    )


def test_committed_data_survives_reopen(tmp_path: Path, sample: TelemetryV1) -> None:
    path = tmp_path / "fleet.duckdb"
    with connect(path) as db:
        writer = AnalyticsStore(db)
        writer.migrate()
        assert writer.insert_telemetry([sample]) == 1
    with connect(path) as db:
        writer = AnalyticsStore(db)
        writer.migrate()
        assert writer.insert_telemetry([sample]) == 0
        result = db.execute("SELECT * FROM raw_telemetry")
        columns = [col[0] for col in result.description]
        (row,) = result.fetchall()
        assert dict(zip(columns, row, strict=True)) == sample.model_dump()


def test_failed_second_migration_rolls_back_ddl_and_history(db: DuckDBPyConnection) -> None:
    db.execute("CREATE TABLE main.raw_telemetry (existing_data INTEGER)")
    writer = AnalyticsStore(db)
    with pytest.raises(duckdb.CatalogException):
        writer.migrate()
    assert db.execute("SELECT table_name FROM information_schema.tables").fetchall() == [
        ("raw_telemetry",)
    ]
    db.execute("DROP TABLE main.raw_telemetry")
    writer.migrate()
    assert db.execute("SELECT count(*) FROM schema_migrations").fetchone() == (3,)


@pytest.mark.parametrize(
    "tamper",
    [
        "UPDATE schema_migrations SET checksum = 'changed' WHERE version = 1",
        "INSERT INTO schema_migrations (version, checksum) VALUES (4, 'newer')",
        "DELETE FROM schema_migrations WHERE version = 1",
    ],
)
def test_refuse_incompatible_migration_history(
    db: DuckDBPyConnection, store: AnalyticsStore, tamper: str
) -> None:
    db.execute(tamper)
    with pytest.raises(MigrationError, match="migration history"):
        store.migrate()


def test_connection_is_local_only(db: DuckDBPyConnection, tmp_path: Path) -> None:
    assert db.execute("SELECT current_setting('enable_external_access')").fetchone() == (False,)
    with pytest.raises(ValueError, match="file path"):
        connect(tmp_path)


def test_conflicting_catalog_name_is_rejected_before_creating_a_file(tmp_path: Path) -> None:
    path = tmp_path / "Ring_Release.test.duckdb"
    with pytest.raises(ValueError, match="ring schema"):
        connect(path)
    assert not path.exists()


def _install_legacy_schema(db: DuckDBPyConnection) -> None:
    # Published v2 checksums, independent of the current migration builder.
    for ring in RINGS:
        db.execute(for_ring(read_sql("001_ring_tables.sql"), ring))
    db.execute(read_sql("002_views.sql"))
    db.execute("""
        CREATE TABLE schema_migrations (
            version UINTEGER PRIMARY KEY, checksum VARCHAR NOT NULL,
            applied_at TIMESTAMPTZ NOT NULL DEFAULT current_timestamp
        );
        INSERT INTO schema_migrations (version, checksum) VALUES
            (1, '703dc0c6147900c81a75b69d5cd18cca9514fa95c362f240cfc895f6d4c2df8f'),
            (2, '6f432f18034097175d3c8080d66ee5159b4971ca271f90508e6c217f2458f49d');
        INSERT INTO ring_beta.build_gate_verdicts
            (baseline_build, candidate_build, evaluated_at, verdict)
        VALUES ('1', '2', current_timestamp, 'BLOCK');
    """)


def test_upgrade_preserves_existing_decisions_and_read_only_history_check(tmp_path: Path) -> None:
    path = tmp_path / "old.duckdb"
    with connect(path) as db:
        _install_legacy_schema(db)
    with connect(path, read_only=True) as db, pytest.raises(MigrationError, match="migrate"):
        require_current_schema(db)
    with connect(path) as db:
        AnalyticsStore(db).migrate()
    with connect(path, read_only=True) as db:
        require_current_schema(db)
        assert db.execute(
            "SELECT ring, verdict, report_json FROM build_gate_verdicts"
        ).fetchall() == [("beta", "BLOCK", None)]


def test_partial_upgrade_does_not_split_schema_versions(db: DuckDBPyConnection) -> None:
    _install_legacy_schema(db)
    db.execute("ALTER TABLE ring_release.build_gate_verdicts ADD COLUMN report_json VARCHAR")
    with pytest.raises(duckdb.CatalogException):
        AnalyticsStore(db).migrate()
    assert db.execute("SELECT max(version) FROM schema_migrations").fetchone() == (2,)
    assert "report_json" not in {
        c[0] for c in db.execute("DESCRIBE ring_canary.build_gate_verdicts").fetchall()
    }
