from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast

import pytest

from app.core.exceptions import ProxyReasoningEffortNotAllowed
from app.core.openai.compaction_routes import (
    CompactionRoute,
    CompactionRouteIncompatibility,
    compaction_route_incompatibility,
    route_reasoning_efforts,
)
from app.core.openai.model_registry import ModelRegistry, ReasoningLevel, UpstreamModel
from app.core.openai.persistent_reasoning import (
    client_supports_persistent,
    operator_reasoning_effort,
    persistent_harness_complete,
)
from app.core.openai.requests import ResponsesRequest
from app.db.models import Account
from app.modules.accounts.schemas import AccountModelSelectionRequest
from app.modules.api_keys.service import ApiKeyData
from app.modules.proxy import account_cache
from app.modules.proxy._service import request_log as request_log_module
from app.modules.proxy._service.request_log import _RequestLogMixin
from app.modules.proxy.request_policy import apply_api_key_enforcement

_MESSAGES = {
    "persistent_instructions": "Keep working.",
    "persistent_turn_budget": {"budget_seconds": 86400, "refresh_interval_seconds": 43200},
}


def _persistent(model: UpstreamModel, messages: object = _MESSAGES) -> UpstreamModel:
    return replace(
        model,
        supported_reasoning_levels=(
            *model.supported_reasoning_levels,
            ReasoningLevel(effort="persistent", description="Keeps working"),
        ),
        raw={**model.raw, "model_messages": messages},
    )


def _registry() -> ModelRegistry:
    """Bootstrap catalog where gpt-6-astra offers Persistent and gpt-5.6-luna does not."""
    registry = ModelRegistry(ttl_seconds=60.0)
    models = dict(registry.get_models_with_fallback())
    models["gpt-6-astra"] = _persistent(models["gpt-6-astra"])
    setattr(registry, "get_models_with_fallback", lambda: models)
    return registry


def _api_key(**fields: object) -> ApiKeyData:
    defaults: dict[str, object] = {
        "id": "key-persistent",
        "allowed_models": None,
        "enforced_model": None,
        "enforced_reasoning_effort": None,
        "enforced_service_tier": None,
        "allowed_reasoning_efforts": None,
    }
    return cast(ApiKeyData, SimpleNamespace(**(defaults | fields)))


def _request(*, trigger: bool = False, model: str = "gpt-6-astra") -> ResponsesRequest:
    items: list[dict[str, Any]] = [{"role": "user", "content": [{"type": "input_text", "text": "work"}]}]
    if trigger:
        items.append({"type": "compaction_trigger"})
    return ResponsesRequest.model_validate(
        {"model": model, "instructions": "", "input": items, "reasoning": {"effort": "disabled"}}
    )


@pytest.mark.parametrize(
    ("version", "supported"),
    [
        ("0.177.0", True),
        ("0.180.2", True),
        ("1.0.0", True),
        ("0.177.0-alpha.3", True),
        ("0.176.9", False),
        ("0.162.1-doca", False),
        ("", False),
        (None, False),
        ("latest", False),
    ],
)
def test_client_version_gate(version: str | None, supported: bool) -> None:
    assert client_supports_persistent(version) is supported


@pytest.mark.parametrize(
    "messages",
    [
        None,
        {"persistent_turn_budget": {"budget_seconds": 86400}},
        {"persistent_instructions": " ", "persistent_turn_budget": {"budget_seconds": 86400}},
        {"persistent_instructions": "Keep working.", "persistent_turn_budget": {"budget_seconds": 0}},
        {"persistent_instructions": "Keep working.", "persistent_turn_budget": {"budget_seconds": True}},
    ],
)
def test_incomplete_harness(messages: object) -> None:
    model = ModelRegistry(ttl_seconds=60.0).get_models_with_fallback()["gpt-6-astra"]
    assert not persistent_harness_complete(_persistent(model, messages))
    assert persistent_harness_complete(_persistent(model))


def test_disabled_is_persistent_only_on_models_offering_it() -> None:
    models = _registry().get_models_with_fallback()
    assert operator_reasoning_effort(models["gpt-6-astra"], "disabled") == "persistent"
    assert operator_reasoning_effort(models["gpt-6-astra"], "high") == "high"
    assert operator_reasoning_effort(models["gpt-5.6-luna"], "disabled") == "disabled"
    assert operator_reasoning_effort(None, "disabled") == "disabled"


def test_api_key_allowlist_names_persistent_and_keeps_the_wire_value() -> None:
    payload = _request()

    apply_api_key_enforcement(payload, _api_key(allowed_reasoning_efforts=["high", "persistent"]), registry=_registry())
    # A second pass (signed bridge hop) stays idempotent.
    apply_api_key_enforcement(payload, _api_key(allowed_reasoning_efforts=["high", "persistent"]), registry=_registry())

    assert payload.reasoning is not None
    assert payload.reasoning.effort == "disabled"
    assert payload._codex_lb_client_reasoning_effort == "disabled"


@pytest.mark.parametrize(
    ("baseline", "updates", "expected_model"),
    [
        ("high", ["disabled"], "gpt-6-astra"),
        ("high", ["disabled", "high"], "gpt-5.6-luna"),
        ("disabled", ["high"], "gpt-5.6-luna"),
    ],
)
def test_persistent_update_controls_routing_without_rewriting_history(
    baseline: str, updates: list[str], expected_model: str
) -> None:
    route = CompactionRoute("gpt-6-astra", "gpt-5.6-luna", None)
    items = [{"type": "configuration_update", "reasoning": {"effort": effort}} for effort in updates]
    payload = ResponsesRequest.model_validate(
        {
            "model": route.slug,
            "instructions": "",
            "reasoning": {"effort": baseline},
            "input": [*items, {"type": "compaction_trigger"}],
        }
    )
    apply_api_key_enforcement(
        payload,
        _api_key(allowed_reasoning_efforts=["high", "persistent"]),
        registry=_registry(),
        compaction_routes={route.slug: route},
    )
    assert payload.model == expected_model
    assert payload.routing_reasoning_effort == updates[-1]
    assert payload.reasoning is not None and payload.reasoning.effort == baseline
    assert payload.input == [*items, {"type": "compaction_trigger"}]


def test_persistent_update_survives_route_baseline_override() -> None:
    route = CompactionRoute("gpt-6-astra", "gpt-5.6-luna", "low")
    payload = ResponsesRequest.model_validate(
        {
            "model": route.slug,
            "instructions": "",
            "reasoning": {"effort": "high"},
            "input": [
                {"type": "configuration_update", "reasoning": {"effort": "disabled"}},
                {"type": "compaction_trigger"},
            ],
        }
    )
    apply_api_key_enforcement(payload, None, registry=_registry(), compaction_routes={route.slug: route})
    assert payload.model == route.slug
    assert payload.routing_reasoning_effort == "disabled"


@pytest.mark.parametrize(
    ("model", "allowed", "denied"),
    [("gpt-6-astra", ["high"], "persistent"), ("gpt-5.6-luna", ["high", "persistent"], "disabled")],
)
def test_later_allowed_update_cannot_hide_a_forbidden_update(model: str, allowed: list[str], denied: str) -> None:
    payload = ResponsesRequest.model_validate(
        {
            "model": model,
            "instructions": "",
            "input": [
                {"type": "configuration_update", "reasoning": {"effort": "disabled"}},
                {"type": "configuration_update", "reasoning": {"effort": "high"}},
            ],
        }
    )
    with pytest.raises(ProxyReasoningEffortNotAllowed, match=f"'{denied}'"):
        apply_api_key_enforcement(payload, _api_key(allowed_reasoning_efforts=allowed), registry=_registry())


def test_api_key_allowlist_without_persistent_rejects_it() -> None:
    with pytest.raises(ProxyReasoningEffortNotAllowed, match="'persistent'"):
        apply_api_key_enforcement(_request(), _api_key(allowed_reasoning_efforts=["high"]), registry=_registry())


def test_persistent_is_never_a_route_effort() -> None:
    registry = _registry()
    astra = registry.get_models_with_fallback()["gpt-6-astra"]
    route = CompactionRoute("gpt-6-astra", "gpt-6-astra", "persistent")

    assert "persistent" not in route_reasoning_efforts(astra)
    assert (
        compaction_route_incompatibility(route, routes={route.slug: route}, registry=registry, client_windows={})
        == CompactionRouteIncompatibility.EFFORT_UNSUPPORTED
    )


def test_effortless_route_to_a_model_without_persistent_is_skipped() -> None:
    route = CompactionRoute("gpt-6-astra", "gpt-5.6-luna", None)
    payload = _request(trigger=True)

    apply_api_key_enforcement(payload, None, registry=_registry(), compaction_routes={route.slug: route})

    assert payload.model == "gpt-6-astra"
    assert payload.reasoning is not None
    assert payload.reasoning.effort == "disabled"


def test_route_with_its_own_effort_still_applies_to_persistent() -> None:
    route = CompactionRoute("gpt-6-astra", "gpt-5.6-luna", "low")
    payload = _request(trigger=True)

    apply_api_key_enforcement(payload, None, registry=_registry(), compaction_routes={route.slug: route})

    assert payload.model == "gpt-5.6-luna"
    assert payload.reasoning is not None
    assert payload.reasoning.effort == "low"


def test_account_restriction_accepts_and_matches_persistent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(account_cache, "get_model_registry", _registry)
    request = AccountModelSelectionRequest.model_validate(
        {"allModels": True, "selectedModels": [], "reasoningRestrictions": {"gpt-6-astra": ["persistent"]}}
    )
    persistent_only = cast(
        Account, SimpleNamespace(id="acc-persistent", reasoning_restrictions=request.reasoning_restrictions)
    )
    no_persistent = cast(
        Account, SimpleNamespace(id="acc-no-persistent", reasoning_restrictions={"gpt-6-astra": ["low", "high"]})
    )

    assert account_cache.is_account_reasoning_allowed(persistent_only, "gpt-6-astra", "disabled")
    assert not account_cache.is_account_reasoning_allowed(persistent_only, "gpt-6-astra", "high")
    assert not account_cache.is_account_reasoning_allowed(no_persistent, "gpt-6-astra", "disabled")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "effort", "logged", "upstream"),
    [
        ("gpt-6-astra", "disabled", "persistent", "disabled"),
        ("gpt-6-astra", "high", "high", None),
        ("gpt-5.6-luna", "disabled", "disabled", None),
    ],
)
async def test_request_log_names_persistent(
    monkeypatch: pytest.MonkeyPatch, model: str, effort: str, logged: str, upstream: str | None
) -> None:
    monkeypatch.setattr(request_log_module, "get_model_registry", _registry)
    rows: list[dict[str, Any]] = []

    class _Logs:
        async def add_log(self, **fields: Any) -> None:
            rows.append(fields)

    @asynccontextmanager
    async def repo_factory() -> AsyncIterator[SimpleNamespace]:
        yield SimpleNamespace(request_logs=_Logs())

    await _RequestLogMixin._persist_request_log(
        cast(_RequestLogMixin, SimpleNamespace(_repo_factory=repo_factory)),
        account_id="acc",
        api_key_id=None,
        request_id="req",
        archive_request_id=None,
        model=model,
        requested_model=None,
        latency_ms=1,
        status="success",
        reasoning_effort=effort,
    )

    assert rows[0]["reasoning_effort"] == logged
    assert rows[0]["upstream_reasoning_effort"] == upstream
