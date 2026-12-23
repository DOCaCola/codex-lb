"""Requests codex-lb originates carry no codex-lb marker to the upstream."""

from __future__ import annotations

from typing import Any, cast
from uuid import UUID

import pytest

from app.core.clients.proxy import _build_upstream_headers
from app.core.crypto import TokenEncryptor
from app.core.utils.time import utcnow
from app.db.models import Account, AccountStatus
from app.modules.cache_isolation_probe import sender as probe_module
from app.modules.limit_warmup import service as warmup_module
from app.modules.usage.authorization import OwnerAuthorization, OwnerAuthorizationKind

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("kind", ["limit_warmup", "cache_probe"])
async def test_synthetic_request_headers_are_unmarked(monkeypatch, kind):
    encryptor = TokenEncryptor()
    account = Account(
        id="acc",
        chatgpt_account_id="workspace",
        email="acc@example.com",
        plan_type="plus",
        access_token_encrypted=encryptor.encrypt("access"),
        refresh_token_encrypted=encryptor.encrypt("refresh"),
        id_token_encrypted=encryptor.encrypt("id"),
        last_refresh=utcnow(),
        status=AccountStatus.ACTIVE,
        limit_warmup_enabled=True,
    )
    sent: list[dict[str, str]] = []

    async def stream(_payload, headers, access_token, account_id, **_kwargs):
        sent.append(_build_upstream_headers(headers, access_token, account_id))
        yield 'data: {"type":"response.completed","response":{"id":"resp_1"}}\n\n'

    async def fresh(_account):
        return account

    async def route(_account):
        return None

    async def authorized(_account_id):
        return warmup_module._LimitWarmupAuthorization(
            account=account, decision=OwnerAuthorization(OwnerAuthorizationKind.ALLOWED)
        )

    if kind == "limit_warmup":
        module: Any = warmup_module
        sender: Any = warmup_module.StreamingLimitWarmupSender(cast(Any, object()))
        monkeypatch.setattr(sender, "_ensure_fresh", fresh)
        monkeypatch.setattr(sender, "_load_fresh_usage_authorization", authorized)
        monkeypatch.setattr(sender, "_resolve_upstream_route", route)
        call = sender.send(account, model="gpt-test", prompt="Say OK.")
    else:
        module = probe_module
        sender = probe_module.CacheProbeSender(cast(Any, object()))
        monkeypatch.setattr(sender, "_refreshed_account", fresh)
        monkeypatch.setattr(sender, "_resolve_route", route)
        call = sender.send("acc", model="gpt-test", prefix="inert")
    monkeypatch.setattr(module, "stream_responses", stream)
    await call

    [headers] = sent
    lowered = {key.lower(): value for key, value in headers.items()}
    assert not [key for key, value in lowered.items() if "codex-lb" in f"{key}{value}"]
    assert str(UUID(lowered["x-request-id"])) == lowered["x-request-id"]
    assert lowered["user-agent"]
