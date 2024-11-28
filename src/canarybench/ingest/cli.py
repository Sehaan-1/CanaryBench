"""Run one local, non-reloading ingestion worker."""

import logging
from collections.abc import Sequence
from ipaddress import ip_address
from pathlib import Path

import uvicorn
from pydantic import Field, ValidationError, field_validator

from canarybench.cli import ArgumentParser, configuration_error
from canarybench.contracts.v1 import StrictRecord
from canarybench.observability import configure_logging

from .api import create_app

_LOG = logging.getLogger(__name__)


class ServerSettings(StrictRecord):
    database: Path
    host: str = "127.0.0.1"
    port: int = Field(ge=1, le=65535)

    @field_validator("host")
    @classmethod
    def bind_ip(cls, host: str) -> str:
        try:
            ip_address(host)
        except ValueError:
            raise ValueError("bind address must be a literal IP address") from None
        return host

    @field_validator("database")
    @classmethod
    def local_file(cls, path: Path) -> Path:
        if (
            path.suffix.lower() != ".duckdb"
            or not path.parent.is_dir()
            or path.is_symlink()
            or (path.exists() and not path.is_file())
        ):
            raise ValueError("use a local .duckdb file in an existing directory")
        return path


def main(argv: Sequence[str] | None = None) -> int:
    parser = ArgumentParser(description="Serve the v1 telemetry API on a local interface.")
    parser.add_argument("--database", required=True, type=Path, help="Private local .duckdb file")
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Literal bind IP (default 127.0.0.1; use 0.0.0.0 only in a trusted container)",
    )
    parser.add_argument("--port", type=int, default=8000, help="TCP port (default 8000)")
    options = parser.parse_args(argv)
    configure_logging(server=True)
    try:
        settings = ServerSettings.model_validate(vars(options))
    except ValidationError as exc:
        _LOG.error("ingest.invalid_configuration", extra=configuration_error(exc, options))
        return 2
    except OSError as exc:
        _LOG.error("ingest.database_unavailable", extra={"error_type": type(exc).__name__})
        return 1
    uvicorn.run(
        create_app(settings.database),
        host=settings.host,
        port=settings.port,
        workers=1,
        loop="asyncio",
        http="h11",
        ws="none",
        proxy_headers=False,
        access_log=False,
        log_config=None,
        log_level="warning",
        server_header=False,
        limit_concurrency=64,
        timeout_keep_alive=5,
        timeout_graceful_shutdown=10,
    )
    return 0
