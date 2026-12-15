"""Claude Code's request-body wire encoding for api.anthropic.com.

From 2.1.316 Claude Code gzips every request body of at least 4096 characters it sends to
api.anthropic.com (Messages and count_tokens), serialized by ``JSON.stringify``. A gzip body that is
rejected, by a non-Anthropic intermediary or by Anthropic as invalid JSON, is re-sent uncompressed once
and compression stays off for the rest of the process. Anthropic accepts only gzip (CLIProxyAPI #9063).
"""

from __future__ import annotations

import asyncio
import json
import logging
import zlib
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Literal

from app.core.types import JsonValue
from app.modules.claude.failover import SendBudget
from app.modules.model_sources.forwarding import ModelSourceForwardingError

logger = logging.getLogger(__name__)

GZIP_MIN_CHARS = 4096
# Bun's fetch compresses at zlib's default level when no level is configured.
_GZIP_LEVEL = 6
_INVALID_JSON_MESSAGES = (
    "The request body is not valid JSON",
    "Failed to parse request: could not parse request body as JSON",
)

EncodingRejection = Literal["non_anthropic_rejection", "invalid_json_at_origin"]


class _GzipLatch:
    off = False


_LATCH = _GzipLatch()


@dataclass(frozen=True)
class WireBody:
    plain: bytes
    data: bytes
    gzip: bool

    def headers(self, headers: Mapping[str, str]) -> dict[str, str]:
        return {**headers, "content-encoding": "gzip"} if self.gzip else dict(headers)

    def uncompressed(self) -> WireBody:
        return WireBody(self.plain, self.plain, gzip=False)


def serialize(body: Mapping[str, JsonValue]) -> bytes:
    return json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode()


def _gzip(plain: bytes) -> bytes:
    return zlib.compress(plain, _GZIP_LEVEL, wbits=31)


async def encode(plain: bytes) -> WireBody:
    if _LATCH.off or len(plain.decode()) < GZIP_MIN_CHARS:
        return WireBody(plain, plain, gzip=False)
    return WireBody(plain, await asyncio.to_thread(_gzip, plain), gzip=True)


def encoding_rejection(error: ModelSourceForwardingError) -> EncodingRejection | None:
    status = error.upstream_status_code
    if status not in (400, 403, 415):
        return None
    headers = {key.lower(): value for key, value in error.upstream_headers.items()}
    if not headers.get("request-id", "").startswith("req_") and "cf-ray" not in headers:
        return "non_anthropic_rejection"
    detail = error.payload.get("error")
    message = detail.get("message") if isinstance(detail, dict) else None
    if status == 400 and isinstance(message, str) and message.startswith(_INVALID_JSON_MESSAGES):
        return "invalid_json_at_origin"
    return None


async def send[T](body: WireBody, budget: SendBudget, source_id: str, attempt: Callable[[WireBody], Awaitable[T]]) -> T:
    """Send ``body``, re-sending it uncompressed once when its gzip encoding was rejected."""
    try:
        return await attempt(body)
    except ModelSourceForwardingError as exc:
        rejection = encoding_rejection(exc) if body.gzip else None
        if rejection is None or budget.remaining == 0:
            raise
        status = exc.upstream_status_code
    _LATCH.off = True
    logger.warning(
        "claude_gzip_request_body_rejected source_id=%s status=%s kind=%s outcome=resent_uncompressed latched_off=true",
        source_id,
        status,
        rejection,
    )
    budget.consume()
    return await attempt(body.uncompressed())
