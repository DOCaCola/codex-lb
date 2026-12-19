"""Announced resets of every Codex account, the resets detected on accounts, and the trackers of announcements."""

from __future__ import annotations

from typing import cast

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit.service import AuditActor, AuditService
from app.core.auth.dashboard_access import DashboardPrincipal, Permission
from app.core.auth.dependencies import (
    require_dashboard_permission,
    require_dashboard_write_access,
    set_dashboard_error_format,
    validate_dashboard_session,
)
from app.core.exceptions import DashboardBadRequestError, DashboardNotFoundError
from app.db.session import get_session
from app.modules.quota_reset_announcements.schemas import (
    FeedProvider,
    QuotaResetAnnouncementObservationResponse,
    QuotaResetAnnouncementResponse,
    QuotaResetAnnouncementSourceResponse,
    QuotaResetAnnouncementsResponse,
    QuotaResetAnnouncementUpdate,
    QuotaResetEventResponse,
    QuotaResetEventsResponse,
    QuotaResetFeedResponse,
    QuotaResetFeedsResponse,
    QuotaResetFeedUpdate,
    ResetEventKind,
    SourceRole,
)
from app.modules.quota_reset_announcements.service import AnnouncementTimePassedError, QuotaResetAnnouncementService

_DASHBOARD = [Depends(validate_dashboard_session), Depends(set_dashboard_error_format)]

router = APIRouter(prefix="/api/quota-reset-announcements", tags=["dashboard"], dependencies=_DASHBOARD)
events_router = APIRouter(prefix="/api/quota-reset-events", tags=["dashboard"], dependencies=_DASHBOARD)
feeds_router = APIRouter(prefix="/api/settings/quota-reset-feeds", tags=["dashboard"], dependencies=_DASHBOARD)


async def _announcements(service: QuotaResetAnnouncementService) -> QuotaResetAnnouncementsResponse:
    return QuotaResetAnnouncementsResponse(
        announcements=[
            QuotaResetAnnouncementResponse(
                id=status.announcement.id,
                resets_at=status.announcement.resets_at,
                announced_at=status.announcement.announced_at,
                confirmed_at=status.announcement.confirmed_at,
                open_until=status.open_until,
                comment=status.announcement.comment,
                url=status.announcement.url,
                state=status.state,
                operator_edited=status.announcement.operator_edited_at is not None,
                accounts_total=status.accounts_total,
                accounts_reset=status.accounts_reset,
                observations=[
                    QuotaResetAnnouncementObservationResponse(
                        account_id=event.account_id,
                        window=event.window,
                        window_minutes=event.window_minutes,
                        observed_at=event.observed_at,
                    )
                    for event in status.events
                ],
                sources=[
                    QuotaResetAnnouncementSourceResponse(
                        provider=cast(FeedProvider, source.provider),
                        role=cast(SourceRole, source.role),
                        post_id=source.post_id,
                        post_url=source.post_url,
                        posted_at=source.posted_at,
                        first_seen_at=source.first_seen_at,
                        expected_at=source.expected_at,
                        expired=source.expired,
                    )
                    for source in status.sources
                ],
            )
            for status in await service.announcements()
        ]
    )


async def _feeds(service: QuotaResetAnnouncementService) -> QuotaResetFeedsResponse:
    return QuotaResetFeedsResponse(
        feeds=[
            QuotaResetFeedResponse(
                provider=cast(FeedProvider, feed.provider),
                enabled=feed.enabled,
                checked_at=feed.checked_at,
                succeeded_at=feed.succeeded_at,
                data_at=feed.data_at,
                error=feed.error,
            )
            for feed in await service.feeds()
        ]
    )


@router.get(
    "",
    response_model=QuotaResetAnnouncementsResponse,
    dependencies=[Depends(require_dashboard_permission(Permission.ACCOUNTS_READ))],
)
async def list_announcements(session: AsyncSession = Depends(get_session)) -> QuotaResetAnnouncementsResponse:
    return await _announcements(QuotaResetAnnouncementService(session))


@router.put(
    "/current",
    response_model=QuotaResetAnnouncementsResponse,
    dependencies=[Depends(require_dashboard_permission(Permission.OPS_WRITE))],
)
async def save_announcement(
    payload: QuotaResetAnnouncementUpdate,
    principal: DashboardPrincipal = Depends(require_dashboard_write_access),
    session: AsyncSession = Depends(get_session),
) -> QuotaResetAnnouncementsResponse:
    service = QuotaResetAnnouncementService(session)
    try:
        result = await service.save(payload)
    except AnnouncementTimePassedError as exc:
        raise DashboardBadRequestError(str(exc), code="announced_reset_time_passed") from exc
    AuditService.log_async(
        f"quota_reset_announcement_{result}",
        actor=AuditActor.from_principal(principal),
        details={"resets_at": payload.resets_at.isoformat() if payload.resets_at is not None else None},
    )
    return await _announcements(service)


@router.delete(
    "/current",
    response_model=QuotaResetAnnouncementsResponse,
    dependencies=[Depends(require_dashboard_permission(Permission.OPS_WRITE))],
)
async def remove_announcement(
    principal: DashboardPrincipal = Depends(require_dashboard_write_access),
    session: AsyncSession = Depends(get_session),
) -> QuotaResetAnnouncementsResponse:
    service = QuotaResetAnnouncementService(session)
    if not await service.remove():
        raise DashboardNotFoundError("No announced reset is open", code="announced_reset_not_found")
    AuditService.log_async("quota_reset_announcement_removed", actor=AuditActor.from_principal(principal))
    return await _announcements(service)


@events_router.get(
    "",
    response_model=QuotaResetEventsResponse,
    dependencies=[Depends(require_dashboard_permission(Permission.ACCOUNTS_READ))],
)
async def list_reset_events(
    account_id: str | None = Query(default=None, alias="accountId"),
    session: AsyncSession = Depends(get_session),
) -> QuotaResetEventsResponse:
    """The resets detected on Codex accounts, newest first."""
    return QuotaResetEventsResponse(
        events=[
            QuotaResetEventResponse(
                id=event.id,
                account_id=event.account_id,
                window=event.window,
                window_minutes=event.window_minutes,
                kind="announced" if announcement is not None else cast(ResetEventKind, event.kind),
                used_percent_before=event.used_percent_before,
                used_percent_after=event.used_percent_after,
                observed_at=event.observed_at,
                announcement_id=event.announcement_id,
                comment=announcement.comment if announcement is not None else None,
                url=announcement.url if announcement is not None else None,
            )
            for event, announcement in await QuotaResetAnnouncementService(session).events(account_id)
        ]
    )


@feeds_router.get("", response_model=QuotaResetFeedsResponse)
async def list_feeds(session: AsyncSession = Depends(get_session)) -> QuotaResetFeedsResponse:
    return await _feeds(QuotaResetAnnouncementService(session))


@feeds_router.put(
    "/{provider}",
    response_model=QuotaResetFeedsResponse,
    dependencies=[Depends(require_dashboard_permission(Permission.OPS_WRITE))],
)
async def set_feed(
    provider: FeedProvider,
    payload: QuotaResetFeedUpdate,
    principal: DashboardPrincipal = Depends(require_dashboard_write_access),
    session: AsyncSession = Depends(get_session),
) -> QuotaResetFeedsResponse:
    service = QuotaResetAnnouncementService(session)
    await service.set_feed_enabled(provider, payload.enabled)
    AuditService.log_async(
        "quota_reset_feed_updated",
        actor=AuditActor.from_principal(principal),
        details={"provider": provider, "enabled": payload.enabled},
    )
    return await _feeds(service)
