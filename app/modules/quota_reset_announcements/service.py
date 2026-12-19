"""Announcements that every Codex account's limits will reset.

OpenAI announces these resets ahead of time, often without an exact schedule. An
entry gives projections the expected time when one is known and labels the
surprise resets that follow. It never changes an account or its routing. Entries
come from the operator or from public trackers of the announcing posts.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Literal, get_args
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.utils.time import to_utc_naive, utcnow
from app.db.models import QuotaResetAnnouncement, QuotaResetEvent, QuotaResetFeed
from app.db.session import sqlite_writer_section
from app.modules.quota_reset_announcements.repository import (
    AnnouncementStatus,
    announcement_statuses,
    attribute_unclaimed_resets,
    current_announcement,
    reset_events,
)
from app.modules.quota_reset_announcements.schemas import FeedProvider, QuotaResetAnnouncementUpdate

# Closed announcements and detected resets stay listed this long for charts and the reset history.
HISTORY = timedelta(days=90)
FEED_PROVIDERS: tuple[FeedProvider, ...] = get_args(FeedProvider)


class AnnouncementTimePassedError(ValueError):
    pass


class QuotaResetAnnouncementService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def announcements(self) -> list[AnnouncementStatus]:
        now = utcnow()
        return await announcement_statuses(self._session, since=now - HISTORY, now=now)

    async def save(self, payload: QuotaResetAnnouncementUpdate) -> Literal["created", "updated"]:
        """Create the current announcement or edit it. A new or moved time must lie ahead.

        The saved time, comment and link are the operator's from then on.
        """
        now = utcnow()
        resets_at = to_utc_naive(payload.resets_at) if payload.resets_at is not None else None
        async with sqlite_writer_section():
            status = await current_announcement(self._session, now=now)
            current = status.announcement if status is not None else None
            if resets_at is not None and resets_at <= now and (current is None or current.resets_at != resets_at):
                raise AnnouncementTimePassedError("The announced reset time must be in the future")
            if current is None:
                current = QuotaResetAnnouncement(id=str(uuid4()), created_at=now, announced_at=now)
                self._session.add(current)
            current.resets_at = resets_at
            current.comment = payload.comment
            current.url = payload.url
            current.operator_edited_at = now
            await self._session.flush()
            await attribute_unclaimed_resets(self._session, current)
            await self._session.commit()
        return "created" if status is None else "updated"

    async def remove(self) -> bool:
        """Remove the current announcement.

        An entry with observed resets or a reported post is closed and kept: the
        resets stay on record, and the trackers do not open it again.
        """
        now = utcnow()
        async with sqlite_writer_section():
            status = await current_announcement(self._session, now=now)
            if status is None:
                return False
            if status.events or status.sources or status.announcement.post_id is not None:
                status.announcement.closed_at = now
            else:
                await self._session.delete(status.announcement)
            await self._session.commit()
        return True

    async def events(self, account_id: str | None) -> list[tuple[QuotaResetEvent, QuotaResetAnnouncement | None]]:
        return await reset_events(self._session, account_id=account_id, since=utcnow() - HISTORY)

    async def feeds(self) -> list[QuotaResetFeed]:
        """Every tracker with its switch and last check. A tracker never checked yet is enabled."""
        rows = {row.provider: row for row in await self._session.scalars(select(QuotaResetFeed))}
        return [rows.get(provider) or QuotaResetFeed(provider=provider, enabled=True) for provider in FEED_PROVIDERS]

    async def set_feed_enabled(self, provider: FeedProvider, enabled: bool) -> None:
        async with sqlite_writer_section():
            await feed_row(self._session, provider, enabled=enabled)
            await self._session.commit()


async def feed_row(session: AsyncSession, provider: FeedProvider, *, enabled: bool | None = None) -> QuotaResetFeed:
    """The stored row of a tracker, created on first use. ``enabled`` sets its switch."""
    row = await session.get(QuotaResetFeed, provider)
    if row is None:
        row = QuotaResetFeed(provider=provider, enabled=True)
        session.add(row)
    if enabled is not None:
        row.enabled = enabled
    return row
