from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

import anyio
from sqlalchemy import select

from app.core.cache.invalidation import (
    NAMESPACE_ACCOUNT_ROUTING,
    NAMESPACE_ACCOUNT_SELECTION,
    get_cache_invalidation_poller,
)
from app.core.metrics.prometheus import PROMETHEUS_AVAILABLE, accounts_total
from app.core.model_routing import ReasoningRestrictions, reasoning_allowed
from app.core.openai.model_registry import get_model_registry
from app.core.openai.persistent_reasoning import operator_reasoning_effort
from app.db.models import Account, AccountCreditPolicy, AccountStatus
from app.db.session import SessionLocal, close_session

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.modules.proxy.load_balancer import SelectionInputs

_AssignedAccountsKey = tuple[str, ...] | None
_CacheKey = tuple[str | None, str | None, str | None, str, _AssignedAccountsKey]


@dataclass(slots=True)
class _CachedSelectionInputs:
    data: SelectionInputs
    expires_at: float


class AccountSelectionCache:
    def __init__(self, ttl_seconds: int | None = None) -> None:
        if ttl_seconds is None:
            import sys

            ttl_seconds = 0 if "pytest" in sys.modules else 5
        if ttl_seconds < 0:
            raise ValueError("ttl_seconds must be non-negative")
        self._ttl_seconds = ttl_seconds
        self._cache: dict[_CacheKey, _CachedSelectionInputs] = {}
        self._lock = anyio.Lock()
        self._generation: int = 0

    @property
    def generation(self) -> int:
        return self._generation

    async def get(self, key: _CacheKey = (None, None, None, "", None)) -> SelectionInputs | None:
        if self._ttl_seconds == 0:
            return None
        entry = self._cache.get(key)
        if entry is None:
            return None
        if time.monotonic() >= entry.expires_at:
            return None
        return entry.data

    async def set(
        self,
        data: SelectionInputs,
        key: _CacheKey = (None, None, None, "", None),
        *,
        generation: int | None = None,
    ) -> None:
        async with self._lock:
            if generation is not None and generation != self._generation:
                return
            self._cache[key] = _CachedSelectionInputs(
                data=data,
                expires_at=time.monotonic() + self._ttl_seconds,
            )

    def invalidate(self, *, propagate: bool = True) -> None:
        """Invalidate the local cache and, unless ``propagate`` is False, enqueue a
        coalesced cross-replica ``account_selection`` bump.

        The cache-invalidation poller callback registers ``propagate=False`` so a
        remote bump never re-bumps (feedback-loop prevention).
        """
        self._generation += 1
        self._cache.clear()
        if propagate:
            poller = get_cache_invalidation_poller()
            if poller is not None:
                poller.request_bump(NAMESPACE_ACCOUNT_SELECTION)


_ROUTING_UNAVAILABLE_STATUSES = frozenset(
    {
        AccountStatus.PAUSED,
        AccountStatus.DEACTIVATED,
    }
)
# Quota blocks that stop an account which may not spend credits: upstream
# bills credits instead of refusing, so its live sessions would keep running.
_CREDIT_POLICY_BLOCKED_STATUSES = frozenset(
    {
        AccountStatus.QUOTA_EXCEEDED,
        AccountStatus.RATE_LIMITED,
    }
)


def credit_policy_blocks_status(credit_policy: AccountCreditPolicy, status: AccountStatus) -> bool:
    return credit_policy == AccountCreditPolicy.NEVER and status in _CREDIT_POLICY_BLOCKED_STATUSES


class RoutingAvailabilityCache:
    """Cluster-coherent view of which accounts are unavailable for routing.

    The cache keeps a snapshot of committed account statuses and credit policies
    seeded at poller start and rebuilt on every ``account_routing`` bump. An account is
    routing-unavailable when its committed status is PAUSED / DEACTIVATED, or it is
    quota-blocked under the ``never`` credit policy, or the id
    is absent from the snapshot (deleted), or a local mark
    overlay entry exists (covering the same-replica window between a mark and the
    snapshot rebuild). For accounts that may spend credits, RATE_LIMITED and
    QUOTA_EXCEEDED deliberately do NOT map to unavailable, preserving
    cooldown-state bridge-session reuse.

    When the snapshot is unseeded (unit tests, poller not running) the cache degrades
    to the historical process-local set semantics.
    """

    def __init__(self, session_factory: Callable[[], AsyncSession] | None = None) -> None:
        self._session_factory = session_factory
        self._snapshot: dict[str, AccountStatus] | None = None
        self._credit_policies: dict[str, AccountCreditPolicy] = {}
        self._local_credit_policies: dict[str, AccountCreditPolicy] = {}
        self._local_marks: set[str] = set()
        self._models: dict[str, tuple[bool, tuple[str, ...]]] = {}
        self._local_models: dict[str, tuple[bool, tuple[str, ...]]] = {}
        self._reasoning: dict[str, ReasoningRestrictions] = {}
        self._local_reasoning: dict[str, ReasoningRestrictions] = {}

    def set_reasoning_restrictions(self, account_id: str, restrictions: ReasoningRestrictions) -> None:
        self._local_reasoning[account_id] = {model: list(levels) for model, levels in restrictions.items()}
        _request_account_routing_bump()

    def reasoning_restrictions(self, account: Account) -> ReasoningRestrictions:
        if account.id in self._local_reasoning:
            return self._local_reasoning[account.id]
        if account.id in self._reasoning:
            return self._reasoning[account.id]
        return account.reasoning_restrictions or {}

    def set_model_selection(self, account_id: str, all_models: bool, selected_models: list[str]) -> None:
        self._local_models[account_id] = (all_models, tuple(selected_models))
        _request_account_routing_bump()

    def model_selection(self, account: Account) -> tuple[bool, tuple[str, ...]]:
        return (
            self._local_models.get(account.id)
            or self._models.get(account.id)
            or (account.all_models is not False, tuple(account.selected_models or ()))
        )

    def set_credit_policy(self, account_id: str, credit_policy: AccountCreditPolicy) -> None:
        self._local_credit_policies[account_id] = credit_policy
        _request_account_routing_bump()

    def credit_policy(self, account_id: str) -> AccountCreditPolicy:
        return (
            self._local_credit_policies.get(account_id)
            or self._credit_policies.get(account_id)
            or AccountCreditPolicy.SPEND
        )

    @property
    def seeded(self) -> bool:
        return self._snapshot is not None

    def mark_unavailable(self, account_id: str) -> None:
        self._local_marks.add(account_id)
        _request_account_routing_bump()

    def clear_unavailable(self, account_id: str) -> None:
        self._local_marks.discard(account_id)
        if self._snapshot is not None:
            self._snapshot[account_id] = AccountStatus.ACTIVE
        _request_account_routing_bump()

    def is_unavailable(self, account_id: str) -> bool:
        if account_id in self._local_marks:
            return True
        snapshot = self._snapshot
        if snapshot is None:
            return False
        status = snapshot.get(account_id)
        return (
            status is None
            or status in _ROUTING_UNAVAILABLE_STATUSES
            or credit_policy_blocks_status(self.credit_policy(account_id), status)
        )

    async def refresh_from_db(self) -> None:
        """Rebuild the snapshot from committed account statuses.

        Local overlay marks whose committed status became routable again are dropped —
        this is what lets a reactivation or re-authentication served by another replica
        clear this replica's marker without a restart. Only marks that already existed
        when this refresh started are eligible to be dropped: a mark added while the
        SELECT is in flight may not be reflected in the rows it read (the status commit
        can land after the read), so filtering it against that snapshot would silently
        lose the mark. Such marks are preserved and re-evaluated by the next refresh,
        which the mark's own queued ``account_routing`` bump guarantees.

        Database errors propagate to the caller: when invoked as an
        ``account_routing`` invalidation callback the poller then leaves the
        namespace version unacknowledged and retries on the next poll cycle, so
        a transient failure cannot make a replica permanently miss a pause,
        deletion, or deactivation.
        """
        marks_before_refresh = frozenset(self._local_marks)
        models_before_refresh = dict(self._local_models)
        reasoning_before_refresh = dict(self._local_reasoning)
        credit_policies_before_refresh = dict(self._local_credit_policies)
        factory = self._session_factory or SessionLocal
        session = factory()
        try:
            result = await session.execute(
                select(
                    Account.id,
                    Account.status,
                    Account.all_models,
                    Account.selected_models,
                    Account.reasoning_restrictions,
                    Account.credit_policy,
                )
            )
            rows = result.all()
            snapshot: dict[str, AccountStatus] = {row.id: row.status for row in rows}
            models = {row.id: (row.all_models, tuple(row.selected_models)) for row in rows}
            reasoning = {row.id: row.reasoning_restrictions for row in rows}
            credit_policies = {row.id: AccountCreditPolicy(row.credit_policy) for row in rows}
        finally:
            await close_session(session)
        self._snapshot = snapshot
        self._models = models
        self._reasoning = reasoning
        self._credit_policies = credit_policies
        self._local_reasoning = {
            key: value for key, value in self._local_reasoning.items() if reasoning_before_refresh.get(key) is not value
        }
        self._local_models = {
            key: value for key, value in self._local_models.items() if models_before_refresh.get(key) is not value
        }
        self._local_credit_policies = {
            key: value
            for key, value in self._local_credit_policies.items()
            if credit_policies_before_refresh.get(key) is not value
        }
        self._local_marks = {
            account_id
            for account_id in self._local_marks
            if account_id not in marks_before_refresh
            or (status := snapshot.get(account_id)) is None
            or status in _ROUTING_UNAVAILABLE_STATUSES
            or credit_policy_blocks_status(self.credit_policy(account_id), status)
        }
        _publish_account_status_counts(snapshot)

    def reset(self) -> None:
        """Drop all state (snapshot back to unseeded). Test isolation helper."""
        self._snapshot = None
        self._credit_policies.clear()
        self._local_credit_policies.clear()
        self._local_marks.clear()
        self._models.clear()
        self._local_models.clear()
        self._reasoning.clear()
        self._local_reasoning.clear()


def _publish_account_status_counts(snapshot: Mapping[str, AccountStatus]) -> None:
    """Set ``codex_lb_accounts_total{status}`` from a committed-status snapshot.

    Every ``AccountStatus`` gets a sample, so a status that empties reports 0
    instead of keeping its last value.
    """
    if not PROMETHEUS_AVAILABLE or accounts_total is None:
        return
    counts = Counter(snapshot.values())
    for status in AccountStatus:
        accounts_total.labels(status=status.value).set(counts.get(status, 0))


_account_selection_cache = AccountSelectionCache()
_routing_availability_cache = RoutingAvailabilityCache()


def get_account_selection_cache() -> AccountSelectionCache:
    return _account_selection_cache


def get_routing_availability_cache() -> RoutingAvailabilityCache:
    return _routing_availability_cache


def _request_account_routing_bump() -> None:
    poller = get_cache_invalidation_poller()
    if poller is not None:
        poller.request_bump(NAMESPACE_ACCOUNT_ROUTING)


def mark_account_routing_unavailable(account_id: str) -> None:
    _routing_availability_cache.mark_unavailable(account_id)


def clear_account_routing_unavailable(account_id: str) -> None:
    _routing_availability_cache.clear_unavailable(account_id)


def clear_all_account_routing_unavailable() -> None:
    _routing_availability_cache.reset()


def record_account_quota_status(account_id: str, credit_policy: AccountCreditPolicy, status: AccountStatus) -> None:
    """Propagate a persisted quota status change of an account that may not spend credits.

    Such an account's open sessions are only stopped through routing
    availability, so its quota blocks and recoveries must reach every replica.
    """
    if credit_policy != AccountCreditPolicy.NEVER:
        return
    if credit_policy_blocks_status(credit_policy, status):
        _routing_availability_cache.mark_unavailable(account_id)
    elif status == AccountStatus.ACTIVE:
        _routing_availability_cache.clear_unavailable(account_id)


def is_account_routing_unavailable(account_id: str) -> bool:
    return _routing_availability_cache.is_unavailable(account_id)


def is_account_model_allowed(account: Account, model: str | None) -> bool:
    if model is None:
        return True
    all_models, selected = _routing_availability_cache.model_selection(account)
    return all_models or model.strip().lower() in {item.strip().lower() for item in selected}


def is_account_reasoning_allowed(account: Account, model: str | None, effort: str | None) -> bool:
    if model is None:
        return True
    allowed = _routing_availability_cache.reasoning_restrictions(account).get(model)
    metadata = get_model_registry().get_models_with_fallback().get(model)
    return reasoning_allowed(
        allowed,
        operator_reasoning_effort(metadata, effort),
        metadata.default_reasoning_level if metadata else None,
    )


async def propagate_account_routing_change() -> bool:
    """Durably bump the ``account_routing`` namespace before returning.

    Used by API-endpoint mutation paths (pause/reactivate/delete, OAuth re-auth,
    proxy-binding reactivation) so the cross-replica signal is written before the
    HTTP response returns. Returns False when no poller is wired or the bump failed
    after retries; the coalesced bump enqueued by ``mark_``/``clear_`` remains the
    fallback path.
    """
    poller = get_cache_invalidation_poller()
    if poller is None:
        return False
    return await poller.bump(NAMESPACE_ACCOUNT_ROUTING)
