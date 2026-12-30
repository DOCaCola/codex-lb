from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import ceil, inf, isfinite
from types import MappingProxyType
from typing import Literal, Protocol

from app.core.usage import PLAN_CAPACITY_CREDITS_SECONDARY
from app.core.usage.depletion import EWMAState, ewma_update
from app.core.utils.time import naive_utc_to_epoch
from app.db.models import Account, AccountCreditPolicy, AccountStatus, UsageHistory
from app.modules.accounts.schemas import AccountSummary
from app.modules.dashboard.schemas import (
    WeeklyCreditAnnouncedReset,
    WeeklyCreditPaceResponse,
    WeeklyCreditPaceStatus,
    WeeklyCreditPaceUnit,
    WeeklyCreditResetEvent,
    WeeklyCreditRunwayStatus,
    WeeklyCreditSubscriptionEnd,
)

PRO_WEEKLY_CAPACITY_CREDITS = PLAN_CAPACITY_CREDITS_SECONDARY["pro"]
RECENT_BURN_WINDOW = timedelta(hours=6)
FLEET_BURN_WINDOW = timedelta(hours=3)
FLEET_BURN_WINDOW_HOURS = FLEET_BURN_WINDOW.total_seconds() / 3600.0
DEMAND_WINDOW = timedelta(days=7)
RELIEF_COHORT_USED_PERCENT = 95.0
RELIEF_CLUSTER_WINDOW = timedelta(hours=1)
SATURATED_USED_PERCENT = 99.5
TIGHT_MARGIN_HOURS = 24.0
TIGHT_HEADROOM_PERCENT = 12.0
# Quota left unspent when subscriptions end, as a share of the pool, that turns
# the verdict to "lapses" so the operator can still spend it.
LAPSE_NOTICE_PERCENT = 5.0
MIN_FRESHNESS_SECONDS = 300.0
FRESHNESS_MISSED_REFRESH_CYCLES = 3.0
PACE_ELIGIBLE_ACCOUNT_STATUSES = frozenset(
    (
        AccountStatus.ACTIVE,
        AccountStatus.REAUTH_REQUIRED,
        AccountStatus.RATE_LIMITED,
        AccountStatus.QUOTA_EXCEEDED,
    )
)


class PaceSample(Protocol):
    """One weekly-window usage observation; ``reset_at`` identifies the window instance."""

    @property
    def recorded_at(self) -> datetime: ...

    @property
    def used_percent(self) -> float: ...

    @property
    def reset_at(self) -> int | None: ...

    @property
    def window_minutes(self) -> int | None: ...


@dataclass(frozen=True)
class PaceAccountInput:
    """A fresh, eligible weekly window expressed in the pool's capacity unit.

    ``full_units`` is the capacity the pool may use. ``provider_full_units`` also
    counts the share an account usage limit reserves: usage readings are percentages
    of that provider capacity.

    ``ends_at_ms`` is the operator-set subscription end, still in the future:
    from then on the account holds no capacity. None means the subscription renews.

    ``announced_reset_at_ms`` is an announced provider-wide reset, still in the
    future, that the account has not received yet: it resets then as well as at
    its own ``reset_at_ms``.

    ``automatic_resets_ms`` are the times, all in the future and in order, by
    which automatic redemption spends the account's expiring banked resets: each
    resets the account like an announced reset.

    ``purchased_units`` is what an account running on purchased credits can still
    spend, infinite when unlimited; it is None while the account runs on its quota.
    ``purchased_spent_units`` is what the account spent of its purchased credits over
    the last ``FLEET_BURN_WINDOW``, which its usage readings do not show.
    """

    account_id: str
    full_units: float
    provider_full_units: float
    remaining_units: float
    reset_at_ms: float
    window_ms: float
    history: Sequence[PaceSample]
    ends_at_ms: float | None
    announced_reset_at_ms: float | None = None
    automatic_resets_ms: Sequence[float] = ()
    purchased_units: float | None = None
    purchased_spent_units: float = 0.0


@dataclass(frozen=True)
class PendingAnnouncedReset:
    """An announced reset of every Codex account, still ahead, and the accounts that already received it."""

    at: datetime
    reset_account_ids: frozenset[str]


@dataclass
class _PaceAccount:
    account_id: str
    full_credits: float
    provider_full_credits: float
    remaining_credits: float
    # The next reset: the account's own, or an announced or automatic one that comes first.
    reset_at_ms: float
    own_reset_at_ms: float
    window_ms: float
    ends_at_ms: float | None
    announced_reset_at_ms: float | None
    automatic_resets_ms: Sequence[float]
    forecast_burn_rate_credits_per_hour: float | None
    history: Sequence[PaceSample]
    purchased_credits: float | None
    purchased_spent_credits: float

    @property
    def resets_before_end(self) -> bool:
        return self.ends_at_ms is None or self.reset_at_ms < self.ends_at_ms

    @property
    def resets_at_announcement(self) -> bool:
        return self.reset_at_ms == self.announced_reset_at_ms

    @property
    def resets_automatically(self) -> bool:
        """The next reset spends a banked reset ahead of the account's own and any announced one."""
        return self.reset_at_ms < self.own_reset_at_ms and not self.resets_at_announcement

    @property
    def is_saturated(self) -> bool:
        """Nothing shows the account's further demand: neither its usage nor a purchased balance can move."""
        return _used_percent(self) >= SATURATED_USED_PERCENT and self.purchased_credits in (None, inf)

    def simulation(self) -> _SimulationAccount:
        announced = () if self.announced_reset_at_ms is None else (self.announced_reset_at_ms,)
        return _SimulationAccount(
            full_credits=self.full_credits,
            balance_credits=self.remaining_credits,
            reset_at_ms=self.reset_at_ms,
            window_ms=self.window_ms,
            ends_at_ms=self.ends_at_ms,
            early_resets_ms=(*announced, *self.automatic_resets_ms),
            purchased_credits=self.purchased_credits or 0.0,
        )


@dataclass(frozen=True)
class _Lapse:
    credits: float
    in_hours: float | None
    use_up_rate_credits_per_hour: float


@dataclass
class _SimulationAccount:
    full_credits: float
    balance_credits: float
    reset_at_ms: float
    window_ms: float
    ends_at_ms: float | None
    # Announced and automatic resets, which cut a window short.
    early_resets_ms: Sequence[float] = ()
    # Spent after every quota balance, and kept across resets.
    purchased_credits: float = 0.0

    @property
    def expires_at_ms(self) -> float:
        """When the current balance stops being usable: its reset, or the subscription end before it."""
        return self.reset_at_ms if self.ends_at_ms is None else min(self.reset_at_ms, self.ends_at_ms)

    def refill(self) -> None:
        """Reset the balance. The next window runs from this reset unless an early reset cuts it short."""
        own_reset_at_ms = self.reset_at_ms + self.window_ms
        self.balance_credits = self.full_credits
        self.reset_at_ms = min([own_reset_at_ms, *(at for at in self.early_resets_ms if at > self.reset_at_ms)])


def pending_subscription_end(ends_at: datetime | None, now: datetime) -> datetime | None:
    """The operator-set subscription end (naive UTC) while it lies ahead.

    The end date only informs projections and never changes the account; once it
    has passed, the account is projected as renewing again.
    """
    return ends_at if ends_at is not None and ends_at > now else None


def pending_subscription_end_ms(ends_at: datetime | None, now: datetime) -> float | None:
    pending = pending_subscription_end(ends_at, now)
    return naive_utc_to_epoch(pending) * 1000.0 if pending is not None else None


@dataclass
class _Projection:
    projected_shortfall_credits: float
    projected_depletion_hours: float | None
    projected_minimum_remaining_credits: float


def build_weekly_credit_pace(
    *,
    accounts: list[Account],
    account_summaries: list[AccountSummary],
    secondary_history: dict[str, list[UsageHistory]],
    now: datetime,
    usage_refresh_interval_seconds: int,
    trailing_demand_used_percent_by_account: Mapping[str, float] | None = None,
    working_days: set[int] | None = None,
    smoothing_window_minutes: int = 30,
    announced_reset: PendingAnnouncedReset | None = None,
    automatic_resets: Mapping[str, Sequence[datetime]] = MappingProxyType({}),
    purchased_credits_spent: Mapping[str, float] = MappingProxyType({}),
) -> WeeklyCreditPaceResponse | None:
    """Codex weekly credit pace from active, fresh weekly usage rows.

    Status and freshness filters stay aligned with the routing pool; the shared
    pace core turns the eligible windows into runway, relief and forecasts.
    ``automatic_resets`` holds, by account, when automatic redemption spends its
    expiring reset credits. ``purchased_credits_spent`` holds, by account, the
    purchased credits spent over the last ``FLEET_BURN_WINDOW``.
    """

    now_ms = naive_utc_to_epoch(now) * 1000.0
    if not _is_finite_positive(now_ms):
        return None

    accounts_by_id = {account.id: account for account in accounts}
    freshness_cutoff = now - timedelta(seconds=_freshness_seconds(usage_refresh_interval_seconds))

    inputs: list[PaceAccountInput] = []
    stale_account_count = 0
    inactive_account_count = 0

    for summary in account_summaries:
        timing = _weekly_timing(summary)
        if timing is None:
            continue

        account = accounts_by_id.get(summary.account_id)
        if account is None or account.status not in PACE_ELIGIBLE_ACCOUNT_STATUSES:
            inactive_account_count += 1
            continue

        rows = sorted(secondary_history.get(summary.account_id, []), key=lambda row: row.recorded_at)
        latest = rows[-1] if rows else None
        if latest is None or latest.recorded_at < freshness_cutoff:
            stale_account_count += 1
            continue

        full_credits, provider_full_credits, actual_remaining_credits, reset_at_ms, window_ms = timing
        inputs.append(
            PaceAccountInput(
                account_id=summary.account_id,
                full_units=full_credits,
                provider_full_units=provider_full_credits,
                remaining_units=actual_remaining_credits,
                reset_at_ms=reset_at_ms,
                window_ms=window_ms,
                history=rows,
                ends_at_ms=pending_subscription_end_ms(account.subscription_ends_at, now),
                announced_reset_at_ms=(
                    naive_utc_to_epoch(announced_reset.at) * 1000.0
                    if announced_reset is not None and summary.account_id not in announced_reset.reset_account_ids
                    else None
                ),
                automatic_resets_ms=[at.timestamp() * 1000.0 for at in automatic_resets.get(summary.account_id, ())],
                purchased_units=_purchased_credits_in_use(summary),
                purchased_spent_units=purchased_credits_spent.get(summary.account_id, 0.0),
            )
        )

    return build_weekly_pace(
        accounts=inputs,
        now=now,
        unit="credits",
        pro_account_units=PRO_WEEKLY_CAPACITY_CREDITS,
        stale_account_count=stale_account_count,
        inactive_account_count=inactive_account_count,
        trailing_demand_used_percent_by_account=trailing_demand_used_percent_by_account,
        working_days=working_days,
        smoothing_window_minutes=smoothing_window_minutes,
    )


def build_weekly_pace(
    *,
    accounts: Sequence[PaceAccountInput],
    now: datetime,
    unit: WeeklyCreditPaceUnit,
    pro_account_units: float,
    stale_account_count: int,
    inactive_account_count: int,
    trailing_demand_used_percent_by_account: Mapping[str, float] | None,
    working_days: set[int] | None,
    smoothing_window_minutes: int,
) -> WeeklyCreditPaceResponse | None:
    """Provider-neutral weekly pace over eligible windows sharing one capacity unit.

    The dashboard card needs two separate signals:
    - current schedule gap: actual remaining vs. linear expected remaining now
    - forecast shortfall: whether recent burn will deplete the pool before resets

    ``pro_account_units`` is one Pro account's weekly capacity in ``unit``; it
    scales the add-capacity recommendation. History must be sorted by
    ``recorded_at`` so the forecast uses the recent slope instead of a
    full-window cumulative average.

    A subscription end is a capacity cutoff: the account's schedule ends there,
    resets at or after it bring nothing, and its balance lapses at the end.

    An announced reset, or a banked one redeemed automatically before it expires,
    ends the current window early: the account's schedule and balance end at that
    time and its next window starts there.

    Purchased credits count toward burn, depletion and the verdict once an account
    runs on them. Headroom, schedule and lapse describe the weekly quota alone.
    """

    now_ms = naive_utc_to_epoch(now) * 1000.0
    if not _is_finite_positive(now_ms):
        return None

    pace_accounts: list[_PaceAccount] = []
    rate_sample_count = 0
    total_full_credits = 0.0
    total_actual_remaining_credits = 0.0
    total_smoothed_remaining_credits = 0.0
    total_expected_remaining_credits = 0.0
    scheduled_burn_rate_credits_per_hour = 0.0
    forecast_burn_rate_credits_per_hour = 0.0

    for account_input in accounts:
        full_credits = account_input.full_units
        actual_remaining_credits = _clamp(account_input.remaining_units, 0.0, full_credits)
        window_ms = account_input.window_ms
        own_reset_at_ms = _advance_reset_at(account_input.reset_at_ms, window_ms, now_ms)
        window_start_ms = own_reset_at_ms - window_ms
        announced_reset_at_ms = account_input.announced_reset_at_ms
        effective_reset_at_ms = min(
            [
                own_reset_at_ms,
                *([] if announced_reset_at_ms is None else [announced_reset_at_ms]),
                *account_input.automatic_resets_ms,
            ]
        )
        ends_at_ms = account_input.ends_at_ms
        schedule_end_ms = effective_reset_at_ms if ends_at_ms is None else min(effective_reset_at_ms, ends_at_ms)
        rows = account_input.history
        used_schedule_fraction = _used_schedule_fraction(
            start_ms=window_start_ms,
            end_ms=schedule_end_ms,
            now_ms=now_ms,
            working_days=working_days,
        )
        expected_remaining_credits = full_credits * (1.0 - used_schedule_fraction)
        provider_full_credits = account_input.provider_full_units
        reserved_credits = provider_full_credits - full_credits
        account_rate = _recent_burn_rate_credits_per_hour(rows, provider_full_credits, now)
        smoothed_remaining_credits = _smoothed_remaining_credits(
            rows=rows,
            full_credits=provider_full_credits,
            current_remaining_credits=actual_remaining_credits + reserved_credits,
            now=now,
            smoothing_window_minutes=smoothing_window_minutes,
        )

        smoothed_remaining_credits = max(0.0, smoothed_remaining_credits - reserved_credits)
        total_full_credits += full_credits
        total_actual_remaining_credits += actual_remaining_credits
        total_smoothed_remaining_credits += smoothed_remaining_credits
        total_expected_remaining_credits += expected_remaining_credits
        scheduled_burn_rate_credits_per_hour += full_credits * _working_schedule_share_per_hour(
            start_ms=window_start_ms,
            end_ms=schedule_end_ms,
            working_days=working_days,
        )
        if account_rate is not None:
            rate_sample_count += 1
            forecast_burn_rate_credits_per_hour += (
                account_rate + account_input.purchased_spent_units / FLEET_BURN_WINDOW_HOURS
            )

        pace_accounts.append(
            _PaceAccount(
                account_id=account_input.account_id,
                full_credits=full_credits,
                provider_full_credits=provider_full_credits,
                remaining_credits=actual_remaining_credits,
                reset_at_ms=effective_reset_at_ms,
                own_reset_at_ms=own_reset_at_ms,
                window_ms=window_ms,
                ends_at_ms=ends_at_ms,
                announced_reset_at_ms=announced_reset_at_ms,
                automatic_resets_ms=account_input.automatic_resets_ms,
                forecast_burn_rate_credits_per_hour=account_rate,
                history=rows,
                purchased_credits=account_input.purchased_units,
                purchased_spent_credits=account_input.purchased_spent_units,
            )
        )

    if not pace_accounts or total_full_credits <= 0:
        return None

    actual_used_percent = 100.0 * (total_full_credits - total_actual_remaining_credits) / total_full_credits
    scheduled_used_percent = 100.0 * (total_full_credits - total_expected_remaining_credits) / total_full_credits
    delta_percent = actual_used_percent - scheduled_used_percent
    schedule_gap_credits = max(0.0, total_expected_remaining_credits - total_actual_remaining_credits)
    smoothed_used_percent = 100.0 * (total_full_credits - total_smoothed_remaining_credits) / total_full_credits
    smoothed_delta_percent = smoothed_used_percent - scheduled_used_percent
    smoothed_schedule_gap_credits = max(0.0, total_expected_remaining_credits - total_smoothed_remaining_credits)

    forecast_rate = forecast_burn_rate_credits_per_hour if rate_sample_count > 0 else None
    projection = _project_weekly_pool(pace_accounts, now_ms, forecast_rate)
    projected_shortfall_credits = projection.projected_shortfall_credits
    pace_multiplier = (
        forecast_rate / scheduled_burn_rate_credits_per_hour
        if forecast_rate is not None and scheduled_burn_rate_credits_per_hour > 0
        else None
    )
    pause_for_break_even_hours = (
        projected_shortfall_credits / forecast_rate
        if forecast_rate is not None and forecast_rate > 0 and projected_shortfall_credits > 0
        else None
    )
    throttle_to_percent = (
        _clamp((scheduled_burn_rate_credits_per_hour / forecast_rate) * 100.0, 0.0, 100.0)
        if forecast_rate is not None
        and forecast_rate > 0
        and scheduled_burn_rate_credits_per_hour > 0
        and projected_shortfall_credits > 0
        else None
    )
    reduce_by_percent = 100.0 - throttle_to_percent if throttle_to_percent is not None else None
    pro_equivalent = projected_shortfall_credits / pro_account_units if projected_shortfall_credits > 0 else None
    pro_accounts = ceil(pro_equivalent) if pro_equivalent is not None else None

    headroom_credits = total_actual_remaining_credits
    headroom_percent = 100.0 * headroom_credits / total_full_credits
    purchased_balances = [
        account.purchased_credits for account in pace_accounts if account.purchased_credits is not None
    ]
    purchased_credits = sum(purchased_balances)
    recent_burn_rate = _fleet_recent_burn_rate_credits_per_hour(pace_accounts, now)
    depletion_eta_hours = _depletion_eta_hours(pace_accounts, now_ms, recent_burn_rate)
    next_relief_in_hours, next_relief_credits = _next_relief(pace_accounts, now_ms)
    lapse = _subscription_lapse(pace_accounts, now_ms, recent_burn_rate)
    runway_status = _runway_status(
        depletion_eta_hours=depletion_eta_hours,
        next_relief_in_hours=next_relief_in_hours,
        available_percent=100.0 * (headroom_credits + purchased_credits) / total_full_credits,
        lapse_percent=100.0 * lapse.credits / total_full_credits if lapse is not None else None,
    )
    saturated_account_count = sum(account.is_saturated for account in pace_accounts)
    add_pro_accounts = None
    if trailing_demand_used_percent_by_account is not None:
        trailing_demand_credits = sum(
            account.provider_full_credits
            * max(0.0, trailing_demand_used_percent_by_account.get(account.account_id, 0.0))
            / 100.0
            for account in pace_accounts
        )
        demand_quota_weeks = trailing_demand_credits / pro_account_units
        fleet_capacity_quota_weeks = (
            sum(account.full_credits * _active_share_of_week(account, now_ms) for account in pace_accounts)
            / pro_account_units
        )
        demand_surplus_accounts = demand_quota_weeks - fleet_capacity_quota_weeks
        if demand_surplus_accounts > 0 and (runway_status == "runs_dry" or saturated_account_count > 0):
            add_pro_accounts = ceil(demand_surplus_accounts)

    return WeeklyCreditPaceResponse(
        unit=unit,
        total_full_credits=total_full_credits,
        total_actual_remaining_credits=total_actual_remaining_credits,
        total_expected_remaining_credits=total_expected_remaining_credits,
        actual_used_percent=actual_used_percent,
        scheduled_used_percent=scheduled_used_percent,
        delta_percent=delta_percent,
        schedule_gap_credits=schedule_gap_credits,
        smoothed_delta_percent=smoothed_delta_percent,
        smoothed_schedule_gap_credits=smoothed_schedule_gap_credits,
        pace_gap_smoothing_minutes=smoothing_window_minutes,
        over_plan_credits=schedule_gap_credits,
        projected_shortfall_credits=projected_shortfall_credits,
        pause_for_break_even_hours=pause_for_break_even_hours,
        pace_multiplier=pace_multiplier,
        throttle_to_percent=throttle_to_percent,
        reduce_by_percent=reduce_by_percent,
        pro_account_equivalent_to_cover_over_plan=pro_equivalent,
        pro_accounts_to_cover_over_plan=pro_accounts,
        projected_depletion_hours=projection.projected_depletion_hours,
        projected_minimum_remaining_credits=projection.projected_minimum_remaining_credits,
        forecast_burn_rate_credits_per_hour=forecast_rate,
        scheduled_burn_rate_credits_per_hour=scheduled_burn_rate_credits_per_hour,
        headroom_percent=headroom_percent,
        headroom_credits=headroom_credits,
        purchased_credits=purchased_credits if purchased_balances and isfinite(purchased_credits) else None,
        purchased_credits_unlimited=not isfinite(purchased_credits),
        burn_rate_recent_credits_per_hour=recent_burn_rate,
        depletion_eta_hours=depletion_eta_hours,
        next_relief_in_hours=next_relief_in_hours,
        next_relief_credits=next_relief_credits,
        lapsing_credits=lapse.credits if lapse is not None else None,
        lapse_in_hours=lapse.in_hours if lapse is not None else None,
        use_up_rate_credits_per_hour=lapse.use_up_rate_credits_per_hour if lapse is not None else None,
        reset_events=_reset_events(pace_accounts, now_ms, recent_burn_rate),
        announced_reset=_announced_reset(pace_accounts, now_ms, recent_burn_rate),
        subscription_ends=_subscription_ends(pace_accounts, now_ms),
        runway_status=runway_status,
        saturated_account_count=saturated_account_count,
        add_pro_accounts=add_pro_accounts,
        status=_legacy_status(runway_status),
        account_count=len(pace_accounts),
        stale_account_count=stale_account_count,
        inactive_account_count=inactive_account_count,
        confidence=_confidence(len(pace_accounts), rate_sample_count, stale_account_count),
    )


def _fleet_recent_burn_rate_credits_per_hour(
    accounts: list[_PaceAccount],
    now: datetime,
) -> float | None:
    window_start = now - FLEET_BURN_WINDOW
    total_burn_credits = 0.0
    considered_recorded_at: list[datetime] = []

    for account in accounts:
        rows = [row for row in account.history if window_start <= row.recorded_at <= now]
        if len(rows) < 2:
            continue

        considered_recorded_at.extend(row.recorded_at for row in rows)
        for previous, current in zip(rows, rows[1:]):
            delta_percent = current.used_percent - previous.used_percent
            if delta_percent > 0:
                total_burn_credits += account.provider_full_credits * delta_percent / 100.0
        total_burn_credits += account.purchased_spent_credits

    if not considered_recorded_at:
        return None

    observed_span_hours = (max(considered_recorded_at) - min(considered_recorded_at)).total_seconds() / 3600.0
    return total_burn_credits / max(0.5, observed_span_hours)


def _depletion_eta_hours(
    accounts: list[_PaceAccount],
    now_ms: float,
    burn_rate_credits_per_hour: float | None,
) -> float | None:
    """Hours until the pool is spent at the recent burn rate, before any reset relief.

    Balances that end first are spent first, and whatever is left of an account
    ending in its current window lapses at its end; without end dates this is
    headroom over burn. A pool whose capacity all ends unspent never runs dry:
    the unspent quota lapses instead (see ``_subscription_lapse``).
    Purchased credits in use extend the runway, without limit when unlimited.
    """
    if burn_rate_credits_per_hour is None or burn_rate_credits_per_hour <= 0:
        return None
    burn_rate_credits_per_ms = burn_rate_credits_per_hour / 3_600_000.0
    balances = sorted(
        (
            _SimulationAccount(
                full_credits=account.full_credits,
                balance_credits=account.remaining_credits,
                reset_at_ms=inf,
                window_ms=account.window_ms,
                # An account that resets before its end brings relief first.
                ends_at_ms=None if account.resets_before_end else account.ends_at_ms,
                purchased_credits=account.purchased_credits or 0.0,
            )
            for account in accounts
        ),
        key=lambda account: account.expires_at_ms,
    )
    cursor_ms = now_ms
    for ends_at_ms in [account.expires_at_ms for account in balances if account.ends_at_ms is not None]:
        spend_credits = burn_rate_credits_per_ms * (ends_at_ms - cursor_ms)
        if spend_credits >= _total_balance(balances):
            break
        _consume_balance(balances, spend_credits)
        cursor_ms = ends_at_ms
        balances.pop(0)
    if not balances or not isfinite(_total_balance(balances)):
        return None
    return (cursor_ms - now_ms + _total_balance(balances) / burn_rate_credits_per_ms) / 3_600_000.0


def _subscription_lapse(
    accounts: list[_PaceAccount],
    now_ms: float,
    burn_rate_credits_per_hour: float | None,
) -> _Lapse | None:
    """Quota that the recent burn leaves unspent when subscriptions end in their current window.

    The simulation spends the balance that expires first and refills renewing
    accounts at their resets, until the last such end. ``in_hours`` is the first end
    that leaves quota behind. The use-up rate is the steady spend on the ending
    accounts alone that leaves nothing behind at any of their ends.
    """
    ending = sorted(
        (account.ends_at_ms, account.remaining_credits)
        for account in accounts
        if account.ends_at_ms is not None and not account.resets_before_end
    )
    if not ending or burn_rate_credits_per_hour is None:
        return None
    burn_rate_credits_per_ms = max(0.0, burn_rate_credits_per_hour) / 3_600_000.0
    simulation = [account.simulation() for account in accounts]
    last_end_ms = ending[-1][0]
    cursor_ms = now_ms
    lapsed_credits = 0.0
    first_lapse_ms: float | None = None
    while simulation:
        event = min(simulation, key=lambda account: account.expires_at_ms)
        if event.expires_at_ms > last_end_ms:
            break
        _consume_balance(simulation, burn_rate_credits_per_ms * (event.expires_at_ms - cursor_ms))
        cursor_ms = event.expires_at_ms
        if event.ends_at_ms is not None and event.ends_at_ms <= event.reset_at_ms:
            if event.balance_credits > 0 and first_lapse_ms is None:
                first_lapse_ms = cursor_ms
            lapsed_credits += event.balance_credits
            simulation.remove(event)
        else:
            event.refill()

    use_up_rate = 0.0
    ending_balance = 0.0
    for ends_at_ms, remaining_credits in ending:
        ending_balance += remaining_credits
        use_up_rate = max(use_up_rate, ending_balance / ((ends_at_ms - now_ms) / 3_600_000.0))
    return _Lapse(
        credits=lapsed_credits,
        in_hours=(first_lapse_ms - now_ms) / 3_600_000.0 if first_lapse_ms is not None else None,
        use_up_rate_credits_per_hour=use_up_rate,
    )


def _next_relief(accounts: list[_PaceAccount], now_ms: float) -> tuple[float | None, float]:
    """The soonest reset cluster that returns quota; none when every account ends before its reset."""
    renewing = [account for account in accounts if account.resets_before_end]
    if not renewing:
        return None, 0.0
    cohort = [account for account in renewing if _used_percent(account) >= RELIEF_COHORT_USED_PERCENT]
    if not cohort:
        cohort = renewing

    soonest_reset_ms = min(account.reset_at_ms for account in cohort)
    cluster_end_ms = soonest_reset_ms + RELIEF_CLUSTER_WINDOW.total_seconds() * 1000.0
    relief_credits = sum(
        account.full_credits * _used_percent(account) / 100.0
        for account in cohort
        if account.reset_at_ms <= cluster_end_ms
    )
    return max(0.0, (soonest_reset_ms - now_ms) / 3_600_000.0), relief_credits


def _reset_events(
    accounts: list[_PaceAccount],
    now_ms: float,
    burn_rate_credits_per_hour: float | None,
) -> list[WeeklyCreditResetEvent]:
    horizon_ms = now_ms + DEMAND_WINDOW.total_seconds() * 1000.0
    return [
        WeeklyCreditResetEvent(
            at=datetime.fromtimestamp(account.reset_at_ms / 1000.0, UTC),
            credits_returned=account.full_credits * _used_percent(account) / 100.0,
            automatic_account_id=account.account_id if account.resets_automatically else None,
            unused_credits=(
                _expiring_balances(accounts, now_ms, burn_rate_credits_per_hour, account.reset_at_ms)[
                    account.account_id
                ]
                if account.resets_automatically and burn_rate_credits_per_hour is not None
                else None
            ),
        )
        for account in sorted(accounts, key=lambda item: item.reset_at_ms)
        if account.reset_at_ms <= horizon_ms and account.resets_before_end and not account.resets_at_announcement
    ]


def _expiring_balances(
    accounts: list[_PaceAccount],
    now_ms: float,
    burn_rate_credits_per_hour: float,
    at_ms: float,
) -> dict[str, float]:
    """What the recent burn leaves on each account whose balance a reset replaces, or an end removes, at ``at_ms``."""
    burn_rate_credits_per_ms = max(0.0, burn_rate_credits_per_hour) / 3_600_000.0
    simulation = {account.account_id: account.simulation() for account in accounts}
    cursor_ms = now_ms
    while True:
        account_id, event = min(simulation.items(), key=lambda item: item[1].expires_at_ms)
        if event.expires_at_ms >= at_ms:
            break
        _consume_balance(list(simulation.values()), burn_rate_credits_per_ms * (event.expires_at_ms - cursor_ms))
        cursor_ms = event.expires_at_ms
        if event.ends_at_ms is not None and event.ends_at_ms <= event.reset_at_ms:
            del simulation[account_id]
        else:
            event.refill()
    _consume_balance(list(simulation.values()), burn_rate_credits_per_ms * (at_ms - cursor_ms))
    return {
        account_id: account.balance_credits
        for account_id, account in simulation.items()
        if account.expires_at_ms == at_ms
    }


def _announced_reset(
    accounts: list[_PaceAccount],
    now_ms: float,
    burn_rate_credits_per_hour: float | None,
) -> WeeklyCreditAnnouncedReset | None:
    """The announced reset as one event for the accounts whose current window it ends.

    ``unused_credits`` is what the recent burn leaves on those accounts when the
    reset replaces their balance; it is unknown without a measured burn.
    """
    waiting = [account for account in accounts if account.resets_at_announcement and account.resets_before_end]
    if not waiting:
        return None
    announced_at_ms = waiting[0].reset_at_ms
    return WeeklyCreditAnnouncedReset(
        at=datetime.fromtimestamp(announced_at_ms / 1000.0, UTC),
        credits_returned=sum(account.full_credits * _used_percent(account) / 100.0 for account in waiting),
        unused_credits=(
            sum(_expiring_balances(accounts, now_ms, burn_rate_credits_per_hour, announced_at_ms).values())
            if burn_rate_credits_per_hour is not None
            else None
        ),
    )


def _subscription_ends(accounts: list[_PaceAccount], now_ms: float) -> list[WeeklyCreditSubscriptionEnd]:
    horizon_ms = now_ms + DEMAND_WINDOW.total_seconds() * 1000.0
    return sorted(
        (
            WeeklyCreditSubscriptionEnd(
                at=datetime.fromtimestamp(account.ends_at_ms / 1000.0, UTC),
                weekly_credits=account.full_credits,
            )
            for account in accounts
            if account.ends_at_ms is not None and account.ends_at_ms <= horizon_ms
        ),
        key=lambda event: event.at,
    )


def _active_share_of_week(account: _PaceAccount, now_ms: float) -> float:
    """Share of the next seven days in which the account still holds capacity."""
    if account.ends_at_ms is None:
        return 1.0
    return _clamp((account.ends_at_ms - now_ms) / (DEMAND_WINDOW.total_seconds() * 1000.0), 0.0, 1.0)


def _runway_status(
    *,
    depletion_eta_hours: float | None,
    next_relief_in_hours: float | None,
    available_percent: float,
    lapse_percent: float | None,
) -> WeeklyCreditRunwayStatus:
    if depletion_eta_hours is not None and (next_relief_in_hours is None or depletion_eta_hours < next_relief_in_hours):
        return "runs_dry"
    if (
        depletion_eta_hours is not None
        and next_relief_in_hours is not None
        and depletion_eta_hours - next_relief_in_hours < TIGHT_MARGIN_HOURS
    ):
        return "tight"
    # Quota that will lapse is spare, not scarce: it outranks low headroom.
    if lapse_percent is not None and lapse_percent >= LAPSE_NOTICE_PERCENT:
        return "lapses"
    if available_percent < TIGHT_HEADROOM_PERCENT:
        return "tight"
    return "safe"


def _used_percent(account: _PaceAccount) -> float:
    return 100.0 * (account.full_credits - account.remaining_credits) / account.full_credits


def _purchased_credits_in_use(summary: AccountSummary) -> float | None:
    """The purchased balance an account runs on, or None while its quota or its credit policy keeps it off credits.

    OpenAI charges credits once either quota window is used up.
    """
    quota_used_up = summary.remaining_credits_primary == 0 or summary.remaining_credits_secondary == 0
    if not quota_used_up or summary.credit_policy != AccountCreditPolicy.SPEND:
        return None
    if summary.credits_unlimited:
        return inf
    return summary.credits_balance or None


def _weekly_timing(summary: AccountSummary) -> tuple[float, float, float, float, float] | None:
    """Return usable and provider capacity, usable remainder, reset time and window length."""
    raw_full_credits = summary.capacity_credits_secondary
    raw_remaining_credits = summary.remaining_credits_secondary
    reset_at = summary.reset_at_secondary
    raw_window_minutes = summary.window_minutes_secondary
    if (
        not isinstance(raw_full_credits, int | float)
        or raw_full_credits <= 0
        or not isinstance(raw_remaining_credits, int | float)
        or raw_remaining_credits < 0
        or reset_at is None
        or not isinstance(raw_window_minutes, int | float)
        or raw_window_minutes <= 0
    ):
        return None

    provider_full_credits = float(raw_full_credits)
    full_credits = provider_full_credits
    remaining_credits = float(raw_remaining_credits)
    cap = summary.effective_limit_secondary
    if cap is not None:
        usable_capacity = full_credits * cap / 100.0
        remaining_credits = max(0.0, remaining_credits - (full_credits - usable_capacity))
        full_credits = usable_capacity
    window_minutes = float(raw_window_minutes)
    reset_at_ms = naive_utc_to_epoch(reset_at) * 1000.0
    window_ms = window_minutes * 60_000.0
    if not _is_finite_positive(reset_at_ms) or not _is_finite_positive(window_ms):
        return None
    return full_credits, provider_full_credits, remaining_credits, reset_at_ms, window_ms


def _recent_burn_rate_credits_per_hour(
    rows: Sequence[PaceSample],
    full_credits: float,
    now: datetime,
) -> float | None:
    recent_start = now - RECENT_BURN_WINDOW
    recent_rows = [row for row in rows if row.recorded_at >= recent_start and row.recorded_at <= now]
    if len(recent_rows) < 2:
        return None

    state: EWMAState | None = None
    for row in recent_rows:
        state = ewma_update(
            state,
            row.used_percent,
            float(naive_utc_to_epoch(row.recorded_at)),
            reset_at=row.reset_at,
        )
    if state is None or state.rate is None:
        return None
    return max(0.0, state.rate * full_credits * 36.0)


def _smoothed_remaining_credits(
    *,
    rows: Sequence[PaceSample],
    full_credits: float,
    current_remaining_credits: float,
    now: datetime,
    smoothing_window_minutes: int,
) -> float:
    smoothing_start = now - timedelta(minutes=smoothing_window_minutes)
    latest = rows[-1] if rows else None
    latest_reset_at = latest.reset_at if latest is not None else None
    latest_window_minutes = latest.window_minutes if latest is not None else None
    recent_rows = [
        row
        for row in rows
        if row.recorded_at >= smoothing_start
        and row.recorded_at <= now
        and (latest_reset_at is None or row.reset_at == latest_reset_at)
        and (latest_window_minutes is None or row.window_minutes == latest_window_minutes)
    ]
    if not recent_rows:
        return current_remaining_credits

    total_remaining = 0.0
    sample_count = 0
    for row in recent_rows:
        if not isinstance(row.used_percent, int | float) or not isfinite(row.used_percent):
            continue
        used_percent = _clamp(float(row.used_percent), 0.0, 100.0)
        total_remaining += full_credits * (1.0 - used_percent / 100.0)
        sample_count += 1

    if sample_count == 0:
        return current_remaining_credits
    return _clamp(total_remaining / sample_count, 0.0, full_credits)


def _project_weekly_pool(
    accounts: list[_PaceAccount],
    now_ms: float,
    forecast_burn_rate_credits_per_hour: float | None,
) -> _Projection:
    total_remaining = sum(account.remaining_credits for account in accounts)
    if forecast_burn_rate_credits_per_hour is None or forecast_burn_rate_credits_per_hour <= 0:
        return _Projection(
            projected_shortfall_credits=0.0,
            projected_depletion_hours=None,
            projected_minimum_remaining_credits=total_remaining,
        )

    burn_rate_credits_per_ms = forecast_burn_rate_credits_per_hour / 3_600_000.0
    simulation_accounts = [account.simulation() for account in accounts]
    horizon_ms = now_ms + (max(account.window_ms for account in accounts) * 2.0)
    cursor_ms = now_ms
    minimum_remaining = total_remaining

    while cursor_ms < horizon_ms:
        if not simulation_accounts:
            # Every subscription has ended: the remaining forecast demand goes unserved.
            return _Projection(
                projected_shortfall_credits=burn_rate_credits_per_ms * (horizon_ms - cursor_ms),
                projected_depletion_hours=(cursor_ms - now_ms) / 3_600_000.0,
                projected_minimum_remaining_credits=0.0,
            )
        next_event = min(simulation_accounts, key=lambda account: account.expires_at_ms)
        next_event_at_ms = min(next_event.expires_at_ms, horizon_ms)
        interval_ms = max(0.0, next_event_at_ms - cursor_ms)
        interval_burn = burn_rate_credits_per_ms * interval_ms
        total_balance = _total_balance(simulation_accounts)

        if interval_burn > total_balance:
            depletion_wait_ms = total_balance / burn_rate_credits_per_ms if burn_rate_credits_per_ms > 0 else 0.0
            return _Projection(
                projected_shortfall_credits=interval_burn - total_balance,
                projected_depletion_hours=(cursor_ms - now_ms + depletion_wait_ms) / 3_600_000.0,
                projected_minimum_remaining_credits=0.0,
            )

        _consume_balance(simulation_accounts, interval_burn)
        minimum_remaining = min(minimum_remaining, _quota_balance(simulation_accounts))
        cursor_ms = next_event_at_ms
        if cursor_ms >= horizon_ms:
            break

        if next_event.ends_at_ms is not None and next_event.ends_at_ms <= next_event.reset_at_ms:
            # The subscription ends before this reset: its balance lapses and it never refills.
            simulation_accounts.remove(next_event)
        else:
            next_event.refill()
        minimum_remaining = min(minimum_remaining, _quota_balance(simulation_accounts))

    return _Projection(
        projected_shortfall_credits=0.0,
        projected_depletion_hours=None,
        projected_minimum_remaining_credits=minimum_remaining,
    )


def _consume_balance(accounts: list[_SimulationAccount], amount_credits: float) -> None:
    """Spend the balance that expires first, by reset or subscription end, and purchased credits last."""
    remaining_to_consume = amount_credits
    by_expiry = sorted(accounts, key=lambda item: item.expires_at_ms)
    for account in by_expiry:
        if remaining_to_consume <= 0:
            return
        consumed = min(account.balance_credits, remaining_to_consume)
        account.balance_credits -= consumed
        remaining_to_consume -= consumed
    for account in by_expiry:
        consumed = min(account.purchased_credits, remaining_to_consume)
        account.purchased_credits -= consumed
        remaining_to_consume -= consumed


def _total_balance(accounts: list[_SimulationAccount]) -> float:
    return sum(account.balance_credits + account.purchased_credits for account in accounts)


def _quota_balance(accounts: list[_SimulationAccount]) -> float:
    return sum(account.balance_credits for account in accounts)


def _advance_reset_at(reset_at_ms: float, window_ms: float, now_ms: float) -> float:
    if reset_at_ms > now_ms:
        return reset_at_ms
    missed_windows = int((now_ms - reset_at_ms) // window_ms) + 1
    return reset_at_ms + (missed_windows * window_ms)


def _used_schedule_fraction(
    *,
    start_ms: float,
    end_ms: float,
    now_ms: float,
    working_days: set[int] | None,
) -> float:
    """Share of the linear schedule from ``start_ms`` to ``end_ms`` (reset or subscription end) elapsed by now."""
    span_ms = end_ms - start_ms
    elapsed_ms = _clamp(now_ms - start_ms, 0.0, span_ms)
    if elapsed_ms <= 0:
        return 0.0
    if not working_days:
        return elapsed_ms / span_ms

    total_working_ms = _working_duration_ms(start_ms, end_ms, working_days)
    if total_working_ms <= 0:
        return elapsed_ms / span_ms

    used_working_ms = _working_duration_ms(start_ms, start_ms + elapsed_ms, working_days)
    return _clamp(used_working_ms / total_working_ms, 0.0, 1.0)


def _working_schedule_share_per_hour(
    *,
    start_ms: float,
    end_ms: float,
    working_days: set[int] | None,
) -> float:
    span_ms = end_ms - start_ms
    if not working_days:
        return 3_600_000.0 / span_ms

    total_working_ms = _working_duration_ms(start_ms, end_ms, working_days)
    if total_working_ms <= 0:
        return 3_600_000.0 / span_ms
    return 3_600_000.0 / total_working_ms


def _working_duration_ms(start_ms: float, end_ms: float, working_days: set[int]) -> float:
    if end_ms <= start_ms:
        return 0.0

    cursor_ms = start_ms
    total_ms = 0.0
    while cursor_ms < end_ms:
        next_day_ms = _day_start_ms(cursor_ms) + 86_400_000.0
        segment_end_ms = min(end_ms, next_day_ms)
        if _weekday(cursor_ms) in working_days:
            total_ms += segment_end_ms - cursor_ms
        cursor_ms = segment_end_ms
    return total_ms


def _day_start_ms(epoch_ms: float) -> float:
    return float(int(epoch_ms // 86_400_000.0) * 86_400_000)


def _weekday(epoch_ms: float) -> int:
    return datetime.fromtimestamp(epoch_ms / 1000.0, UTC).weekday()


def _legacy_status(runway_status: WeeklyCreditRunwayStatus) -> WeeklyCreditPaceStatus:
    if runway_status == "runs_dry":
        return "danger"
    if runway_status == "tight":
        return "ahead"
    if runway_status == "lapses":
        return "behind"
    return "on_track"


def _confidence(
    account_count: int,
    rate_sample_count: int,
    stale_account_count: int,
) -> Literal["high", "medium", "low"]:
    if rate_sample_count >= account_count and stale_account_count == 0:
        return "high"
    if rate_sample_count > 0:
        return "medium"
    return "low"


def _freshness_seconds(usage_refresh_interval_seconds: int) -> float:
    return max(MIN_FRESHNESS_SECONDS, float(usage_refresh_interval_seconds) * FRESHNESS_MISSED_REFRESH_CYCLES)


def _clamp(value: float, min_value: float, max_value: float) -> float:
    return min(max_value, max(min_value, value))


def _is_finite_positive(value: object) -> bool:
    return isinstance(value, int | float) and isfinite(value) and value > 0
