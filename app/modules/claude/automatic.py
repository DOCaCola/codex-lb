"""Which banked Claude reset grants the automatic redemption will spend, and when."""

from __future__ import annotations

from datetime import datetime

from app.db.models import ClaudeAccount
from app.modules.claude.schemas import AccountState


def redeems_automatically(account: ClaudeAccount) -> bool:
    return (
        account.credential_status == "ready" and account.source.is_enabled and account.identity_fingerprint is not None
    )


def expected_automatic_weekly_resets(account: ClaudeAccount, state: AccountState, now: datetime) -> list[datetime]:
    """When automatic redemption resets the weekly window at the latest: the expiry of each grant that clears it.

    Grants that need the account at its limit, or that a cooldown outlasts, may expire unused and are left out.
    """
    status = state.usage.cedar_ember if state.usage is not None else None
    if status is None or not redeems_automatically(account):
        return []
    return sorted(
        grant.ends_at
        for grant in status.banked(now)
        if grant.ends_at is not None
        and "seven_day" in grant.clears
        and not grant.use_requires_limit
        and (status.cooldown_until is None or status.cooldown_until < grant.ends_at)
    )
