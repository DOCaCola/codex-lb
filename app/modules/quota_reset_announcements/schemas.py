from __future__ import annotations

from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit

from pydantic import AwareDatetime, Field, field_validator

from app.modules.shared.schemas import DashboardModel

COMMENT_MAX_LENGTH = 120

AnnouncementState = Literal["upcoming", "rolling", "overdue", "closed"]


class QuotaResetAnnouncementObservationResponse(DashboardModel):
    account_id: str
    window: str
    window_minutes: int | None
    observed_at: datetime


class QuotaResetAnnouncementResponse(DashboardModel):
    id: str
    resets_at: datetime
    comment: str | None
    url: str | None
    state: AnnouncementState
    accounts_total: int
    accounts_reset: int
    observations: list[QuotaResetAnnouncementObservationResponse]


class QuotaResetAnnouncementsResponse(DashboardModel):
    announcements: list[QuotaResetAnnouncementResponse]


class QuotaResetAnnouncementUpdate(DashboardModel):
    resets_at: AwareDatetime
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
