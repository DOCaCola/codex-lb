from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.db.models import QuotaResetAnnouncement, QuotaResetFeed
from app.db.session import SessionLocal
from app.modules.accounts.repository import AccountsRepository
from app.modules.quota_reset_announcements import feed_scheduler
from app.modules.quota_reset_announcements.feed_engine import apply_signals
from app.modules.quota_reset_announcements.feed_providers import FeedError, FeedResponse, Signal
from app.modules.quota_reset_announcements.feed_scheduler import QuotaResetFeedScheduler
from app.modules.quota_webhook.repository import now_utc
from app.modules.usage.repository import UsageRepository, UsageWindowWrite
from tests.integration.test_usage_api import _make_account

pytestmark = pytest.mark.integration
PATH = "/api/quota-reset-announcements"
EVENTS_PATH = "/api/quota-reset-events"
FEEDS_PATH = "/api/settings/quota-reset-feeds"
POST = "2134162240869916889"
URL = f"https://x.com/thsottiaux/status/{POST}"


@pytest.fixture
async def start(async_client) -> datetime:
    async with SessionLocal() as session:
        for account_id in ("feed-a", "feed-b"):
            await AccountsRepository(session).upsert(_make_account(account_id, f"{account_id}@example.com"))
    return now_utc().replace(microsecond=0)


def _sighting(post: str, at: datetime, *, live: bool = True) -> Signal:
    return Signal("tokenusage", "sighting", post, f"https://x.com/i/status/{post}", at, live=live)


def _detail(post: str, at: datetime, *, expected: datetime | None = None, text: str | None = None) -> Signal:
    url = f"https://x.com/thsottiaux/status/{post}"
    return Signal("codexreset", "detail", post, url, at, expected_at=expected, text=text)


def _announcement(
    post: str,
    at: datetime,
    *,
    expected: datetime | None = None,
    text: str | None = None,
    live: bool = True,
    expired: bool = False,
    announcing: tuple[str, datetime] | None = None,
    updates_time: bool = False,
    superseded: bool = False,
) -> Signal:
    first_post, first_at = announcing or (post, at)
    return Signal(
        "nextreset",
        "announcement",
        post,
        f"https://x.com/thsottiaux/status/{post}",
        at,
        live=live,
        announcing_post_id=first_post,
        announced_at=first_at,
        expected_at=expected,
        text=text,
        expired=expired,
        updates_time=updates_time,
        superseded=superseded,
    )


def _confirmation(post: str, at: datetime, *, announcing: str | None = None, live: bool = True) -> Signal:
    url = f"https://x.com/thsottiaux/status/{post}"
    return Signal("nextreset", "confirmation", post, url, at, live=live, announcing_post_id=announcing)


async def _apply(*signals: Signal, now: datetime | None = None) -> None:
    async with SessionLocal() as session:
        await apply_signals(session, signals, now=now or now_utc())
        await session.commit()


async def _entries(async_client) -> list[dict]:
    """Every entry, oldest first."""
    response = await async_client.get(PATH)
    assert response.status_code == 200, response.text
    return response.json()["announcements"][::-1]


async def _surprise_reset(at: datetime, account: str = "feed-a") -> None:
    reset = int((at + timedelta(days=3)).replace(tzinfo=UTC).timestamp())
    for moment, percent in ((at, 80), (at + timedelta(seconds=60), 0)):
        async with SessionLocal() as session:
            await UsageRepository(session).add_account_snapshot(
                account,
                [UsageWindowWrite(window="secondary", used_percent=percent, reset_at=reset, window_minutes=10080)],
                recorded_at=moment,
            )


def _iso(value: datetime) -> str:
    return value.isoformat() + "Z"


async def test_first_sighting_opens_an_entry_that_later_reports_fill_in(async_client, start):
    posted = start - timedelta(minutes=2)
    await _apply(_sighting(POST, posted))

    (sighted,) = await _entries(async_client)
    assert (sighted["resetsAt"], sighted["comment"], sighted["state"]) == (None, None, "upcoming")
    assert (sighted["announcedAt"], sighted["operatorEdited"]) == (_iso(posted), False)
    assert sighted["url"] == f"https://x.com/i/status/{POST}"
    assert [(source["provider"], source["role"]) for source in sighted["sources"]] == [("tokenusage", "sighting")]

    deadline = start + timedelta(hours=18)
    await _apply(_detail(POST, posted, expected=deadline, text="Reset landing tomorrow by 4pm PST. https://t.co/x"))
    await _apply(_announcement(POST, posted, expected=deadline, text="tomorrow by 4pm PST"))

    (dated,) = await _entries(async_client)
    assert dated["id"] == sighted["id"]
    assert (dated["resetsAt"], dated["comment"], dated["url"]) == (
        _iso(deadline),
        "Reset landing tomorrow by 4pm PST.",
        URL,
    )
    assert dated["openUntil"] == _iso(deadline + timedelta(hours=24))
    assert sorted((source["provider"], source["role"]) for source in dated["sources"]) == [
        ("codexreset", "detail"),
        ("nextreset", "announcement"),
        ("tokenusage", "sighting"),
    ]
    # Reading the same reports again changes nothing.
    await _apply(_sighting(POST, posted), _announcement(POST, posted, expected=deadline, text="tomorrow by 4pm PST"))
    assert await _entries(async_client) == [dated]


async def test_reports_about_past_resets_open_nothing(async_client, start):
    old = start - timedelta(days=7)
    await _apply(
        _sighting("1", old, live=False),
        _detail(POST, start - timedelta(hours=1), expected=start + timedelta(hours=5)),
        _announcement("2", old, expected=old + timedelta(hours=7), live=False, expired=True),
        _confirmation("3", old + timedelta(hours=7), live=False),
        _confirmation("4", old + timedelta(hours=8), announcing="2"),
    )

    assert await _entries(async_client) == []


async def test_saved_entry_keeps_the_operator_values(async_client, start):
    posted = start - timedelta(minutes=5)
    await _apply(_announcement(POST, posted, expected=start + timedelta(hours=18), text="tomorrow by 4pm PST"))
    edited_time = start + timedelta(hours=20)
    saved = await async_client.put(PATH + "/current", json={"resetsAt": _iso(edited_time), "comment": "My note"})
    assert saved.status_code == 200, saved.text

    confirmed = start + timedelta(minutes=1)
    await _apply(
        _announcement(POST, posted, expected=start + timedelta(hours=30), text="moved"),
        _confirmation("7", confirmed, announcing=POST),
    )

    (entry,) = await _entries(async_client)
    assert (entry["resetsAt"], entry["comment"], entry["url"]) == (_iso(edited_time), "My note", None)
    assert (entry["operatorEdited"], entry["confirmedAt"], entry["state"]) == (True, _iso(confirmed), "confirmed")
    assert len(entry["sources"]) == 2


async def test_removed_entry_is_not_opened_again_by_its_posts(async_client, start):
    posted = start - timedelta(minutes=5)
    await _apply(_sighting(POST, posted))
    removed = await async_client.delete(PATH + "/current")
    assert removed.status_code == 200, removed.text

    await _apply(_sighting(POST, posted), _announcement(POST, posted, expected=start + timedelta(hours=18)))
    # A follow-up post of the removed announcement joins it.
    await _apply(_sighting("8", start + timedelta(minutes=1)))

    (entry,) = await _entries(async_client)
    assert (entry["state"], entry["resetsAt"], len(entry["sources"])) == ("closed", None, 3)
    # A new announcement still opens its own entry.
    await _apply(_announcement("9", start + timedelta(minutes=2)))
    assert [item["state"] for item in await _entries(async_client)] == ["closed", "upcoming"]


async def test_entry_made_by_hand_is_joined_by_the_announcing_post(async_client, start):
    saved = await async_client.put(PATH + "/current", json={"comment": "Heard about a reset"})
    assert saved.status_code == 200, saved.text
    posted = start - timedelta(hours=3)

    await _apply(_sighting(POST, posted))
    await _apply(_announcement(POST, posted, expected=start + timedelta(hours=18), text="tomorrow"))

    (entry,) = await _entries(async_client)
    assert (entry["comment"], entry["resetsAt"], len(entry["sources"])) == ("Heard about a reset", None, 2)
    async with SessionLocal() as session:
        assert list(await session.scalars(select(QuotaResetAnnouncement.post_id))) == [POST]


async def test_confirmation_keeps_an_entry_open_for_late_accounts(async_client, start):
    posted = start - timedelta(hours=30)
    deadline = start - timedelta(hours=23)
    await _apply(_announcement(POST, posted, expected=deadline, text="by 4pm"), now=posted)
    confirmed = start - timedelta(hours=2)

    await _apply(_confirmation("7", confirmed, announcing=POST))
    await _surprise_reset(start + timedelta(hours=3))

    (entry,) = await _entries(async_client)
    assert (entry["confirmedAt"], entry["openUntil"]) == (_iso(confirmed), _iso(confirmed + timedelta(hours=24)))
    assert (entry["state"], entry["accountsReset"]) == ("rolling", 1)


async def test_confirmation_without_an_announcement_opens_a_confirmed_entry(async_client, start):
    await _surprise_reset(start + timedelta(seconds=5))
    confirmed = start + timedelta(minutes=10)

    await _apply(_confirmation("7", confirmed), now=confirmed + timedelta(minutes=1))

    (entry,) = await _entries(async_client)
    assert (entry["resetsAt"], entry["confirmedAt"], entry["announcedAt"]) == (None, _iso(confirmed), _iso(confirmed))
    # The reset observed shortly before the confirmation belongs to it.
    assert (entry["state"], entry["accountsReset"]) == ("rolling", 1)
    events = (await async_client.get(EVENTS_PATH)).json()["events"]
    assert [(event["kind"], event["announcementId"]) for event in events] == [("announced", entry["id"])]


async def test_announcement_a_tracker_gave_up_on_stays_overdue_and_takes_late_resets(async_client, start):
    posted = start - timedelta(hours=9)
    deadline = start - timedelta(hours=2)
    await _apply(_announcement(POST, posted, expected=deadline), now=posted)
    assert [entry["state"] for entry in await _entries(async_client)] == ["overdue"]

    await _apply(_announcement(POST, posted, expected=deadline, live=False, expired=True))
    (entry,) = await _entries(async_client)
    assert (entry["state"], entry["openUntil"]) == ("overdue", _iso(deadline + timedelta(hours=24)))
    assert [source["expired"] for source in entry["sources"]] == [True]

    await _surprise_reset(start + timedelta(seconds=5))
    (entry,) = await _entries(async_client)
    assert (entry["state"], entry["accountsReset"]) == ("rolling", 1)


async def test_expired_announcement_closes_a_day_after_its_time(async_client, start):
    posted = start - timedelta(hours=30)
    deadline = start - timedelta(hours=25)
    await _apply(_announcement(POST, posted, expected=deadline), now=posted)
    await _apply(_announcement(POST, posted, expected=deadline, live=False, expired=True))

    assert [entry["state"] for entry in await _entries(async_client)] == ["closed"]


async def test_expiry_ends_an_announcement_without_a_time_a_day_later(async_client, start):
    posted = start - timedelta(hours=40)
    expired_at = start - timedelta(hours=25)
    await _apply(_announcement(POST, posted), now=posted)
    (entry,) = await _entries(async_client)
    assert (entry["state"], entry["openUntil"]) == ("upcoming", _iso(posted + timedelta(days=7)))

    await _apply(_announcement(POST, posted, live=False, expired=True), now=expired_at)
    (entry,) = await _entries(async_client)
    assert (entry["state"], entry["openUntil"]) == ("closed", _iso(expired_at + timedelta(hours=24)))

    # The tracker withdrew the expiry.
    await _apply(_announcement(POST, posted, live=False))
    assert [entry["state"] for entry in await _entries(async_client)] == ["upcoming"]


async def test_post_that_confirms_one_reset_and_announces_the_next(async_client, start):
    first_posted = start - timedelta(hours=22)
    shared_posted = start - timedelta(minutes=30)
    await _apply(_announcement("1", first_posted, expected=start - timedelta(hours=4)), now=first_posted)

    await _apply(_sighting("2", shared_posted))
    await _apply(
        _confirmation("2", shared_posted, announcing="1"),
        _announcement("2", shared_posted, text="tomorrow, we reset again by EOD"),
    )

    first, second = await _entries(async_client)
    assert (first["confirmedAt"], first["state"]) == (_iso(shared_posted), "confirmed")
    assert (second["resetsAt"], second["comment"], second["state"]) == (
        None,
        "tomorrow, we reset again by EOD",
        "upcoming",
    )
    # Each account's first reset belongs to the older announcement, the one after it to the next.
    await _surprise_reset(start + timedelta(seconds=5))
    await _surprise_reset(start + timedelta(minutes=10))
    first, second = await _entries(async_client)
    assert (first["accountsReset"], second["accountsReset"]) == (1, 1)


@pytest.mark.parametrize("by_hand", [False, True], ids=["opened", "entered by hand"])
async def test_next_reset_filed_under_a_rolling_one_gets_its_own_entry(async_client, start, by_hand):
    posted = start - timedelta(hours=3)
    deadline = start - timedelta(hours=2)
    await _apply(_announcement(POST, posted, expected=deadline, text="before 1pm"), now=posted)
    await _surprise_reset(start + timedelta(seconds=5))
    if by_hand:
        # The first entry completes, so the operator's entry is a new one.
        await _surprise_reset(start + timedelta(seconds=6), "feed-b")
        body = {"resetsAt": _iso(start + timedelta(hours=24)), "comment": "Second reset"}
        assert (await async_client.put(PATH + "/current", json=body)).status_code == 200

    # NextReset appends the second announcement to the first reset's event and moves the event's time.
    second_posted = start + timedelta(minutes=2)
    second_deadline = start + timedelta(hours=24)
    first_post = (POST, posted)
    reports = [
        _announcement(POST, posted, superseded=True),
        _announcement("2", second_posted, expected=second_deadline, text="tomorrow by 4pm", announcing=first_post),
        _confirmation("2", second_posted, announcing=POST),
    ]
    now = second_posted + timedelta(minutes=1)
    await _apply(*reports, now=now)

    entries = await _entries(async_client)
    first = next(entry for entry in entries if entry["accountsReset"])
    second = next(entry for entry in entries if entry is not first)
    assert len(entries) == 2
    assert (first["resetsAt"], first["confirmedAt"]) == (_iso(deadline), _iso(second_posted))
    assert (second["resetsAt"], second["confirmedAt"], second["accountsReset"]) == (_iso(second_deadline), None, 0)
    assert second["comment"] == ("Second reset" if by_hand else "tomorrow by 4pm")
    # Reading the same reports again changes nothing.
    await _apply(*reports, now=now)
    assert await _entries(async_client) == entries

    # Later posts of the event are about the second reset.
    moved = start + timedelta(hours=26)
    await _apply(
        _announcement(POST, posted, superseded=True),
        _announcement("2", second_posted, announcing=first_post, superseded=True),
        _announcement("3", start + timedelta(hours=20), expected=moved, announcing=first_post, updates_time=True),
        _confirmation("4", start + timedelta(hours=25), announcing=POST),
        now=start + timedelta(hours=25),
    )
    updated = {entry["id"]: entry for entry in await _entries(async_client)}
    assert len(updated) == 2
    assert updated[first["id"]]["confirmedAt"] == _iso(second_posted)
    assert updated[second["id"]]["confirmedAt"] == _iso(start + timedelta(hours=25))
    assert updated[second["id"]]["resetsAt"] == _iso(second_deadline if by_hand else moved)


async def test_new_time_before_the_rollout_updates_the_same_entry(async_client, start):
    posted = start - timedelta(hours=3)
    await _apply(_announcement(POST, posted, expected=start + timedelta(hours=1)), now=posted)

    moved = start + timedelta(hours=20)
    await _apply(
        _announcement(POST, posted, superseded=True),
        _announcement("2", start - timedelta(minutes=5), expected=moved, announcing=(POST, posted)),
    )

    (entry,) = await _entries(async_client)
    assert (entry["resetsAt"], entry["state"]) == (_iso(moved), "upcoming")


async def test_time_update_during_a_rollout_stays_with_its_reset(async_client, start):
    posted = start - timedelta(hours=3)
    await _apply(_announcement(POST, posted, expected=start), now=posted)
    await _surprise_reset(start + timedelta(seconds=5))

    finished_by = start + timedelta(hours=2)
    later = start + timedelta(minutes=5)
    await _apply(
        _announcement(POST, posted, superseded=True),
        _announcement("2", later, expected=finished_by, announcing=(POST, posted), updates_time=True),
        now=later,
    )

    (entry,) = await _entries(async_client)
    assert (entry["resetsAt"], entry["state"]) == (_iso(finished_by), "rolling")


@pytest.mark.parametrize("edited", [False, True], ids=["tracked", "saved by the operator"])
async def test_new_time_that_names_a_later_post_updates_the_same_entry(async_client, start, edited):
    posted = start - timedelta(hours=20)
    second_posted = start - timedelta(hours=18)
    estimate = start + timedelta(hours=9)
    await _apply(
        _sighting(POST, posted),
        _announcement(POST, posted, superseded=True),
        _announcement("2", second_posted, announcing=(POST, posted)),
        _detail("2", second_posted, expected=estimate, text="Tomorrow = Reset"),
        now=second_posted,
    )
    (opened,) = await _entries(async_client)
    assert opened["resetsAt"] == _iso(estimate)
    if edited:
        saved = await async_client.put(PATH + "/current", json={"resetsAt": _iso(estimate), "comment": "My note"})
        assert saved.status_code == 200, saved.text

    moved = start + timedelta(hours=2)
    update = _announcement(
        "3", start - timedelta(minutes=5), expected=moved, announcing=("2", second_posted), updates_time=True
    )
    await _apply(update)
    await _apply(update)

    (entry,) = await _entries(async_client)
    assert (entry["id"], entry["announcedAt"]) == (opened["id"], _iso(posted))
    assert entry["resetsAt"] == _iso(estimate if edited else moved)
    assert len(entry["sources"]) == 5


async def test_new_time_of_an_unseen_announcement_opens_the_entry_the_announcement_joins(async_client, start):
    posted = start - timedelta(hours=2)
    moved = start + timedelta(hours=2)
    await _apply(
        _announcement("3", start - timedelta(minutes=5), expected=moved, announcing=(POST, posted), updates_time=True)
    )
    (opened,) = await _entries(async_client)
    assert (opened["announcedAt"], opened["resetsAt"]) == (_iso(posted), _iso(moved))

    await _apply(
        _sighting(POST, posted), _detail(POST, posted, expected=start + timedelta(hours=9), text="Reset today")
    )

    (entry,) = await _entries(async_client)
    assert (entry["id"], entry["resetsAt"], entry["comment"]) == (opened["id"], _iso(moved), "Reset today")


async def test_post_after_every_account_reset_joins_the_finished_entry(async_client, start):
    posted = start - timedelta(hours=2)
    await _apply(_sighting(POST, posted), now=posted)
    for account in ("feed-a", "feed-b"):
        await _surprise_reset(start + timedelta(seconds=5), account)
    assert [entry["state"] for entry in await _entries(async_client)] == ["closed"]

    later = start + timedelta(minutes=5)
    await _apply(_sighting("7", later), now=later + timedelta(minutes=1))
    await _apply(_detail("7", later, text="Reset is live"), now=later + timedelta(minutes=1))

    (entry,) = await _entries(async_client)
    assert (entry["resetsAt"], entry["comment"], len(entry["sources"])) == (None, None, 3)


@pytest.mark.parametrize("confirming", [False, True], ids=["next reset", "confirmation"])
async def test_deadline_after_a_finished_reset_announces_the_next(async_client, start, confirming):
    posted = start - timedelta(hours=2)
    await _apply(_announcement(POST, posted, expected=start, text="by 4pm"), now=posted)
    for account in ("feed-a", "feed-b"):
        await _surprise_reset(start + timedelta(seconds=5), account)

    later = start + timedelta(hours=1)
    now = later + timedelta(minutes=1)
    deadline = start + timedelta(days=1)
    await _apply(_sighting("2", later), now=now)
    assert [entry["state"] for entry in await _entries(async_client)] == ["closed"]
    if confirming:
        await _apply(_confirmation("2", later, announcing=POST), now=now)
    await _apply(_detail("2", later, expected=deadline, text="We will reset again tomorrow"), now=now)
    await _apply(_sighting("2", later), now=now)

    first, *further = await _entries(async_client)
    assert (first["resetsAt"], first["accountsReset"]) == (_iso(start), 2)
    if confirming:
        assert further == []
        return
    (second,) = further
    assert (second["resetsAt"], second["comment"]) == (_iso(deadline), "We will reset again tomorrow")
    assert (second["state"], second["accountsReset"], len(second["sources"])) == ("upcoming", 0, 2)

    # NextReset files the post under the finished reset and has no time for it yet.
    await _apply(
        _announcement(POST, posted, superseded=True),
        _announcement("2", later, text="again tomorrow", announcing=(POST, posted)),
        now=now,
    )
    assert [entry["resetsAt"] for entry in await _entries(async_client)] == [_iso(start), _iso(deadline)]


async def _feed(provider: str) -> QuotaResetFeed:
    async with SessionLocal() as session:
        row = await session.get(QuotaResetFeed, provider)
        assert row is not None
        return row


async def test_poll_records_the_outcome_of_each_check(async_client, start, monkeypatch):
    calls: list[tuple[str, str | None]] = []
    replies: list[FeedResponse | None | FeedError] = []

    async def fetch(provider: str, etag: str | None) -> FeedResponse | None:
        calls.append((provider, etag))
        reply = replies.pop(0)
        if isinstance(reply, FeedError):
            raise reply
        return reply

    monkeypatch.setattr(feed_scheduler, "fetch_feed", fetch)
    scheduler = QuotaResetFeedScheduler()
    posted = _iso(start - timedelta(minutes=1))
    document = (
        '{"lastPolledAt": "%s", "resets": [{"postId": "%s", "url": "https://x.com/i/status/%s", '
        '"postedAt": "%s", "detectedAt": "%s", "resetType": "automatic"}]}' % (posted, POST, POST, posted, posted)
    )

    replies.append(FeedResponse(body=document.encode(), etag='"v1"'))
    await scheduler.poll("tokenusage")
    checked = await _feed("tokenusage")
    assert (checked.etag, checked.error, checked.succeeded_at) == ('"v1"', None, checked.checked_at)
    assert checked.data_at == start - timedelta(minutes=1)
    assert [entry["state"] for entry in await _entries(async_client)] == ["upcoming"]

    # Not due again yet.
    await scheduler.poll("tokenusage")
    assert calls == [("tokenusage", None)]

    async def overdue() -> None:
        async with SessionLocal() as session:
            row = await session.get(QuotaResetFeed, "tokenusage")
            assert row is not None
            row.checked_at = now_utc() - timedelta(minutes=2)
            await session.commit()

    await overdue()
    replies.append(None)
    await scheduler.poll("tokenusage")
    unchanged = await _feed("tokenusage")
    assert (calls[-1], unchanged.etag, unchanged.error) == (("tokenusage", '"v1"'), '"v1"', None)

    await overdue()
    replies.append(FeedError("returned HTTP 503"))
    await scheduler.poll("tokenusage")
    failed = await _feed("tokenusage")
    assert (failed.error, failed.etag) == ("returned HTTP 503", '"v1"')
    assert failed.succeeded_at is not None and failed.checked_at is not None
    assert failed.succeeded_at < failed.checked_at

    await overdue()
    replies.append(FeedResponse(body=b"<html>", etag='"v2"'))
    await scheduler.poll("tokenusage")
    unreadable = await _feed("tokenusage")
    assert (unreadable.error, unreadable.etag) == ("returned data in an unknown format", '"v1"')

    switched = await async_client.put(FEEDS_PATH + "/tokenusage", json={"enabled": False})
    assert switched.status_code == 200, switched.text
    await overdue()
    await scheduler.poll("tokenusage")
    assert len(calls) == 4
    listed = (await async_client.get(FEEDS_PATH)).json()["feeds"][0]
    assert (listed["provider"], listed["enabled"], listed["error"]) == (
        "tokenusage",
        False,
        "returned data in an unknown format",
    )
