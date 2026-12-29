from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from app.db.models import (
    QuotaResetEvent,
    QuotaWebhookBaseline,
    QuotaWebhookDelivery,
    QuotaWebhookRedemption,
    UsageHistory,
)
from app.db.session import SessionLocal
from app.modules.accounts.repository import AccountsRepository
from app.modules.quota_webhook.repository import now_utc, redemption_intent
from app.modules.usage.repository import UsageRepository, UsageWindowWrite
from tests.integration.test_usage_api import _make_account

pytestmark = pytest.mark.integration
PATH = "/api/quota-reset-announcements"
EVENTS_PATH = "/api/quota-reset-events"
FEEDS_PATH = "/api/settings/quota-reset-feeds"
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


async def _events(async_client, account: str | None = None) -> list[dict]:
    response = await async_client.get(EVENTS_PATH, params={"accountId": account} if account else {})
    assert response.status_code == 200, response.text
    return response.json()["events"]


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


@pytest.mark.parametrize("kind", ["scheduled", "unexpected", "redeemed"])
async def test_short_refill_never_tracks_or_claims_an_announcement(async_client, accounts, kind):
    await _announce(async_client, accounts + timedelta(hours=2))
    start = int(accounts.replace(tzinfo=UTC).timestamp())
    async with SessionLocal() as session:
        repo = UsageRepository(session)
        if kind == "redeemed":
            await redemption_intent(session, "upstream-announce-a")
        for seconds, used in [(0, 90), (60, 0)]:
            await repo.add_account_snapshot(
                "announce-a",
                [
                    UsageWindowWrite(
                        window="primary",
                        used_percent=used,
                        reset_at=start + (30 if kind == "scheduled" else 3600),
                        window_minutes=300,
                    )
                ],
                recorded_at=accounts + timedelta(seconds=seconds),
            )
        assert await session.scalar(select(QuotaWebhookBaseline)) is None
        assert await session.scalar(select(QuotaResetEvent)) is None
        assert list(await session.scalars(select(UsageHistory.used_percent).order_by(UsageHistory.id))) == [90, 0]
    assert (await _current(async_client))["state"] == "upcoming"
    assert await _payloads() == []


@pytest.mark.parametrize("weekly_only", [False, True])
async def test_rollout_tracks_the_week_regardless_of_slot(async_client, accounts, weekly_only):
    await _announce(async_client, accounts + timedelta(hours=2))
    start = int(accounts.replace(tzinfo=UTC).timestamp())
    async with SessionLocal() as session:
        for seconds, used in [(0, 85), (60, 0)]:
            windows = [
                UsageWindowWrite(
                    window="primary" if weekly_only else "secondary",
                    used_percent=used,
                    reset_at=start + 86400,
                    window_minutes=10080,
                )
            ]
            if not weekly_only:
                windows.append(
                    UsageWindowWrite(window="primary", used_percent=used, reset_at=start + 3600, window_minutes=300)
                )
            await UsageRepository(session).add_account_snapshot(
                "announce-a", windows, recorded_at=accounts + timedelta(seconds=seconds)
            )
    (event,) = await _events(async_client)
    assert (event["kind"], event["windowMinutes"]) == ("announced", 10080)
    (payload,) = await _payloads()
    assert payload["window_minutes"] == 10080
    (observation,) = (await _current(async_client))["observations"]
    assert observation["windowMinutes"] == 10080


@pytest.mark.parametrize(("window", "minutes"), [("primary", 10080), ("monthly", 43200)])
async def test_scheduled_long_reset_keeps_its_history_and_webhook(async_client, accounts, window, minutes):
    start = int(accounts.replace(tzinfo=UTC).timestamp())
    async with SessionLocal() as session:
        for seconds, used, deadline in [(0, 90, start + 30), (60, 0, start + 30 + minutes * 60)]:
            await UsageRepository(session).add_account_snapshot(
                "announce-a",
                [UsageWindowWrite(window=window, used_percent=used, reset_at=deadline, window_minutes=minutes)],
                recorded_at=accounts + timedelta(seconds=seconds),
            )
    (event,) = await _events(async_client)
    assert (event["kind"], event["windowMinutes"]) == ("scheduled", minutes)
    (payload,) = await _payloads()
    assert (payload["kind"], payload["window_minutes"]) == ("scheduled", minutes)


async def test_existing_short_events_neither_count_nor_get_backfilled(async_client, accounts):
    announcement = await _announce(async_client, accounts + timedelta(hours=2))
    async with SessionLocal() as session:
        for account, link in [("announce-a", announcement["id"]), ("announce-b", None)]:
            session.add(
                QuotaResetEvent(
                    id=account,
                    account_id=account,
                    window="primary",
                    window_minutes=300,
                    kind="unexpected",
                    announcement_id=link,
                    used_percent_before=80,
                    used_percent_after=0,
                    observed_at=accounts,
                )
            )
        await session.commit()
    await _announce(async_client, accounts + timedelta(hours=1))
    assert (await _current(async_client))["observations"] == []
    assert await _events(async_client) == []
    async with SessionLocal() as session:
        old_event = await session.get(QuotaResetEvent, "announce-b")
        assert old_event is not None and old_event.announcement_id is None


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


async def test_surprise_reset_before_the_announcement_and_the_tolerance_is_not_counted(async_client, accounts):
    await _surprise_reset(accounts)
    # Entered after the reset, which is more than six hours ahead of the announced time.
    async with SessionLocal() as session:
        await session.execute(update(QuotaResetEvent).values(observed_at=now_utc() - timedelta(minutes=1)))
        await session.commit()
    await _announce(async_client, accounts + timedelta(hours=7))

    (payload,) = await _payloads()
    assert (payload["kind"], payload["announcement"]) == ("unexpected", None)
    assert (await _current(async_client))["state"] == "upcoming"


async def test_surprise_reset_long_before_the_deadline_is_counted(async_client, accounts):
    entry = await _announce(async_client, accounts + timedelta(hours=30))

    await _surprise_reset(accounts)

    (payload,) = await _payloads()
    assert payload["announcement"]["id"] == entry["id"]
    assert (await _current(async_client))["state"] == "rolling"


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
        observed = await session.scalars(
            select(QuotaResetEvent.account_id).where(QuotaResetEvent.announcement_id.is_not(None))
        )
        assert list(observed) == ["announce-a"]


async def test_saving_and_removing_require_ops_permission(app_instance, async_client, monkeypatch):
    from app.core.auth.dashboard_access import Permission
    from tests.integration.test_dashboard_permission_gates import _principal_without, _use_principal

    _use_principal(app_instance, monkeypatch, _principal_without(Permission.SECURITY_WRITE, Permission.OPS_WRITE))
    assert (await async_client.get(PATH)).status_code == 200
    saved = await async_client.put(PATH + "/current", json={"resetsAt": _iso(now_utc() + timedelta(hours=1))})
    assert saved.status_code == 403
    assert (await async_client.delete(PATH + "/current")).status_code == 403
    assert (await async_client.get(FEEDS_PATH)).status_code == 200
    assert (await async_client.put(FEEDS_PATH + "/nextreset", json={"enabled": False})).status_code == 403


async def test_every_detected_reset_enters_the_history(async_client, accounts):
    entry = await _announce(async_client, accounts + timedelta(hours=1), comment="Rollout", url="https://x.com/p")
    deadline = int((accounts + timedelta(seconds=30)).replace(tzinfo=UTC).timestamp())

    await _snapshot(accounts, 80, reset=deadline)
    await _snapshot(accounts + timedelta(seconds=60), 0)
    await _surprise_reset(accounts + timedelta(minutes=10))
    # The window counts once for the announcement.
    await _surprise_reset(accounts + timedelta(minutes=20))

    events = await _events(async_client, "announce-a")
    assert [(event["kind"], event["usedPercentBefore"], event["usedPercentAfter"]) for event in events] == [
        ("unexpected", 80, 0),
        ("announced", 80, 0),
        ("scheduled", 80, 0),
    ]
    assert (events[1]["announcementId"], events[1]["comment"], events[1]["url"]) == (
        entry["id"],
        "Rollout",
        "https://x.com/p",
    )
    assert (events[0]["announcementId"], events[0]["comment"]) == (None, None)
    assert (events[0]["window"], events[0]["windowMinutes"]) == ("secondary", 10080)
    assert await _events(async_client, "announce-b") == []
    assert len(await _events(async_client)) == 3


async def test_redeemed_reset_enters_the_history_without_webhook_delivery(async_client, accounts):
    disabled = await async_client.put(WEBHOOK_PATH, json={"enabled": False, "kinds": ["unexpected"]})
    assert disabled.status_code == 200, disabled.text
    start = now_utc() + timedelta(seconds=1)
    reset = int((start + timedelta(days=3)).replace(tzinfo=UTC).timestamp())

    await _snapshot(start, 80, reset=reset)
    async with SessionLocal() as session:
        await redemption_intent(session, "upstream-announce-a")
        await session.execute(update(QuotaWebhookRedemption).values(redeemed_at=start + timedelta(seconds=30)))
        await session.commit()
    await _snapshot(start + timedelta(seconds=60), 0, reset=reset)

    assert [event["kind"] for event in await _events(async_client)] == ["redeemed"]


async def test_entry_without_a_time_counts_resets_from_its_announcement(async_client, accounts):
    saved = await async_client.put(PATH + "/current", json={"comment": "Reset soon"})
    assert saved.status_code == 200, saved.text
    (entry,) = saved.json()["announcements"]
    assert (entry["resetsAt"], entry["confirmedAt"], entry["state"]) == (None, None, "upcoming")
    assert entry["operatorEdited"] is True
    start = now_utc() + timedelta(seconds=1)

    await _surprise_reset(start)

    rolling = await _current(async_client)
    assert (rolling["state"], rolling["accountsReset"]) == ("rolling", 1)
    (payload,) = await _payloads()
    assert payload["announcement"] == {"id": entry["id"], "expected_at": None, "comment": "Reset soon", "url": None}
    # The time can follow later. The entry stays the same one.
    timed = await _announce(async_client, start + timedelta(hours=2), comment="Reset soon")
    assert (timed["id"], timed["resetsAt"] is None, timed["accountsReset"]) == (entry["id"], False, 1)


async def test_resets_observed_before_the_entry_are_attributed_when_it_is_saved(async_client, accounts):
    await _surprise_reset(accounts)
    assert [event["kind"] for event in await _events(async_client)] == ["unexpected"]

    entry = await _announce(async_client, accounts + timedelta(hours=1))

    assert (entry["state"], entry["accountsReset"]) == ("rolling", 1)
    assert [(event["kind"], event["announcementId"]) for event in await _events(async_client)] == [
        ("announced", entry["id"])
    ]


async def test_trackers_are_listed_and_switched(async_client):
    listed = (await async_client.get(FEEDS_PATH)).json()["feeds"]
    assert [(feed["provider"], feed["enabled"], feed["checkedAt"]) for feed in listed] == [
        ("tokenusage", True, None),
        ("codexreset", True, None),
        ("nextreset", True, None),
    ]

    switched = await async_client.put(FEEDS_PATH + "/nextreset", json={"enabled": False})

    assert switched.status_code == 200, switched.text
    assert [feed["enabled"] for feed in switched.json()["feeds"]] == [True, True, False]
    assert (await async_client.put(FEEDS_PATH + "/elsewhere", json={"enabled": False})).status_code == 422
