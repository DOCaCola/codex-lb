from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest

from app.core.clients.rate_limit_reset_credits import RateLimitResetCreditsSnapshot, ResetCreditItem
from app.core.utils.time import naive_utc_to_epoch
from app.db.models import Account, AccountStatus
from app.modules.dashboard.weekly_pace import PaceAccountInput, build_weekly_pace
from app.modules.rate_limit_reset_credits.automatic import expected_automatic_resets

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 22, 8, 0, 0)
NOW_MS = naive_utc_to_epoch(NOW) * 1000.0
HOUR_MS = 3_600_000.0
WEEK_MS = 7 * 24 * HOUR_MS


@dataclass(frozen=True)
class _Sample:
    recorded_at: datetime
    used_percent: float
    reset_at: int | None
    window_minutes: int | None


def _input(
    account_id: str,
    *,
    used_percent: float,
    reset_in_hours: float,
    automatic_in_hours: tuple[float, ...] = (),
    announced_in_hours: float | None = None,
    ends_in_hours: float | None = None,
    hourly_delta: float = 0.0,
) -> PaceAccountInput:
    reset_at = int(naive_utc_to_epoch(NOW + timedelta(hours=reset_in_hours)))
    return PaceAccountInput(
        account_id=account_id,
        full_units=1.0,
        provider_full_units=1.0,
        remaining_units=1.0 - used_percent / 100.0,
        reset_at_ms=NOW_MS + reset_in_hours * HOUR_MS,
        window_ms=WEEK_MS,
        history=[
            _Sample(NOW - timedelta(hours=1), used_percent - hourly_delta, reset_at, 10_080),
            _Sample(NOW, used_percent, reset_at, 10_080),
        ],
        ends_at_ms=NOW_MS + ends_in_hours * HOUR_MS if ends_in_hours is not None else None,
        announced_reset_at_ms=NOW_MS + announced_in_hours * HOUR_MS if announced_in_hours is not None else None,
        automatic_resets_ms=[NOW_MS + hours * HOUR_MS for hours in automatic_in_hours],
    )


def _pace(*accounts: PaceAccountInput):
    pace = build_weekly_pace(
        accounts=accounts,
        now=NOW,
        unit="pro_units",
        pro_account_units=1.0,
        stale_account_count=0,
        inactive_account_count=0,
        trailing_demand_used_percent_by_account=None,
        working_days=None,
        smoothing_window_minutes=30,
    )
    assert pace is not None
    return pace


def _hours_from_now(at: datetime) -> float:
    return (at.timestamp() * 1000.0 - NOW_MS) / HOUR_MS


def test_automatic_reset_ends_the_plan_and_brings_relief_before_the_own_reset() -> None:
    # 0.2 units left at 0.002 an hour last 100 hours: short of the own reset, past the automatic one.
    own = _pace(_input("a", used_percent=80.0, reset_in_hours=109.0, hourly_delta=0.2))
    automatic = _pace(
        _input("a", used_percent=80.0, reset_in_hours=109.0, automatic_in_hours=(93.0,), hourly_delta=0.2)
    )

    assert own.runway_status == "runs_dry"
    assert automatic.runway_status == "tight"
    assert automatic.next_relief_in_hours == pytest.approx(93.0)
    assert automatic.projected_shortfall_credits == 0.0
    # 59 of the window's 152 hours are gone.
    assert automatic.scheduled_used_percent == pytest.approx(100.0 * 59.0 / 152.0)
    [event] = automatic.reset_events
    assert _hours_from_now(event.at) == pytest.approx(93.0)
    assert event.automatic_account_id == "a"
    assert event.credits_returned == pytest.approx(0.8)
    assert event.unused_credits == pytest.approx(0.2 - 0.002 * 93.0)


def test_automatic_reset_after_the_own_reset_cuts_the_next_window_short() -> None:
    # The own reset comes first; the new window's unit at 0.02 an hour lasts 50 hours, until a second reset 40 hours in.
    own = _pace(_input("a", used_percent=50.0, reset_in_hours=10.0, hourly_delta=2.0))
    automatic = _pace(_input("a", used_percent=50.0, reset_in_hours=10.0, automatic_in_hours=(50.0,), hourly_delta=2.0))

    assert [event.automatic_account_id for event in automatic.reset_events] == [None]
    assert automatic.next_relief_in_hours == pytest.approx(10.0)
    assert own.projected_depletion_hours == pytest.approx(60.0)
    assert automatic.projected_depletion_hours == pytest.approx(100.0)


def test_every_automatic_reset_refills_the_account() -> None:
    pace = _pace(
        _input("a", used_percent=50.0, reset_in_hours=100.0, automatic_in_hours=(20.0, 60.0), hourly_delta=2.0)
    )

    # Refills at 20 and 60 hours; the second one lasts until 110 hours.
    assert pace.projected_depletion_hours == pytest.approx(110.0)


def test_announced_reset_ahead_of_the_automatic_one_stays_the_next_reset() -> None:
    pace = _pace(
        _input("a", used_percent=50.0, reset_in_hours=100.0, announced_in_hours=24.0, automatic_in_hours=(48.0,))
    )

    assert pace.announced_reset is not None
    assert _hours_from_now(pace.announced_reset.at) == pytest.approx(24.0)
    assert pace.reset_events == []


def test_automatic_reset_after_the_subscription_end_brings_nothing() -> None:
    pace = _pace(_input("a", used_percent=50.0, reset_in_hours=100.0, automatic_in_hours=(48.0,), ends_in_hours=24.0))

    assert pace.reset_events == []
    assert pace.next_relief_in_hours is None


def _account(status: AccountStatus = AccountStatus.ACTIVE) -> Account:
    return Account(id="acc", chatgpt_account_id="chatgpt", status=status)


def _snapshot(*credits: tuple[str, datetime | None]) -> RateLimitResetCreditsSnapshot:
    return RateLimitResetCreditsSnapshot(
        available_count=sum(status == "available" for status, _ in credits),
        credits=[
            ResetCreditItem(id=f"credit-{index}", status=status, expires_at=expires_at)
            for index, (status, expires_at) in enumerate(credits)
        ],
    )


def test_expected_resets_are_one_per_expiry_date() -> None:
    first = datetime(2026, 12, 26, 5, 58, tzinfo=UTC)
    later_date = datetime(2027, 1, 3, 9, 0, tzinfo=UTC)
    snapshot = _snapshot(
        ("available", later_date),
        ("available", first + timedelta(hours=3)),
        ("available", first),
        ("redeemed", NOW.replace(tzinfo=UTC) + timedelta(days=1)),
        ("available", None),
    )

    assert expected_automatic_resets(_account(), snapshot, NOW) == [first, later_date]


def test_accounts_that_are_not_redeemed_expect_no_reset() -> None:
    snapshot = _snapshot(("available", datetime(2026, 12, 26, tzinfo=UTC)))

    assert expected_automatic_resets(_account(AccountStatus.REAUTH_REQUIRED), snapshot, NOW) == []
    assert expected_automatic_resets(Account(id="acc", status=AccountStatus.ACTIVE), snapshot, NOW) == []
    assert expected_automatic_resets(_account(), None, NOW) == []
    expired = _snapshot(("available", NOW.replace(tzinfo=UTC) - timedelta(minutes=1)))
    assert expected_automatic_resets(_account(), expired, NOW) == []
