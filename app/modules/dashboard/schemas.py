from __future__ import annotations

from datetime import datetime
from typing import List, Literal

from pydantic import Field

from app.modules.accounts.schemas import AccountSummary
from app.modules.antigravity.schemas import QuotaFamily
from app.modules.shared.schemas import DashboardModel, RequestCostCoverage
from app.modules.usage.schemas import MetricsTrends, UsageWindow, UsageWindowResponse

DashboardOverviewTimeframeKey = Literal["1d", "7d", "30d"]


class DashboardOverviewTimeframe(DashboardModel):
    key: DashboardOverviewTimeframeKey
    window_minutes: int = Field(alias="windowMinutes")
    bucket_seconds: int = Field(alias="bucketSeconds")
    bucket_count: int = Field(alias="bucketCount")


class DashboardUsageCost(DashboardModel):
    currency: str
    total_usd: float = Field(alias="totalUsd")
    cost_coverage: RequestCostCoverage = Field(default_factory=RequestCostCoverage)


class DashboardUsageMetrics(DashboardModel):
    requests: int | None = None
    tokens: int | None = None
    conversations: int = 0
    conversation_requests: int = 0
    cached_input_tokens: int | None = Field(default=None, alias="cachedInputTokens")
    error_rate: float | None = Field(default=None, alias="errorRate")
    error_count: int | None = Field(default=None, alias="errorCount")
    cancelled_count: int | None = Field(default=None, alias="cancelledCount")
    top_error: str | None = None


class DashboardMetricsComparisonPrevious(DashboardModel):
    requests: int
    tokens: int
    cost_usd: float = Field(alias="costUsd")
    cost_coverage: RequestCostCoverage = Field(default_factory=RequestCostCoverage)


class DashboardMetricsComparison(DashboardModel):
    can_compare: bool = Field(alias="canCompare")
    previous: DashboardMetricsComparisonPrevious


class DashboardOverviewSummary(DashboardModel):
    primary_window: UsageWindow
    secondary_window: UsageWindow | None = None
    cost: DashboardUsageCost
    metrics: DashboardUsageMetrics | None = None
    comparison: DashboardMetricsComparison | None = None


class DashboardUsageWindows(DashboardModel):
    primary: UsageWindowResponse
    secondary: UsageWindowResponse | None = None


class DepletionResponse(DashboardModel):
    risk: float
    risk_level: str  # "safe" | "warning" | "danger" | "critical"
    burn_rate: float
    safe_usage_percent: float
    projected_exhaustion_at: datetime | None = None
    seconds_until_exhaustion: float | None = None


WeeklyCreditPaceStatus = Literal["behind", "on_track", "ahead", "danger"]
WeeklyCreditPaceConfidence = Literal["high", "medium", "low"]
# "lapses": subscriptions end with quota the recent burn leaves unspent.
WeeklyCreditRunwayStatus = Literal["safe", "tight", "lapses", "runs_dry"]
# Capacity unit of every *_credits pace field: Codex quota credits, or Claude
# Pro units (plan-weighted subscription windows; Pro 1, Max 5x 5, Max 20x 20).
WeeklyCreditPaceUnit = Literal["credits", "pro_units"]


class WeeklyCreditResetEvent(DashboardModel):
    """The next weekly reset of one account."""

    at: datetime
    credits_returned: float
    # Set when automatic redemption of a banked reset brings this reset, before the account's own one.
    automatic_account_id: str | None = None
    # Quota the recent burn leaves on the account at an automatic reset. None without a measured burn.
    unused_credits: float | None = None


class WeeklyCreditSubscriptionEnd(DashboardModel):
    """An operator-set subscription end: the account's weekly capacity leaves the pool."""

    at: datetime
    weekly_credits: float


class WeeklyCreditAnnouncedReset(DashboardModel):
    """An announced reset of every account, for the accounts whose current window it ends."""

    at: datetime
    credits_returned: float
    # Quota the recent burn leaves on those accounts at the reset. None without a measured burn.
    unused_credits: float | None = None


class WeeklyCreditApiKeyAttribution(DashboardModel):
    api_key_id: str | None = None
    name: str
    requests: int
    billable_tokens: int
    cached_tokens: int
    dominant_model: str
    cost_coverage: RequestCostCoverage
    # Known cost in 10-minute buckets across the attribution window, oldest first.
    cost_buckets: list[float]


class WeeklyCreditPaceResponse(DashboardModel):
    unit: WeeklyCreditPaceUnit
    total_full_credits: float
    total_actual_remaining_credits: float
    total_expected_remaining_credits: float
    actual_used_percent: float
    scheduled_used_percent: float
    delta_percent: float
    schedule_gap_credits: float
    smoothed_delta_percent: float
    smoothed_schedule_gap_credits: float
    pace_gap_smoothing_minutes: int
    # Legacy frontend field name kept as an alias-compatible value for one release.
    over_plan_credits: float
    projected_shortfall_credits: float
    pause_for_break_even_hours: float | None = None
    pace_multiplier: float | None = None
    throttle_to_percent: float | None = None
    reduce_by_percent: float | None = None
    pro_account_equivalent_to_cover_over_plan: float | None = None
    pro_accounts_to_cover_over_plan: int | None = None
    projected_depletion_hours: float | None = None
    projected_minimum_remaining_credits: float | None = None
    forecast_burn_rate_credits_per_hour: float | None = None
    scheduled_burn_rate_credits_per_hour: float
    headroom_percent: float
    headroom_credits: float
    # What accounts running on purchased credits can still spend, on top of the
    # weekly headroom. None while no account runs on them, or when unlimited.
    purchased_credits: float | None = None
    purchased_credits_unlimited: bool = False
    burn_rate_recent_credits_per_hour: float | None = None
    depletion_eta_hours: float | None = None
    # None when every pooled account's subscription ends before its next reset.
    next_relief_in_hours: float | None = None
    next_relief_credits: float
    # Set when an account's subscription ends in its current window: quota the
    # recent burn leaves unspent at those ends, hours until the first such end
    # (None when nothing lapses), and the spend on the ending accounts that uses
    # them up. None without ending accounts or a measured burn.
    lapsing_credits: float | None = None
    lapse_in_hours: float | None = None
    use_up_rate_credits_per_hour: float | None = None
    reset_events: list[WeeklyCreditResetEvent] = Field(default_factory=list)
    # Accounts waiting for the announced reset are reported here, not in reset_events.
    announced_reset: WeeklyCreditAnnouncedReset | None = None
    subscription_ends: list[WeeklyCreditSubscriptionEnd] = Field(default_factory=list)
    runway_status: WeeklyCreditRunwayStatus
    saturated_account_count: int
    add_pro_accounts: int | None = None
    status: WeeklyCreditPaceStatus
    account_count: int
    stale_account_count: int = 0
    inactive_account_count: int = 0
    confidence: WeeklyCreditPaceConfidence = "low"


class DashboardTopConsumers(DashboardModel):
    """Trailing two-hour API-key attribution, split by the provider that served the requests."""

    codex: list[WeeklyCreditApiKeyAttribution] = Field(default_factory=list)
    claude: list[WeeklyCreditApiKeyAttribution] = Field(default_factory=list)
    antigravity: list[WeeklyCreditApiKeyAttribution] = Field(default_factory=list)


class AntigravityFamilyPace(DashboardModel):
    """Weekly pace of one Antigravity model family; families are limited separately."""

    family: QuotaFamily
    pace: WeeklyCreditPaceResponse


class DashboardOverviewResponse(DashboardModel):
    last_sync_at: datetime | None = None
    timeframe: DashboardOverviewTimeframe
    accounts: List[AccountSummary] = Field(default_factory=list)
    summary: DashboardOverviewSummary
    windows: DashboardUsageWindows
    trends: MetricsTrends
    depletion_primary: DepletionResponse | None = None
    depletion_secondary: DepletionResponse | None = None
    weekly_credit_pace: WeeklyCreditPaceResponse | None = None
    claude_weekly_pace: WeeklyCreditPaceResponse | None = None
    antigravity_weekly_pace: list[AntigravityFamilyPace] = Field(default_factory=list)
    top_consumers: DashboardTopConsumers


class DashboardProjectionsResponse(DashboardModel):
    depletion_primary: DepletionResponse | None = None
    depletion_secondary: DepletionResponse | None = None
    weekly_credit_pace: WeeklyCreditPaceResponse | None = None
    claude_weekly_pace: WeeklyCreditPaceResponse | None = None
    antigravity_weekly_pace: list[AntigravityFamilyPace] = Field(default_factory=list)
    top_consumers: DashboardTopConsumers
