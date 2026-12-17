"""Message limits the upstream Responses WebSocket announces at its handshake.

The Codex backend states the largest message it accepts in a handshake
response header, and the Codex client reads the same header to decide when a
request is too large for WebSocket. A connected socket keeps the limit its own
handshake announced. The proxy also decides the transport of a request before
any socket exists, so it keeps the limit of the socket each account opened
most recently and retains it across restarts.

A retained limit only decides whether a socket is dialed. The handshake of
that socket replaces it before the request is sent.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import anyio
from anyio.to_thread import run_sync

from app.core.metadata_store import write_metadata

logger = logging.getLogger(__name__)

MAX_MESSAGE_BYTES_HEADER = "x-codex-websocket-max-message-bytes"
# Rejects implausible header values.
_LIMIT_CEILING_BYTES = 1 << 30
_LIMIT_CEILING_DIGITS = len(str(_LIMIT_CEILING_BYTES))


def parse_max_message_bytes(header_value: str | None) -> int | None:
    """Return the announced limit, or ``None`` for a missing or invalid header."""
    if header_value is None:
        return None
    text = header_value.strip()
    if not text.isascii() or not text.isdecimal():
        return None
    digits = text.lstrip("0")
    if len(digits) > _LIMIT_CEILING_DIGITS:
        return None
    limit = int(digits or "0")
    if limit <= 0 or limit > _LIMIT_CEILING_BYTES:
        return None
    return limit


class UpstreamWebSocketMessageLimits:
    """The message limit of the socket each account opened most recently."""

    def __init__(self) -> None:
        self._limits: dict[str, int] = {}
        self._path: Path | None = None
        self._write_lock = anyio.Lock()

    async def restore(self, path: Path) -> None:
        """Load the limits a previous process retained at ``path`` and keep writing there."""
        self._path = path
        try:
            retained = json.loads(await run_sync(path.read_text))
        except (OSError, ValueError):
            logger.debug("No retained upstream websocket message limits at %s", path)
            return
        if not isinstance(retained, dict):
            return
        for account_id, value in retained.items():
            if type(value) is int and 0 < value <= _LIMIT_CEILING_BYTES:
                # A handshake recorded since startup is newer than the file.
                self._limits.setdefault(account_id, value)

    async def record_handshake(self, account_id: str, limit: int | None) -> None:
        """Store the message limit of the socket one successful handshake opened.

        ``None`` is a handshake that announced no valid limit. It clears the
        stored value, so the account returns to the default budget.
        """
        previous = self._limits.get(account_id)
        if limit == previous:
            return
        if limit is None:
            del self._limits[account_id]
        else:
            self._limits[account_id] = limit
        logger.info(
            "upstream_websocket_message_limit account_id=%s max_message_bytes=%s previous=%s",
            account_id,
            limit,
            previous,
        )
        if self._path is not None:
            # Writers queue here and each one writes the limits as they are
            # when its turn comes, so the file ends with the newest state.
            async with self._write_lock:
                try:
                    await run_sync(write_metadata, self._path, json.dumps(self._limits, sort_keys=True))
                except OSError:
                    logger.warning(
                        "Failed to retain upstream websocket message limits at %s", self._path, exc_info=True
                    )

    def announced_bytes(self, account_id: str) -> int | None:
        return self._limits.get(account_id)

    def response_create_max_bytes(self, account_id: str | None, *, default: int) -> int:
        """Largest ``response.create`` frame worth dialing the account's WebSocket for.

        The announced limit applies as stated: callers measure the exact frame
        that crosses the socket. ``default`` applies while no limit is known.
        """
        if account_id is None:
            return default
        announced = self.announced_bytes(account_id)
        return default if announced is None else announced

    def clear(self) -> None:
        self._limits.clear()
        self._path = None


upstream_websocket_message_limits = UpstreamWebSocketMessageLimits()
