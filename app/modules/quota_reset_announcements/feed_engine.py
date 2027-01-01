"""Turns the trackers' reports about X posts into announcement entries.

Posts are the identity: an entry is found by its announcing post, or by any
post a tracker linked to it. A report opens an entry only while its reset is
pending. Everything an entry shows is derived from the reports, until the
operator saves it. Only resets observed on our own accounts complete an entry.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import datetime
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import QuotaResetAnnouncement, QuotaResetAnnouncementSource
from app.modules.quota_reset_announcements.feed_providers import Signal
from app.modules.quota_reset_announcements.repository import (
    MATCH_AFTER,
    attribute_unclaimed_resets,
    match_window,
    statuses_of,
)
from app.modules.quota_reset_announcements.schemas import COMMENT_MAX_LENGTH, SourceRole

# Reports about one post are read in this order, so the entry a post announces exists before the post joins it.
_ROLE_ORDER: dict[SourceRole, int] = {"announcement": 0, "sighting": 1, "confirmation": 2, "detail": 3}
_LINK = re.compile(r"https?://\S+")


def post_comment(text: str) -> str | None:
    """A post's text as an entry comment: without links, on one line, within the comment length."""
    cleaned = " ".join(_LINK.sub("", text).split())
    if len(cleaned) > COMMENT_MAX_LENGTH:
        cleaned = cleaned[: COMMENT_MAX_LENGTH - 1].rstrip() + "…"
    return cleaned or None


class _Entries:
    """The announcements and reported posts, held in memory for one pass over a tracker's reports."""

    def __init__(self, session: AsyncSession, now: datetime) -> None:
        self._session = session
        self._now = now
        self._announcements: list[QuotaResetAnnouncement] = []
        self._sources: dict[tuple[str, str, str], QuotaResetAnnouncementSource] = {}
        # Entries that no longer wait for resets, with the moment that settled them when
        # follow-up posts may still arrive: the operator's removal or the last observed reset.
        self._settled: dict[str, datetime | None] = {}
        # When the first of our accounts reset for an entry.
        self._rollout_began: dict[str, datetime] = {}
        # The resets announced next inside one tracked event, by the event's announcing post:
        # when each was announced and its own entry, oldest first.
        self._next_resets: dict[str, list[tuple[datetime, QuotaResetAnnouncement]]] = {}
        # Entries whose reports changed, and those whose matching window moved.
        self.changed: dict[str, QuotaResetAnnouncement] = {}
        self.rewindowed: dict[str, QuotaResetAnnouncement] = {}

    async def load(self) -> None:
        self._announcements = list(await self._session.scalars(select(QuotaResetAnnouncement)))
        self._sources = {
            (source.provider, source.post_id, source.role): source
            for source in await self._session.scalars(select(QuotaResetAnnouncementSource))
        }
        for status in await statuses_of(self._session, self._announcements, self._now):
            if status.events:
                self._rollout_began[status.announcement.id] = status.events[0].observed_at
            if status.state == "closed":
                last_reset = status.events[-1].observed_at if status.events else None
                self._settled[status.announcement.id] = status.announcement.closed_at or last_reset

    def _by_post(self, post_id: str) -> QuotaResetAnnouncement | None:
        return next((entry for entry in self._announcements if entry.post_id == post_id), None)

    def _linked(self, post_id: str) -> QuotaResetAnnouncement | None:
        """The newest entry a tracker linked the post to."""
        ids = {source.announcement_id for source in self._sources.values() if source.post_id == post_id}
        return _newest(entry for entry in self._announcements if entry.id in ids)

    def _by_event(self, signal: Signal) -> QuotaResetAnnouncement | None:
        """The entry of the reset a tracked event was about before the reported post."""
        assert signal.announcing_post_id is not None
        for announced_at, entry in reversed(self._next_resets.get(signal.announcing_post_id, [])):
            if announced_at < signal.posted_at:
                return entry
        return self._by_post(signal.announcing_post_id)

    def _unposted(self) -> QuotaResetAnnouncement | None:
        """The entry the operator made that waits for its announcing post."""
        return _newest(
            entry for entry in self._announcements if entry.post_id is None and entry.id not in self._settled
        )

    def _about(self, posted_at: datetime, *, fresh: bool) -> QuotaResetAnnouncement | None:
        """The newest entry a post without a known announcement is about.

        That is an entry waiting for its reset when the post was made, or one settled
        within the last day: a provider often confirms a reset after the accounts
        received it, and a removed entry keeps taking its follow-up posts.
        """

        def takes(entry: QuotaResetAnnouncement) -> bool:
            if entry.id not in self._settled:
                unposted = entry.post_id is None and fresh
                return unposted or entry.announced_at <= posted_at <= match_window(entry)[1]
            settled_at = self._settled[entry.id]
            return settled_at is not None and entry.announced_at <= posted_at <= settled_at + MATCH_AFTER

        return _newest(entry for entry in self._announcements if takes(entry))

    async def _open(self, post_id: str, announced_at: datetime) -> QuotaResetAnnouncement:
        entry = QuotaResetAnnouncement(
            id=str(uuid4()), created_at=self._now, announced_at=announced_at, post_id=post_id
        )
        self._session.add(entry)
        await self._session.flush()
        self._announcements.append(entry)
        self.rewindowed[entry.id] = entry
        return entry

    async def _next_reset(self, signal: Signal, previous: QuotaResetAnnouncement) -> QuotaResetAnnouncement | None:
        """The entry of a further reset the post announces, when the tracker filed it under ``previous``.

        Once the first account has reset, a new announcement cannot be about that reset any more.
        """
        if signal.post_id == signal.announcing_post_id or signal.updates_time:
            return None
        entry = self._by_post(signal.post_id)
        if entry is None:
            began = self._rollout_began.get(previous.id)
            if not signal.live or began is None or signal.posted_at <= began:
                return None
            entry = await self._adopt_or_open(signal.post_id, signal.posted_at)
        assert signal.announcing_post_id is not None
        self._next_resets.setdefault(signal.announcing_post_id, []).append((signal.posted_at, entry))
        return entry

    async def _adopt_or_open(self, post_id: str, announced_at: datetime) -> QuotaResetAnnouncement:
        """The operator's entry that waits for its announcing post, or a new one."""
        adopted = self._unposted()
        if adopted is None:
            return await self._open(post_id, announced_at)
        adopted.post_id = post_id
        if announced_at < adopted.announced_at:
            adopted.announced_at = announced_at
            self.rewindowed[adopted.id] = adopted
        return adopted

    async def _reset_after(self, signal: Signal, previous: QuotaResetAnnouncement) -> QuotaResetAnnouncement | None:
        """The entry of a further reset a post announces that was read as a follow-up to ``previous``.

        A deadline still ahead of a post made after every account reset can only be that of another reset.
        """
        if signal.role != "detail" or signal.expected_at is None or previous.closed_at is not None:
            return None
        completed_at = self._settled.get(previous.id)
        if completed_at is None or not completed_at < signal.posted_at < signal.expected_at:
            return None
        if any(post_id == signal.post_id and role == "confirmation" for _, post_id, role in self._sources):
            return None
        return await self._adopt_or_open(signal.post_id, signal.posted_at)

    async def target(self, signal: Signal) -> QuotaResetAnnouncement | None:
        """The entry a report belongs to. None when it is about a reset that is no longer pending."""
        if signal.role == "announcement":
            assert signal.announcing_post_id is not None and signal.announced_at is not None
            found = self._by_event(signal)
            if found is None and signal.updates_time:
                # The new time can name a later post of the announcement than the one the entry has.
                found = self._linked(signal.announcing_post_id)
            if found is not None:
                return await self._next_reset(signal, found) or found
            if (found := self._by_post(signal.post_id)) is not None:
                # The entry was opened from a later post of this announcement.
                found.post_id, found.announced_at = signal.announcing_post_id, signal.announced_at
                self.rewindowed[found.id] = found
            if found is not None or not signal.live:
                return found
            return await self._adopt_or_open(signal.announcing_post_id, signal.announced_at)
        if signal.announcing_post_id is not None and (found := self._by_event(signal)) is not None:
            return found
        if (found := self._by_post(signal.post_id)) is not None:
            return found
        if (found := self._linked(signal.post_id)) is not None:
            return await self._reset_after(signal, found) or found
        # Codex Reset cannot open an entry for a post no other tracker reported.
        # A confirmation of a named announcement belongs to that one only.
        if signal.role == "detail" or signal.announcing_post_id is not None:
            return None
        found = self._about(signal.posted_at, fresh=signal.live)
        if found is not None or not signal.live:
            return found
        return await self._open(signal.post_id, signal.posted_at)

    def record(self, signal: Signal, entry: QuotaResetAnnouncement) -> None:
        key = (signal.provider, signal.post_id, signal.role)
        source = self._sources.get(key)
        if source is None:
            source = QuotaResetAnnouncementSource(
                provider=signal.provider, post_id=signal.post_id, role=signal.role, first_seen_at=self._now
            )
            self._session.add(source)
            self._sources[key] = source
            self.changed[entry.id] = entry
        elif source.announcement_id != entry.id:
            previous = next(item for item in self._announcements if item.id == source.announcement_id)
            self.changed[previous.id] = previous
        reported: dict[str, str | datetime | bool | None] = {
            "announcement_id": entry.id,
            "post_url": signal.post_url,
            "posted_at": signal.posted_at,
            "expired": signal.expired,
        }
        if not signal.superseded:
            reported |= {"expected_at": signal.expected_at, "post_text": signal.text}
        for field, value in reported.items():
            if getattr(source, field, None) != value:
                setattr(source, field, value)
                self.changed[entry.id] = entry

    def resolve(self, entry: QuotaResetAnnouncement) -> None:
        """Derive what the entry shows from its reports, newest post first.

        The time, comment and link stay as they are once the operator saved the entry or its resets are over.
        """
        reports = sorted(
            (source for source in self._sources.values() if source.announcement_id == entry.id),
            key=lambda source: source.posted_at,
            reverse=True,
        )
        window = match_window(entry)
        if entry.operator_edited_at is None and entry.id not in self._settled and reports:
            entry.resets_at = _first(
                source.expected_at
                for source in sorted(
                    reports, key=lambda source: (source.posted_at, source.role != "detail"), reverse=True
                )
                if source.role in ("announcement", "detail")
            )
            text = _first(
                source.post_text for role in ("detail", "announcement") for source in reports if source.role == role
            )
            entry.comment = post_comment(text) if text is not None else None
            announcing = [source for source in reports if source.post_id == entry.post_id] or reports
            # TokenUsage links a post without its author's handle.
            entry.url = min(announcing, key=lambda source: source.provider == "tokenusage").post_url
        confirmations = [source.posted_at for source in reports if source.role == "confirmation"]
        entry.confirmed_at = min(confirmations) if confirmations else None
        if any(source.expired for source in reports):
            entry.expired_at = entry.expired_at or self._now
        else:
            entry.expired_at = None
        if match_window(entry) != window:
            self.rewindowed[entry.id] = entry


def _first[T](values: Iterable[T | None]) -> T | None:
    return next((value for value in values if value), None)


def _newest(entries: Iterable[QuotaResetAnnouncement]) -> QuotaResetAnnouncement | None:
    ordered = sorted(entries, key=lambda entry: entry.announced_at)
    return ordered[-1] if ordered else None


async def apply_signals(session: AsyncSession, signals: Iterable[Signal], *, now: datetime) -> None:
    """Record a tracker's reports and bring the entries they belong to up to date.

    An entry the operator removed keeps collecting its posts, so they never open it again, and stays closed.
    """
    entries = _Entries(session, now)
    await entries.load()
    for signal in sorted(signals, key=lambda signal: (signal.posted_at, _ROLE_ORDER[signal.role])):
        entry = await entries.target(signal)
        if entry is not None:
            entries.record(signal, entry)
    for entry in entries.changed.values():
        if entry.closed_at is None:
            entries.resolve(entry)
    await session.flush()
    for entry in entries.rewindowed.values():
        if entry.closed_at is None:
            await attribute_unclaimed_resets(session, entry)
