from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from pydantic import JsonValue
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import TokenEncryptor
from app.core.usage import DEFAULT_WINDOW_MINUTES_SECONDARY
from app.db.models import (
    Account,
    QuotaResetEvent,
    QuotaWebhookBaseline,
    QuotaWebhookConfig,
    QuotaWebhookDelivery,
    QuotaWebhookRedemption,
)
from app.db.session import get_background_session
from app.modules.quota_reset_announcements.repository import attribute_reset
from app.modules.quota_webhook.schemas import ALL_KINDS, Baseline, Observation, ResetKind, WebhookUpdate, detect_reset

logger = logging.getLogger(__name__)
MAX_PENDING = 1000
# Longer than any gap between two usage refreshes of an account, including a
# paused account's slower cadence, so a redemption is still known when the
# next sample after it arrives.
REDEMPTION_RETENTION = timedelta(days=8)
# A redeemed credit can take a few samples to show in the usage endpoint, so a sample
# taken this soon after the redemption may still carry the old usage.
REDEMPTION_SETTLE = timedelta(minutes=5)


@dataclass(frozen=True, slots=True)
class DetectedReset:
    window: str
    kind: ResetKind
    window_minutes: int | None


@dataclass(frozen=True, slots=True)
class ResetObservation:
    resets: list[DetectedReset]
    # True when the observation wrote more than baselines: the notification outbox is
    # active or a reset entered the history. Its commit must stay durable.
    durable: bool


def now_utc() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def lock_config(session: AsyncSession, *, create: bool = False) -> QuotaWebhookConfig | None:
    if create:
        insert = sqlite_insert if session.get_bind().dialect.name == "sqlite" else pg_insert
        await session.execute(
            insert(QuotaWebhookConfig)
            .values(
                id=1,
                enabled=False,
                kinds=json.dumps(ALL_KINDS, separators=(",", ":")),
                generation=1,
                changed_at=now_utc(),
            )
            .on_conflict_do_nothing(index_elements=["id"])
        )
    # This write obtains the SQLite cross-process write lock as well as a
    # PostgreSQL row lock. Every baseline/config/claim mutation uses this order.
    await session.execute(
        update(QuotaWebhookConfig)
        .where(QuotaWebhookConfig.id == 1)
        .values(
            generation=QuotaWebhookConfig.generation,
        )
    )
    return await session.get(QuotaWebhookConfig, 1, populate_existing=True)


async def configure(session: AsyncSession, payload: WebhookUpdate) -> None:
    config = await lock_config(session, create=True)
    assert config is not None
    encryptor = TokenEncryptor()
    if payload.url is not None:
        config.url_encrypted = encryptor.encrypt(payload.url.get_secret_value())
    if payload.clear_url:
        config.url_encrypted = None
    if payload.signing_secret is not None:
        config.secret_encrypted = encryptor.encrypt(payload.signing_secret.get_secret_value())
    if payload.clear_signing_secret:
        config.secret_encrypted = None
    if payload.enabled and config.url_encrypted is None:
        raise ValueError("Configure a webhook URL before enabling delivery")
    config.enabled = payload.enabled
    config.kinds = json.dumps(list(dict.fromkeys(payload.kinds)))
    config.generation += 1
    config.changed_at = now_utc()
    await session.execute(delete(QuotaWebhookBaseline))
    await session.execute(
        update(QuotaWebhookDelivery)
        .where(
            QuotaWebhookDelivery.status.in_(["pending", "sending"]),
        )
        .values(status="cancelled", lease_id=None, lease_until=None)
    )
    await session.commit()


async def enqueue(
    session: AsyncSession, config: QuotaWebhookConfig, payload: dict[str, JsonValue], *, now: datetime
) -> str | None:
    pending = await session.scalar(
        select(func.count())
        .select_from(QuotaWebhookDelivery)
        .where(
            QuotaWebhookDelivery.status.in_(["pending", "sending"]),
        )
    )
    assert pending is not None
    if pending >= MAX_PENDING:
        logger.warning("quota_webhook_queue_full")
        return None
    event_id = str(uuid4())
    payload.update(schema_version=1, event_id=event_id, detected_at=now.replace(tzinfo=UTC).isoformat())
    session.add(
        QuotaWebhookDelivery(
            id=event_id,
            generation=config.generation,
            payload=json.dumps(payload, separators=(",", ":")),
            status="pending",
            attempts=0,
            created_at=now,
            next_at=now,
        )
    )
    await session.flush()
    return event_id


async def observe(
    session: AsyncSession,
    account_id: str,
    windows: list[tuple[str, Observation]],
    *,
    observed_at: datetime,
) -> ResetObservation:
    """Track only long quotas. Weekly-only plans report the week in the primary slot.

    Baselines are kept whether or not webhook delivery is enabled, because turbo mode also ends on detected
    resets. Only delivery depends on the webhook configuration.
    """
    config = await lock_config(session, create=True)
    assert config is not None
    resets: list[DetectedReset] = []
    account = await session.get(Account, account_id)
    if account is None:
        return ResetObservation(resets=resets, durable=config.enabled)
    kinds = json.loads(config.kinds)
    identity = json.dumps([account.chatgpt_account_id, account.chatgpt_user_id, account.email, account.plan_type])
    redemption = (
        await session.get(QuotaWebhookRedemption, account.chatgpt_account_id) if account.chatgpt_account_id else None
    )
    now = now_utc()
    # An omitted window is unknown, not zero. Reappearance starts a new
    # baseline rather than interpreting a degraded snapshot as a reset.
    tracked = [
        (window, sample)
        for window, sample in windows
        if sample.window_minutes is not None and sample.window_minutes >= DEFAULT_WINDOW_MINUTES_SECONDARY
    ]
    present = [window for window, _ in tracked]
    await session.execute(
        update(QuotaWebhookBaseline)
        .where(
            QuotaWebhookBaseline.account_id == account_id,
            QuotaWebhookBaseline.window.not_in(present),
            QuotaWebhookBaseline.observed_at < observed_at,
        )
        .values(snapshot="null", observed_at=observed_at)
    )
    for window, sample in tracked:
        observed_at = sample.observed_at.astimezone(UTC).replace(tzinfo=None)
        if observed_at <= config.changed_at:
            continue
        baseline = await session.get(QuotaWebhookBaseline, (account_id, window))
        if baseline is not None and observed_at <= baseline.observed_at:
            continue
        accepted = Baseline(**sample.model_dump())
        if baseline is not None and baseline.snapshot != "null" and baseline.identity == identity:
            before = Baseline.model_validate_json(baseline.snapshot)
            if before.is_superseded(sample):
                continue
            kind: ResetKind | None = detect_reset(before, sample)
            accepted = before.followed_by(sample, reset=kind is not None)
            if (
                kind == "unexpected"
                and redemption is not None
                and await _redemption_explains(session, redemption, account_id, window, baseline, observed_at)
            ):
                kind = "redeemed"
            announcement = None
            if kind is not None:
                resets.append(DetectedReset(window=window, kind=kind, window_minutes=sample.window_minutes))
                event = QuotaResetEvent(
                    id=str(uuid4()),
                    account_id=account_id,
                    window=window,
                    window_minutes=sample.window_minutes,
                    kind=kind,
                    used_percent_before=before.used_percent,
                    used_percent_after=sample.used_percent,
                    observed_at=observed_at,
                )
                session.add(event)
                if kind == "unexpected":
                    announcement = await attribute_reset(session, event)
            if kind is not None and config.enabled and kind in kinds:
                await enqueue(
                    session,
                    config,
                    {
                        "type": "quota.reset",
                        "kind": kind,
                        "provider": "openai",
                        "account_id": account_id,
                        "window": window,
                        "window_minutes": sample.window_minutes,
                        "used_percent_before": before.used_percent,
                        "used_percent_after": sample.used_percent,
                        "previous_reset_at": _deadline(before.reset_at),
                        "reset_at": _deadline(sample.reset_at),
                        "observed_at": sample.observed_at.isoformat(),
                        # The announcement this surprise reset belongs to. It may name no time.
                        "announcement": {
                            "id": announcement.id,
                            "expected_at": announcement.resets_at.replace(tzinfo=UTC).isoformat()
                            if announcement.resets_at is not None
                            else None,
                            "comment": announcement.comment,
                            "url": announcement.url,
                        }
                        if announcement is not None
                        else None,
                    },
                    now=now,
                )
        if baseline is None:
            baseline = QuotaWebhookBaseline(account_id=account_id, window=window)
            session.add(baseline)
        baseline.identity = identity
        baseline.snapshot = accepted.model_dump_json()
        baseline.observed_at = observed_at
    return ResetObservation(resets=resets, durable=config.enabled or bool(resets))


async def _redemption_explains(
    session: AsyncSession,
    redemption: QuotaWebhookRedemption,
    account_id: str,
    window: str,
    baseline: QuotaWebhookBaseline,
    observed_at: datetime,
) -> bool:
    """Whether a surprise drop is the reset a redeemed credit granted.

    The first drop of a window after the redemption is. A sample taken while the
    credit settles may still show the old usage, so the drop can follow it.
    """
    if not (
        redemption.redeemed_at <= observed_at and baseline.observed_at < redemption.redeemed_at + REDEMPTION_SETTLE
    ):
        return False
    claimed = await session.scalar(
        select(QuotaResetEvent.id)
        .where(
            QuotaResetEvent.account_id == account_id,
            QuotaResetEvent.window == window,
            QuotaResetEvent.kind == "redeemed",
            QuotaResetEvent.observed_at >= redemption.redeemed_at,
        )
        .limit(1)
    )
    return claimed is None


def _deadline(value: int | None) -> str | None:
    return datetime.fromtimestamp(value, UTC).isoformat() if value and value > 0 else None


async def redemption_intent(session: AsyncSession, upstream_account_id: str) -> None:
    """Record that codex-lb is about to redeem a reset credit for this upstream account.

    Recorded before the upstream call: an ambiguous consume outcome that did
    reset quota is still reported as redeemed rather than unexpected.
    Recorded whether or not webhook delivery is enabled, for the reset history.
    """
    await lock_config(session, create=True)
    row = await session.get(QuotaWebhookRedemption, upstream_account_id)
    if row is None:
        row = QuotaWebhookRedemption(upstream_account_id=upstream_account_id)
        session.add(row)
    row.redeemed_at = now_utc()
    await session.commit()


async def note_redemption(upstream_account_id: str) -> None:
    """Record a redemption from any consume path in its own transaction."""
    async with get_background_session() as session:
        await redemption_intent(session, upstream_account_id)


@dataclass(frozen=True)
class ClaimedDelivery:
    event_id: str
    lease_id: str
    generation: int
    url: str = field(repr=False)
    secret: str | None = field(repr=False)
    payload: str = field(repr=False)


async def claim(session: AsyncSession) -> ClaimedDelivery | None:
    config = await lock_config(session)
    now = now_utc()
    await session.execute(delete(QuotaWebhookDelivery).where(QuotaWebhookDelivery.created_at < now - timedelta(days=7)))
    await session.execute(
        delete(QuotaWebhookRedemption).where(QuotaWebhookRedemption.redeemed_at < now - REDEMPTION_RETENTION)
    )
    if config is None or not config.enabled:
        await session.commit()
        return None
    await session.execute(
        update(QuotaWebhookDelivery)
        .where(
            QuotaWebhookDelivery.status.in_(["pending", "sending"]),
            or_(
                QuotaWebhookDelivery.created_at < now - timedelta(minutes=15),
                (QuotaWebhookDelivery.attempts >= 4) & (QuotaWebhookDelivery.lease_until < now),
            ),
        )
        .values(status="failed", last_error="delivery_budget_exhausted", lease_id=None, lease_until=None)
    )
    row = await session.scalar(
        select(QuotaWebhookDelivery)
        .where(
            QuotaWebhookDelivery.generation == config.generation,
            QuotaWebhookDelivery.attempts < 4,
            or_(
                (QuotaWebhookDelivery.status == "pending") & (QuotaWebhookDelivery.next_at <= now),
                (QuotaWebhookDelivery.status == "sending") & (QuotaWebhookDelivery.lease_until < now),
            ),
        )
        .order_by(QuotaWebhookDelivery.created_at)
        .limit(1)
    )
    if row is None:
        await session.commit()
        return None
    row.status, row.lease_id, row.lease_until = "sending", str(uuid4()), now + timedelta(seconds=45)
    row.attempts += 1
    encryptor = TokenEncryptor()
    assert config.url_encrypted is not None
    assert row.lease_id is not None
    result = ClaimedDelivery(
        row.id,
        row.lease_id,
        config.generation,
        encryptor.decrypt(config.url_encrypted),
        encryptor.decrypt(config.secret_encrypted) if config.secret_encrypted else None,
        row.payload,
    )
    await session.commit()
    return result


async def settle(
    session: AsyncSession,
    delivery: ClaimedDelivery,
    *,
    status: int | None,
    error: str | None,
    retryable: bool,
    retry_after: int = 0,
) -> None:
    config = await lock_config(session)
    row = await session.get(QuotaWebhookDelivery, delivery.event_id, populate_existing=True)
    if row is None or row.lease_id != delivery.lease_id or config is None or config.generation != delivery.generation:
        await session.commit()
        return
    now = now_utc()
    row.last_http_status, row.last_error = status, error
    row.lease_id, row.lease_until = None, None
    if error is None:
        row.status = "delivered"
    elif retryable and row.attempts < 4 and now < row.created_at + timedelta(minutes=15):
        row.status = "pending"
        row.next_at = now + timedelta(seconds=max(5 * 2 ** (row.attempts - 1), min(retry_after, 300)))
    else:
        row.status = "failed"
    await session.commit()
