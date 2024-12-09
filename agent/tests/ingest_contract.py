"""Exercise the real SQLite → libcurl → Uvicorn → DuckDB acknowledgement path."""

import asyncio
import socket
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn
from contract import queued, run

from canarybench.contracts.batch import BATCH_PATH
from canarybench.contracts.v1 import TelemetryV1
from canarybench.ingest.api import create_app
from canarybench.replay.client import Destination, replay
from canarybench.replay.sources import read_capture
from canarybench.storage import connect


def flush(binary: Path, queue: Path, url: str) -> None:
    run(binary, queue, "--flush", "--endpoint", url)
    assert queued(queue) == 0
    # This test client samples a fixed timestamp. A fresh enqueue simulates a lost reply.
    run(binary, queue, "--once", "--endpoint", url)
    assert queued(queue) == 0


async def verify(binary: Path, directory: Path) -> None:
    queue = directory / "test.sqlite3"
    database = directory / "test.duckdb"
    capture = directory / "capture.jsonl"
    dry_run = run(binary, queue, "--dry-run", "--ring", "release")
    sample = TelemetryV1.model_validate_json(dry_run)
    capture.write_bytes(dry_run * 2)
    run(binary, queue, "--once")
    run(binary, queue, "--once", "--ring", "beta")
    assert queued(queue) == 2

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()  # Keep the port reserved across server startup, without polling.
        url = f"http://127.0.0.1:{listener.getsockname()[1]}{BATCH_PATH}"
        config = uvicorn.Config(create_app(database), http="h11", ws="none", log_level="warning")
        server = uvicorn.Server(config)
        async with asyncio.timeout(30), asyncio.TaskGroup() as tasks:
            tasks.create_task(server.serve(sockets=[listener]))
            try:
                await asyncio.to_thread(flush, binary, queue, url)
                summary = await replay(read_capture(capture), Destination(endpoint=url))
                assert summary.accepted == 2 and summary.batches == 1
            finally:
                server.should_exit = True

    with connect(database) as db:
        rows = db.execute("""
            SELECT ring, device_id_hash, captured_at, battery_drain_mw_hr
            FROM raw_telemetry ORDER BY ring
        """).fetchall()
        assert rows == [
            (ring, sample.device_id_hash, sample.captured_at, None)
            for ring in ("beta", "canary", "release")
        ]


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        asyncio.run(verify(Path(sys.argv[1]), Path(temp)))
