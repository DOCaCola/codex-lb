import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from pydantic import JsonValue

from app.db.models import ClaudeAccount, ClaudeCooldown
from app.db.session import SessionLocal
from app.modules.api_keys.service import ApiKeyData
from app.modules.claude.client import ClaudeClient
from app.modules.claude.routing import ClaudePoolUnavailable, select_account
from app.modules.claude.schemas import AccountState, CatalogModel, QuotaWindow, UsageSnapshot
from tests.claude_json_helpers import array, at
from tests.integration import test_claude_accounts as account_fixtures
from tests.integration.test_claude_accounts import import_body

pytestmark = pytest.mark.integration
MODEL = "anthropic/claude-opus-5"
# Capability tree Claude's OAuth /v1/models reports for Opus 5 / Sonnet 5 (2026-09-29).
ADAPTIVE_XHIGH = {
    "effort": {"supported": True} | {level: {"supported": True} for level in ("low", "medium", "high", "xhigh", "max")},
    "thinking": {"supported": True, "types": {"adaptive": {"supported": True}, "enabled": {"supported": False}}},
}


def key(**overrides):
    value = ApiKeyData(
        id="key-a",
        name="test",
        key_prefix="test",
        allowed_models=None,
        enforced_model=None,
        enforced_reasoning_effort=None,
        enforced_service_tier=None,
        expires_at=None,
        is_active=True,
        created_at=datetime.now(UTC),
        last_used_at=None,
    )
    return replace(value, **overrides)


@pytest.fixture
async def pool(async_client, monkeypatch):
    account_fixtures.install_profile_stub(monkeypatch)
    monkeypatch.setattr(
        ClaudeClient,
        "catalog",
        AsyncMock(
            return_value=[
                CatalogModel(id="claude-opus-5", display_name="Opus", capabilities=ADAPTIVE_XHIGH),
                CatalogModel(id="claude-sonnet-5", display_name="Sonnet", capabilities=ADAPTIVE_XHIGH),
            ]
        ),
    )
    monkeypatch.setattr(ClaudeClient, "usage", AsyncMock(return_value=UsageSnapshot()))
    ids = []
    for token in ("account-a", "account-b"):
        response = await async_client.post("/api/claude-accounts/import", json=import_body(refresh=token))
        source_id = response.json()["id"]
        ids.append(source_id)
        await async_client.post(f"/api/claude-accounts/{source_id}/refresh")
        await async_client.patch(
            f"/api/claude-accounts/{source_id}",
            json={
                "selections": [
                    {"model": "claude-opus-5"},
                    {"model": "claude-sonnet-5"},
                ]
            },
        )
    return ids


async def choose(*, model=MODEL, api_key=None, **kwargs):
    async with SessionLocal() as session:
        return (await select_account(session, model, api_key, conversation_id="conversation", **kwargs)).source_id


async def test_affinity_survives_new_session_and_excludes_account(pool):
    selected = await choose(api_key=key())
    assert await choose(api_key=key()) == selected
    assert await choose(api_key=key(), excluded_source_ids=frozenset({selected})) == next(
        value for value in pool if value != selected
    )


async def test_preference_never_overrides_authorization_or_eligibility(pool):
    assert await choose(api_key=key(), preferred_source_id=pool[0]) == pool[0]
    scoped = key(source_assignment_scope_enabled=True, assigned_source_ids=[pool[1]])
    assert await choose(api_key=scoped, preferred_source_id=pool[0]) == pool[1]
    assert await choose(api_key=key(), preferred_source_id=pool[0], excluded_source_ids=frozenset({pool[0]})) == pool[1]


async def test_permissions_applied_before_owner_or_affinity(pool):
    scoped = key(source_assignment_scope_enabled=True, assigned_source_ids=[pool[1]])
    assert await choose(api_key=scoped) == pool[1]
    with pytest.raises(ClaudePoolUnavailable) as error:
        await choose(api_key=scoped, owner_source_id=pool[0])
    assert error.value.code == "previous_response_owner_unavailable"
    with pytest.raises(ClaudePoolUnavailable):
        await choose(api_key=replace(scoped, assigned_source_ids=[]))
    with pytest.raises(ClaudePoolUnavailable) as error:
        await choose(api_key=key(allowed_models=["gpt-6-astra"]))
    assert error.value.code == "model_not_allowed"
    with pytest.raises(ClaudePoolUnavailable):
        await choose(api_key=key(enforced_model="gpt-6-astra"))


async def test_bound_owner_not_replaced_when_paused(pool, async_client):
    assert await choose(owner_source_id=pool[0]) == pool[0]
    await async_client.patch(f"/api/claude-accounts/{pool[0]}", json={"isEnabled": False})
    assert await choose() == pool[1]
    with pytest.raises(ClaudePoolUnavailable) as error:
        await choose(owner_source_id=pool[0])
    assert error.value.code == "previous_response_owner_unavailable"


async def test_native_messages_reports_actual_mixed_exclusions_without_identities(pool, async_client):
    await async_client.patch(f"/api/claude-accounts/{pool[0]}", json={"isEnabled": False})
    async with SessionLocal() as session:
        session.add(
            ClaudeCooldown(
                source_id=pool[1],
                model="*",
                until=datetime.now(UTC).replace(tzinfo=None) + timedelta(minutes=2),
            )
        )
        await session.commit()
    response = await async_client.post(
        "/v1/messages",
        json={
            "model": "claude-opus-5",
            "max_tokens": 100,
            "messages": [{"role": "user", "content": "Hi"}],
        },
    )
    assert response.status_code == 503, response.text
    message = response.json()["error"]["message"]
    assert "cooldown: 1, paused: 1" in message
    assert "known recovery:" in message
    assert all(source_id not in response.text for source_id in pool)


async def test_routing_policy_does_not_override_owner_or_affinity(pool, async_client):
    for source_id, policy in zip(pool, ["preserve", "burn_first"], strict=True):
        response = await async_client.patch(f"/api/claude-accounts/{source_id}", json={"routingPolicy": policy})
        assert response.status_code == 200
    assert await choose(owner_source_id=pool[0]) == pool[0]
    assert await choose(preferred_source_id=pool[0]) == pool[0]


async def test_reasoning_policy_filters_priority_affinity_and_strict_owner(pool, async_client):
    restricted = await async_client.patch(
        f"/api/claude-accounts/{pool[0]}",
        json={
            "routingPolicy": "burn_first",
            "reasoningRestrictions": {"claude-opus-5": ["medium"]},
        },
    )
    assert restricted.status_code == 200, restricted.text
    assert await choose(reasoning_effort="medium") == pool[0]
    assert await choose(reasoning_effort="high", preferred_source_id=pool[0]) == pool[1]
    assert await choose(reasoning_effort="none", preferred_source_id=pool[0]) == pool[1]
    # Opus 5 advertises high by default; omission must not turn into medium.
    assert await choose(preferred_source_id=pool[0]) == pool[1]
    with pytest.raises(ClaudePoolUnavailable) as error:
        await choose(reasoning_effort="high", owner_source_id=pool[0])
    assert error.value.code == "previous_response_owner_unavailable"


async def test_missing_claude_catalog_retains_editable_reasoning_and_membership(pool, async_client, monkeypatch):
    configured = await async_client.patch(
        f"/api/claude-accounts/{pool[0]}",
        json={
            "reasoningRestrictions": {"claude-opus-5": ["high"]},
        },
    )
    assert configured.status_code == 200, configured.text
    original = [CatalogModel.model_validate(item) for item in configured.json()["state"]["catalog"]]
    monkeypatch.setattr(ClaudeClient, "catalog", AsyncMock(return_value=[]))
    refreshed = await async_client.post(f"/api/claude-accounts/{pool[0]}/refresh")
    assert refreshed.json()["state"]["reasoning_restrictions"] == {"claude-opus-5": ["high"]}
    with pytest.raises(ClaudePoolUnavailable):
        await choose(owner_source_id=pool[0], reasoning_effort="high")
    edited = await async_client.patch(
        f"/api/claude-accounts/{pool[0]}",
        json={
            "selections": [],
            "reasoningRestrictions": {"claude-opus-5": ["medium"]},
        },
    )
    assert edited.status_code == 200, edited.text
    selected = await async_client.patch(
        f"/api/claude-accounts/{pool[0]}",
        json={
            "selections": [{"model": "claude-opus-5"}],
        },
    )
    assert selected.status_code == 200, selected.text
    monkeypatch.setattr(ClaudeClient, "catalog", AsyncMock(return_value=original))
    await async_client.post(f"/api/claude-accounts/{pool[0]}/refresh")
    assert await choose(owner_source_id=pool[0], reasoning_effort="medium") == pool[0]
    with pytest.raises(ClaudePoolUnavailable):
        await choose(owner_source_id=pool[0], reasoning_effort="high")


@pytest.mark.parametrize("condition", ["reauth", "uncertain", "refresh", "backoff", "quota"])
async def test_unavailable_owner_cannot_cross_account(pool, condition):
    async with SessionLocal() as session:
        row = await session.get(ClaudeAccount, pool[0])
        assert row is not None
        if condition == "reauth":
            row.credential_status = "reauth_required"
        elif condition == "uncertain":
            row.credential_status = "uncertain"
        elif condition == "refresh":
            row.refresh_intent = "other-worker"
        elif condition == "backoff":
            row.retry_at = datetime.now(UTC).replace(tzinfo=None) + timedelta(minutes=5)
        else:
            state = AccountState.model_validate_json(row.state_json)
            state.usage = UsageSnapshot(
                seven_day_opus=QuotaWindow(utilization=100, resets_at=datetime.now(UTC) + timedelta(hours=1))
            )
            state.usage_updated_at = datetime.now(UTC)
            row.state_json = state.model_dump_json()
        await session.commit()
    assert await choose() == pool[1]
    with pytest.raises(ClaudePoolUnavailable):
        await choose(owner_source_id=pool[0])
    if condition == "quota":
        assert await choose(model="anthropic/claude-sonnet-5", owner_source_id=pool[0]) == pool[0]


async def test_empty_or_disabled_pool_is_explicit_error(pool, async_client):
    for source_id in pool:
        await async_client.patch(f"/api/claude-accounts/{source_id}", json={"isEnabled": False})
    with pytest.raises(ClaudePoolUnavailable) as error:
        await choose()
    assert error.value.code == "claude_pool_unavailable"


async def test_unknown_quota_distribution_and_stability(pool):
    chosen = set()
    for index in range(20):
        conversation = f"conversation-{index}"
        async with SessionLocal() as session:
            first = await select_account(session, MODEL, key(), conversation_id=conversation)
            second = await select_account(session, MODEL, key(), conversation_id=conversation)
            assert first.source_id == second.source_id
            chosen.add(first.source_id)
    assert chosen == set(pool)


async def test_single_account_targets_are_provider_scoped(pool, async_client):
    response = await async_client.put(
        "/api/settings", json={"routingStrategy": "single_account", "singleAccountId": "openai-only"}
    )
    assert response.status_code == 200
    with pytest.raises(ClaudePoolUnavailable, match="Select a Claude account"):
        await choose()
    response = await async_client.put("/api/settings", json={"claudeSingleAccountId": pool[1]})
    assert response.status_code == 200
    assert response.json()["singleAccountId"] == "openai-only"
    assert await choose(preferred_source_id=pool[0]) == pool[1]
    with pytest.raises(ClaudePoolUnavailable, match="conflicts"):
        await choose(owner_source_id=pool[0])
    with pytest.raises(ClaudePoolUnavailable):
        await choose(api_key=key(source_assignment_scope_enabled=True, assigned_source_ids=[pool[0]]))
    response = await async_client.put("/api/settings", json={"warmupModel": "auto"})
    assert response.json()["claudeSingleAccountId"] == pool[1]
    response = await async_client.put("/api/settings", json={"claudeSingleAccountId": None})
    assert response.json()["claudeSingleAccountId"] is None


async def test_round_robin_recency_and_affinity(pool, async_client):
    from app.modules.claude.session import NativeSessionBinding, record_admission

    response = await async_client.put("/api/settings", json={"routingStrategy": "round_robin"})
    assert response.status_code == 200
    first = await choose()
    await record_admission(first)
    second = await choose()
    assert second != first
    await NativeSessionBinding("anonymous", "conversation", MODEL, None).commit(first)
    assert await choose() == first
    with pytest.raises(ClaudePoolUnavailable):
        await choose(model="gpt-6-astra")


async def test_prepare_uses_provider_credentials_and_preserves_logical_history(pool):
    from app.modules.claude.dispatch import ClaudeDispatchPreparer
    from app.modules.claude.repository import ClaudeRepository

    logical: dict[str, JsonValue] = {
        "model": MODEL,
        "max_tokens": 100,
        "system": "Caller instructions",
        "messages": [{"role": "user", "content": "Hello"}],
    }
    async with SessionLocal() as session:
        prepared = await ClaudeDispatchPreparer(ClaudeRepository(session)).prepare(
            logical,
            key(),
            conversation_id="thread",
            incoming_headers={"Authorization": "Bearer caller-secret"},
            endpoint="messages",
            translated=True,
        )
        assert prepared.url == "https://api.anthropic.com/v1/messages?beta=true"
        assert prepared.body["model"] == "claude-opus-5"
        assert prepared.headers["authorization"] in {"Bearer access-account-a", "Bearer access-account-b"}
        assert at(prepared.body, "messages", 1) == {
            "role": "system",
            "content": [
                {"type": "text", "text": "Caller instructions", "cache_control": {"type": "ephemeral", "ttl": "1h"}}
            ],
        }
        assert "access-secret" not in repr(prepared)
        assert "Caller instructions" not in repr(prepared)
    assert logical["model"] == MODEL


async def test_prepare_native_billing_first_preserves_cache_layout(pool):
    from app.modules.claude.dispatch import ClaudeDispatchPreparer
    from app.modules.claude.repository import ClaudeRepository
    from app.modules.claude.version import ClaudeVersionService

    logical: dict[str, JsonValue] = {
        "model": MODEL,
        "max_tokens": 100,
        "system": [
            {"type": "text", "text": "x-anthropic-billing-header: cch=volatile; entrypoint=teammate"},
            {"type": "text", "text": "Native prompt", "cache_control": {"type": "ephemeral"}},
        ],
        "messages": [{"role": "user", "content": "Hello"}],
    }
    async with SessionLocal() as session:
        version = (await ClaudeVersionService(session).snapshot()).version
        prepared = await ClaudeDispatchPreparer(ClaudeRepository(session)).prepare(
            logical,
            key(),
            conversation_id="native-billing-first",
            ingress_body=json.dumps({**logical, "model": MODEL.removeprefix("anthropic/")}, indent=2).encode(),
            incoming_headers={
                "user-agent": f"claude-cli/{version} (external, cli)",
                "x-app": "cli",
                "x-stainless-lang": "js",
                "anthropic-beta": "oauth-2025-04-20",
            },
            endpoint="messages",
            translated=False,
        )
        assert prepared.body["system"] == logical["system"]
        assert prepared.body["messages"] == logical["messages"]
        assert "mid-conversation-system" not in prepared.headers["anthropic-beta"]
    assert len(array(logical["messages"])) == 1


@pytest.mark.parametrize("endpoint,translated", [("messages", True), ("messages", False), ("count_tokens", False)])
async def test_prepare_unforces_tool_choice_for_claude_5_5(pool, async_client, monkeypatch, endpoint, translated):
    from app.modules.claude.dispatch import ClaudeDispatchPreparer
    from app.modules.claude.repository import ClaudeRepository

    monkeypatch.setattr(
        ClaudeClient,
        "catalog",
        AsyncMock(return_value=[CatalogModel(id="claude-opus-5-5", display_name="Opus", capabilities=ADAPTIVE_XHIGH)]),
    )
    for source_id in pool:
        await async_client.post(f"/api/claude-accounts/{source_id}/refresh")
        await async_client.patch(
            f"/api/claude-accounts/{source_id}", json={"selections": [{"model": "claude-opus-5-5"}]}
        )
    logical: dict[str, JsonValue] = {
        "model": "anthropic/claude-opus-5-5",
        "tools": [{"name": "lookup", "input_schema": {"type": "object"}}],
        "tool_choice": {"type": "tool", "name": "lookup", "disable_parallel_tool_use": True},
        "thinking": {"type": "adaptive"},
        "messages": [{"role": "user", "content": "Hello"}],
    }
    if endpoint == "messages":
        logical["max_tokens"] = 100
    async with SessionLocal() as session:
        prepared = await ClaudeDispatchPreparer(ClaudeRepository(session)).prepare(
            logical,
            key(),
            conversation_id=f"unforced-{endpoint}-{translated}",
            incoming_headers={},
            endpoint=endpoint,
            translated=translated,
        )
    assert prepared.body["tool_choice"] == {"type": "auto", "disable_parallel_tool_use": True}
    assert prepared.body["thinking"] == {"type": "adaptive"}
    assert "tool_choice_auto" in prepared.transformations
    assert at(logical, "tool_choice", "type") == "tool"


async def test_prepare_keeps_forced_tool_choice_where_supported(pool):
    from app.modules.claude.dispatch import ClaudeDispatchPreparer
    from app.modules.claude.repository import ClaudeRepository

    choice: dict[str, JsonValue] = {"type": "tool", "name": "lookup"}
    logical: dict[str, JsonValue] = {
        "model": MODEL,
        "max_tokens": 100,
        "tools": [{"name": "lookup", "input_schema": {"type": "object"}}],
        "tool_choice": choice,
        "messages": [{"role": "user", "content": "Hello"}],
    }
    async with SessionLocal() as session:
        prepared = await ClaudeDispatchPreparer(ClaudeRepository(session)).prepare(
            logical, key(), conversation_id="forced", incoming_headers={}, endpoint="messages", translated=True
        )
    assert prepared.body["tool_choice"] == choice
    assert "tool_choice_auto" not in prepared.transformations


async def test_prepare_rechecks_pause_after_credential_refresh(pool):
    from app.modules.claude.dispatch import ClaudeDispatchPreparer
    from app.modules.claude.repository import ClaudeRepository
    from app.modules.claude.schemas import Credentials

    async with SessionLocal() as session:
        row = await session.get(ClaudeAccount, pool[0])
        assert row is not None
        from app.core.crypto import TokenEncryptor
        from app.modules.claude.credentials import decrypt_credentials, encrypt_credentials

        credentials = decrypt_credentials(row.credentials_encrypted, TokenEncryptor())
        expired = credentials.model_copy(update={"expires_at": datetime.now(UTC) - timedelta(minutes=1)})
        row.credentials_encrypted = encrypt_credentials(expired, TokenEncryptor())
        row.expires_at = expired.expires_at.replace(tzinfo=None)
        await session.commit()

    async def rotate(_credentials):
        async with SessionLocal() as session:
            row = await session.get(ClaudeAccount, pool[0])
            assert row is not None
            row.source.is_enabled = False
            await session.commit()
        return Credentials(
            access_token="rotated",
            refresh_token="rotated-refresh",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            scopes=["user:inference"],
        )

    client = ClaudeClient()
    client.refresh = AsyncMock(side_effect=rotate)
    async with SessionLocal() as session:
        with pytest.raises(ClaudePoolUnavailable):
            await ClaudeDispatchPreparer(ClaudeRepository(session), client).prepare(
                {"model": MODEL, "max_tokens": 100, "messages": [{"role": "user", "content": "Hello"}]},
                key(),
                conversation_id="thread",
                incoming_headers={},
                endpoint="messages",
                translated=True,
                owner_source_id=pool[0],
            )
    client.refresh.assert_awaited_once()


async def test_invalid_payload_rejected_before_token_refresh(pool):
    from app.modules.claude.credentials import ClaudeError
    from app.modules.claude.dispatch import ClaudeDispatchPreparer
    from app.modules.claude.repository import ClaudeRepository

    async with SessionLocal() as session:
        preparer = ClaudeDispatchPreparer(ClaudeRepository(session))
        preparer.auth.snapshot = AsyncMock()
        with pytest.raises(ClaudeError):
            await preparer.prepare(
                {"model": MODEL, "max_tokens": 100, "messages": []},
                key(),
                conversation_id="thread",
                incoming_headers={},
                endpoint="messages",
                translated=True,
            )
        preparer.auth.snapshot.assert_not_awaited()
