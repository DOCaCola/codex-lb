"""Storage and matching for announced Codex quota resets.

An announcement holds at most one estimated time. Each account resets on its own
around it, so a surprise reset observed inside the announcement's window is
attributed to it per account and limit window.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.usage import DEFAULT_WINDOW_MINUTES_SECONDARY
from app.db.models import (
    Account,
    AccountStatus,
    QuotaResetAnnouncement,
    QuotaResetAnnouncementSource,
    QuotaResetEvent,
)
from app.modules.quota_reset_announcements.schemas import AnnouncementState

# Older databases can contain 5h events, including ones already linked to a rollout.
_TRACKED_RESET = QuotaResetEvent.window_minutes >= DEFAULT_WINDOW_MINUTES_SECONDARY

# A surprise reset this long before or after the announced or confirmed time belongs to the announcement.
MATCH_BEFORE = timedelta(hours=6)
MATCH_AFTER = timedelta(hours=24)
# An announcement without a time or confirmation waits this long. By then every weekly
# limit has reset on its own schedule, so the announcement can no longer explain a reset.
OPEN_ENDED = timedelta(days=7)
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
    # The surprise resets attributed to the announcement, oldest first.
    events: list[QuotaResetEvent]
    sources: list[QuotaResetAnnouncementSource]
    state: AnnouncementState
    accounts_total: int
    accounts_reset: int

    @property
    def reset_account_ids(self) -> frozenset[str]:
        return frozenset(event.account_id for event in self.events)

    @property
    def open_until(self) -> datetime:
        """The latest moment a surprise reset still counts towards the announcement."""
        return match_window(self.announcement)[1]


def match_window(announcement: QuotaResetAnnouncement) -> tuple[datetime, datetime]:
    """The span in which a surprise reset belongs to the announcement.

    Without a time the span starts when the reset was announced. A confirmation
    keeps it open for the accounts that reset late.
    """
    if announcement.resets_at is not None:
        start, end = announcement.resets_at - MATCH_BEFORE, announcement.resets_at + MATCH_AFTER
    else:
        start, end = announcement.announced_at, announcement.announced_at + OPEN_ENDED
    confirmed_at = announcement.confirmed_at
    if confirmed_at is None:
        return start, end
    confirmed_end = confirmed_at + MATCH_AFTER
    return (
        min(start, confirmed_at - MATCH_BEFORE),
        confirmed_end if announcement.resets_at is None else max(end, confirmed_end),
    )


def lapsed(announcement: QuotaResetAnnouncement, *, has_resets: bool) -> bool:
    """Whether a tracker saw the announcement expire with neither a confirmation nor a reset of ours."""
    return announcement.expired_at is not None and announcement.confirmed_at is None and not has_resets


def _awaiting(now: datetime):
    """Announcements whose window can still be open at ``now``."""
    return (
        QuotaResetAnnouncement.closed_at.is_(None),
        or_(
            QuotaResetAnnouncement.resets_at >= now - MATCH_AFTER,
            QuotaResetAnnouncement.confirmed_at >= now - MATCH_AFTER,
            QuotaResetAnnouncement.resets_at.is_(None) & (QuotaResetAnnouncement.announced_at >= now - OPEN_ENDED),
        ),
    )


async def _claimed_windows(session: AsyncSession, announcement_id: str) -> set[tuple[str, str]]:
    rows = await session.execute(
        select(QuotaResetEvent.account_id, QuotaResetEvent.window).where(
            _TRACKED_RESET, QuotaResetEvent.announcement_id == announcement_id
        )
    )
    return {(account_id, window) for account_id, window in rows}


async def attribute_reset(session: AsyncSession, event: QuotaResetEvent) -> QuotaResetAnnouncement | None:
    """Attribute a surprise reset to the oldest open announcement whose window contains it.

    A limit window counts once per announcement: a second surprise reset of the
    same window goes to the next announcement, or stays unattributed.
    """
    announcements = await session.scalars(
        select(QuotaResetAnnouncement)
        .where(*_awaiting(event.observed_at))
        .order_by(QuotaResetAnnouncement.announced_at)
    )
    for announcement in announcements:
        start, end = match_window(announcement)
        if not start <= event.observed_at <= end:
            continue
        claimed = await _claimed_windows(session, announcement.id)
        if (event.account_id, event.window) in claimed or lapsed(announcement, has_resets=bool(claimed)):
            continue
        event.announcement_id = announcement.id
        return announcement
    return None


async def attribute_unclaimed_resets(session: AsyncSession, announcement: QuotaResetAnnouncement) -> None:
    """Give the announcement the surprise resets inside its window that no announcement claimed.

    Resets can be observed before the announcement is entered or before its time is known.
    """
    start, end = match_window(announcement)
    claimed = await _claimed_windows(session, announcement.id)
    if lapsed(announcement, has_resets=bool(claimed)):
        return
    events = await session.scalars(
        select(QuotaResetEvent)
        .where(
            _TRACKED_RESET,
            QuotaResetEvent.kind == "unexpected",
            QuotaResetEvent.announcement_id.is_(None),
            QuotaResetEvent.observed_at >= start,
            QuotaResetEvent.observed_at <= end,
        )
        .order_by(QuotaResetEvent.observed_at)
    )
    for event in events:
        key = (event.account_id, event.window)
        if key not in claimed:
            event.announcement_id = announcement.id
            claimed.add(key)


async def statuses_of(
    session: AsyncSession, announcements: Sequence[QuotaResetAnnouncement], now: datetime
) -> list[AnnouncementStatus]:
    if not announcements:
        return []
    ids = [entry.id for entry in announcements]
    events = list(
        await session.scalars(
            select(QuotaResetEvent)
            .where(_TRACKED_RESET, QuotaResetEvent.announcement_id.in_(ids))
            .order_by(QuotaResetEvent.observed_at)
        )
    )
    sources = list(
        await session.scalars(
            select(QuotaResetAnnouncementSource)
            .where(QuotaResetAnnouncementSource.announcement_id.in_(ids))
            .order_by(QuotaResetAnnouncementSource.first_seen_at)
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
        own = [event for event in events if event.announcement_id == announcement.id]
        reset_accounts = observable & {event.account_id for event in own}
        statuses.append(
            AnnouncementStatus(
                announcement=announcement,
                events=own,
                sources=[source for source in sources if source.announcement_id == announcement.id],
                state=_state(announcement, observable, reset_accounts, now, has_resets=bool(own)),
                accounts_total=len(observable),
                accounts_reset=len(reset_accounts),
            )
        )
    return statuses


async def announcement_statuses(session: AsyncSession, *, since: datetime, now: datetime) -> list[AnnouncementStatus]:
    """Announcements made at or after ``since``, newest first, with their observed resets."""
    announcements = list(
        await session.scalars(
            select(QuotaResetAnnouncement)
            .where(QuotaResetAnnouncement.announced_at >= since)
            .order_by(QuotaResetAnnouncement.announced_at.desc())
        )
    )
    return await statuses_of(session, announcements, now)


async def open_announcements(session: AsyncSession, *, now: datetime) -> list[AnnouncementStatus]:
    """The announcements still waiting for resets, oldest first."""
    announcements = list(
        await session.scalars(
            select(QuotaResetAnnouncement).where(*_awaiting(now)).order_by(QuotaResetAnnouncement.announced_at)
        )
    )
    return [status for status in await statuses_of(session, announcements, now) if status.state != "closed"]


async def current_announcement(session: AsyncSession, *, now: datetime) -> AnnouncementStatus | None:
    """The announcement the accounts are waiting for: the oldest one still open."""
    return next(iter(await open_announcements(session, now=now)), None)


async def reset_events(
    session: AsyncSession, *, account_id: str | None, since: datetime
) -> list[tuple[QuotaResetEvent, QuotaResetAnnouncement | None]]:
    """Detected resets since ``since``, newest first, each with the announcement it belongs to."""
    statement = (
        select(QuotaResetEvent, QuotaResetAnnouncement)
        .outerjoin(QuotaResetAnnouncement, QuotaResetAnnouncement.id == QuotaResetEvent.announcement_id)
        .where(_TRACKED_RESET, QuotaResetEvent.observed_at >= since)
        .order_by(QuotaResetEvent.observed_at.desc())
    )
    if account_id is not None:
        statement = statement.where(QuotaResetEvent.account_id == account_id)
    return [(event, announcement) for event, announcement in await session.execute(statement)]


def _state(
    announcement: QuotaResetAnnouncement,
    observable: Collection[str],
    reset_accounts: Collection[str],
    now: datetime,
    *,
    has_resets: bool,
) -> AnnouncementState:
    if (
        announcement.closed_at is not None
        or now > match_window(announcement)[1]
        or (observable and len(reset_accounts) == len(observable))
        or lapsed(announcement, has_resets=has_resets)
    ):
        return "closed"
    if reset_accounts:
        return "rolling"
    if announcement.confirmed_at is not None:
        return "confirmed"
    return "overdue" if announcement.resets_at is not None and now >= announcement.resets_at else "upcoming"
