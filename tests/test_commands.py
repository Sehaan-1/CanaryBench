import logging
from collections.abc import Iterator
from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, datetime, timedelta
from typing import ClassVar

import httpx
import pytest

from canarybench.commands import GateEndpoint, main
from canarybench.contracts.gate import GateRequest
from canarybench.regression.engine import evaluate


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


def test_gate_command_posts_strict_request_and_returns_warn_exit(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    start = datetime(2026, 4, 1, tzinfo=UTC)
    end = start + timedelta(minutes=10)
    posted: list[tuple[str, GateRequest]] = []

    class Client:
        def __init__(self, **options: object) -> None:
            assert options["follow_redirects"] is False
            assert options["trust_env"] is False

        def __enter__(self) -> "Client":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def stream(
            self, method: str, url: str, **options: object
        ) -> AbstractContextManager[httpx.Response]:
            assert method == "POST"
            body = options["json"]
            assert isinstance(body, dict)
            request = GateRequest.model_validate(body)
            posted.append((url, request))
            report = evaluate(request, ())
            return nullcontext(
                httpx.Response(
                    200,
                    json=report.model_dump(mode="json"),
                    request=httpx.Request("POST", url),
                )
            )

    monkeypatch.setattr("canarybench.commands.httpx.Client", Client)
    assert (
        main(
            [
                "gate",
                "--baseline",
                "26100.1",
                "--canary",
                "26100.2",
                "--start",
                start.isoformat().replace("+00:00", "Z"),
                "--end",
                end.isoformat().replace("+00:00", "Z"),
            ]
        )
        == 3
    )
    output = capsys.readouterr()
    assert output.err
    assert '"verdict":"WARN"' in output.out
    assert len(posted) == 1
    endpoint, posted_request = posted[0]
    assert endpoint == "http://127.0.0.1:8000/v1/gate"
    assert posted_request.baseline_build == "26100.1"
    assert posted_request.candidate_build == "26100.2"
    assert posted_request.ring == "canary"


def test_gate_command_rejects_oversized_reply_while_streaming(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    chunk = b"x" * (1024 * 1024)
    chunks = [chunk, chunk, chunk, chunk]
    consumed: list[int] = []

    class Reply:
        status_code = 200
        headers: ClassVar[dict[str, str]] = {"content-encoding": "identity"}

        def iter_bytes(self) -> Iterator[bytes]:
            for index, chunk in enumerate(chunks):
                consumed.append(index)
                yield chunk

    class Client:
        def __init__(self, **options: object) -> None:
            assert options["follow_redirects"] is False
            assert options["trust_env"] is False

        def __enter__(self) -> "Client":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def stream(
            self, _method: str, _url: str, **_options: object
        ) -> AbstractContextManager[Reply]:
            return nullcontext(Reply())

    monkeypatch.setattr("canarybench.commands.httpx.Client", Client)
    start = datetime(2026, 4, 1, tzinfo=UTC)
    end = start + timedelta(minutes=10)
    assert (
        main(
            [
                "gate",
                "--baseline",
                "26100.1",
                "--canary",
                "26100.2",
                "--start",
                start.isoformat().replace("+00:00", "Z"),
                "--end",
                end.isoformat().replace("+00:00", "Z"),
            ]
        )
        == 1
    )
    output = capsys.readouterr()
    assert not output.out
    assert "gate.invalid_reply" in output.err
    assert consumed == [0, 1, 2]


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/v1/gate",
        "http://api.example.com/v1/gate",
        "http://api:9000/v1/gate",
        "http://localhost/v1/gate?ring=beta",
        "http://localhost/v1/gate#fragment",
        "http://name@localhost/v1/gate",
        "http://localhost/other",
    ],
)
def test_gate_endpoint_rejects_untrusted_or_ambiguous_urls(url: str) -> None:
    with pytest.raises(ValueError):
        GateEndpoint(url=url)
