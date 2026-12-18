from __future__ import annotations

import pytest
from sqlalchemy import select

from app.core.cache.invalidation import (
    NAMESPACE_ACCOUNT_ROUTING,
    CacheInvalidationPoller,
    set_cache_invalidation_poller,
)
from app.core.clients.upstream_websocket_limits import UpstreamWebSocketMessageLimits
from app.core.utils.time import utcnow
from app.db.models import Account, AccountStatus
from app.db.session import SessionLocal
from app.modules.accounts.repository import AccountsRepository
from app.modules.accounts.websocket_message_limit_store import AccountWebSocketMessageLimitStore


def _account(account_id: str) -> Account:
    return Account(
        id=account_id,
        chatgpt_account_id=f"chatgpt_{account_id}",
        email=f"{account_id}@example.com",
        plan_type="plus",
        access_token_encrypted=b"access",
        refresh_token_encrypted=b"refresh",
        id_token_encrypted=b"id",
        last_refresh=utcnow(),
        status=AccountStatus.ACTIVE,
        deactivation_reason=None,
    )


async def _add_accounts(*account_ids: str) -> None:
    async with SessionLocal() as session:
        repo = AccountsRepository(session)
        for account_id in account_ids:
            await repo.upsert(_account(account_id), merge_by_email=False)


async def _stored_limit(account_id: str) -> int | None:
    async with SessionLocal() as session:
        return await session.scalar(
            select(Account.upstream_websocket_max_message_bytes).where(Account.id == account_id)
        )


@pytest.mark.asyncio
async def test_limits_are_kept_on_the_account_row(db_setup):
    del db_setup
    await _add_accounts("acc_a", "acc_b", "acc_c")
    store = AccountWebSocketMessageLimitStore()

    assert await store.load() == {}

    await store.save({"acc_a": 134217728, "acc_b": 1048576})

    assert await store.load() == {"acc_a": 134217728, "acc_b": 1048576}
    assert await _stored_limit("acc_c") is None

    await store.save({"acc_a": None, "acc_b": 2097152})

    assert await store.load() == {"acc_b": 2097152}
    assert await _stored_limit("acc_a") is None


@pytest.mark.asyncio
async def test_limit_is_removed_with_its_account(db_setup):
    del db_setup
    await _add_accounts("acc_a", "acc_b")
    store = AccountWebSocketMessageLimitStore()
    await store.save({"acc_a": 134217728, "acc_b": 1048576, "acc_gone": 134217728})

    async with SessionLocal() as session:
        assert await AccountsRepository(session).delete("acc_a") is True

    assert await store.load() == {"acc_b": 1048576}


@pytest.mark.asyncio
async def test_change_asks_the_other_replicas_to_reload(db_setup):
    del db_setup
    await _add_accounts("acc_a")
    poller = CacheInvalidationPoller(SessionLocal)
    set_cache_invalidation_poller(poller)

    await AccountWebSocketMessageLimitStore().save({"acc_a": 134217728})

    assert NAMESPACE_ACCOUNT_ROUTING in poller._pending_bumps


@pytest.mark.asyncio
async def test_replicas_follow_the_limit_another_replica_recorded(db_setup):
    del db_setup
    await _add_accounts("acc_a")
    first, second = UpstreamWebSocketMessageLimits(), UpstreamWebSocketMessageLimits()
    await first.restore(AccountWebSocketMessageLimitStore())
    await second.restore(AccountWebSocketMessageLimitStore())

    await first.record_handshake("acc_a", 134217728)
    await second.refresh()

    assert second.announced_bytes("acc_a") == 134217728

    await second.record_handshake("acc_a", None)
    await first.refresh()

    assert first.announced_bytes("acc_a") is None
    restarted = UpstreamWebSocketMessageLimits()
    await restarted.restore(AccountWebSocketMessageLimitStore())
    assert restarted.announced_bytes("acc_a") is None
