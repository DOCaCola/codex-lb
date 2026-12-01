"""Turbo mode: per-account speed tier forced on client traffic."""

from __future__ import annotations

import json
from datetime import datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest

from app.core.clients.proxy import UpstreamAccountStamp, apply_upstream_account_stamp
from app.core.openai.requests import ResponsesRequest
from app.modules.proxy import capability_routing
from app.modules.proxy._service.http_bridge.request_submit import _text_with_account_stamp

ULTRAFAST_ACCOUNT = "acc-pro500"
FAST_ONLY_ACCOUNT = "acc-plus"


class _Registry:
    """Catalog where gpt-6.2-sol offers ultrafast on the Pro 500 account and fast on both accounts."""

    def account_ids_for_model_service_tier(self, slug: str, service_tier: str | None) -> frozenset[str] | None:
        if slug != "gpt-6.2-sol":
            return frozenset()
        if service_tier == "ultrafast":
            return frozenset({ULTRAFAST_ACCOUNT})
        if service_tier == "priority":
            return frozenset({ULTRAFAST_ACCOUNT, FAST_ONLY_ACCOUNT})
        return frozenset()

    def cyber_access_programs_for_account(self, slug: str, account_id: str) -> frozenset[str]:
        return frozenset()


@pytest.fixture(autouse=True)
def _registry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(capability_routing, "get_model_registry", lambda: _Registry())


def _account(account_id: str, *, turbo: bool = True, ultrafast: bool = True) -> Any:
    return cast(
        Any,
        SimpleNamespace(
            id=account_id,
            codex_installation_id=None,
            security_work_authorized=False,
            turbo_enabled_at=datetime(2026, 12, 1) if turbo else None,
            turbo_ultrafast=ultrafast,
        ),
    )


@pytest.mark.parametrize(
    ("account", "model", "expected"),
    [
        (_account(ULTRAFAST_ACCOUNT), "gpt-6.2-sol", "ultrafast"),
        (_account(ULTRAFAST_ACCOUNT, ultrafast=False), "gpt-6.2-sol", "priority"),
        (_account(FAST_ONLY_ACCOUNT), "gpt-6.2-sol", "priority"),
        (_account(ULTRAFAST_ACCOUNT), "gpt-6.2-astra", None),
        (_account(ULTRAFAST_ACCOUNT, turbo=False), "gpt-6.2-sol", None),
        (_account(ULTRAFAST_ACCOUNT), None, None),
    ],
)
def test_turbo_uses_the_fastest_tier_the_account_offers(account: Any, model: str | None, expected: str | None) -> None:
    assert capability_routing.turbo_service_tier_for_account(account, model, None) == expected


def test_api_key_enforced_tier_wins_over_turbo() -> None:
    api_key = cast(Any, SimpleNamespace(enforced_service_tier="default"))

    assert (
        capability_routing.turbo_service_tier_for_account(_account(ULTRAFAST_ACCOUNT), "gpt-6.2-sol", api_key) is None
    )


def test_turbo_payload_copy_leaves_the_client_request_untouched() -> None:
    payload = ResponsesRequest.model_validate(
        {"model": "gpt-6.2-sol", "instructions": "", "input": [], "service_tier": "fast"}
    )

    turbo_payload = capability_routing.with_turbo_service_tier(payload, _account(ULTRAFAST_ACCOUNT), None)

    assert turbo_payload.service_tier == "ultrafast"
    assert payload.service_tier == "priority"
    assert (
        capability_routing.with_turbo_service_tier(payload, _account(ULTRAFAST_ACCOUNT, turbo=False), None) is payload
    )


def _stamp(account: Any, *, client: str | None, sent: str | None) -> UpstreamAccountStamp:
    return capability_routing.upstream_account_stamp(
        account, "gpt-6.2-sol", client_service_tier=client, sent_service_tier=sent, api_key=None
    )


def test_stamp_sets_the_turbo_tier_and_restores_the_client_tier_on_another_account() -> None:
    turbo_stamp = _stamp(_account(ULTRAFAST_ACCOUNT), client=None, sent=None)
    assert (turbo_stamp.service_tier, turbo_stamp.service_tier_set) == ("ultrafast", True)

    moved_stamp = _stamp(_account(FAST_ONLY_ACCOUNT, turbo=False), client=None, sent="ultrafast")
    assert (moved_stamp.service_tier, moved_stamp.service_tier_set) == (None, True)

    plain_stamp = _stamp(_account(FAST_ONLY_ACCOUNT, turbo=False), client="fast", sent="priority")
    assert plain_stamp.service_tier_set is False


def test_stamp_rewrites_the_tier_in_the_sent_frame() -> None:
    text = json.dumps({"type": "response.create", "model": "gpt-6.2-sol", "service_tier": "priority"})

    turbo_text = _text_with_account_stamp(text, _stamp(_account(ULTRAFAST_ACCOUNT), client="priority", sent="priority"))
    assert json.loads(turbo_text)["service_tier"] == "ultrafast"

    restored = _text_with_account_stamp(
        turbo_text, _stamp(_account(FAST_ONLY_ACCOUNT, turbo=False), client=None, sent="ultrafast")
    )
    assert "service_tier" not in json.loads(restored)


def test_payload_stamp_pops_or_sets_the_tier() -> None:
    payload: dict[str, Any] = {"service_tier": "ultrafast"}
    apply_upstream_account_stamp(payload, UpstreamAccountStamp(None, None, service_tier=None, service_tier_set=True))
    assert "service_tier" not in payload

    apply_upstream_account_stamp(
        payload, UpstreamAccountStamp(None, None, service_tier="priority", service_tier_set=True)
    )
    assert payload["service_tier"] == "priority"
