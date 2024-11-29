"""One in-flight v1 batch, retried byte-for-byte until acknowledged or abandoned."""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable
from itertools import batched
from random import SystemRandom

import httpx
from pydantic import Field, field_validator

from canarybench.contracts.batch import (
    BATCH_PATH,
    MAX_BATCH_ROWS,
    MAX_BODY_BYTES,
    TRACE_HEADER,
    Acknowledgement,
    TelemetryBatch,
    decode_json,
)
from canarybench.contracts.v1 import StrictRecord, TelemetryV1
from canarybench.observability import trace, trace_id

_LOG = logging.getLogger(__name__)
_JITTER = SystemRandom()
ATTEMPT_TIMEOUT_S = 5.0
MAX_REPLY_BYTES = 4096
MAX_ATTEMPTS = 3

type Sleep = Callable[[float], Awaitable[None]]


class Destination(StrictRecord):
    endpoint: str = Field(min_length=1, max_length=2048, repr=False)
    batch_size: int = Field(default=MAX_BATCH_ROWS, ge=1, le=MAX_BATCH_ROWS)
    interval_ms: int = Field(default=0, ge=0, le=60_000)

    @field_validator("endpoint")
    @classmethod
    def validate_endpoint(cls, value: str) -> str:
        if (
            not value.isprintable()
            or any(char in value for char in "?#@\\% ")
            or value.partition("://")[2].partition("/")[2] != BATCH_PATH[1:]
        ):
            raise ValueError("expected a full, uncredentialed batch URL")
        try:
            url = httpx.URL(value)
        except httpx.InvalidURL:
            raise ValueError("invalid endpoint") from None
        loopback = url.host in ("localhost", "127.0.0.1", "::1")
        # The Compose seed container reaches its private receiver by this service name.
        compose_receiver = url.host == "api" and url.port == 8000
        if (
            not url.is_absolute_url
            or url.userinfo
            or (url.port is not None and not 1 <= url.port <= 65535)
            or (
                url.scheme != "https"
                and not (url.scheme == "http" and (loopback or compose_receiver))
            )
        ):
            raise ValueError("expected HTTPS or local HTTP")
        return str(url)


class ReplaySummary(StrictRecord):
    accepted: int
    batches: int
    retries: int


class DeliveryError(RuntimeError):
    def __init__(self, reason: str, status: int | None) -> None:
        self.status = status
        self.trace_id = trace_id()
        super().__init__(reason)


async def _acknowledged(response: httpx.Response, expected: int) -> bool:
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        return False
    body = bytearray()
    async for chunk in response.aiter_bytes():
        if len(body) + len(chunk) > MAX_REPLY_BYTES:
            return False
        body.extend(chunk)
    try:
        return Acknowledgement.model_validate(decode_json(bytes(body))).accepted == expected
    except ValueError:
        return False


async def _send(client: httpx.AsyncClient, url: str, batch: TelemetryBatch, sleep: Sleep) -> int:
    data = batch.model_dump_json().encode("utf-8")
    if len(data) > MAX_BODY_BYTES:
        raise DeliveryError("oversized_batch", None)
    headers = {
        "Content-Type": "application/json",
        "Accept-Encoding": "identity",
        TRACE_HEADER: trace_id(),
    }
    status: int | None = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        # Inactivity limits alone cannot stop a peer sending one byte at a time.
        error_type = None
        try:
            async with (
                asyncio.timeout(ATTEMPT_TIMEOUT_S),
                client.stream("POST", url, headers=headers, content=data) as response,
            ):
                status = response.status_code
                if status == 204:
                    return attempt - 1
                if status == 200:
                    if await _acknowledged(response, len(batch.records)):
                        return attempt - 1
                    raise DeliveryError("invalid_ack", status)
                if status not in (408, 429) and not 500 <= status < 600:
                    raise DeliveryError("rejected", status)
        except (
            TimeoutError,
            httpx.TimeoutException,
            httpx.NetworkError,
            httpx.RemoteProtocolError,
        ) as exc:
            status = None
            error_type = type(exc).__name__
        if attempt == MAX_ATTEMPTS:
            break
        _LOG.warning(
            "replay.retry",
            extra={
                "trace_id": trace_id(),
                "status": status,
                "attempt": attempt,
                "error_type": error_type,
            },
        )
        ceiling = 2 ** (attempt - 1)
        await sleep(_JITTER.uniform(ceiling / 2, ceiling))
    raise DeliveryError("retries_exhausted", status)


async def replay(
    samples: Iterable[TelemetryV1],
    destination: Destination,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    sleep: Sleep = asyncio.sleep,
) -> ReplaySummary:
    target = Destination.model_validate(destination)
    accepted = batches = retries = 0
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(ATTEMPT_TIMEOUT_S, connect=2.0),
        transport=transport,
        follow_redirects=False,
        trust_env=False,
    ) as client:
        for rows in batched(samples, target.batch_size):
            batch = TelemetryBatch(records=rows)
            if batches and target.interval_ms:
                await sleep(target.interval_ms / 1000)
            with trace():
                retries += await _send(client, target.endpoint, batch, sleep)
            accepted += len(rows)
            batches += 1
    return ReplaySummary(accepted=accepted, batches=batches, retries=retries)
