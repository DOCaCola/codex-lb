"""Which banked Codex reset credits the automatic redemption will spend, and when."""

from __future__ import annotations

from datetime import UTC, datetime

from app.core.clients.rate_limit_reset_credits import RateLimitResetCreditsSnapshot
from app.db.models import Account, AccountStatus

# Accounts whose credits are neither polled nor redeemed.
RESET_CREDITS_SKIP_STATUSES = frozenset(
    {AccountStatus.PAUSED, AccountStatus.REAUTH_REQUIRED, AccountStatus.DEACTIVATED}
)


def expected_automatic_resets(
    account: Account,
    snapshot: RateLimitResetCreditsSnapshot | None,
    now: datetime,
) -> list[datetime]:
    """When automatic redemption resets the account at the latest: the expiry of each credit it will spend.

    It spends one credit per account and UTC expiry date (reset_credits_refresh_scheduler._auto_redeem_request_id),
    so further credits expiring on the same date bring no reset. ``now`` is naive UTC; the result is aware UTC.
    """
    if (
        snapshot is None
        or snapshot.available_count <= 0
        or account.status in RESET_CREDITS_SKIP_STATUSES
        or not account.chatgpt_account_id
    ):
        return []
    expiries = sorted(
        credit.expires_at.replace(tzinfo=UTC) if credit.expires_at.tzinfo is None else credit.expires_at.astimezone(UTC)
        for credit in snapshot.credits
        if credit.status == "available" and credit.expires_at is not None
    )
    first_per_date = {expiry.date(): expiry for expiry in reversed(expiries)}
    return sorted(expiry for expiry in first_per_date.values() if expiry > now.replace(tzinfo=UTC))
