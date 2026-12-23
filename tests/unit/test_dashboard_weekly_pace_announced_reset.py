from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

import pytest

from app.core.utils.time import naive_utc_to_epoch
from app.db.models import Account, AccountStatus
from app.modules.accounts.schemas import AccountSummary
from app.modules.dashboard.weekly_pace import (
    PRO_WEEKLY_CAPACITY_CREDITS,
    PaceAccountInput,
    PendingAnnouncedReset,
    build_weekly_credit_pace,
    build_weekly_pace,
)

NOW = datetime(2026, 12, 19, 12, 0, 0)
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
    announced_in_hours: float | None = None,
    ends_in_hours: float | None = None,
    hourly_delta: float | None = None,
) -> PaceAccountInput:
    reset_at = int(naive_utc_to_epoch(NOW + timedelta(hours=reset_in_hours)))
    history = (
        [
            _Sample(NOW - timedelta(hours=1), used_percent - hourly_delta, reset_at, 10_080),
            _Sample(NOW, used_percent, reset_at, 10_080),
        ]
        if hourly_delta is not None
        else [_Sample(NOW - timedelta(minutes=1), used_percent, reset_at, 10_080)]
    )
    return PaceAccountInput(
        account_id=account_id,
        full_units=1.0,
        provider_full_units=1.0,
        remaining_units=1.0 - used_percent / 100.0,
        reset_at_ms=NOW_MS + reset_in_hours * HOUR_MS,
        window_ms=WEEK_MS,
        history=history,
        ends_at_ms=NOW_MS + ends_in_hours * HOUR_MS if ends_in_hours is not None else None,
        announced_reset_at_ms=NOW_MS + announced_in_hours * HOUR_MS if announced_in_hours is not None else None,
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


def test_linear_plan_ends_at_the_announced_reset() -> None:
    # Half the week has passed. With the reset announced in 24 hours, 84 of the plan's 108 hours are gone.
    own = _pace(_input("a", used_percent=50.0, reset_in_hours=84.0))
    announced = _pace(_input("a", used_percent=50.0, reset_in_hours=84.0, announced_in_hours=24.0))

    assert own.scheduled_used_percent == pytest.approx(50.0)
    assert announced.scheduled_used_percent == pytest.approx(100.0 * 84.0 / 108.0)
    assert announced.next_relief_in_hours == pytest.approx(24.0)


def test_waiting_accounts_are_one_announced_event() -> None:
    pace = _pace(
        _input("waiting-a", used_percent=50.0, reset_in_hours=84.0, announced_in_hours=24.0),
        _input("waiting-b", used_percent=80.0, reset_in_hours=100.0, announced_in_hours=24.0),
        _input("already-reset", used_percent=10.0, reset_in_hours=160.0),
    )

    assert pace.announced_reset is not None
    assert _hours_from_now(pace.announced_reset.at) == pytest.approx(24.0)
    assert pace.announced_reset.credits_returned == pytest.approx(1.3)
    assert pace.announced_reset.unused_credits is None
    assert [_hours_from_now(event.at) for event in pace.reset_events] == [pytest.approx(160.0)]


def test_own_reset_before_the_announcement_stays_a_regular_event() -> None:
    pace = _pace(_input("a", used_percent=50.0, reset_in_hours=5.0, announced_in_hours=24.0))

    assert pace.announced_reset is None
    assert [_hours_from_now(event.at) for event in pace.reset_events] == [pytest.approx(5.0)]
    assert pace.next_relief_in_hours == pytest.approx(5.0)


def test_unused_credits_are_what_the_recent_burn_leaves_at_the_reset() -> None:
    # 0.1 units an hour for 2 hours leaves 0.8 of the 1.0 the waiting accounts hold.
    pace = _pace(
        _input("a", used_percent=50.0, reset_in_hours=84.0, announced_in_hours=2.0, hourly_delta=10.0),
        _input("b", used_percent=50.0, reset_in_hours=100.0, announced_in_hours=2.0),
    )

    assert pace.announced_reset is not None
    assert pace.announced_reset.unused_credits == pytest.approx(0.8)


def test_next_week_starts_at_the_announced_reset() -> None:
    # 0.1 units left at 0.005 an hour lasts 20 hours, well short of the account's own reset.
    own = _pace(_input("a", used_percent=90.0, reset_in_hours=100.0, hourly_delta=0.5))
    announced = _pace(_input("a", used_percent=90.0, reset_in_hours=100.0, announced_in_hours=10.0, hourly_delta=0.5))

    assert own.projected_depletion_hours == pytest.approx(20.0)
    assert announced.projected_depletion_hours is None
    assert announced.projected_shortfall_credits == 0.0


def test_announced_reset_after_the_subscription_end_brings_nothing() -> None:
    pace = _pace(
        _input("ending", used_percent=50.0, reset_in_hours=100.0, announced_in_hours=24.0, ends_in_hours=12.0),
        _input("renewing", used_percent=50.0, reset_in_hours=100.0, announced_in_hours=24.0),
    )

    assert pace.announced_reset is not None
    assert pace.announced_reset.credits_returned == pytest.approx(0.5)


def test_codex_pace_applies_the_announcement_to_accounts_that_have_not_reset() -> None:
    summaries = [
        AccountSummary(
            account_id=account_id,
            email=f"{account_id}@example.com",
            display_name=account_id,
            plan_type="pro",
            status="active",
            reset_at_secondary=NOW + timedelta(hours=84),
            window_minutes_secondary=10_080,
            capacity_credits_secondary=PRO_WEEKLY_CAPACITY_CREDITS,
            remaining_credits_secondary=PRO_WEEKLY_CAPACITY_CREDITS / 2,
        )
        for account_id in ("acc-waiting", "acc-reset")
    ]
    accounts = [Account(id=account_id, status=AccountStatus.ACTIVE) for account_id in ("acc-waiting", "acc-reset")]
    history = {
        account_id: [_Sample(NOW - timedelta(minutes=1), 50.0, None, 10_080)]
        for account_id in ("acc-waiting", "acc-reset")
    }

    pace = build_weekly_credit_pace(
        accounts=accounts,
        account_summaries=summaries,
        secondary_history=history,
        now=NOW,
        usage_refresh_interval_seconds=60,
        announced_reset=PendingAnnouncedReset(at=NOW + timedelta(hours=24), reset_account_ids=frozenset({"acc-reset"})),
    )

    assert pace is not None
    assert pace.announced_reset is not None
    assert _hours_from_now(pace.announced_reset.at) == pytest.approx(24.0)
    assert pace.announced_reset.credits_returned == pytest.approx(PRO_WEEKLY_CAPACITY_CREDITS / 2)
    assert [_hours_from_now(event.at) for event in pace.reset_events] == [pytest.approx(84.0)]
