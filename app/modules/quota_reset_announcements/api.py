"""Operator-entered announcements of a reset for every Codex account."""

from __future__ import annotations

from fastapi import APIRouter, Depends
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
    QuotaResetAnnouncementObservationResponse,
    QuotaResetAnnouncementResponse,
    QuotaResetAnnouncementsResponse,
    QuotaResetAnnouncementUpdate,
)
from app.modules.quota_reset_announcements.service import AnnouncementTimePassedError, QuotaResetAnnouncementService

router = APIRouter(
    prefix="/api/quota-reset-announcements",
    tags=["dashboard"],
    dependencies=[
        Depends(validate_dashboard_session),
        Depends(set_dashboard_error_format),
    ],
)


async def _announcements(service: QuotaResetAnnouncementService) -> QuotaResetAnnouncementsResponse:
    return QuotaResetAnnouncementsResponse(
        announcements=[
            QuotaResetAnnouncementResponse(
                id=status.announcement.id,
                resets_at=status.announcement.resets_at,
                comment=status.announcement.comment,
                url=status.announcement.url,
                state=status.state,
                accounts_total=status.accounts_total,
                accounts_reset=status.accounts_reset,
                observations=[
                    QuotaResetAnnouncementObservationResponse(
                        account_id=observation.account_id,
                        window=observation.window,
                        window_minutes=observation.window_minutes,
                        observed_at=observation.observed_at,
                    )
                    for observation in status.observations
                ],
            )
            for status in await service.announcements()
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
        details={"resets_at": payload.resets_at.isoformat()},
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
