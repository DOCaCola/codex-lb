"""Operator-entered announcements that every Codex account's limits will reset.

OpenAI announces these resets ahead of time without an exact schedule. The entry
gives projections the expected time and labels the surprise resets that follow.
It never changes an account or its routing.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Literal
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.utils.time import to_utc_naive, utcnow
from app.db.models import QuotaResetAnnouncement
from app.db.session import sqlite_writer_section
from app.modules.quota_reset_announcements.repository import (
    AnnouncementStatus,
    announcement_statuses,
    open_announcement,
)
from app.modules.quota_reset_announcements.schemas import QuotaResetAnnouncementUpdate

# Closed announcements stay listed this long so charts can mark their observed resets.
HISTORY = timedelta(days=90)


class AnnouncementTimePassedError(ValueError):
    pass


class QuotaResetAnnouncementService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def announcements(self) -> list[AnnouncementStatus]:
        now = utcnow()
        return await announcement_statuses(self._session, since=now - HISTORY, now=now)

    async def save(self, payload: QuotaResetAnnouncementUpdate) -> Literal["created", "updated"]:
        """Create the open announcement or edit it. A new or moved time must lie ahead."""
        now = utcnow()
        resets_at = to_utc_naive(payload.resets_at)
        async with sqlite_writer_section():
            status = await open_announcement(self._session, now=now)
            if (status is None or status.announcement.resets_at != resets_at) and resets_at <= now:
                raise AnnouncementTimePassedError("The announced reset time must be in the future")
            if status is None:
                self._session.add(
                    QuotaResetAnnouncement(
                        id=str(uuid4()),
                        resets_at=resets_at,
                        comment=payload.comment,
                        url=payload.url,
                        created_at=now,
                    )
                )
            else:
                status.announcement.resets_at = resets_at
                status.announcement.comment = payload.comment
                status.announcement.url = payload.url
            await self._session.commit()
        return "created" if status is None else "updated"

    async def remove(self) -> bool:
        """Remove the open announcement. Resets already observed for it stay on record."""
        now = utcnow()
        async with sqlite_writer_section():
            status = await open_announcement(self._session, now=now)
            if status is None:
                return False
            if status.observations:
                status.announcement.closed_at = now
            else:
                await self._session.delete(status.announcement)
            await self._session.commit()
        return True
