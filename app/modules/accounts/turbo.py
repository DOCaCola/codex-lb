"""Turbo mode lifecycle for Codex accounts.

While turbo is on, the proxy sends an account's client traffic at the fastest speed tier its catalog offers
(see ``app.modules.proxy.capability_routing.turbo_service_tier_for_account``). Turbo ends when cancelled, when the
operator prohibits fast mode, when the weekly quota is used up, so turbo never spends credits, or, with auto-off
enabled, at the next detected reset of a weekly window.
"""

from __future__ import annotations

import logging
from collections.abc import Collection

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.usage import DEFAULT_WINDOW_MINUTES_SECONDARY
from app.db.models import Account, UsageHistory
from app.modules.quota_webhook.repository import DetectedReset

logger = logging.getLogger(__name__)


async def end_turbo_after_resets(session: AsyncSession, account_id: str, resets: Collection[DetectedReset]) -> bool:
    """End turbo on ``account_id`` when ``resets`` include a weekly reset and auto-off is enabled.

    Runs in the caller's transaction. Returns whether turbo was ended.
    """
    weekly = [reset for reset in resets if (reset.window_minutes or 0) >= DEFAULT_WINDOW_MINUTES_SECONDARY]
    if not weekly:
        return False
    result = await session.execute(
        update(Account)
        .where(Account.id == account_id)
        .where(Account.turbo_enabled_at.is_not(None))
        .where(Account.turbo_auto_off.is_(True))
        .values(turbo_enabled_at=None)
        .returning(Account.id)
    )
    if result.scalar_one_or_none() is None:
        return False
    logger.info(
        "turbo_mode_ended account_id=%s reason=reset kind=%s window=%s",
        account_id,
        weekly[0].kind,
        weekly[0].window,
    )
    return True


async def end_turbo_when_weekly_drained(
    session: AsyncSession, account_id: str, readings: Collection[UsageHistory]
) -> bool:
    """End turbo on ``account_id`` when ``readings`` show its weekly quota used up, whatever auto-off says.

    Runs in the caller's transaction. Returns whether turbo was ended.
    """
    if not any(
        reading.used_percent >= 100 and (reading.window_minutes or 0) >= DEFAULT_WINDOW_MINUTES_SECONDARY
        for reading in readings
    ):
        return False
    result = await session.execute(
        update(Account)
        .where(Account.id == account_id)
        .where(Account.turbo_enabled_at.is_not(None))
        .values(turbo_enabled_at=None)
        .returning(Account.id)
    )
    if result.scalar_one_or_none() is None:
        return False
    logger.info("turbo_mode_ended account_id=%s reason=weekly_quota_drained", account_id)
    return True


async def cancel_all_turbo(session: AsyncSession) -> list[str]:
    """End turbo on every account, in the caller's transaction. Returns the affected account ids."""
    result = await session.execute(
        update(Account).where(Account.turbo_enabled_at.is_not(None)).values(turbo_enabled_at=None).returning(Account.id)
    )
    account_ids = list(result.scalars())
    for account_id in account_ids:
        logger.info("turbo_mode_ended account_id=%s reason=fast_mode_prohibited", account_id)
    return account_ids
