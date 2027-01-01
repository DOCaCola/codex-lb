"""Public trackers of OpenAI's reset announcements, read as signals about X posts.

Three independent services watch the announcing account. Each reports a different
part: TokenUsage sees a new post first, Codex Reset reads its deadline and text,
and NextReset follows an announcement until it is confirmed or lapses. Only resets
for every account are read. Grants of banked reset credits are ignored.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import aiohttp
from pydantic import AwareDatetime, BaseModel, Field, ValidationError

from app import __version__
from app.core.clients.http import lease_model_source_session, read_capped
from app.modules.quota_reset_announcements.repository import MATCH_AFTER
from app.modules.quota_reset_announcements.schemas import FeedProvider, SourceRole

USER_AGENT = f"codex-lb/{__version__} (+https://github.com/DOCaCola/codex-lb)"
FEED_URLS: dict[FeedProvider, str] = {
    "tokenusage": "https://tokenusage.dev/api/resets",
    "codexreset": "https://codex-reset.com/api/forecast",
    "nextreset": "https://nextreset.org/api/v1/events.json",
}
# Seconds between two checks. NextReset asks for five minutes, Codex Reset for one.
FEED_INTERVALS: dict[FeedProvider, int] = {"tokenusage": 60, "codexreset": 60, "nextreset": 300}
MAX_BODY_BYTES = 4 * 1024 * 1024
# A post first sighted this long after it was published is a backfill, not news.
SIGHTING_FRESH = timedelta(hours=24)
_STATUS_ID = re.compile(r"/status/(\d+)")
_ANNOUNCEMENT_GROUP = re.compile(r"source-(\d+)")
# X post IDs carry their publication time: milliseconds since this moment, above 22 other bits.
_POST_ID_EPOCH = datetime(2010, 11, 4, 1, 42, 54, 657000)


class FeedError(ValueError):
    """A tracker could not be read. The message is shown in the settings."""


@dataclass(frozen=True, slots=True)
class Signal:
    """What one tracker reports about one X post. Times are naive UTC."""

    provider: FeedProvider
    role: SourceRole
    post_id: str
    post_url: str
    posted_at: datetime
    # True when the report may open an entry: the post is fresh or its reset is still pending.
    live: bool = False
    # The post that announced the reset this report is about, when the tracker names it.
    announcing_post_id: str | None = None
    announced_at: datetime | None = None
    expected_at: datetime | None = None
    text: str | None = None
    # The tracker saw the announcement lapse without a confirmation.
    expired: bool = False
    # The post only changes the time of a reset announced before.
    updates_time: bool = False
    # A later post of the same tracked reset gives its time and text now, so this report has none.
    superseded: bool = False


@dataclass(frozen=True, slots=True)
class FeedReport:
    signals: list[Signal]
    # When the tracker last refreshed its own data.
    data_at: datetime | None


@dataclass(frozen=True, slots=True)
class FeedResponse:
    body: bytes
    etag: str | None


def _naive(value: datetime) -> datetime:
    return value.astimezone(UTC).replace(tzinfo=None)


def _optional(value: datetime | None) -> datetime | None:
    return _naive(value) if value is not None else None


def _published_at(post_id: str) -> datetime:
    return (_POST_ID_EPOCH + timedelta(milliseconds=int(post_id) >> 22)).replace(microsecond=0)


class _TokenUsageReset(BaseModel):
    post_id: str = Field(alias="postId")
    url: str
    posted_at: AwareDatetime = Field(alias="postedAt")
    reset_type: str = Field(alias="resetType")


class _TokenUsage(BaseModel):
    last_polled_at: AwareDatetime | None = Field(default=None, alias="lastPolledAt")
    resets: list[_TokenUsageReset]


def parse_tokenusage(body: bytes, now: datetime) -> FeedReport:
    data = _TokenUsage.model_validate_json(body)
    return FeedReport(
        signals=[
            Signal(
                provider="tokenusage",
                role="sighting",
                post_id=reset.post_id,
                post_url=reset.url,
                posted_at=_naive(reset.posted_at),
                live=_naive(reset.posted_at) >= now - SIGHTING_FRESH,
            )
            for reset in data.resets
            if reset.reset_type == "automatic"
        ],
        data_at=_optional(data.last_polled_at),
    )


class _CodexResetWindow(BaseModel):
    target_kind: str | None = None
    target_at: AwareDatetime | None = None


class _CodexResetSignal(BaseModel):
    tweet_id: str
    url: str
    at: AwareDatetime
    summary: str | None = None
    window: _CodexResetWindow | None = None


class _CodexReset(BaseModel):
    updated_at: AwareDatetime | None = None
    official_signal: _CodexResetSignal | None = None


def parse_codexreset(body: bytes, now: datetime) -> FeedReport:
    """The deadline and text of the post Codex Reset currently follows.

    The service does not say whether the post announces a reset for everyone,
    so its report only adds to a post another tracker reported.
    """
    data = _CodexReset.model_validate_json(body)
    signal = data.official_signal
    signals: list[Signal] = []
    if signal is not None:
        window = signal.window
        deadline = window.target_at if window is not None and window.target_kind == "deadline" else None
        signals.append(
            Signal(
                provider="codexreset",
                role="detail",
                post_id=signal.tweet_id,
                post_url=signal.url,
                posted_at=_naive(signal.at),
                expected_at=_optional(deadline),
                text=signal.summary,
            )
        )
    return FeedReport(signals=signals, data_at=_optional(data.updated_at))


class _NextResetEvidence(BaseModel):
    role: str
    source_url: str = Field(alias="sourceUrl")
    published_at: AwareDatetime = Field(alias="publishedAt")


class _NextResetEvent(BaseModel):
    reset_type: str = Field(alias="resetType")
    lifecycle: str
    expected_at: AwareDatetime | None = Field(default=None, alias="expectedAt")
    confirmed_at: AwareDatetime | None = Field(default=None, alias="confirmedAt")
    target_window_text: str | None = Field(default=None, alias="targetWindowText")
    announcement_group_id: str | None = Field(default=None, alias="announcementGroupId")
    evidence: list[_NextResetEvidence]


class _NextReset(BaseModel):
    data_as_of: AwareDatetime | None = Field(default=None, alias="dataAsOf")
    events: list[_NextResetEvent]


_ANNOUNCING_EVIDENCE = ("announcement", "timing_update")
_CONFIRMING_EVIDENCE = ("confirmation", "rollout")


def _grouped_post(event: _NextResetEvent) -> tuple[str, datetime] | None:
    """The post an event's group names, with its publication time."""
    match = _ANNOUNCEMENT_GROUP.fullmatch(event.announcement_group_id or "")
    return (match.group(1), _published_at(match.group(1))) if match is not None else None


def parse_nextreset(body: bytes, now: datetime) -> FeedReport:
    """One report per post of each event for every account.

    An event is one announced reset. Its first announcement post identifies it,
    later posts update its time or confirm it. The event's time, text and expiry
    are those of its latest announcing post. NextReset can file the next reset
    under the event of the last one and keep the old time, so a time that had
    passed when the latest post was made is left out. A confirmation can also
    arrive as an event of its own, without an announcement. So can a new time:
    the event's group then names the post that announced the reset. The group of
    an event with an announcement can name another post, so it is not used there.
    """
    data = _NextReset.model_validate_json(body)
    signals: list[Signal] = []
    for event in data.events:
        if event.reset_type != "automatic_global":
            continue
        posts = sorted(
            (
                (match.group(1), evidence)
                for evidence in event.evidence
                if (match := _STATUS_ID.search(evidence.source_url)) is not None
            ),
            key=lambda post: post[1].published_at,
        )
        announcing = next(
            (
                (post_id, _naive(evidence.published_at))
                for post_id, evidence in posts
                if evidence.role == "announcement"
            ),
            None,
        )
        updated = announcing or _grouped_post(event)
        latest = next((post_id for post_id, evidence in reversed(posts) if evidence.role in _ANNOUNCING_EVIDENCE), None)
        confirmed_at = _optional(event.confirmed_at)
        live = event.lifecycle == "scheduled" or (
            event.lifecycle == "confirmed" and confirmed_at is not None and confirmed_at >= now - MATCH_AFTER
        )
        for post_id, evidence in posts:
            if evidence.role in _ANNOUNCING_EVIDENCE and updated is not None:
                role: SourceRole = "announcement"
                about = updated
            elif evidence.role in _CONFIRMING_EVIDENCE:
                role = "confirmation"
                about = announcing
            else:
                continue
            current = role == "announcement" and post_id == latest
            ahead = event.expected_at is not None and event.expected_at > evidence.published_at
            signals.append(
                Signal(
                    provider="nextreset",
                    role=role,
                    post_id=post_id,
                    post_url=evidence.source_url,
                    posted_at=_naive(evidence.published_at),
                    live=live,
                    announcing_post_id=about[0] if about is not None else None,
                    announced_at=about[1] if about is not None else None,
                    expected_at=_optional(event.expected_at) if current and ahead else None,
                    text=event.target_window_text if current else None,
                    expired=current and event.lifecycle == "expired_unconfirmed",
                    updates_time=evidence.role == "timing_update",
                    superseded=role == "announcement" and not current,
                )
            )
    return FeedReport(signals=signals, data_at=_optional(data.data_as_of))


_PARSERS = {"tokenusage": parse_tokenusage, "codexreset": parse_codexreset, "nextreset": parse_nextreset}


def parse_feed(provider: FeedProvider, body: bytes, now: datetime) -> FeedReport:
    try:
        return _PARSERS[provider](body, now)
    except ValidationError as exc:
        raise FeedError("returned data in an unknown format") from exc


async def fetch_feed(provider: FeedProvider, etag: str | None) -> FeedResponse | None:
    """The tracker's current document, or None when it has not changed since ``etag``."""
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if etag is not None:
        headers["If-None-Match"] = etag
    try:
        async with lease_model_source_session() as session:
            async with session.get(
                FEED_URLS[provider],
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=20, connect=10),
                allow_redirects=False,
            ) as response:
                if response.status == 304:
                    return None
                if response.status != 200:
                    raise FeedError(f"returned HTTP {response.status}")
                body = await read_capped(response, MAX_BODY_BYTES)
                if len(body) > MAX_BODY_BYTES:
                    raise FeedError("returned too much data")
                return FeedResponse(body=body, etag=response.headers.get("ETag"))
    except (aiohttp.ClientError, TimeoutError) as exc:
        raise FeedError("could not be reached") from exc
