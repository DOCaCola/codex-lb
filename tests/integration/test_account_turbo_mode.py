"""Turbo mode lifecycle: dashboard toggle, fast-mode exclusivity and its end at weekly resets or a drained quota."""

from __future__ import annotations

import json
from datetime import UTC, timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

import app.modules.proxy.api as proxy_api
import app.modules.proxy.service as proxy
from app.db.models import Account, RequestLog
from app.db.session import SessionLocal
from app.dependencies import get_proxy_service_for_app
from app.modules.accounts.repository import AccountsRepository
from app.modules.proxy import capability_routing
from app.modules.proxy.account_cache import RoutingAvailabilityCache, get_routing_availability_cache
from app.modules.quota_webhook.repository import now_utc
from app.modules.usage.repository import UsageRepository, UsageWindowWrite
from tests.integration.test_http_responses_bridge import (
    _FakeBridgeUpstreamWebSocket,
    _get_account,
    _install_bridge_settings,
)
from tests.integration.test_usage_api import _make_account

pytestmark = pytest.mark.integration


@pytest.fixture
async def account_id() -> str:
    async with SessionLocal() as session:
        await AccountsRepository(session).upsert(_make_account("turbo-a", "turbo@example.com", plan_type="pro"))
    return "turbo-a"


async def _turbo(async_client, account_id: str, *, enabled: bool = True, auto_off: bool = True):
    return await async_client.put(
        f"/api/accounts/{account_id}/turbo", json={"enabled": enabled, "ultrafast": True, "autoOff": auto_off}
    )


async def _enabled_at(account_id: str):
    async with SessionLocal() as session:
        account = await session.get(Account, account_id)
        assert account is not None
        return account.turbo_enabled_at


async def _sample(account_id: str, at, percent: float, *, window_minutes: int, reset_at: int) -> None:
    async with SessionLocal() as session:
        await UsageRepository(session).add_account_snapshot(
            account_id,
            [
                UsageWindowWrite(
                    window="secondary" if window_minutes >= 10080 else "primary",
                    used_percent=percent,
                    reset_at=reset_at,
                    window_minutes=window_minutes,
                )
            ],
            recorded_at=at,
        )


def _epoch(value) -> int:
    return int(value.replace(tzinfo=UTC).timestamp())


@pytest.fixture
def fast_catalog(monkeypatch, account_id):
    registry = Mock()
    registry.account_ids_for_model_service_tier.side_effect = lambda model, tier: (
        {account_id} if tier == "priority" or (model == "gpt-6.2-sol" and tier == "ultrafast") else set()
    )
    registry.cyber_access_programs_for_account.return_value = frozenset()
    monkeypatch.setattr(capability_routing, "get_model_registry", lambda: registry)


async def _logged_tiers(account_id):
    async with SessionLocal() as db:
        tiers = await db.scalars(
            select(RequestLog.requested_service_tier).where(RequestLog.account_id == account_id).order_by(RequestLog.id)
        )
        return tiers.all()


@pytest.mark.parametrize("effort", ["disabled", "high"], ids=["persistent", "high"])
@pytest.mark.parametrize("cancel", ["manual", "weekly", "prohibit"])
def test_turbo_changes_on_open_websocket(app_instance, monkeypatch, account_id, fast_catalog, effort, cancel):
    upstream = _FakeBridgeUpstreamWebSocket()
    connects = []

    async def connect(self, *args, **kwargs):
        connects.append(account_id)
        return await _get_account(account_id), upstream

    async def weekly_reset():
        start = now_utc() + timedelta(seconds=1)
        reset = _epoch(start + timedelta(days=3))
        await _sample(account_id, start, 80, window_minutes=10080, reset_at=reset)
        await _sample(account_id, start + timedelta(seconds=60), 0, window_minutes=10080, reset_at=reset)

    async def logged_tiers():
        await get_proxy_service_for_app(app_instance).drain_persistence_tasks(timeout_seconds=5)
        return await _logged_tiers(account_id)

    monkeypatch.setattr(proxy_api, "_websocket_firewall_denial_response", AsyncMock(return_value=None))
    monkeypatch.setattr(proxy_api, "validate_proxy_api_key_authorization", AsyncMock(return_value=None))
    monkeypatch.setattr(proxy.ProxyService, "_connect_proxy_websocket", connect)
    with (
        TestClient(app_instance, base_url="http://localhost", client=("127.0.0.1", 50000)) as client,
        client.websocket_connect("/backend-api/codex/responses") as ws,
    ):
        assert client.portal is not None
        for index, expected in enumerate([None, "priority", None]):
            prohibit = index == 2 and cancel == "prohibit"
            if prohibit:
                settings = client.put("/api/settings", json={"prohibitFastMode": True})
                assert settings.status_code == 200, settings.text
            elif index == 2 and cancel == "weekly":
                client.portal.call(weekly_reset)
            elif index:
                result = client.put(
                    f"/api/accounts/{account_id}/turbo",
                    json={"enabled": index == 1, "ultrafast": True, "autoOff": True},
                )
                assert result.status_code == 200, result.text
            previous = f"resp_bridge_{index}" if index else None
            body = {
                "type": "response.create",
                "model": "gpt-6.3-astra",
                "reasoning": {"effort": effort},
                "input": f"turn {index}",
                "prompt_cache_key": "turbo-thread",
            }
            if prohibit:
                body["service_tier"] = "priority"
            if previous:
                body["previous_response_id"] = previous
            ws.send_json(body)
            assert ws.receive_json()["type"] == "response.created"
            assert ws.receive_json()["type"] == "response.completed"
            frame = json.loads(upstream.sent_text[-1])
            assert frame.get("service_tier") == expected
            assert frame.get("previous_response_id") == previous
            assert frame["prompt_cache_key"] == "turbo-thread"
            assert frame["reasoning"]["effort"] == effort
            assert not upstream.closed
        assert client.portal.call(logged_tiers) == [None, "priority", None]
    assert connects == [account_id]
    assert len(upstream.sent_text) == 3


async def test_turbo_changes_on_reused_http_bridge(async_client, monkeypatch, account_id, fast_catalog):
    _install_bridge_settings(monkeypatch, enabled=True)
    account = await _get_account(account_id)
    await get_routing_availability_cache().refresh_from_db()
    upstream = _FakeBridgeUpstreamWebSocket()
    connect = AsyncMock(return_value=upstream)
    monkeypatch.setattr(proxy, "connect_responses_websocket", connect)
    monkeypatch.setattr(proxy.ProxyService, "_ensure_fresh_with_budget", AsyncMock(return_value=account))
    monkeypatch.setattr(
        proxy.ProxyService,
        "_select_account_with_budget",
        AsyncMock(return_value=proxy.AccountSelection(account=account, error_message=None)),
    )
    for index, expected in enumerate([None, "ultrafast", "priority", None]):
        if index:
            result = await async_client.put(
                f"/api/accounts/{account_id}/turbo",
                json={"enabled": index != 3, "ultrafast": index == 1, "autoOff": True},
            )
            assert result.status_code == 200
        previous = f"resp_bridge_{index}" if index else None
        body = {"model": "gpt-6.2-sol", "instructions": "Answer", "input": f"turn {index}", "prompt_cache_key": "turbo"}
        if previous:
            body["previous_response_id"] = previous
        response = await async_client.post("/v1/responses", json=body)
        assert response.status_code == 200, response.text
        assert response.json()["id"] == f"resp_bridge_{index + 1}"
        frame = json.loads(upstream.sent_text[-1])
        assert frame.get("service_tier") == expected
        assert frame.get("previous_response_id") == previous
        assert frame["prompt_cache_key"] == "turbo"
    connect.assert_awaited_once()
    assert len(upstream.sent_text) == 4
    assert await _logged_tiers(account_id) == [None, "ultrafast", "priority", None]


async def test_turbo_refresh_reaches_existing_accounts_on_another_replica(async_client, account_id):
    replica = RoutingAvailabilityCache()
    stale = await _get_account(account_id)
    await replica.refresh_from_db()
    assert not replica.turbo_policy(stale).enabled
    assert (await _turbo(async_client, account_id)).status_code == 200
    await replica.refresh_from_db()
    assert replica.turbo_policy(stale).enabled
    assert replica.turbo_policy(stale).ultrafast
    enabled_account = await _get_account(account_id)
    assert (await _turbo(async_client, account_id, enabled=False)).status_code == 200
    await replica.refresh_from_db()
    assert not replica.turbo_policy(enabled_account).enabled


async def test_turbo_toggle_keeps_its_start_and_shows_on_the_account(async_client, account_id):
    response = await _turbo(async_client, account_id)
    assert response.status_code == 200, response.text
    started = response.json()["enabledAt"]
    assert started is not None

    again = await _turbo(async_client, account_id, auto_off=False)
    assert again.json() == {"enabledAt": started, "ultrafast": True, "autoOff": False}

    [summary] = [
        row for row in (await async_client.get("/api/accounts")).json()["accounts"] if row["accountId"] == account_id
    ]
    assert (summary["turboEnabledAt"], summary["turboAutoOff"]) == (started, False)

    cancelled = await _turbo(async_client, account_id, enabled=False)
    assert cancelled.json()["enabledAt"] is None


async def test_turbo_and_prohibited_fast_mode_exclude_each_other(async_client, account_id, fast_catalog):
    assert (await _turbo(async_client, account_id)).status_code == 200
    stale = await _get_account(account_id)
    assert capability_routing.turbo_service_tier_for_account(stale, "gpt-6.3-astra", None) == "priority"

    settings = await async_client.put("/api/settings", json={"prohibitFastMode": True})
    assert settings.status_code == 200, settings.text
    assert await _enabled_at(account_id) is None
    assert capability_routing.turbo_service_tier_for_account(stale, "gpt-6.3-astra", None) is None

    refused = await _turbo(async_client, account_id)
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "fast_mode_prohibited"


async def test_weekly_reset_ends_turbo_without_a_webhook(async_client, account_id, fast_catalog):
    assert (await _turbo(async_client, account_id)).status_code == 200
    stale = await _get_account(account_id)
    await get_routing_availability_cache().refresh_from_db()
    start = now_utc() + timedelta(seconds=1)
    weekly_reset = _epoch(start + timedelta(days=3))
    five_hour_reset = _epoch(start + timedelta(hours=2))

    await _sample(account_id, start, 80, window_minutes=300, reset_at=five_hour_reset)
    await _sample(account_id, start + timedelta(seconds=60), 0, window_minutes=300, reset_at=five_hour_reset)
    assert await _enabled_at(account_id) is not None
    assert capability_routing.turbo_service_tier_for_account(stale, "gpt-6.3-astra", None) == "priority"

    await _sample(account_id, start, 80, window_minutes=10080, reset_at=weekly_reset)
    await _sample(account_id, start + timedelta(seconds=60), 0, window_minutes=10080, reset_at=weekly_reset)
    assert await _enabled_at(account_id) is None
    assert capability_routing.turbo_service_tier_for_account(stale, "gpt-6.3-astra", None) is None


async def test_turbo_without_auto_off_survives_a_weekly_reset(async_client, account_id):
    assert (await _turbo(async_client, account_id, auto_off=False)).status_code == 200
    start = now_utc() + timedelta(seconds=1)
    weekly_reset = _epoch(start + timedelta(days=3))

    await _sample(account_id, start, 80, window_minutes=10080, reset_at=weekly_reset)
    await _sample(account_id, start + timedelta(seconds=60), 0, window_minutes=10080, reset_at=weekly_reset)
    assert await _enabled_at(account_id) is not None


async def _reading(account_id: str, source: str, windows: list[UsageWindowWrite]) -> None:
    async with SessionLocal() as session:
        usage = UsageRepository(session)
        if source == "poll":
            await usage.add_account_snapshot(account_id, windows)
        else:
            await usage.settle_live_account_snapshot(account_id=account_id, chatgpt_account_id=None, windows=windows)


@pytest.mark.parametrize("source", ["poll", "live"])
@pytest.mark.parametrize("weekly_slot", ["primary", "secondary"])
async def test_drained_weekly_quota_ends_turbo_even_without_auto_off(
    async_client, account_id, fast_catalog, source, weekly_slot
):
    assert (await _turbo(async_client, account_id, auto_off=False)).status_code == 200
    stale = await _get_account(account_id)
    await get_routing_availability_cache().refresh_from_db()
    reset = _epoch(now_utc() + timedelta(days=3))

    def weekly(percent: float) -> UsageWindowWrite:
        return UsageWindowWrite(window=weekly_slot, used_percent=percent, reset_at=reset, window_minutes=10080)

    await _reading(account_id, source, [weekly(99)])
    assert await _enabled_at(account_id) is not None
    assert capability_routing.turbo_service_tier_for_account(stale, "gpt-6.3-astra", None) == "priority"

    await _reading(account_id, source, [weekly(100)])
    assert await _enabled_at(account_id) is None
    assert capability_routing.turbo_service_tier_for_account(stale, "gpt-6.3-astra", None) is None

    refused = await _turbo(async_client, account_id)
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "weekly_quota_drained"
    assert (await _turbo(async_client, account_id, enabled=False)).status_code == 200

    await _reading(account_id, "poll", [weekly(0)])
    assert (await _turbo(async_client, account_id)).status_code == 200


def _weekly_on_credits(percent: float, reset_at: int, balance: float = 500) -> UsageWindowWrite:
    return UsageWindowWrite(
        window="secondary",
        used_percent=percent,
        reset_at=reset_at,
        window_minutes=10080,
        credits_has=balance > 0,
        credits_unlimited=False,
        credits_balance=balance,
    )


@pytest.mark.parametrize("source", ["poll", "live"])
async def test_turbo_enabled_again_on_credits_lasts_until_the_next_week_is_drained(async_client, account_id, source):
    reset = _epoch(now_utc() + timedelta(days=3))
    assert (await _turbo(async_client, account_id, auto_off=False)).status_code == 200
    await _reading(account_id, source, [_weekly_on_credits(100, reset)])
    assert await _enabled_at(account_id) is None

    assert (await _turbo(async_client, account_id, auto_off=False)).status_code == 200
    await _reading(account_id, source, [_weekly_on_credits(100, reset, balance=400)])
    await _reading(account_id, source, [_weekly_on_credits(100, reset + 1, balance=0)])
    assert await _enabled_at(account_id) is not None
    options = await _turbo(async_client, account_id, auto_off=False)
    assert options.status_code == 200, options.text

    next_reset = _epoch(now_utc() + timedelta(days=7, minutes=1))
    await _reading(account_id, source, [_weekly_on_credits(40, next_reset)])
    assert await _enabled_at(account_id) is not None
    await _reading(account_id, source, [_weekly_on_credits(100, next_reset)])
    assert await _enabled_at(account_id) is None


async def test_turbo_enabled_after_an_elapsed_drained_week_ends_when_the_new_week_is_drained(async_client, account_id):
    now = now_utc()
    await _reading(account_id, "poll", [_weekly_on_credits(100, _epoch(now - timedelta(minutes=1)))])
    assert (await _turbo(async_client, account_id, auto_off=False)).status_code == 200
    await _reading(account_id, "live", [_weekly_on_credits(100, _epoch(now + timedelta(days=6)))])
    assert await _enabled_at(account_id) is None


@pytest.mark.parametrize(("policy", "balance"), [("never", 500), ("spend", 0)])
async def test_turbo_on_a_drained_week_needs_credits_the_account_may_spend(async_client, account_id, policy, balance):
    updated = await async_client.put(f"/api/accounts/{account_id}/credit-policy", json={"creditPolicy": policy})
    assert updated.status_code == 200, updated.text
    await _reading(account_id, "poll", [_weekly_on_credits(100, _epoch(now_utc() + timedelta(days=3)), balance)])
    refused = await _turbo(async_client, account_id)
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "weekly_quota_drained"


@pytest.mark.parametrize("source", ["poll", "live"])
async def test_drained_five_hour_window_keeps_turbo(async_client, account_id, source):
    now = now_utc()
    five_hour = UsageWindowWrite(
        window="primary", used_percent=100, reset_at=_epoch(now + timedelta(hours=2)), window_minutes=300
    )
    weekly = UsageWindowWrite(
        window="secondary", used_percent=60, reset_at=_epoch(now + timedelta(days=3)), window_minutes=10080
    )
    assert (await _turbo(async_client, account_id)).status_code == 200
    await _reading(account_id, source, [five_hour, weekly])
    assert await _enabled_at(account_id) is not None
    assert (await _turbo(async_client, account_id)).status_code == 200


async def test_turbo_can_start_once_the_drained_week_has_elapsed(async_client, account_id):
    elapsed = UsageWindowWrite(
        window="secondary", used_percent=100, reset_at=_epoch(now_utc() - timedelta(minutes=1)), window_minutes=10080
    )
    await _reading(account_id, "poll", [elapsed])
    assert (await _turbo(async_client, account_id)).status_code == 200
