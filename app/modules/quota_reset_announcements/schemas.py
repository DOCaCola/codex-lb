from __future__ import annotations

from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit

from pydantic import AwareDatetime, Field, field_validator

from app.modules.shared.schemas import DashboardModel

COMMENT_MAX_LENGTH = 120

# upcoming: waiting. confirmed: the provider confirmed the rollout, no account has reset yet.
# rolling: some accounts have reset. overdue: the announced time passed without a reset.
AnnouncementState = Literal["upcoming", "confirmed", "rolling", "overdue", "closed"]
FeedProvider = Literal["tokenusage", "codexreset", "nextreset"]
# sighting: a new reset post. announcement and confirmation: what the post says.
# detail: the deadline and text of a post another tracker reported.
SourceRole = Literal["sighting", "announcement", "confirmation", "detail"]
# The detected kinds, and announced for a surprise reset that belongs to an announcement.
ResetEventKind = Literal["scheduled", "unexpected", "redeemed", "announced"]


class QuotaResetAnnouncementObservationResponse(DashboardModel):
    account_id: str
    window: str
    window_minutes: int | None
    observed_at: datetime


class QuotaResetAnnouncementSourceResponse(DashboardModel):
    provider: FeedProvider
    role: SourceRole
    post_id: str
    post_url: str
    posted_at: datetime
    first_seen_at: datetime
    expected_at: datetime | None
    expired: bool


class QuotaResetAnnouncementResponse(DashboardModel):
    id: str
    # Null while the announcement names no time.
    resets_at: datetime | None
    announced_at: datetime
    confirmed_at: datetime | None
    # The latest moment a surprise reset still counts towards the announcement.
    open_until: datetime
    comment: str | None
    url: str | None
    state: AnnouncementState
    # True once the operator saved the entry: trackers then leave its time, comment and link alone.
    operator_edited: bool
    accounts_total: int
    accounts_reset: int
    observations: list[QuotaResetAnnouncementObservationResponse]
    sources: list[QuotaResetAnnouncementSourceResponse]


class QuotaResetAnnouncementsResponse(DashboardModel):
    announcements: list[QuotaResetAnnouncementResponse]


class QuotaResetAnnouncementUpdate(DashboardModel):
    resets_at: AwareDatetime | None = None
    comment: str | None = Field(default=None, max_length=COMMENT_MAX_LENGTH)
    url: str | None = Field(default=None, max_length=2048)

    @field_validator("comment", "url")
    @classmethod
    def _blank_is_unset(cls, value: str | None) -> str | None:
        stripped = value.strip() if value is not None else ""
        return stripped or None

    @field_validator("url")
    @classmethod
    def _http_link(cls, value: str | None) -> str | None:
        if value is not None:
            parts = urlsplit(value)
            if parts.scheme not in ("http", "https") or not parts.netloc:
                raise ValueError("The link must be an http or https URL")
        return value


class QuotaResetEventResponse(DashboardModel):
    id: str
    account_id: str
    window: str
    window_minutes: int | None
    kind: ResetEventKind
    used_percent_before: float
    used_percent_after: float
    observed_at: datetime
    announcement_id: str | None
    comment: str | None
    url: str | None


class QuotaResetEventsResponse(DashboardModel):
    events: list[QuotaResetEventResponse]


class QuotaResetFeedResponse(DashboardModel):
    provider: FeedProvider
    enabled: bool
    checked_at: datetime | None
    succeeded_at: datetime | None
    # When the tracker last refreshed its own data.
    data_at: datetime | None
    error: str | None


class QuotaResetFeedsResponse(DashboardModel):
    feeds: list[QuotaResetFeedResponse]


class QuotaResetFeedUpdate(DashboardModel):
    enabled: bool
