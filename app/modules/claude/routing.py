"""Provider-owned Claude selection; authorization precedes affinity.

Selection does not dispatch or retry a request. An unavailable owned model is an
error, never a signal to try a different provider. The transport must revalidate
credentials and acquire source admission before sending any bytes upstream.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config.settings_cache import get_settings_cache
from app.core.errors import OpenAIErrorDetail
from app.core.model_routing import reasoning_allowed
from app.core.routing_diagnostics import RoutingExclusion, explain_unavailable
from app.db.models import ClaudeAccount, ClaudeCooldown, ModelSource, ModelSourceModel
from app.modules.api_keys.service import ApiKeyData
from app.modules.claude.capabilities import reasoning_spec
from app.modules.claude.credentials import ClaudeError
from app.modules.claude.quota import HEADER_WINDOWS, model_quota, quota_status
from app.modules.claude.quota_evidence import read_evidence
from app.modules.claude.scheduling import choose
from app.modules.claude.schemas import AccountState
from app.modules.claude.session import NativeSessionOwnership
from app.modules.model_sources.selection import allowed_source_ids_for_api_key
from app.modules.proxy.request_policy import provider_model_allowed

# Claude Code's per-window unified header prefixes; model-scoped windows have only a claim.
_UNIFIED_PREFIXES = {"five_hour": "5h", "seven_day": "7d", "seven_day_overage_included": "7d_oi"}


class ClaudePoolUnavailable(ClaudeError):
    status_code = 503

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 503,
        retry_at: datetime | None = None,
        resets_at: datetime | None = None,
        quota_claim: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.retry_at = retry_at
        self.resets_at = resets_at
        self.quota_claim = quota_claim

    @property
    def response_headers(self) -> dict[str, str]:
        if self.retry_at is None:
            return {}
        return {"Retry-After": str(max(1, math.ceil((self.retry_at - datetime.now(UTC)).total_seconds())))}

    @property
    def messages_response_headers(self) -> dict[str, str]:
        """Anthropic's unified quota headers, which Claude Code renders as a usage limit (CLIProxyAPI #7417).

        Overage status is omitted: codex-lb doesn't know the account's extra-usage setup, and Claude Code
        2.1.316 names the blocking window only when overage isn't reported rejected without a reason.
        """
        headers = self.response_headers
        if self.status_code != 429:
            return headers
        prefix = "anthropic-ratelimit-unified"
        headers[f"{prefix}-status"] = "rejected"
        if self.quota_claim is None or self.resets_at is None:
            return headers
        reset = str(math.ceil(self.resets_at.timestamp()))
        headers |= {f"{prefix}-representative-claim": self.quota_claim, f"{prefix}-reset": reset}
        window = _UNIFIED_PREFIXES.get(self.quota_claim)
        if window is not None:
            headers |= {
                f"{prefix}-{window}-status": "rejected",
                f"{prefix}-{window}-reset": reset,
                f"{prefix}-{window}-utilization": "1",
            }
        return headers

    @property
    def error_type(self) -> str:
        return "rate_limit_error" if self.status_code == 429 else super().error_type

    @property
    def error_detail(self) -> OpenAIErrorDetail:
        detail = super().error_detail
        if self.resets_at is not None:
            detail["resets_at"] = math.ceil(self.resets_at.timestamp())
            detail["resets_in_seconds"] = max(1, math.ceil((self.resets_at - datetime.now(UTC)).total_seconds()))
        return detail

    @property
    def responses_error_detail(self) -> OpenAIErrorDetail:
        detail = self.error_detail
        if self.status_code == 429:
            # 429 is quota-only exhaustion. Codex presents only this type as a
            # usage limit with its reset time; other 429s are retried blindly.
            detail["type"] = "usage_limit_reached"
        return detail


@dataclass(frozen=True)
class Eligibility:
    eligible: bool
    reason: Literal[
        "ready",
        "paused",
        "credentials",
        "subscription",
        "refreshing",
        "refresh_backoff",
        "model",
        "reasoning",
        "quota",
        "cooldown",
    ]
    retry_at: datetime | None = None
    quota_windows: tuple[str, ...] = ()
    resets_at: datetime | None = None
    # The blocking window that resets last, when every blocking window's reset is known.
    claim: str | None = None


def eligibility(
    account: ClaudeAccount,
    model: str,
    *,
    now: datetime,
    cooldowns: Sequence[ClaudeCooldown] = (),
    reasoning_effort: str | None = None,
) -> Eligibility:
    source = account.source
    if not source.is_enabled:
        return Eligibility(False, "paused")
    if account.credential_status != "ready":
        return Eligibility(False, "credentials")
    state = AccountState.model_validate_json(account.state_json)
    if state.oauth_refused_at is not None:
        return Eligibility(False, "subscription")
    if account.refresh_intent is not None:
        return Eligibility(False, "refreshing")
    if not source.supports_responses or not any(row.model == model and row.is_enabled for row in source.models):
        return Eligibility(False, "model")
    upstream_model = model.removeprefix("anthropic/")
    entry = next((entry for entry in state.catalog if entry.id == upstream_model), None)
    spec = reasoning_spec(upstream_model, entry.capabilities if entry else None)
    if not reasoning_allowed(
        state.reasoning_restrictions.get(upstream_model), reasoning_effort, spec.default if spec else None
    ):
        return Eligibility(False, "reasoning")
    observed_windows = quota_status(state, now=now).windows
    quota = model_quota(model, observed_windows)
    restrictions = [item for row in cooldowns for item in read_evidence(row).restrictions if item.until > now]
    quota_restrictions = [item for item in restrictions if item.window in HEADER_WINDOWS]
    transient_until = max((item.until for item in restrictions if item.window not in HEADER_WINDOWS), default=None)
    quota_until = max(
        [item.until for item in quota_restrictions] + ([quota.retry_at] if quota.retry_at is not None else []),
        default=None,
    )
    deadlines = [item.until for item in restrictions]
    if quota.retry_at is not None:
        deadlines.append(quota.retry_at)
    refresh_at = account.retry_at.replace(tzinfo=UTC) if account.retry_at is not None else None
    if refresh_at is not None and refresh_at > now:
        deadlines.append(refresh_at)
    retry_at = max(deadlines) if deadlines else None
    if quota.blocked and quota.retry_at is None:
        retry_at = None
        quota_until = None
    if refresh_at is not None and refresh_at > now:
        return Eligibility(False, "refresh_backoff", retry_at)
    # The hold that lasts longest controls presentation (OpenCodex #6995).
    # Ties and unknown quota horizons cannot prove a transient retry futile.
    if transient_until is not None and (quota_until is None or transient_until >= quota_until):
        return Eligibility(False, "cooldown", retry_at)
    if quota.blocked or quota_restrictions:
        windows = tuple(sorted({*quota.blocking_windows, *(item.window for item in quota_restrictions)}))
        resets = {
            window.name: window.resets_at
            for window in observed_windows
            if window.name in windows and window.resets_at is not None and window.resets_at > now
        }
        if len(resets) != len(windows):
            return Eligibility(False, "quota", retry_at, windows)
        claim = max(resets, key=resets.__getitem__)
        return Eligibility(False, "quota", retry_at, windows, resets[claim], claim)
    # Expiry alone is not permanent ineligibility: dispatch owns the durable
    # refresh claim. It must never send the expired token itself.
    return Eligibility(True, "ready")


async def select_account(
    session: AsyncSession,
    model: str,
    api_key: ApiKeyData | None,
    *,
    conversation_id: str,
    owner_source_id: str | None = None,
    preferred_source_id: str | None = None,
    fork_source_conversation_id: str | None = None,
    excluded_source_ids: frozenset[str] = frozenset(),
    require_streaming: bool = False,
    reasoning_effort: str | None = None,
    now: datetime | None = None,
) -> ClaudeAccount:
    now = now or datetime.now(UTC)
    if not provider_model_allowed(api_key, model):
        raise ClaudePoolUnavailable("model_not_allowed", "Claude model is not allowed for this API key")
    allowed = allowed_source_ids_for_api_key(api_key)
    settings = await get_settings_cache().get()
    if settings.routing_strategy == "single_account":
        target = settings.claude_single_account_id
        if not target:
            raise ClaudePoolUnavailable(
                "claude_single_account_missing", "Select a Claude account for single-account routing"
            )
        if owner_source_id is not None and owner_source_id != target:
            raise ClaudePoolUnavailable(
                "previous_response_owner_unavailable",
                "Claude owner conflicts with the configured single-account target",
            )
        owner_source_id = target
    statement = (
        select(ClaudeAccount)
        .options(selectinload(ClaudeAccount.source).selectinload(ModelSource.models))
        .join(ModelSource, ModelSource.id == ClaudeAccount.source_id)
        .join(ModelSourceModel, ModelSourceModel.source_id == ModelSource.id)
        .where(ModelSource.kind == "claude", ModelSourceModel.model == model)
    )
    if allowed is not None:
        statement = statement.where(ModelSource.id.in_(allowed))
    if owner_source_id is not None:
        statement = statement.where(ModelSource.id == owner_source_id)
    if require_streaming:
        statement = statement.where(ModelSourceModel.supports_streaming.is_(True))
    accounts = list((await session.scalars(statement)).unique())
    cooldowns = list(
        await session.scalars(
            select(ClaudeCooldown).where(
                ClaudeCooldown.source_id.in_([account.source_id for account in accounts]),
                ClaudeCooldown.model.in_(("*", model)),
                ClaudeCooldown.until > now.replace(tzinfo=None),
            )
        )
    )
    candidates = [
        (
            account,
            eligibility(
                account,
                model,
                now=now,
                cooldowns=[row for row in cooldowns if row.source_id == account.source_id],
                reasoning_effort=reasoning_effort,
            ),
        )
        for account in accounts
        if account.source_id not in excluded_source_ids
    ]
    eligible = [account for account, diagnostic in candidates if diagnostic.eligible]
    if not eligible:
        reasons: list[RoutingExclusion] = [
            diagnostic.reason for _, diagnostic in candidates if diagnostic.reason != "ready"
        ]
        reasons.extend("excluded" for account in accounts if account.source_id in excluded_source_ids)
        retry_at = min(
            (diagnostic.retry_at for _, diagnostic in candidates if diagnostic.retry_at is not None), default=None
        )
        quota_only = bool(reasons) and all(reason == "quota" for reason in reasons)
        # The account that frees up first represents the pool, provided every reset is known.
        resets = [(item.resets_at, item) for _, item in candidates if item.resets_at is not None]
        first = min(resets, key=lambda item: item[0])[1] if quota_only and len(resets) == len(candidates) else None
        # These exclusions cannot recover by waiting. A retryable 503 traps
        # model-switch compaction on the unavailable previous model instead of
        # letting the client recover using its selected model. A temporary,
        # unknown or per-attempt exclusion keeps the existing retry contract.
        operator_action_required = bool(reasons) and all(
            reason in {"paused", "credentials", "subscription", "model", "reasoning"} for reason in reasons
        )
        unavailable_status = 400 if operator_action_required else 503
        if owner_source_id is not None or quota_only:
            if owner_source_id is not None:
                message = (
                    "Claude continuation owner is quota-exhausted; account-bound state cannot move to another account"
                    if quota_only
                    else "Claude continuation owner is unavailable; account-bound state cannot move to another account"
                )
                code = "previous_response_owner_unavailable"
            else:
                message = "All authorized Claude accounts for this model are rate limited"
                code = "claude_pool_rate_limited"
            if quota_only:
                windows = sorted({window for _, diagnostic in candidates for window in diagnostic.quota_windows})
                message += ". Blocking quota windows: " + ", ".join(windows)
            raise ClaudePoolUnavailable(
                code,
                explain_unavailable(
                    message,
                    reasons,
                    retry_at=retry_at.timestamp() if retry_at is not None else None,
                ),
                status_code=429 if quota_only else unavailable_status,
                retry_at=retry_at,
                resets_at=first.resets_at if first is not None else None,
                quota_claim=first.claim if first is not None else None,
            )
        if reasons and all(reason == "reasoning" for reason in reasons):
            raise ClaudePoolUnavailable(
                "reasoning_effort_not_allowed",
                explain_unavailable(
                    "No eligible Claude account permits the requested or default reasoning effort", reasons
                ),
                status_code=400,
            )
        if reasons and all(reason == "subscription" for reason in reasons):
            raise ClaudePoolUnavailable(
                "claude_subscription_inactive",
                "Anthropic refuses OAuth for this Claude account's organization; renew the subscription, "
                "then refresh or reconnect the account",
                status_code=400,
            )
        raise ClaudePoolUnavailable(
            "claude_pool_unavailable",
            explain_unavailable(
                "No authorized Claude account is available for this model",
                reasons,
                retry_at=retry_at.timestamp() if retry_at is not None else None,
            ),
            status_code=unavailable_status,
            retry_at=retry_at,
        )
    scope = api_key.id if api_key else "anonymous"
    if preferred_source_id is None:
        preferred_source_id = await NativeSessionOwnership(
            session, client_scope=scope, conversation_id=conversation_id, model=model
        ).owner()
    if preferred_source_id is None and fork_source_conversation_id is not None:
        # A new fork replays its source thread's history, which is cached on that thread's account.
        preferred_source_id = await NativeSessionOwnership(
            session, client_scope=scope, conversation_id=fork_source_conversation_id, model=model
        ).owner()
    if preferred_source_id is not None:
        preferred = next((account for account in eligible if account.source_id == preferred_source_id), None)
        if preferred is not None:
            return preferred
    return choose(eligible, settings, now=now, client_scope=scope, conversation_id=conversation_id, model=model)
