from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from app.db.models import QuotaResetAnnouncementObservation, QuotaWebhookDelivery, QuotaWebhookRedemption
from app.db.session import SessionLocal
from app.modules.accounts.repository import AccountsRepository
from app.modules.quota_webhook.repository import now_utc, redemption_intent
from app.modules.usage.repository import UsageRepository, UsageWindowWrite
from tests.integration.test_usage_api import _make_account

pytestmark = pytest.mark.integration
PATH = "/api/quota-reset-announcements"
WEBHOOK_PATH = "/api/settings/quota-reset-webhook"


def _iso(value: datetime) -> str:
    return value.replace(tzinfo=UTC).isoformat()


@pytest.fixture
async def accounts(async_client):
    response = await async_client.put(
        WEBHOOK_PATH,
        json={"enabled": True, "kinds": ["scheduled", "unexpected", "redeemed"], "url": "https://example.com/hook"},
    )
    assert response.status_code == 200, response.text
    async with SessionLocal() as session:
        for account_id in ("announce-a", "announce-b"):
            account = _make_account(account_id, f"{account_id}@example.com")
            account.chatgpt_account_id = f"upstream-{account_id}"
            await AccountsRepository(session).upsert(account)
    return now_utc() + timedelta(seconds=1)


async def _snapshot(at: datetime, percent: float, *, account: str = "announce-a", reset: int | None = None) -> None:
    async with SessionLocal() as session:
        await UsageRepository(session).add_account_snapshot(
            account,
            [
                UsageWindowWrite(
                    window="secondary",
                    used_percent=percent,
                    reset_at=reset or int((at + timedelta(days=3)).replace(tzinfo=UTC).timestamp()),
                    window_minutes=10080,
                )
            ],
            recorded_at=at,
        )


async def _surprise_reset(start: datetime, *, account: str = "announce-a") -> None:
    reset = int((start + timedelta(days=3)).replace(tzinfo=UTC).timestamp())
    await _snapshot(start, 80, account=account, reset=reset)
    await _snapshot(start + timedelta(seconds=60), 0, account=account, reset=reset)


async def _payloads() -> list[dict]:
    async with SessionLocal() as session:
        rows = await session.scalars(select(QuotaWebhookDelivery).order_by(QuotaWebhookDelivery.created_at))
        return [json.loads(row.payload) for row in rows]


async def _announce(async_client, resets_at: datetime, **fields: str) -> dict:
    response = await async_client.put(PATH + "/current", json={"resetsAt": _iso(resets_at), **fields})
    assert response.status_code == 200, response.text
    return response.json()["announcements"][0]


async def _current(async_client) -> dict:
    return (await async_client.get(PATH)).json()["announcements"][0]


async def test_entry_is_created_edited_and_removed(async_client, accounts):
    assert (await async_client.get(PATH)).json() == {"announcements": []}
    resets_at = accounts + timedelta(hours=30)

    created = await _announce(async_client, resets_at, comment="  Reset for everyone  ", url="https://x.com/post")
    assert created["state"] == "upcoming"
    assert created["comment"] == "Reset for everyone"
    assert created["url"] == "https://x.com/post"
    assert (created["accountsTotal"], created["accountsReset"], created["observations"]) == (2, 0, [])

    edited = await _announce(async_client, resets_at + timedelta(hours=1), comment=" ")
    assert edited["id"] == created["id"]
    assert (edited["comment"], edited["url"]) == (None, None)
    assert len((await async_client.get(PATH)).json()["announcements"]) == 1

    removed = await async_client.delete(PATH + "/current")
    assert removed.status_code == 200
    assert removed.json() == {"announcements": []}
    assert (await async_client.delete(PATH + "/current")).status_code == 404


async def test_time_must_be_ahead_and_link_must_be_http(async_client, accounts):
    passed = await async_client.put(PATH + "/current", json={"resetsAt": _iso(accounts - timedelta(hours=1))})
    assert passed.status_code == 400
    assert passed.json()["error"]["code"] == "announced_reset_time_passed"

    for payload in ({"url": "javascript:alert(1)"}, {"comment": "x" * 121}):
        invalid = await async_client.put(
            PATH + "/current", json={"resetsAt": _iso(accounts + timedelta(hours=1)), **payload}
        )
        assert invalid.status_code == 422


async def test_surprise_resets_resolve_each_account_and_close_the_entry(async_client, accounts):
    entry = await _announce(
        async_client, accounts + timedelta(hours=1), comment="After the rollout", url="https://x.com/p"
    )

    await _surprise_reset(accounts)

    rolling = await _current(async_client)
    assert rolling["state"] == "rolling"
    assert (rolling["accountsTotal"], rolling["accountsReset"]) == (2, 1)
    assert [(row["accountId"], row["window"], row["windowMinutes"]) for row in rolling["observations"]] == [
        ("announce-a", "secondary", 10080)
    ]
    (payload,) = await _payloads()
    assert payload["kind"] == "unexpected"
    assert payload["announcement"] == {
        "id": entry["id"],
        "expected_at": _iso(accounts + timedelta(hours=1)),
        "comment": "After the rollout",
        "url": "https://x.com/p",
    }

    await _surprise_reset(accounts + timedelta(minutes=20), account="announce-b")

    closed = await _current(async_client)
    assert closed["state"] == "closed"
    assert closed["accountsReset"] == 2
    # The closed entry is history: the next save starts a new one.
    assert (await _announce(async_client, accounts + timedelta(days=5)))["id"] != entry["id"]


async def test_resets_are_matched_without_webhook_delivery(async_client, accounts):
    disabled = await async_client.put(WEBHOOK_PATH, json={"enabled": False, "kinds": ["unexpected"]})
    assert disabled.status_code == 200, disabled.text
    start = now_utc() + timedelta(seconds=1)
    await _announce(async_client, start + timedelta(hours=1))

    await _surprise_reset(start)

    assert (await _current(async_client))["state"] == "rolling"
    assert await _payloads() == []


async def test_scheduled_reset_inside_the_tolerance_is_not_counted(async_client, accounts):
    await _announce(async_client, accounts + timedelta(hours=1))
    deadline = int((accounts + timedelta(seconds=30)).replace(tzinfo=UTC).timestamp())

    await _snapshot(accounts, 80, reset=deadline)
    await _snapshot(accounts + timedelta(seconds=60), 0)

    (payload,) = await _payloads()
    assert (payload["kind"], payload["announcement"]) == ("scheduled", None)
    waiting = await _current(async_client)
    assert (waiting["state"], waiting["accountsReset"], waiting["observations"]) == ("upcoming", 0, [])

    # The account still resolves when its surprise reset follows.
    await _surprise_reset(accounts + timedelta(minutes=10))
    assert (await _current(async_client))["accountsReset"] == 1


async def test_redeemed_reset_is_not_counted(async_client, accounts):
    await _announce(async_client, accounts + timedelta(hours=1))
    reset = int((accounts + timedelta(days=3)).replace(tzinfo=UTC).timestamp())

    await _snapshot(accounts, 80, reset=reset)
    async with SessionLocal() as session:
        await redemption_intent(session, "upstream-announce-a")
        await session.execute(update(QuotaWebhookRedemption).values(redeemed_at=accounts + timedelta(seconds=30)))
        await session.commit()
    await _snapshot(accounts + timedelta(seconds=60), 0, reset=reset)

    (payload,) = await _payloads()
    assert (payload["kind"], payload["announcement"]) == ("redeemed", None)
    assert (await _current(async_client))["observations"] == []


async def test_surprise_reset_outside_the_tolerance_is_not_counted(async_client, accounts):
    await _announce(async_client, accounts + timedelta(hours=7))

    await _surprise_reset(accounts)

    (payload,) = await _payloads()
    assert (payload["kind"], payload["announcement"]) == ("unexpected", None)
    assert (await _current(async_client))["state"] == "upcoming"


async def test_removing_a_rolling_entry_keeps_its_observed_resets(async_client, accounts):
    entry = await _announce(async_client, accounts + timedelta(hours=1))
    await _surprise_reset(accounts)

    removed = await async_client.delete(PATH + "/current")

    assert removed.status_code == 200
    (kept,) = removed.json()["announcements"]
    assert (kept["id"], kept["state"], len(kept["observations"])) == (entry["id"], "closed", 1)
    # A closed entry takes no further resets.
    await _surprise_reset(accounts + timedelta(minutes=10), account="announce-b")
    async with SessionLocal() as session:
        observed = await session.scalars(select(QuotaResetAnnouncementObservation.account_id))
        assert list(observed) == ["announce-a"]


async def test_saving_and_removing_require_ops_permission(app_instance, async_client, monkeypatch):
    from app.core.auth.dashboard_access import Permission
    from tests.integration.test_dashboard_permission_gates import _principal_without, _use_principal

    _use_principal(app_instance, monkeypatch, _principal_without(Permission.SECURITY_WRITE, Permission.OPS_WRITE))
    assert (await async_client.get(PATH)).status_code == 200
    saved = await async_client.put(PATH + "/current", json={"resetsAt": _iso(now_utc() + timedelta(hours=1))})
    assert saved.status_code == 403
    assert (await async_client.delete(PATH + "/current")).status_code == 403
