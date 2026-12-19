from __future__ import annotations

import asyncio
import contextlib
import logging

from app.core.scheduling.leader_election import get_leader_election
from app.core.utils.time import utcnow
from app.db.models import QuotaResetFeed
from app.db.session import get_background_session, sqlite_writer_section
from app.modules.quota_reset_announcements.feed_engine import apply_signals
from app.modules.quota_reset_announcements.feed_providers import (
    FEED_INTERVALS,
    FeedError,
    FeedReport,
    FeedResponse,
    fetch_feed,
    parse_feed,
)
from app.modules.quota_reset_announcements.schemas import FeedProvider
from app.modules.quota_reset_announcements.service import FEED_PROVIDERS, feed_row

logger = logging.getLogger(__name__)
TICK_SECONDS = 60
# A check is due when its interval has passed, give or take the time a tick itself takes.
_TICK_SLACK_SECONDS = 5


class QuotaResetFeedScheduler:
    """Reads the public trackers of reset announcements and keeps the entries current."""

    def __init__(self) -> None:
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="quota-reset-feeds")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def poll_once(self) -> None:
        for provider in FEED_PROVIDERS:
            try:
                await self.poll(provider)
            except Exception:
                logger.exception("quota_reset_feed_failed provider=%s", provider)

    async def poll(self, provider: FeedProvider) -> None:
        """Check one tracker if it is enabled and due, and record the outcome."""
        now = utcnow()
        async with get_background_session() as session:
            feed = await session.get(QuotaResetFeed, provider)
            etag = feed.etag if feed is not None else None
            if feed is not None and (
                not feed.enabled
                or (
                    feed.checked_at is not None
                    and (now - feed.checked_at).total_seconds() < FEED_INTERVALS[provider] - _TICK_SLACK_SECONDS
                )
            ):
                return
        response: FeedResponse | None = None
        report: FeedReport | None = None
        error: str | None = None
        try:
            response = await fetch_feed(provider, etag)
            if response is not None:
                report = parse_feed(provider, response.body, now)
        except FeedError as exc:
            error = str(exc)
            logger.warning("quota_reset_feed_unavailable provider=%s reason=%s", provider, error)
        async with get_background_session() as session:
            async with sqlite_writer_section():
                if report is not None:
                    await apply_signals(session, report.signals, now=now)
                feed = await feed_row(session, provider)
                feed.checked_at = now
                feed.error = error
                if error is None:
                    feed.succeeded_at = now
                if response is not None and report is not None:
                    feed.etag = response.etag
                    feed.data_at = report.data_at
                await session.commit()

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(TICK_SECONDS)
            try:
                await get_leader_election().run_if_leader(self.poll_once)
            except Exception:
                logger.exception("quota_reset_feed_cycle_failed")


def build_quota_reset_feed_scheduler() -> QuotaResetFeedScheduler:
    return QuotaResetFeedScheduler()
