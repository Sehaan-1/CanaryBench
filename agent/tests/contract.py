"""Process-level CTest. Only the test client replaces the OS probes; --live uses Windows."""

import json
import socket
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread

from canarybench.contracts.v1 import TelemetryV1

ROUTE = "/v1/telemetry/batch"


def run(binary: Path, queue: Path, *arguments: str, expected: int = 0) -> bytes:
    # CMake supplies the path to a locally built executable, never a shell command.
    result = subprocess.run(  # noqa: S603
        [str(binary), "--queue", str(queue), *arguments],
        capture_output=True,
        timeout=35,
        check=False,
    )
    assert result.returncode == expected, (result.returncode, result.stderr)
    assert b"device_id_hash" not in result.stderr
    assert b"secret-token" not in result.stderr
    for line in result.stderr.splitlines():
        event = json.loads(line)
        assert event["trace_id"] and event["event"]
    return result.stdout


def queued(path: Path) -> int:
    with closing(sqlite3.connect(path)) as db:
        (count,) = db.execute("SELECT count(*) FROM outbox").fetchone()
        assert isinstance(count, int)
        return count


@contextmanager
def receiver(live: bool) -> Iterator[tuple[str, list[bytes]]]:
    received: list[bytes] = []
    release = Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            assert self.path == ROUTE
            assert self.headers.get("Content-Type") == "application/json"
            assert self.headers.get("X-CanaryBench-Trace-Id")
            length = int(self.headers["Content-Length"])
            assert 0 < length <= 64 * 4096 + 256
            received.append(self.rfile.read(length))
            attempt = len(received)
            if attempt == 1:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"accepted":1}')  # Partial ack: keep both observations.
            elif attempt == 2:
                if live:
                    self.send_response(503)
                    self.end_headers()
                else:
                    # Hold the response past libcurl's 5 s deadline, then let a retry succeed.
                    release.wait(timeout=10)
            else:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"accepted":2}')
                release.set()

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        owner = Thread(target=server.serve_forever, daemon=True)
        owner.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}{ROUTE}", received
        finally:
            release.set()
            server.shutdown()
            owner.join(timeout=3)
            assert not owner.is_alive()


def verify(binary: Path, directory: Path, live: bool) -> None:
    path = directory / "private queue.sqlite3"
    run(binary, path, "--dry-run", "--watch", expected=1)
    run(binary, path, "--ring", "preview", expected=1)
    run(binary, path, "--flush", expected=1)
    run(binary, path, "--endpoint", "https://secret-token@example.org" + ROUTE, expected=1)
    dry = run(binary, path, "--dry-run", "--ring", "release")
    assert len(dry.splitlines()) == 1
    assert TelemetryV1.model_validate_json(dry).ring == "release"
    assert not path.exists()

    offline_output = run(binary, path, "--once")
    assert offline_output == b""
    assert queued(path) == 1
    with socket.socket() as offline:
        offline.bind(("127.0.0.1", 0))  # Reserved port with no listener.
        endpoint = f"http://127.0.0.1:{offline.getsockname()[1]}{ROUTE}"
        run(binary, path, "--once", "--ring", "beta", "--endpoint", endpoint, expected=2)
    assert queued(path) == 2

    with receiver(live) as (url, requests):
        run(binary, path, "--flush", "--endpoint", url, expected=2)
        assert queued(path) == 2
        run(binary, path, "--flush", "--endpoint", url)
        assert queued(path) == 0
        assert len(requests) == 3 and len(set(requests)) == 1
        records = json.loads(requests[0])["records"]
        samples = [TelemetryV1.model_validate(record) for record in records]
        assert [sample.ring for sample in samples] == ["canary", "beta"]
        assert samples[0].device_id_hash == samples[1].device_id_hash

    if not live:
        run(binary, path, "--watch")  # The test wait cancels at the first minute boundary.
        assert queued(path) == 1


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        verify(Path(sys.argv[1]), Path(temp), "--live" in sys.argv[2:])
