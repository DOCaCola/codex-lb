"""Storage and matching for announced Codex quota resets.

An announcement holds one estimated time. Each account resets on its own around
it, so a surprise reset observed inside the tolerance is attributed to the
announcement per account and window.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Account, AccountStatus, QuotaResetAnnouncement, QuotaResetAnnouncementObservation
from app.modules.quota_reset_announcements.schemas import AnnouncementState

# A surprise reset this long before or after the announced time belongs to the announcement.
MATCH_BEFORE = timedelta(hours=6)
MATCH_AFTER = timedelta(hours=24)
# Accounts whose usage is still refreshed, so a reset on them can be observed.
OBSERVABLE_ACCOUNT_STATUSES = frozenset(
    (
        AccountStatus.ACTIVE,
        AccountStatus.RATE_LIMITED,
        AccountStatus.QUOTA_EXCEEDED,
        AccountStatus.PAUSED,
    )
)


@dataclass(frozen=True, slots=True)
class AnnouncementStatus:
    announcement: QuotaResetAnnouncement
    observations: list[QuotaResetAnnouncementObservation]
    state: AnnouncementState
    accounts_total: int
    accounts_reset: int

    @property
    def reset_account_ids(self) -> frozenset[str]:
        return frozenset(observation.account_id for observation in self.observations)


async def attribute_reset(
    session: AsyncSession,
    *,
    account_id: str,
    window: str,
    window_minutes: int | None,
    observed_at: datetime,
) -> QuotaResetAnnouncement | None:
    """Attribute a surprise reset to the announcement whose tolerance contains it.

    A window counts once per announcement: a second surprise reset of the same
    window stays unattributed.
    """
    announcement = await session.scalar(
        select(QuotaResetAnnouncement)
        .where(
            QuotaResetAnnouncement.closed_at.is_(None),
            QuotaResetAnnouncement.resets_at >= observed_at - MATCH_AFTER,
            QuotaResetAnnouncement.resets_at <= observed_at + MATCH_BEFORE,
        )
        .order_by(QuotaResetAnnouncement.created_at.desc())
        .limit(1)
    )
    if announcement is None:
        return None
    if await session.get(QuotaResetAnnouncementObservation, (announcement.id, account_id, window)) is not None:
        return None
    session.add(
        QuotaResetAnnouncementObservation(
            announcement_id=announcement.id,
            account_id=account_id,
            window=window,
            window_minutes=window_minutes,
            observed_at=observed_at,
        )
    )
    return announcement


async def announcement_statuses(session: AsyncSession, *, since: datetime, now: datetime) -> list[AnnouncementStatus]:
    """Announcements expected at or after ``since``, newest first, with their observed resets."""
    announcements = list(
        await session.scalars(
            select(QuotaResetAnnouncement)
            .where(QuotaResetAnnouncement.resets_at >= since)
            .order_by(QuotaResetAnnouncement.created_at.desc())
        )
    )
    if not announcements:
        return []
    observations = list(
        await session.scalars(
            select(QuotaResetAnnouncementObservation)
            .where(QuotaResetAnnouncementObservation.announcement_id.in_([entry.id for entry in announcements]))
            .order_by(QuotaResetAnnouncementObservation.observed_at)
        )
    )
    observable = frozenset(
        await session.scalars(
            select(Account.id).where(
                Account.delete_requested_at.is_(None),
                Account.status.in_(OBSERVABLE_ACCOUNT_STATUSES),
            )
        )
    )
    statuses: list[AnnouncementStatus] = []
    for announcement in announcements:
        own = [observation for observation in observations if observation.announcement_id == announcement.id]
        reset_accounts = observable & {observation.account_id for observation in own}
        statuses.append(
            AnnouncementStatus(
                announcement=announcement,
                observations=own,
                state=_state(announcement, observable, reset_accounts, now),
                accounts_total=len(observable),
                accounts_reset=len(reset_accounts),
            )
        )
    return statuses


async def open_announcement(session: AsyncSession, *, now: datetime) -> AnnouncementStatus | None:
    """The announcement still waiting for resets, if any."""
    statuses = await announcement_statuses(session, since=now - MATCH_AFTER, now=now)
    return next((status for status in statuses if status.state != "closed"), None)


def _state(
    announcement: QuotaResetAnnouncement,
    observable: Collection[str],
    reset_accounts: Collection[str],
    now: datetime,
) -> AnnouncementState:
    if (
        announcement.closed_at is not None
        or now > announcement.resets_at + MATCH_AFTER
        or (observable and len(reset_accounts) == len(observable))
    ):
        return "closed"
    if reset_accounts:
        return "rolling"
    return "overdue" if now >= announcement.resets_at else "upcoming"
