"""Turbo mode lifecycle: dashboard toggle, fast-mode exclusivity and auto-off at weekly resets."""

from __future__ import annotations

from datetime import UTC, timedelta

import pytest

from app.db.models import Account
from app.db.session import SessionLocal
from app.modules.accounts.repository import AccountsRepository
from app.modules.quota_webhook.repository import now_utc
from app.modules.usage.repository import UsageRepository, UsageWindowWrite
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


async def test_turbo_and_prohibited_fast_mode_exclude_each_other(async_client, account_id):
    assert (await _turbo(async_client, account_id)).status_code == 200

    settings = await async_client.put("/api/settings", json={"prohibitFastMode": True})
    assert settings.status_code == 200, settings.text
    assert await _enabled_at(account_id) is None

    refused = await _turbo(async_client, account_id)
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "fast_mode_prohibited"


async def test_weekly_reset_ends_turbo_without_a_webhook(async_client, account_id):
    assert (await _turbo(async_client, account_id)).status_code == 200
    start = now_utc() + timedelta(seconds=1)
    weekly_reset = _epoch(start + timedelta(days=3))
    five_hour_reset = _epoch(start + timedelta(hours=2))

    await _sample(account_id, start, 80, window_minutes=300, reset_at=five_hour_reset)
    await _sample(account_id, start + timedelta(seconds=60), 0, window_minutes=300, reset_at=five_hour_reset)
    assert await _enabled_at(account_id) is not None

    await _sample(account_id, start, 80, window_minutes=10080, reset_at=weekly_reset)
    await _sample(account_id, start + timedelta(seconds=60), 0, window_minutes=10080, reset_at=weekly_reset)
    assert await _enabled_at(account_id) is None


async def test_turbo_without_auto_off_survives_a_weekly_reset(async_client, account_id):
    assert (await _turbo(async_client, account_id, auto_off=False)).status_code == 200
    start = now_utc() + timedelta(seconds=1)
    weekly_reset = _epoch(start + timedelta(days=3))

    await _sample(account_id, start, 80, window_minutes=10080, reset_at=weekly_reset)
    await _sample(account_id, start + timedelta(seconds=60), 0, window_minutes=10080, reset_at=weekly_reset)
    assert await _enabled_at(account_id) is not None
