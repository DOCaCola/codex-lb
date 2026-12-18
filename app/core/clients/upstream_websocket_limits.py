"""Message limits the upstream Responses WebSocket announces at its handshake.

The Codex backend states the largest message it accepts in a handshake
response header, and the Codex client reads the same header to decide when a
request is too large for WebSocket. A connected socket keeps the limit its own
handshake announced. The proxy also decides the transport of a request before
any socket exists, so it keeps the limit each account's upstream announced
most recently and retains it on the account.

Every account dials the same backend, so an account that has not recorded a
limit yet uses one another account recorded. While no account has recorded
one, the socket is dialed and its handshake decides, as in the Codex client.

A limit read here only decides whether a socket is dialed. The handshake of
that socket replaces it before the request is sent.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Protocol

import anyio
from sqlalchemy.exc import SQLAlchemyError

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


class MessageLimitStore(Protocol):
    """Where the announced limits are retained across restarts and replicas."""

    async def load(self) -> dict[str, int]:
        """Return the retained limit of every account that has one."""
        ...

    async def save(self, limits: Mapping[str, int | None]) -> None:
        """Retain each account's limit; ``None`` removes it."""
        ...


class UpstreamWebSocketMessageLimits:
    """The message limit each account's upstream announced most recently.

    Readers use the copy in memory. With a store attached, every change is
    written through, and ``refresh`` reads what other replicas wrote.
    """

    def __init__(self) -> None:
        self._limits: dict[str, int] = {}
        # Accounts whose limit in memory the store does not hold yet.
        self._unsaved: set[str] = set()
        self._store: MessageLimitStore | None = None
        # One writer or reader of the store at a time, so a reload cannot
        # return a value older than a write that finished during it.
        self._store_lock = anyio.Lock()

    async def restore(self, store: MessageLimitStore) -> None:
        """Load the limits ``store`` retains and keep writing changes to it."""
        self._store = store
        await self.refresh()

    async def refresh(self) -> None:
        """Reload the retained limits.

        A limit recorded here that the store does not hold yet outranks the
        stored one. A failed read propagates, so the caller can retry it.
        """
        store = self._store
        if store is None:
            return
        async with self._store_lock:
            await self._save_unsaved(store)
            retained = await store.load()
            for account_id in self._unsaved:
                retained.pop(account_id, None)
                if account_id in self._limits:
                    retained[account_id] = self._limits[account_id]
            self._limits = retained

    async def record_handshake(self, account_id: str, limit: int | None) -> None:
        """Record what one successful handshake of the account announced.

        ``None`` is a handshake without a valid limit. It removes the recorded
        value, so the account returns to the limit the other accounts recorded.
        """
        previous = self._limits.get(account_id)
        if limit != previous:
            if limit is None:
                del self._limits[account_id]
            else:
                self._limits[account_id] = limit
            self._unsaved.add(account_id)
            logger.info(
                "upstream_websocket_message_limit account_id=%s max_message_bytes=%s previous=%s",
                account_id,
                limit,
                previous,
            )
        store = self._store
        # Every handshake also retries a write that failed earlier.
        if store is not None and self._unsaved:
            async with self._store_lock:
                await self._save_unsaved(store)

    async def _save_unsaved(self, store: MessageLimitStore) -> None:
        if not self._unsaved:
            return
        pending = {account_id: self._limits.get(account_id) for account_id in self._unsaved}
        try:
            await store.save(pending)
        except (SQLAlchemyError, OSError):
            logger.warning(
                "Failed to retain upstream websocket message limits account_ids=%s",
                sorted(pending),
                exc_info=True,
            )
            return
        # A handshake recorded during the write left a newer value unsaved.
        self._unsaved -= {account_id for account_id, limit in pending.items() if self._limits.get(account_id) == limit}

    def announced_bytes(self, account_id: str) -> int | None:
        return self._limits.get(account_id)

    def response_create_max_bytes(self, account_id: str | None) -> int | None:
        """Largest ``response.create`` frame worth dialing the account's WebSocket for.

        The announced limit applies as stated: callers measure the exact frame
        that crosses the socket. An account without a recorded limit uses the
        largest one any account recorded. A limit that proves too high costs
        one handshake, which records the account's own. One that is too low
        would keep the account from dialing the socket that corrects it.

        ``None`` means no account has recorded a limit, so no frame is too
        large to dial for.
        """
        announced = None if account_id is None else self._limits.get(account_id)
        if announced is not None:
            return announced
        return max(self._limits.values(), default=None)

    def clear(self) -> None:
        self._limits.clear()
        self._unsaved.clear()
        self._store = None


upstream_websocket_message_limits = UpstreamWebSocketMessageLimits()
