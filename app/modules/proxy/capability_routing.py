from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import TypeVar

from pydantic import BaseModel

from app.core.clients.proxy import CODEX_LB_REQUIRED_CAPABILITY_HEADER, ProxyResponseError, UpstreamAccountStamp
from app.core.errors import openai_error
from app.core.openai.model_registry import canonical_service_tier_value, get_model_registry
from app.core.types import JsonValue
from app.core.utils.json_guards import is_json_mapping
from app.db.models import Account
from app.modules.api_keys.service import ApiKeyData
from app.modules.proxy.account_cache import get_routing_availability_cache
from app.modules.proxy.capability_lineage import (
    CapabilityLineageAlias,
    normalize_capability_lineage_aliases,
)
from app.modules.proxy.repo_bundle import ProxyRepoFactory

REQUIRED_CAPABILITY_HEADER = CODEX_LB_REQUIRED_CAPABILITY_HEADER
CODEX_PARENT_THREAD_ID_HEADER = "x-codex-parent-thread-id"
CODEX_WINDOW_ID_HEADER = "x-codex-window-id"
CAPABILITY_SIGNAL_UNTRUSTED_CODE = "capability_signal_untrusted"
UNSUPPORTED_REQUIRED_CAPABILITY_CODE = "unsupported_required_capability"
CAPABILITY_LINEAGE_UNAVAILABLE_CODE = "capability_lineage_unavailable"
CAPABILITY_ROUTING_UNAVAILABLE_CODE = "capability_routing_unavailable"
CAPABILITY_ROUTING_UNAVAILABLE_MESSAGE = "Required capability routing is unavailable; retry later."

_TERMINAL_WINDOW_SLOT_RE = re.compile(r":\d+$")

# Codex prefers Daybreak blue over red when a model advertises both.
_DAYBREAK_ACCESS_PROGRAMS = ("daybreak_blue", "daybreak_red")
_STANDARD_ACCESS_PROGRAM = "standard"

TURBO_ULTRAFAST_TIER = "ultrafast"
TURBO_FAST_TIER = "priority"

_TieredPayload = TypeVar("_TieredPayload", bound=BaseModel)


class RoutingCapability(StrEnum):
    TRUSTED_CYBER = "trusted_cyber"


@dataclass(frozen=True, slots=True)
class RoutingIntent:
    required_capabilities: frozenset[RoutingCapability] = frozenset()

    @classmethod
    def empty(cls) -> RoutingIntent:
        return cls()

    @classmethod
    def requiring(cls, capability: RoutingCapability) -> RoutingIntent:
        return cls(required_capabilities=frozenset({capability}))

    @property
    def requires_trusted_cyber(self) -> bool:
        return RoutingCapability.TRUSTED_CYBER in self.required_capabilities


@dataclass(frozen=True, slots=True)
class CapabilityRoute:
    require_security_work_authorized: bool
    aliases: tuple[CapabilityLineageAlias, ...]


class CapabilityRouter:
    def __init__(self, repo_factory: ProxyRepoFactory) -> None:
        self._repo_factory = repo_factory

    async def route(
        self,
        intent: RoutingIntent,
        *,
        api_key_id: str | None,
        aliases: Collection[CapabilityLineageAlias],
    ) -> CapabilityRoute:
        normalized_aliases = normalize_capability_lineage_aliases(aliases)
        explicitly_required = intent.requires_trusted_cyber
        if api_key_id is None or not normalized_aliases:
            return CapabilityRoute(
                require_security_work_authorized=explicitly_required,
                aliases=normalized_aliases,
            )

        try:
            async with self._repo_factory() as repositories:
                repository = repositories.capability_lineage
                if repository is None:
                    raise RuntimeError("capability lineage repository is unavailable")
                inherited_requirement = False
                if not explicitly_required:
                    inherited_requirement = await repository.is_required(
                        capability=RoutingCapability.TRUSTED_CYBER.value,
                        api_key_scope=api_key_id,
                        aliases=normalized_aliases,
                    )
                required = explicitly_required or inherited_requirement
                if required:
                    marker_hashes = await repository.require(
                        capability=RoutingCapability.TRUSTED_CYBER.value,
                        api_key_scope=api_key_id,
                        aliases=normalized_aliases,
                    )
                    if not marker_hashes:
                        raise RuntimeError("capability lineage marker was not persisted")
        except Exception as exc:
            raise _capability_lineage_unavailable_error() from exc

        return CapabilityRoute(
            require_security_work_authorized=required,
            aliases=normalized_aliases,
        )


def cyber_access_program_for_account(account: Account, model: str | None) -> str | None:
    """Return the cyber program a stock Codex client would send on ``account`` for ``model``.

    Codex sends a Daybreak program when Daybreak is enabled and the catalog advertises one, otherwise
    ``standard`` when advertised, otherwise nothing. Programs are account entitlements, so the account's own
    catalog decides, and the account's security-work authorization stands in for the Daybreak setting.
    """
    if model is None:
        return None
    programs = get_model_registry().cyber_access_programs_for_account(model, account.id)
    if not programs:
        return None
    if account.security_work_authorized:
        for program in _DAYBREAK_ACCESS_PROGRAMS:
            if program in programs:
                return program
    return _STANDARD_ACCESS_PROGRAM if _STANDARD_ACCESS_PROGRAM in programs else None


def turbo_service_tier_for_account(account: Account, model: str | None, api_key: ApiKeyData | None) -> str | None:
    """Return the speed tier turbo mode forces on ``account`` for ``model``, or ``None`` when it forces none.

    Turbo uses the fastest tier the account's own catalog offers for the model: Ultrafast when enabled and
    offered, otherwise Fast. An API key's enforced tier always wins, and a model the account offers neither
    tier for keeps the client's tier.
    """
    if model is None:
        return None
    if api_key is not None and api_key.enforced_service_tier is not None:
        return None
    policy = get_routing_availability_cache().turbo_policy(account)
    if not policy.enabled:
        return None
    registry = get_model_registry()
    tiers = (TURBO_ULTRAFAST_TIER, TURBO_FAST_TIER) if policy.ultrafast else (TURBO_FAST_TIER,)
    for tier in tiers:
        account_ids = registry.account_ids_for_model_service_tier(model, tier)
        if account_ids is not None and account.id in account_ids:
            return tier
    return None


def with_turbo_service_tier(payload: _TieredPayload, account: Account, api_key: ApiKeyData | None) -> _TieredPayload:
    """Return ``payload`` at the tier turbo mode forces on ``account``, or ``payload`` itself without turbo."""
    tier = turbo_service_tier_for_account(account, getattr(payload, "model", None), api_key)
    if tier is None or getattr(payload, "service_tier", None) == tier:
        return payload
    return payload.model_copy(update={"service_tier": tier})


def upstream_account_stamp(
    account: Account,
    model: str | None,
    *,
    client_service_tier: str | None,
    sent_service_tier: str | None,
    api_key: ApiKeyData | None,
) -> UpstreamAccountStamp:
    """Derive the account-specific request fields for one upstream send.

    ``client_service_tier`` is the tier the request carried before any account stamp and
    ``sent_service_tier`` the tier the current request text carries. The stamp sets the tier whenever turbo
    changes it, or when a previous account's turbo stamp must be undone after a move to another account.
    """
    turbo_tier = turbo_service_tier_for_account(account, model, api_key)
    service_tier = turbo_tier if turbo_tier is not None else client_service_tier
    canonical_client_tier = _canonical_tier(client_service_tier)
    service_tier_set = (
        _canonical_tier(service_tier) != canonical_client_tier
        or _canonical_tier(sent_service_tier) != canonical_client_tier
    )
    return UpstreamAccountStamp(
        codex_installation_id=account.codex_installation_id,
        cyber_access_program=cyber_access_program_for_account(account, model),
        service_tier=service_tier,
        service_tier_set=service_tier_set,
    )


def _canonical_tier(value: str | None) -> str | None:
    return canonical_service_tier_value(value) if value is not None else None


def capability_lineage_aliases(
    headers: Mapping[str, str],
    *,
    session_id: str | None = None,
    turn_state: str | None = None,
    previous_response_ids: Collection[str | None] = (),
    client_metadata: JsonValue | None = None,
) -> tuple[CapabilityLineageAlias, ...]:
    aliases: list[CapabilityLineageAlias] = []
    _append_alias(aliases, "session_header", session_id)
    _append_alias(aliases, "turn_state", turn_state)
    for previous_response_id in previous_response_ids:
        _append_alias(aliases, "previous_response", previous_response_id)

    parent_thread_ids = (
        *_header_values(headers, CODEX_PARENT_THREAD_ID_HEADER),
        *_metadata_string_values(client_metadata, CODEX_PARENT_THREAD_ID_HEADER),
    )
    for parent_thread_id in parent_thread_ids:
        _append_alias(aliases, "codex_task", parent_thread_id)

    window_ids = (
        *_header_values(headers, CODEX_WINDOW_ID_HEADER),
        *_metadata_string_values(client_metadata, CODEX_WINDOW_ID_HEADER),
    )
    for window_id in window_ids:
        _append_alias(aliases, "codex_window", window_id)
        stable_task_id = _TERMINAL_WINDOW_SLOT_RE.sub("", window_id.strip())
        _append_alias(aliases, "codex_task", stable_task_id)
    return normalize_capability_lineage_aliases(aliases)


def parse_routing_intent(
    headers: Mapping[str, str],
    *,
    api_key: ApiKeyData | None,
    client_metadata: JsonValue | None = None,
    header_values: Collection[str] | None = None,
    client_metadata_values: Collection[JsonValue] | None = None,
) -> RoutingIntent:
    values: tuple[JsonValue, ...] = (
        *(tuple(header_values) if header_values is not None else _header_values(headers, REQUIRED_CAPABILITY_HEADER)),
        *(
            tuple(client_metadata_values)
            if client_metadata_values is not None
            else _metadata_values(client_metadata, REQUIRED_CAPABILITY_HEADER)
        ),
    )
    if not values:
        return RoutingIntent.empty()
    if api_key is None:
        raise ProxyResponseError(
            403,
            openai_error(
                CAPABILITY_SIGNAL_UNTRUSTED_CODE,
                "Required capability signal requires an authenticated proxy API key.",
                error_type="permission_error",
            ),
        )
    if len(values) != 1:
        raise _unsupported_capability_error()
    raw_capability = values[0]
    if not isinstance(raw_capability, str):
        raise _unsupported_capability_error()
    try:
        capability = RoutingCapability(raw_capability)
    except ValueError as exc:
        raise _unsupported_capability_error() from exc
    return RoutingIntent.requiring(capability)


def required_capability_metadata_values(client_metadata: JsonValue | None) -> tuple[JsonValue, ...]:
    """Required-capability values carried in a request's ``client_metadata``."""

    return _metadata_values(client_metadata, REQUIRED_CAPABILITY_HEADER)


def reject_capability_signal_outside_response_create(
    *,
    api_key: ApiKeyData | None,
    client_metadata: JsonValue | None,
    client_metadata_values: Collection[JsonValue] | None = None,
) -> None:
    intent = parse_routing_intent(
        {},
        api_key=api_key,
        client_metadata=client_metadata,
        client_metadata_values=client_metadata_values,
    )
    if intent.required_capabilities:
        raise _unsupported_capability_error()


def strip_capability_metadata(client_metadata: JsonValue | None) -> JsonValue | None:
    if not is_json_mapping(client_metadata):
        return client_metadata
    normalized_name = REQUIRED_CAPABILITY_HEADER.lower()
    return {
        key: value
        for key, value in client_metadata.items()
        if not isinstance(key, str) or key.lower() != normalized_name
    }


def _header_values(headers: Mapping[str, str], name: str) -> tuple[str, ...]:
    normalized_name = name.lower()
    return tuple(value for header_name, value in headers.items() if header_name.lower() == normalized_name)


def _metadata_values(client_metadata: JsonValue | None, name: str) -> tuple[JsonValue, ...]:
    if not is_json_mapping(client_metadata):
        return ()
    normalized_name = name.lower()
    return tuple(
        value for key, value in client_metadata.items() if isinstance(key, str) and key.lower() == normalized_name
    )


def _metadata_string_values(client_metadata: JsonValue | None, name: str) -> tuple[str, ...]:
    return tuple(value for value in _metadata_values(client_metadata, name) if isinstance(value, str))


def _append_alias(aliases: list[CapabilityLineageAlias], kind: str, value: str | None) -> None:
    if value is not None:
        aliases.append(CapabilityLineageAlias(kind=kind, value=value))


def _unsupported_capability_error() -> ProxyResponseError:
    return ProxyResponseError(
        400,
        openai_error(
            UNSUPPORTED_REQUIRED_CAPABILITY_CODE,
            "Required routing capability is unsupported.",
            error_type="invalid_request_error",
        ),
    )


def _capability_lineage_unavailable_error() -> ProxyResponseError:
    return ProxyResponseError(
        503,
        openai_error(
            CAPABILITY_LINEAGE_UNAVAILABLE_CODE,
            "Required capability lineage is unavailable; retry later.",
            error_type="server_error",
        ),
    )
