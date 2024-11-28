import json
import logging
from pathlib import Path

import pytest
from pydantic import ValidationError

from canarybench.ingest.cli import ServerSettings
from canarybench.observability import JsonFormatter, trace, trace_id


def test_server_requires_a_local_database_file_and_valid_bind(tmp_path: Path) -> None:
    valid = tmp_path / "test.duckdb"
    default = ServerSettings(database=valid, port=8000)
    assert default.database == valid and default.host == "127.0.0.1"
    container_bind = ".".join(("0", "0", "0", "0"))
    assert ServerSettings(database=valid, host=container_bind, port=8000).host == container_bind
    for path in (tmp_path / "capture.jsonl", tmp_path, tmp_path / "missing" / "data.duckdb"):
        with pytest.raises(ValidationError):
            ServerSettings(database=path, port=8000)
    for host in ("localhost", "api", "example.com"):
        with pytest.raises(ValidationError):
            ServerSettings(database=valid, host=host, port=8000)
    for port in (0, -1, 65536):
        with pytest.raises(ValidationError):
            ServerSettings(database=valid, port=port)
    assert not valid.exists()


def test_diagnostics_do_not_emit_uvicorn_messages_or_exception_values() -> None:
    with trace("a" * 16) as parent:
        with trace("rejected value") as child:
            record = logging.LogRecord(
                "uvicorn.error", logging.ERROR, "", 0, "untrusted path: %s", ("private",), None
            )
            record.exc_text = "raw traceback"
            encoded = JsonFormatter().format(record)
            assert json.loads(encoded)["trace_id"] == child
            assert not any(s in encoded for s in ("rejected", "untrusted", "private", "traceback"))
        assert trace_id() == parent and child != parent
