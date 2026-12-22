"""Dashboard-managed background job toggles (M2, slop-removal 0908).

``auth_guardian_enabled``, ``automations_scheduler_enabled`` and
``rate_limit_reset_credits_refresh_enabled`` are nullable ``dashboard_settings``
columns that inherit the deprecated ``CODEX_LB_*`` environment alias and then
the code default, resolved through :func:`resolve_inheritable`.

The schedulers always start their loop; each cycle reads the ``SettingsCache``
snapshot at its entry and skips the pass while the effective value is False, so
a dashboard change takes effect on the next tick without a restart. Nothing
here reads the database inside a runtime lock or per-item loop: the snapshot is
taken once per cycle, before the scheduler's lock. The one exception is
:func:`automatic_reset_redemption_enabled`, which spending sweeps read again
before each redemption.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from app.core.config.inheritable import resolve_inheritable
from app.core.config.settings import Settings, get_settings

if TYPE_CHECKING:
    from app.db.models import DashboardSettings

# ``dashboard_settings`` column, ``Settings`` field and provenance key share
# one name (configuration-tiers).
BACKGROUND_JOB_SETTINGS: Final[tuple[str, ...]] = (
    "auth_guardian_enabled",
    "automations_scheduler_enabled",
    "rate_limit_reset_credits_refresh_enabled",
)


def resolve_background_job_toggle(
    dashboard_settings: object | None,
    name: str,
    *,
    startup_settings: object | None = None,
) -> bool:
    """Effective value of one background job toggle from a dashboard-settings snapshot.

    ``dashboard_settings`` is the cached ``DashboardSettings`` row (or any object
    exposing the same attribute; a missing attribute reads as NULL).
    ``startup_settings`` supplies the environment layer when the caller already
    holds it; it defaults to ``get_settings()``.
    """
    default = bool(Settings.model_fields[name].default)
    startup = get_settings() if startup_settings is None else startup_settings
    return bool(
        resolve_inheritable(
            getattr(dashboard_settings, name, None),
            bool(getattr(startup, name, default)),
            default,
        ).value
    )


async def background_job_enabled(name: str, *, startup_settings: object | None = None) -> bool:
    """Effective toggle from the shared ``SettingsCache`` snapshot (one read per scheduler cycle)."""
    from app.core.config.settings_cache import get_settings_cache

    return resolve_background_job_toggle(await get_settings_cache().get(), name, startup_settings=startup_settings)


def automatic_reset_redemption_effective(dashboard_settings: DashboardSettings) -> bool:
    """Whether this settings snapshot lets a sweep redeem expiring Codex reset credits and Claude reset grants.

    Redemption is driven by reset-credit polling, so it stops with that job too.
    """
    return bool(dashboard_settings.auto_redeem_reset_credits_before_expiry) and resolve_background_job_toggle(
        dashboard_settings, "rate_limit_reset_credits_refresh_enabled"
    )


async def automatic_reset_redemption_enabled() -> bool:
    """Whether an automatic sweep may redeem a Codex reset credit or a Claude reset grant now.

    A redeemed reset cannot be undone, so each redemption asks again after its own upstream reads, right before it
    reserves the reset, instead of trusting the value read when the sweep started (sub2api
    b34b484). Every dashboard change invalidates the settings cache on all replicas, so this read
    reflects a change made during the sweep.
    """
    from app.core.config.settings_cache import get_settings_cache

    return automatic_reset_redemption_effective(await get_settings_cache().get())


def auth_guardian_blocked_by_topology(settings: Settings | None = None) -> bool:
    """True when the static topology forbids the Auth Guardian regardless of its toggle.

    Concurrent force token refreshes across replicas can invalidate rotated
    refresh tokens, so without leader election the guardian must not run in a
    multi-replica ring at all (usage-refresh-policy "Multi-replica leader
    guard"). The dashboard toggle cannot override this; the settings API
    reports it so the UI can say why the guardian is idle.
    """
    startup = get_settings() if settings is None else settings
    multi_replica = len(startup.http_responses_session_bridge_instance_ring) > 1
    return multi_replica and not startup.leader_election_enabled
