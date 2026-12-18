"""Retains the upstream WebSocket message limit each account announced.

The limit lives on the account row, so it survives restarts, is shared by
every replica and is removed with the account. A change bumps the
``account_routing`` invalidation namespace, which makes the other replicas
reload their copy.
"""

from __future__ import annotations

from collections.abc import Mapping

from sqlalchemy import select, update

from app.core.cache.invalidation import NAMESPACE_ACCOUNT_ROUTING, get_cache_invalidation_poller
from app.db.models import Account
from app.db.session import get_background_session, sqlite_writer_section


class AccountWebSocketMessageLimitStore:
    async def load(self) -> dict[str, int]:
        async with get_background_session() as session:
            rows = await session.execute(select(Account.id, Account.upstream_websocket_max_message_bytes))
            return {account_id: limit for account_id, limit in rows.all() if limit is not None}

    async def save(self, limits: Mapping[str, int | None]) -> None:
        async with get_background_session() as session:
            async with sqlite_writer_section():
                for account_id, limit in limits.items():
                    await session.execute(
                        update(Account)
                        .where(Account.id == account_id)
                        .values(upstream_websocket_max_message_bytes=limit)
                    )
                await session.commit()
        poller = get_cache_invalidation_poller()
        if poller is not None:
            poller.request_bump(NAMESPACE_ACCOUNT_ROUTING)
