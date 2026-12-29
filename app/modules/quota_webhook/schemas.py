from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, SecretStr

from app.modules.shared.schemas import DashboardModel

ResetKind = Literal["scheduled", "unexpected", "redeemed"]
ALL_KINDS: list[ResetKind] = ["scheduled", "unexpected", "redeemed"]
# The provider reports one deadline with a difference of a second or two between samples.
DEADLINE_JITTER_SECONDS = 60


class Observation(BaseModel):
    used_percent: float = Field(ge=0, le=100, allow_inf_nan=False)
    reset_at: int | None
    window_minutes: int | None
    observed_at: datetime


class Baseline(Observation):
    """The last accepted sample of a window."""

    # The deadline of the cycle the last reset cut short. Until a rollout has reached all of
    # its servers, the provider can still answer with that cycle.
    ended_reset_at: int | None = None

    def is_superseded(self, sample: Observation) -> bool:
        """Whether the sample still shows the cycle that already ended with a reset."""
        return (
            self.ended_reset_at is not None
            and sample.reset_at is not None
            and abs(sample.reset_at - self.ended_reset_at) <= DEADLINE_JITTER_SECONDS
        )

    def followed_by(self, sample: Observation, *, reset: bool) -> "Baseline":
        """The baseline after an accepted sample. A reset that keeps the deadline ends no cycle."""
        ended = self.ended_reset_at
        if (
            reset
            and self.reset_at is not None
            and sample.reset_at is not None
            and sample.reset_at > self.reset_at + DEADLINE_JITTER_SECONDS
        ):
            ended = self.reset_at
        return Baseline(**sample.model_dump(), ended_reset_at=ended)


class WebhookUpdate(DashboardModel):
    enabled: bool
    kinds: list[ResetKind] = Field(min_length=1, max_length=3)
    url: SecretStr | None = None
    signing_secret: SecretStr | None = None
    clear_url: bool = False
    clear_signing_secret: bool = False


class DeliveryStatus(DashboardModel):
    event_id: str
    status: str
    attempts: int
    created_at: datetime
    http_status: int | None
    error: str | None


class WebhookStatus(DashboardModel):
    enabled: bool = False
    kinds: list[ResetKind] = ALL_KINDS
    url_configured: bool = False
    signing_secret_configured: bool = False
    pending: int = 0
    last_delivery: DeliveryStatus | None = None


class QueuedTest(DashboardModel):
    event_id: str


class SavedDestination(DashboardModel):
    url: str | None = Field(repr=False)


def detect_reset(before: Observation, after: Observation) -> ResetKind | None:
    """Observation-based evidence, never an assertion of the provider's cause.

    Returns only "scheduled" or "unexpected"; the caller relabels an unexpected
    reset as "redeemed" when codex-lb redeemed a reset credit between the two
    observations.
    """
    if after.observed_at <= before.observed_at or before.window_minutes != after.window_minutes:
        return None
    previous_deadline = before.reset_at
    if previous_deadline is None or previous_deadline <= 0 or after.used_percent >= 100:
        return None
    now = after.observed_at.timestamp()
    drop = before.used_percent - after.used_percent
    if before.observed_at.timestamp() <= previous_deadline <= now:
        if drop > 0 or (drop == 0 and after.reset_at is not None and after.reset_at > previous_deadline):
            return "scheduled"
        return None
    if now >= previous_deadline or drop < 5:
        return None
    if after.reset_at is not None:
        shift = after.reset_at - previous_deadline
        elapsed = (after.observed_at - before.observed_at).total_seconds()
        if 0 < shift <= elapsed * 2:
            return None
    return "unexpected"
