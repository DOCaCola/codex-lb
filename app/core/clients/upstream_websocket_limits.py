"""Message limits the upstream Responses WebSocket announces at its handshake.

The Codex backend states the largest message it accepts in a handshake
response header, and the Codex client reads the same header to decide when a
request is too large for WebSocket. The transport decision for a request is
made before its frame reaches a socket, and often before any socket exists, so
the proxy keeps the limit each account last announced.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

logger = logging.getLogger(__name__)

MAX_MESSAGE_BYTES_HEADER = "x-codex-websocket-max-message-bytes"
# How long an announced limit is trusted without a fresh handshake from the
# same account.
_LIMIT_TTL_SECONDS = 24 * 60 * 60
# Rejects implausible header values.
_LIMIT_CEILING_BYTES = 1 << 30


def parse_max_message_bytes(header_value: str | None) -> int | None:
    """Return the announced limit, or ``None`` for a missing or invalid header."""
    if header_value is None:
        return None
    text = header_value.strip()
    if not text.isascii() or not text.isdecimal():
        return None
    limit = int(text)
    if limit <= 0 or limit > _LIMIT_CEILING_BYTES:
        return None
    return limit


@dataclass(frozen=True, slots=True)
class _AnnouncedLimit:
    max_message_bytes: int
    observed_at: float


class UpstreamWebSocketMessageLimits:
    """The message limit each account announced at its most recent handshake."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._limits: dict[str, _AnnouncedLimit] = {}

    def record_handshake(self, account_id: str, header_value: str | None) -> None:
        """Store what one successful handshake announced.

        A handshake without a valid limit clears the stored value, so the
        account returns to the default budget.
        """
        limit = parse_max_message_bytes(header_value)
        previous = self.announced_bytes(account_id)
        if limit is None:
            self._limits.pop(account_id, None)
        else:
            self._limits[account_id] = _AnnouncedLimit(limit, self._clock())
        if limit != previous:
            logger.info(
                "upstream_websocket_message_limit account_id=%s max_message_bytes=%s previous=%s",
                account_id,
                limit,
                previous,
            )

    def announced_bytes(self, account_id: str) -> int | None:
        entry = self._limits.get(account_id)
        if entry is None:
            return None
        if self._clock() - entry.observed_at > _LIMIT_TTL_SECONDS:
            del self._limits[account_id]
            return None
        return entry.max_message_bytes

    def response_create_max_bytes(self, account_id: str | None, *, default: int) -> int:
        """Largest ``response.create`` frame the account's WebSocket carries.

        The announced limit applies as stated: callers measure the exact frame
        that crosses the socket. ``default`` applies while no limit is known.
        """
        if account_id is None:
            return default
        announced = self.announced_bytes(account_id)
        return default if announced is None else announced

    def clear(self) -> None:
        self._limits.clear()


upstream_websocket_message_limits = UpstreamWebSocketMessageLimits()
