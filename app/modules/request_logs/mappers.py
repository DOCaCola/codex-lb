from __future__ import annotations

from typing import cast as typing_cast

from app.core.errors import UPSTREAM_USAGE_LIMIT_CODES
from app.core.usage.logs import (
    CANCELLED_STATUS,
    CLIENT_INTERRUPT_ERROR_CODE,
    WEBSOCKET_CONNECTION_LIMIT_ERROR_CODE,
    RequestLogLike,
    cached_input_tokens_from_log,
    cost_breakdown_from_log,
    output_tokens_from_log,
    total_tokens_from_log,
)
from app.core.usage.request_operation import RequestOperation
from app.db.models import RequestLog
from app.modules.request_logs.schemas import RequestLogCostBreakdown, RequestLogEntry

RATE_LIMIT_CODES = {"rate_limit_exceeded", *UPSTREAM_USAGE_LIMIT_CODES}
QUOTA_CODES = {"insufficient_quota", "usage_not_included", "quota_exceeded"}
# Cancelled rows whose error code names why the turn ended get their own public
# status; every other cancelled row is public status ``cancelled``.
CANCELLED_PUBLIC_STATUSES: dict[str, str] = {
    WEBSOCKET_CONNECTION_LIMIT_ERROR_CODE: "reconnect",
    CLIENT_INTERRUPT_ERROR_CODE: "interrupted",
}
ALL_CANCELLED_PUBLIC_STATUSES = frozenset((*CANCELLED_PUBLIC_STATUSES.values(), CANCELLED_STATUS))


def normalize_log_status(status: str, error_code: str | None) -> str:
    if status == "success":
        return "ok"
    if status == CANCELLED_STATUS:
        return CANCELLED_PUBLIC_STATUSES.get(error_code, CANCELLED_STATUS) if error_code else CANCELLED_STATUS
    if error_code in RATE_LIMIT_CODES:
        return "rate_limit"
    if error_code in QUOTA_CODES:
        return "quota"
    return "error"


def log_status(log: RequestLog) -> str:
    return normalize_log_status(log.status, log.error_code)


def to_request_log_entry(
    log: RequestLog,
    *,
    api_key_name: str | None = None,
    model_source_name: str | None = None,
    include_sensitive_metadata: bool,
    include_api_key_identity: bool = True,
) -> RequestLogEntry:
    log_like = typing_cast(RequestLogLike, log)
    cost_breakdown = cost_breakdown_from_log(log_like, precision=6)
    return RequestLogEntry(
        id=log.id,
        sticky_key_source=log.sticky_key_source if include_sensitive_metadata else None,
        sticky_kind=log.sticky_kind if include_sensitive_metadata else None,
        sticky_key_hash=log.sticky_key_hash if include_sensitive_metadata else None,
        requested_at=log.requested_at,
        conversation_id=log.conversation_id if include_sensitive_metadata else None,
        account_id=log.account_id,
        plan_type=log.plan_type,
        api_key_id=log.api_key_id if include_api_key_identity else None,
        api_key_name=api_key_name if include_api_key_identity else None,
        request_id=log.request_id,
        archive_request_id=log.archive_request_id if include_sensitive_metadata else None,
        request_kind=log.request_kind,
        connection_request_kind=log.connection_request_kind,
        request_operation=RequestOperation(log.request_operation) if log.request_operation is not None else None,
        model=log.model,
        requested_model=log.requested_model,
        source=log.source,
        model_source_id=log.model_source_id,
        model_source_kind=log.model_source_kind,
        model_source_name=model_source_name,
        useragent=log.useragent if include_sensitive_metadata else None,
        useragent_group=log.useragent_group,
        client_ip=log.client_ip if include_sensitive_metadata else None,
        transport=log.transport,
        upstream_transport=log.upstream_transport,
        upstream_proxy_route_mode=log.upstream_proxy_route_mode,
        upstream_proxy_pool_id=log.upstream_proxy_pool_id,
        upstream_proxy_endpoint_id=log.upstream_proxy_endpoint_id,
        upstream_proxy_fallback_used=log.upstream_proxy_fallback_used,
        upstream_proxy_fail_closed_reason=log.upstream_proxy_fail_closed_reason,
        service_tier=log.service_tier,
        requested_service_tier=log.requested_service_tier,
        actual_service_tier=log.actual_service_tier,
        reasoning_effort=log.reasoning_effort,
        status=log_status(log),
        error_code=log.error_code,
        error_message=log.error_message,
        failure_phase=log.failure_phase,
        failure_detail=log.failure_detail,
        failure_exception_type=log.failure_exception_type,
        upstream_status_code=log.upstream_status_code,
        upstream_error_code=log.upstream_error_code,
        bridge_stage=log.bridge_stage,
        tokens=total_tokens_from_log(log_like),
        input_tokens=log.input_tokens,
        output_tokens=output_tokens_from_log(log_like),
        output_tokens_raw=log.output_tokens,
        reasoning_tokens=log.reasoning_tokens,
        cached_input_tokens=cached_input_tokens_from_log(log_like),
        cache_creation_tokens=log.cache_creation_tokens,
        cache_creation_5m_tokens=log.cache_creation_5m_tokens,
        cache_creation_1h_tokens=log.cache_creation_1h_tokens,
        upstream_reasoning_effort=log.upstream_reasoning_effort,
        upstream_thinking_mode=log.upstream_thinking_mode,
        upstream_thinking_budget_tokens=log.upstream_thinking_budget_tokens,
        cost_usd=cost_breakdown.total_usd,
        cost_provenance=log.cost_provenance,
        cost_breakdown=RequestLogCostBreakdown(**cost_breakdown.__dict__),
        latency_ms=log.latency_ms,
        latency_first_token_ms=log.latency_first_token_ms,
        latency_upstream_terminal_ms=log.latency_upstream_terminal_ms,
        latency_queue_ms=log.latency_queue_ms,
    )
