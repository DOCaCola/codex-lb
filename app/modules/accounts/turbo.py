"""Turbo mode lifecycle for Codex accounts.

While turbo is on, the proxy sends an account's client traffic at the fastest speed tier its catalog offers
(see ``app.modules.proxy.capability_routing.turbo_service_tier_for_account``). Turbo ends when cancelled, when the
operator prohibits fast mode, when the weekly quota runs out, so turbo never moves on to credits by itself, or, with
auto-off enabled, at the next detected reset of a weekly window. Turbo enabled while the weekly quota is already used
up is meant to spend credits and stays on.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.usage import DEFAULT_WINDOW_MINUTES_SECONDARY
from app.core.utils.time import naive_utc_to_epoch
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
    """End turbo on ``account_id`` when ``readings`` show its weekly quota ran out since turbo was enabled.

    This does not depend on auto-off. Runs in the caller's transaction, before it stores ``readings``. Returns whether
    turbo was ended.
    """
    drained = [
        (reading.window_minutes, reading.reset_at)
        for reading in readings
        if reading.used_percent >= 100
        and reading.window_minutes is not None
        and reading.window_minutes >= DEFAULT_WINDOW_MINUTES_SECONDARY
    ]
    if not drained:
        return False
    enabled_at = await session.scalar(select(Account.turbo_enabled_at).where(Account.id == account_id))
    if enabled_at is None:
        return False
    if all([await _was_drained_when_enabled(session, account_id, enabled_at, *window) for window in drained]):
        return False
    result = await session.execute(
        update(Account)
        .where(Account.id == account_id)
        .where(Account.turbo_enabled_at == enabled_at)
        .values(turbo_enabled_at=None)
        .returning(Account.id)
    )
    if result.scalar_one_or_none() is None:
        return False
    logger.info("turbo_mode_ended account_id=%s reason=weekly_quota_drained", account_id)
    return True


async def _was_drained_when_enabled(
    session: AsyncSession, account_id: str, enabled_at: datetime, window_minutes: int, reset_at: int | None
) -> bool:
    """Whether turbo was enabled during the window that resets at ``reset_at``, with that window already used up."""
    previous = (
        await session.execute(
            select(UsageHistory.used_percent, UsageHistory.reset_at)
            .where(UsageHistory.account_id == account_id)
            .where(UsageHistory.window_minutes == window_minutes)
            .where(UsageHistory.recorded_at <= enabled_at)
            .order_by(UsageHistory.recorded_at.desc(), UsageHistory.id.desc())
            .limit(1)
        )
    ).one_or_none()
    if previous is None or previous.used_percent < 100:
        return False
    enabled_epoch = naive_utc_to_epoch(enabled_at)
    return all(
        window_reset is None or window_reset - window_minutes * 60 <= enabled_epoch < window_reset
        for window_reset in (previous.reset_at, reset_at)
    )


async def cancel_all_turbo(session: AsyncSession) -> list[str]:
    """End turbo on every account, in the caller's transaction. Returns the affected account ids."""
    result = await session.execute(
        update(Account).where(Account.turbo_enabled_at.is_not(None)).values(turbo_enabled_at=None).returning(Account.id)
    )
    account_ids = list(result.scalars())
    for account_id in account_ids:
        logger.info("turbo_mode_ended account_id=%s reason=fast_mode_prohibited", account_id)
    return account_ids
