"""The dashboard button that starts an account's idle 5h countdown."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.core.usage.models import UsagePayload
from app.core.utils.time import naive_utc_to_epoch, utcnow
from app.db.models import AccountLimitWarmup, RequestLog, UsageHistory
from app.db.session import SessionLocal
from app.modules.claude import transport
from app.modules.claude.client import ClaudeClient
from app.modules.claude.schemas import QuotaWindow, UsageSnapshot
from app.modules.limit_warmup import service as limit_warmup_service
from tests.claude_json_helpers import posted_json
from tests.integration import test_claude_routing as routing_fixtures
from tests.integration.test_accounts_api_probe import _import_test_account
from tests.integration.test_claude_inference import native_json_response

pytestmark = pytest.mark.integration
pool = routing_fixtures.pool

FIVE_HOURS = 300 * 60
COMPLETED = (
    'data: {"type":"response.completed","response":{"id":"resp_1",'
    '"usage":{"input_tokens":18,"output_tokens":5,"total_tokens":23}}}\n\n'
)


async def _codex_account(async_client, *, reset_in: int = FIVE_HOURS, window_minutes: int = 300) -> str:
    account_id = await _import_test_account(
        async_client, email="warmup@example.com", account_id="acc_warmup", plan_type="plus"
    )
    await _record_usage(account_id, reset_in=reset_in, window_minutes=window_minutes)
    return account_id


async def _record_usage(account_id: str, *, reset_in: int = FIVE_HOURS, window_minutes: int = 300) -> None:
    now = utcnow()
    async with SessionLocal() as session:
        session.add(
            UsageHistory(
                account_id=account_id,
                window="primary",
                used_percent=0.0,
                recorded_at=now,
                reset_at=naive_utc_to_epoch(now) + reset_in,
                window_minutes=window_minutes,
            )
        )
        await session.commit()


def _install_codex_upstream(monkeypatch, event: str) -> list:
    sent = []

    async def stream(payload, *_args, **_kwargs):
        sent.append(payload)
        yield event

    async def fetch_usage(**_kwargs):
        return UsagePayload(plan_type="plus")

    monkeypatch.setattr(limit_warmup_service, "stream_responses", stream)
    monkeypatch.setattr("app.modules.usage.updater.fetch_usage", fetch_usage)
    return sent


async def _is_idle(async_client, account_id: str) -> bool:
    accounts = (await async_client.get("/api/accounts")).json()["accounts"]
    return next(account for account in accounts if account["accountId"] == account_id)["fiveHourWindowIdle"]


async def test_codex_warmup_uses_the_automatic_settings_without_the_automatic_switches(async_client, monkeypatch):
    sent = _install_codex_upstream(monkeypatch, COMPLETED)
    account_id = await _codex_account(async_client)
    settings = (await async_client.get("/api/settings")).json()
    updated = await async_client.put(
        "/api/settings",
        json={
            **settings,
            "limitWarmupEnabled": False,
            "limitWarmupModel": "gpt-5.1-codex-mini",
            "limitWarmupPrompt": "choices: Wake up. ",
        },
    )
    assert updated.status_code == 200, updated.text
    assert await _is_idle(async_client, account_id) is True

    response = await async_client.post(f"/api/accounts/{account_id}/warmup")

    assert response.status_code == 200, response.text
    assert response.json() == {"status": "started", "accountId": account_id}
    assert [payload.model for payload in sent] == ["gpt-5.1-codex-mini"]
    assert "Wake up." in sent[0].model_dump_json()
    assert "choices:" not in sent[0].model_dump_json()
    async with SessionLocal() as session:
        attempt = (await session.scalars(select(AccountLimitWarmup))).one()
        log = (await session.scalars(select(RequestLog))).one()
    assert attempt.status == "succeeded"
    assert (log.account_id, log.request_kind, log.source, log.status) == (
        account_id,
        "warmup",
        "limit_warmup",
        "success",
    )
    # The reading from before the warm-up no longer counts as idle, so a second click sends nothing.
    assert await _is_idle(async_client, account_id) is False
    repeated = await async_client.post(f"/api/accounts/{account_id}/warmup")
    assert repeated.status_code == 409
    assert len(sent) == 1


@pytest.mark.parametrize(
    "usage",
    [{"reset_in": 3 * 3600}, {"reset_in": 7 * 86400, "window_minutes": 10_080}],
    ids=["running", "weekly-only"],
)
async def test_codex_warmup_is_refused_unless_a_five_hour_window_is_idle(async_client, monkeypatch, usage):
    sent = _install_codex_upstream(monkeypatch, COMPLETED)
    account_id = await _codex_account(async_client, **usage)

    response = await async_client.post(f"/api/accounts/{account_id}/warmup")

    assert await _is_idle(async_client, account_id) is False
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "account_warmup_unavailable"
    assert sent == []


async def test_codex_warmup_is_refused_for_paused_and_missing_accounts(async_client, monkeypatch):
    sent = _install_codex_upstream(monkeypatch, COMPLETED)
    account_id = await _codex_account(async_client)
    assert (await async_client.post(f"/api/accounts/{account_id}/pause")).status_code == 200

    assert (await async_client.post(f"/api/accounts/{account_id}/warmup")).status_code == 409
    assert (await async_client.post("/api/accounts/missing/warmup")).status_code == 404
    assert sent == []


async def test_failed_codex_warmup_reports_the_reason_and_can_be_retried(async_client, monkeypatch):
    sent = _install_codex_upstream(
        monkeypatch, 'data: {"type":"error","error":{"code":"server_error","message":"Try later"}}\n\n'
    )
    account_id = await _codex_account(async_client)

    response = await async_client.post(f"/api/accounts/{account_id}/warmup")

    assert response.status_code == 502
    assert response.json()["error"]["message"] == "Try later"
    # The next usage reading still shows an idle window.
    await _record_usage(account_id, reset_in=FIVE_HOURS + 1)
    assert await _is_idle(async_client, account_id) is True
    assert (await async_client.post(f"/api/accounts/{account_id}/warmup")).status_code == 502
    assert len(sent) == 2


def _install_claude_upstream(monkeypatch, *, status: int = 200) -> list:
    sent = []
    reset = int((datetime.now(UTC) + timedelta(hours=5)).timestamp())
    headers = {
        "anthropic-ratelimit-unified-5h-utilization": "0.01",
        "anthropic-ratelimit-unified-5h-reset": str(reset),
    }

    @asynccontextmanager
    async def post(url, **kwargs):
        sent.append(posted_json(kwargs))
        if status == 200:
            data = {
                "id": "msg_warmup",
                "content": [{"type": "text", "text": "OK"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 10, "output_tokens": 1},
            }
            yield native_json_response(200, headers, data)
        else:
            yield native_json_response(status, {}, {"error": {"type": "overloaded_error", "message": "Overloaded"}})

    @asynccontextmanager
    async def lease():
        yield SimpleNamespace(post=post)

    monkeypatch.setattr(transport, "lease_model_source_session", lease)
    return sent


async def _claude_account(async_client, monkeypatch, source_id: str, resets_at: datetime | None) -> dict:
    usage = UsageSnapshot(five_hour=QuotaWindow(utilization=0, resets_at=resets_at))
    monkeypatch.setattr(ClaudeClient, "usage", AsyncMock(return_value=usage))
    response = await async_client.post(f"/api/claude-accounts/{source_id}/refresh")
    assert response.status_code == 200, response.text
    return response.json()


async def test_claude_warmup_targets_one_account_with_its_cheapest_model(async_client, pool, monkeypatch):
    sent = _install_claude_upstream(monkeypatch)
    settings = (await async_client.get("/api/settings")).json()
    updated = await async_client.put("/api/settings", json={**settings, "limitWarmupPrompt": "choices: Wake up. "})
    assert updated.status_code == 200, updated.text
    assert (await _claude_account(async_client, monkeypatch, pool[1], None))["fiveHourWindowIdle"] is True

    response = await async_client.post(f"/api/claude-accounts/{pool[1]}/warmup")

    assert response.status_code == 200, response.text
    assert response.json()["id"] == pool[1]
    assert response.json()["fiveHourWindowIdle"] is False
    assert [body["model"] for body in sent] == ["claude-sonnet-5"]
    assert "Wake up." in str(sent[0]["messages"])
    assert "choices:" not in str(sent[0]["messages"])
    async with SessionLocal() as session:
        log = (await session.scalars(select(RequestLog))).one()
    assert (log.model_source_id, log.request_kind, log.source, log.status, log.input_tokens) == (
        pool[1],
        "warmup",
        "limit_warmup",
        "success",
        10,
    )
    assert (await async_client.post(f"/api/claude-accounts/{pool[1]}/warmup")).status_code == 409
    assert len(sent) == 1


async def test_claude_warmup_is_refused_while_the_countdown_runs_or_is_unknown(async_client, pool, monkeypatch):
    sent = _install_claude_upstream(monkeypatch)
    running = await _claude_account(async_client, monkeypatch, pool[0], datetime.now(UTC) + timedelta(hours=2))
    assert running["fiveHourWindowIdle"] is False

    response = await async_client.post(f"/api/claude-accounts/{pool[0]}/warmup")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "claude_warmup_unavailable"
    assert (await async_client.post("/api/claude-accounts/missing/warmup")).status_code == 404
    assert sent == []


async def test_failed_claude_warmup_is_logged_and_reported(async_client, pool, monkeypatch):
    _install_claude_upstream(monkeypatch, status=400)
    await _claude_account(async_client, monkeypatch, pool[0], None)

    response = await async_client.post(f"/api/claude-accounts/{pool[0]}/warmup")

    assert response.status_code == 502
    assert response.json()["error"]["message"] == "Overloaded"
    async with SessionLocal() as session:
        log = (await session.scalars(select(RequestLog))).one()
    assert (log.status, log.error_code, log.request_kind) == ("error", "overloaded_error", "warmup")
