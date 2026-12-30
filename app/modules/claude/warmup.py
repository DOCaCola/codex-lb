"""Operator-requested warm-up that starts a Claude account's idle 5h countdown."""

from __future__ import annotations

import uuid

from sqlalchemy import select

from app.core.config.settings_cache import get_settings_cache
from app.core.types import JsonValue
from app.core.usage.request_operation import RequestOperation
from app.db.models import ModelSourceModel
from app.db.session import detach_session_objects, get_background_session
from app.modules.claude.credentials import ClaudeError
from app.modules.claude.dispatch import ClaudeDispatchPreparer, PreparedClaudeRequest
from app.modules.claude.repository import ClaudeRepository
from app.modules.claude.schemas import ClaudeAccountResponse
from app.modules.claude.service import ClaudeService
from app.modules.claude.transport import forward_native
from app.modules.limit_warmup.service import (
    LIMIT_WARMUP_REQUEST_KIND,
    LIMIT_WARMUP_SOURCE,
    _select_warmup_prompt,
)
from app.modules.model_sources.forwarding import ModelSourceForwardingError, SourceTimings, SourceUsage
from app.modules.proxy.source_dispatch import (
    error_code_from_payload,
    error_message_from_payload,
    source_usage_cost_usd,
)
from app.modules.request_logs.repository import RequestLogsRepository

_MAX_OUTPUT_TOKENS = 16


class ClaudeWarmupUnavailable(ClaudeError):
    """The account has no idle 5h window that a warm-up could start."""


class ClaudeWarmupFailed(ClaudeError):
    """Anthropic did not complete the warm-up request."""


async def start_five_hour_window(service: ClaudeService, source_id: str) -> ClaudeAccountResponse:
    """Send the configured warm-up message to one account; its reply headers carry the started window."""
    account = await service.get_account(source_id)
    if not account.five_hour_window_idle:
        raise ClaudeWarmupUnavailable("The 5h countdown is already running or its state is unknown")
    settings = await get_settings_cache().get()
    # The upstream reply can take a while; do not hold this read transaction meanwhile.
    await service.repository.session.commit()
    async with get_background_session() as session:
        # The configured warm-up model names a Codex model, so Claude uses its own cheapest one.
        model = await session.scalar(
            select(ModelSourceModel.model)
            .where(
                ModelSourceModel.source_id == source_id,
                ModelSourceModel.is_enabled.is_(True),
                ModelSourceModel.input_per_1m.is_not(None),
                ModelSourceModel.output_per_1m.is_not(None),
            )
            .order_by(ModelSourceModel.input_per_1m + ModelSourceModel.output_per_1m, ModelSourceModel.model)
            .limit(1)
        )
        if model is None:
            raise ClaudeWarmupUnavailable("No priced Claude model is available for warm-up")
        body: dict[str, JsonValue] = {
            "model": model,
            "max_tokens": _MAX_OUTPUT_TOKENS,
            "messages": [{"role": "user", "content": _select_warmup_prompt(settings.limit_warmup_prompt)}],
        }
        prepared = await ClaudeDispatchPreparer(ClaudeRepository(session)).prepare(
            body,
            None,
            conversation_id=str(uuid.uuid4()),
            incoming_headers={},
            endpoint="messages",
            translated=False,
            owner_source_id=source_id,
        )
        detach_session_objects(session)
    try:
        result = await forward_native(prepared)
    except ModelSourceForwardingError as exc:
        message = error_message_from_payload(exc.payload)
        await _log(
            prepared,
            model,
            error_code=error_code_from_payload(exc.payload),
            error_message=message,
            upstream_status_code=exc.upstream_status_code,
        )
        raise ClaudeWarmupFailed(message or "The warm-up request failed") from exc
    await _log(
        prepared,
        model,
        usage=result.usage,
        timings=result.timings,
        upstream_status_code=result.upstream_status_code,
    )
    return await service.get_account(source_id)


async def _log(
    prepared: PreparedClaudeRequest,
    model: str,
    *,
    usage: SourceUsage | None = None,
    timings: SourceTimings | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    upstream_status_code: int | None,
) -> None:
    cost_usd = source_usage_cost_usd(prepared.source, model, usage)
    async with get_background_session() as session:
        await RequestLogsRepository(session).add_log(
            account_id=None,
            request_id=str(uuid.uuid4()),
            model_source_id=prepared.source.id,
            model_source_kind=prepared.source.kind,
            plan_type=prepared.plan_type,
            model=model,
            request_kind=LIMIT_WARMUP_REQUEST_KIND,
            request_operation=RequestOperation.MESSAGES,
            source=LIMIT_WARMUP_SOURCE,
            input_tokens=usage.input_tokens if usage is not None else None,
            output_tokens=usage.output_tokens if usage is not None else None,
            cached_input_tokens=usage.cached_input_tokens if usage is not None else None,
            cache_creation_tokens=usage.cache_creation_tokens if usage is not None else None,
            cache_creation_5m_tokens=usage.cache_creation_5m_tokens if usage is not None else None,
            cache_creation_1h_tokens=usage.cache_creation_1h_tokens if usage is not None else None,
            reasoning_tokens=usage.reasoning_tokens if usage is not None else None,
            cost_usd=cost_usd,
            cost_provenance=("api_equivalent_estimate" if cost_usd is not None else "unpriced")
            if usage is not None
            else None,
            preserve_unknown_cost=True,
            latency_ms=timings.latency_ms if timings is not None else None,
            latency_first_token_ms=timings.latency_first_token_ms if timings is not None else None,
            latency_upstream_terminal_ms=timings.latency_ms if timings is not None else None,
            status="success" if usage is not None else "error",
            error_code=error_code,
            error_message=error_message,
            upstream_status_code=upstream_status_code,
            transport="http",
            upstream_transport="openai_compatible_http",
        )
