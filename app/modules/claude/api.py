from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response

from app.core.audit.service import AuditActor, AuditService, AuditTarget
from app.core.auth.dashboard_access import DashboardPrincipal
from app.core.auth.dependencies import (
    require_dashboard_write_access,
    set_dashboard_error_format,
    validate_dashboard_session,
)
from app.core.exceptions import (
    DashboardBadRequestError,
    DashboardConflictError,
    DashboardNotFoundError,
    DashboardUpstreamError,
)
from app.core.usage.recent import RecentLookbacks, recent_lookbacks_query
from app.dependencies import get_claude_service
from app.modules.claude.credentials import ClaudeError
from app.modules.claude.identity import ReconnectIdentityMismatch
from app.modules.claude.reset_schemas import ConsumeGrant, ConsumeView, GrantsView
from app.modules.claude.resets import ClaudeResets
from app.modules.claude.schemas import (
    ClaudeAccountResponse,
    ClaudeAccountsResponse,
    ClaudeImport,
    ClaudeReconnect,
    ClaudeUpdate,
    OAuthComplete,
    OAuthStart,
    OAuthStarted,
)
from app.modules.claude.service import ClaudeService
from app.modules.claude.version import ClaudeVersionService, VersionPin, VersionStatus
from app.modules.claude.warmup import ClaudeWarmupFailed, ClaudeWarmupUnavailable, start_five_hour_window
from app.modules.model_sources.service import ModelSourceNotFoundError
from app.modules.model_sources.trends import ProviderTrends, read_trends

router = APIRouter(
    prefix="/api/claude-accounts",
    tags=["dashboard"],
    dependencies=[Depends(validate_dashboard_session), Depends(set_dashboard_error_format)],
)


def _audit(request: Request, principal: DashboardPrincipal, action: str, source_id: str) -> None:
    AuditService.log_async(
        action,
        actor_ip=request.client.host if request.client else None,
        actor=AuditActor.from_principal(principal),
        target=AuditTarget("model_source", source_id),
    )


def _held(exc: ReconnectIdentityMismatch) -> DashboardConflictError:
    """A reconnect with a different identity, answered with what the operator confirms."""
    return DashboardConflictError(str(exc), code=exc.code, details=exc.pending.model_dump(mode="json", by_alias=True))


@router.get("", response_model=ClaudeAccountsResponse)
async def list_accounts(
    lookbacks: RecentLookbacks = Depends(recent_lookbacks_query),
    service: ClaudeService = Depends(get_claude_service),
) -> ClaudeAccountsResponse:
    return ClaudeAccountsResponse(accounts=await service.list_accounts(lookbacks))


@router.post("/import", response_model=ClaudeAccountResponse)
async def import_account(
    payload: ClaudeImport,
    request: Request,
    principal: DashboardPrincipal = Depends(require_dashboard_write_access),
    service: ClaudeService = Depends(get_claude_service),
) -> ClaudeAccountResponse:
    try:
        result = await service.import_account(payload)
    except ClaudeError as exc:
        raise DashboardBadRequestError(str(exc), code="claude_error") from exc
    _audit(request, principal, "claude_account_imported", result.id)
    return result


@router.get("/{source_id}/trends", response_model=ProviderTrends)
async def account_trends(source_id: str, service: ClaudeService = Depends(get_claude_service)) -> ProviderTrends:
    if await service.repository.get(source_id) is None:
        raise DashboardNotFoundError("Claude account not found")
    return await read_trends(service.repository.session, source_id, quota=True)


@router.get("/{source_id}/reset-grants", response_model=GrantsView)
async def reset_grants(source_id: str, service: ClaudeService = Depends(get_claude_service)) -> GrantsView:
    try:
        return await ClaudeResets(service.repository).read(source_id)
    except ModelSourceNotFoundError as exc:
        raise DashboardNotFoundError(str(exc)) from exc
    except ClaudeError as exc:
        raise DashboardBadRequestError(str(exc), code="claude_reset_unavailable") from exc


@router.post("/{source_id}/reset-grants/consume", response_model=ConsumeView)
async def consume_reset_grant(
    source_id: str,
    payload: ConsumeGrant,
    request: Request,
    principal: DashboardPrincipal = Depends(require_dashboard_write_access),
    service: ClaudeService = Depends(get_claude_service),
) -> ConsumeView:
    try:
        result = await ClaudeResets(service.repository).consume(source_id, payload)
    except ModelSourceNotFoundError as exc:
        raise DashboardNotFoundError(str(exc)) from exc
    except ClaudeError as exc:
        raise DashboardBadRequestError(str(exc), code="claude_reset_refused") from exc
    _audit(request, principal, "claude_reset_requested", source_id)
    return result


@router.post("/oauth/start", response_model=OAuthStarted)
async def start_oauth(
    payload: OAuthStart,
    request: Request,
    principal: DashboardPrincipal = Depends(require_dashboard_write_access),
    service: ClaudeService = Depends(get_claude_service),
) -> OAuthStarted:
    try:
        result = await service.start_oauth(payload)
    except ModelSourceNotFoundError as exc:
        raise DashboardNotFoundError(str(exc)) from exc
    except ClaudeError as exc:
        raise DashboardBadRequestError(str(exc), code="claude_error") from exc
    _audit(request, principal, "claude_oauth_started", "new")
    return result


@router.post("/oauth/complete", response_model=ClaudeAccountResponse)
async def complete_oauth(
    payload: OAuthComplete,
    request: Request,
    principal: DashboardPrincipal = Depends(require_dashboard_write_access),
    service: ClaudeService = Depends(get_claude_service),
) -> ClaudeAccountResponse:
    try:
        result = await service.complete_oauth(payload)
    except ReconnectIdentityMismatch as exc:
        raise _held(exc) from exc
    except ClaudeError as exc:
        raise DashboardBadRequestError(str(exc), code="claude_error") from exc
    _audit(request, principal, "claude_account_created", result.id)
    return result


@router.get("/version", response_model=VersionStatus)
async def version_status(service: ClaudeService = Depends(get_claude_service)) -> VersionStatus:
    return await ClaudeVersionService(service.repository.session).status()


@router.patch("/version", response_model=VersionStatus)
async def pin_version(
    payload: VersionPin,
    request: Request,
    principal: DashboardPrincipal = Depends(require_dashboard_write_access),
    service: ClaudeService = Depends(get_claude_service),
) -> VersionStatus:
    versions = ClaudeVersionService(service.repository.session)
    try:
        await versions.pin(payload.version)
    except ClaudeError as exc:
        raise DashboardBadRequestError(str(exc), code="claude_error") from exc
    _audit(request, principal, "claude_version_pin_updated", "version")
    return await versions.status()


@router.patch("/{source_id}", response_model=ClaudeAccountResponse)
async def update_account(
    source_id: str,
    payload: ClaudeUpdate,
    request: Request,
    principal: DashboardPrincipal = Depends(require_dashboard_write_access),
    service: ClaudeService = Depends(get_claude_service),
) -> ClaudeAccountResponse:
    try:
        result = await service.update(source_id, payload)
    except ModelSourceNotFoundError as exc:
        raise DashboardNotFoundError(str(exc)) from exc
    except ClaudeError as exc:
        raise DashboardBadRequestError(str(exc), code="claude_error") from exc
    _audit(request, principal, "claude_account_updated", source_id)
    return result


@router.post("/{source_id}/refresh", response_model=ClaudeAccountResponse)
async def refresh_account(
    source_id: str,
    request: Request,
    principal: DashboardPrincipal = Depends(require_dashboard_write_access),
    service: ClaudeService = Depends(get_claude_service),
) -> ClaudeAccountResponse:
    try:
        result = await service.refresh(source_id)
    except ModelSourceNotFoundError as exc:
        raise DashboardNotFoundError(str(exc)) from exc
    except ClaudeError as exc:
        raise DashboardBadRequestError(str(exc), code="claude_error") from exc
    _audit(request, principal, "claude_account_refreshed", source_id)
    return result


@router.post("/{source_id}/warmup", response_model=ClaudeAccountResponse)
async def warm_up_account(
    source_id: str,
    request: Request,
    principal: DashboardPrincipal = Depends(require_dashboard_write_access),
    service: ClaudeService = Depends(get_claude_service),
) -> ClaudeAccountResponse:
    try:
        result = await start_five_hour_window(service, source_id)
    except ModelSourceNotFoundError as exc:
        raise DashboardNotFoundError(str(exc)) from exc
    except ClaudeWarmupUnavailable as exc:
        raise DashboardConflictError(str(exc), code="claude_warmup_unavailable") from exc
    except ClaudeWarmupFailed as exc:
        raise DashboardUpstreamError(str(exc), code="claude_warmup_failed") from exc
    except ClaudeError as exc:
        raise DashboardBadRequestError(str(exc), code="claude_error") from exc
    _audit(request, principal, "claude_account_warmup_sent", source_id)
    return result


@router.post("/{source_id}/reconnect", response_model=ClaudeAccountResponse)
async def reconnect_account(
    source_id: str,
    payload: ClaudeReconnect,
    request: Request,
    principal: DashboardPrincipal = Depends(require_dashboard_write_access),
    service: ClaudeService = Depends(get_claude_service),
) -> ClaudeAccountResponse:
    try:
        result = await service.reconnect(source_id, payload)
    except ModelSourceNotFoundError as exc:
        raise DashboardNotFoundError(str(exc)) from exc
    except ReconnectIdentityMismatch as exc:
        raise _held(exc) from exc
    except ClaudeError as exc:
        raise DashboardBadRequestError(str(exc), code="claude_error") from exc
    _audit(request, principal, "claude_account_reconnected", source_id)
    return result


@router.post("/{source_id}/pending-reconnects/{pending_id}/confirm", response_model=ClaudeAccountResponse)
async def confirm_reconnect(
    source_id: str,
    pending_id: str,
    request: Request,
    principal: DashboardPrincipal = Depends(require_dashboard_write_access),
    service: ClaudeService = Depends(get_claude_service),
) -> ClaudeAccountResponse:
    try:
        result = await service.confirm_reconnect(source_id, pending_id)
    except ModelSourceNotFoundError as exc:
        raise DashboardNotFoundError(str(exc)) from exc
    except ClaudeError as exc:
        raise DashboardBadRequestError(str(exc), code="claude_error") from exc
    _audit(request, principal, "claude_identity_replaced", source_id)
    return result


@router.delete("/{source_id}/pending-reconnects/{pending_id}", status_code=204)
async def discard_reconnect(
    source_id: str,
    pending_id: str,
    principal: DashboardPrincipal = Depends(require_dashboard_write_access),
    service: ClaudeService = Depends(get_claude_service),
) -> Response:
    try:
        await service.discard_reconnect(source_id, pending_id)
    except ModelSourceNotFoundError as exc:
        raise DashboardNotFoundError(str(exc)) from exc
    return Response(status_code=204)


@router.delete("/{source_id}", status_code=204)
async def delete_account(
    source_id: str,
    request: Request,
    principal: DashboardPrincipal = Depends(require_dashboard_write_access),
    service: ClaudeService = Depends(get_claude_service),
) -> Response:
    try:
        await service.delete(source_id)
    except ModelSourceNotFoundError as exc:
        raise DashboardNotFoundError(str(exc)) from exc
    _audit(request, principal, "claude_account_deleted", source_id)
    return Response(status_code=204)
