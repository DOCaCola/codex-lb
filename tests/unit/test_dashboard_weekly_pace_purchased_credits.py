from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.core.utils.time import naive_utc_to_epoch
from app.db.models import Account, AccountStatus, UsageHistory
from app.modules.accounts.schemas import AccountSummary
from app.modules.dashboard.schemas import WeeklyCreditPaceResponse
from app.modules.dashboard.weekly_pace import PRO_WEEKLY_CAPACITY_CREDITS, build_weekly_credit_pace

NOW = datetime(2026, 8, 17, 12, 0, 0)
RESET_IN_HOURS = 100.0


def _summary(
    account_id: str,
    *,
    used_percent: float = 100.0,
    reset_in_hours: float = RESET_IN_HOURS,
    five_hour_remaining: float | None = None,
    balance: float | None = None,
    unlimited: bool = False,
    credit_policy: str = "spend",
) -> AccountSummary:
    return AccountSummary(
        account_id=account_id,
        email=f"{account_id}@example.com",
        display_name=account_id,
        plan_type="pro",
        status="active",
        credit_policy=credit_policy,
        remaining_credits_primary=five_hour_remaining,
        reset_at_secondary=NOW + timedelta(hours=reset_in_hours),
        window_minutes_secondary=10_080,
        capacity_credits_secondary=PRO_WEEKLY_CAPACITY_CREDITS,
        remaining_credits_secondary=PRO_WEEKLY_CAPACITY_CREDITS * (1.0 - used_percent / 100.0),
        credits_balance=balance,
        credits_unlimited=unlimited,
    )


def _pace(
    *summaries: AccountSummary,
    spent: dict[str, float],
    subscription_ends_at: datetime | None = None,
) -> WeeklyCreditPaceResponse:
    """The pace over flat usage readings across the whole three-hour burn window."""
    pace = build_weekly_credit_pace(
        accounts=[
            Account(id=summary.account_id, status=AccountStatus.ACTIVE, subscription_ends_at=subscription_ends_at)
            for summary in summaries
        ],
        account_summaries=list(summaries),
        secondary_history={
            summary.account_id: [
                UsageHistory(
                    account_id=summary.account_id,
                    used_percent=100.0 - 100.0 * _remaining(summary) / PRO_WEEKLY_CAPACITY_CREDITS,
                    recorded_at=NOW - timedelta(minutes=minutes_ago),
                    window="secondary",
                    reset_at=int(naive_utc_to_epoch(NOW + timedelta(hours=RESET_IN_HOURS))),
                    window_minutes=10_080,
                )
                for minutes_ago in (180, 90, 0)
            ]
            for summary in summaries
        },
        now=NOW,
        usage_refresh_interval_seconds=60,
        purchased_credits_spent=spent,
    )
    assert pace is not None
    return pace


def _remaining(summary: AccountSummary) -> float:
    assert summary.remaining_credits_secondary is not None
    return summary.remaining_credits_secondary


def test_spending_purchased_credits_keeps_the_burn_and_the_run_out_time_measured() -> None:
    pace = _pace(_summary("acc", balance=30_000.0), spent={"acc": 3_000.0})

    assert pace.burn_rate_recent_credits_per_hour == pytest.approx(1_000.0)
    assert pace.forecast_burn_rate_credits_per_hour == pytest.approx(1_000.0)
    assert pace.purchased_credits == pytest.approx(30_000.0)
    assert pace.depletion_eta_hours == pytest.approx(30.0)
    assert pace.projected_depletion_hours == pytest.approx(30.0)
    assert pace.runway_status == "runs_dry"
    # The balance shows the demand that a used-up quota hides.
    assert pace.saturated_account_count == 0
    # Quota figures stay about the weekly quota.
    assert pace.headroom_credits == 0.0
    assert pace.actual_used_percent == pytest.approx(100.0)


def test_purchased_credits_that_last_past_the_reset_are_safe() -> None:
    pace = _pace(_summary("acc", balance=30_000.0), spent={"acc": 600.0})

    assert pace.depletion_eta_hours == pytest.approx(150.0)
    assert pace.runway_status == "safe"
    assert pace.projected_shortfall_credits == 0.0


def test_purchased_credits_extend_the_quota_left_on_other_accounts() -> None:
    pace = _pace(
        _summary("acc-credits", balance=20_000.0),
        _summary("acc-quota", used_percent=50.0, balance=40_000.0),
        spent={"acc-credits": 3_000.0},
    )

    # The second account still runs on its quota, so its own balance stays out.
    assert pace.purchased_credits == pytest.approx(20_000.0)
    assert pace.depletion_eta_hours == pytest.approx((PRO_WEEKLY_CAPACITY_CREDITS / 2 + 20_000.0) / 1_000.0)


def test_a_used_up_five_hour_window_also_puts_the_account_on_purchased_credits() -> None:
    pace = _pace(
        _summary("acc", used_percent=50.0, five_hour_remaining=0.0, balance=20_000.0),
        spent={"acc": 300.0},
    )

    assert pace.purchased_credits == pytest.approx(20_000.0)


@pytest.mark.parametrize(
    "summary",
    [
        _summary("acc", balance=30_000.0, credit_policy="never"),
        _summary("acc", balance=0.0),
        _summary("acc"),
    ],
    ids=["policy never", "empty balance", "no balance"],
)
def test_an_account_that_cannot_spend_credits_stays_saturated(summary: AccountSummary) -> None:
    pace = _pace(summary, spent={})

    assert pace.purchased_credits is None
    assert pace.purchased_credits_unlimited is False
    assert pace.saturated_account_count == 1
    assert pace.depletion_eta_hours is None
    assert pace.runway_status == "tight"


def test_unlimited_credits_never_run_dry() -> None:
    pace = _pace(
        _summary("acc-unlimited", unlimited=True),
        _summary("acc-credits", balance=5_000.0),
        spent={"acc-credits": 3_000.0},
    )

    assert pace.purchased_credits is None
    assert pace.purchased_credits_unlimited is True
    assert pace.depletion_eta_hours is None
    assert pace.projected_depletion_hours is None
    assert pace.runway_status == "safe"
    # An unlimited balance never drops, so that account's demand stays unknown.
    assert pace.saturated_account_count == 1
    WeeklyCreditPaceResponse.model_validate_json(pace.model_dump_json())


def test_purchased_credits_leave_the_pool_with_the_subscription() -> None:
    pace = _pace(
        _summary("acc", balance=30_000.0),
        spent={"acc": 3_000.0},
        subscription_ends_at=NOW + timedelta(hours=10),
    )

    # 20,000 are left at the end: they neither run dry before it nor count as lapsing weekly quota.
    assert pace.depletion_eta_hours is None
    assert pace.lapsing_credits == 0.0
    assert pace.projected_depletion_hours == pytest.approx(10.0)
