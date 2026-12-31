from __future__ import annotations

import asyncio
import json
import time
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from sqlalchemy import select
from starlette.requests import Request

from app.core.auth import dependencies as auth_dependencies
from app.core.auth.dashboard_access import guest_principal
from app.core.config.settings import get_settings
from app.core.openai.compaction import decode_codex_lb_compaction_summary
from app.core.openai.exceptions import ClientPayloadError
from app.db.models import ModelSource, RequestLog
from app.db.session import SessionLocal
from app.dependencies import get_proxy_service_for_app
from app.modules.model_sources import pooled_accounts as routing
from app.modules.model_sources.continuation import SourceContinuation
from app.modules.openrouter.client import OpenRouterClient, OpenRouterError
from app.modules.openrouter.schemas import CatalogResponse, CreditInfo, KeyInfo
from app.modules.proxy.replay_store import ReplayScope, continuation_store
from tests.integration.model_source_helpers import (
    _enable_api_key_auth,
    completed_responses_sse,
    stub_source_upstreams,
)

pytestmark = pytest.mark.integration


async def test_reasoning_policy_filters_source_priority_and_reports_denial(async_client, provider):
    from app.core.clients.proxy import ProxyResponseError
    from app.modules.model_sources.selection import select_responses_model_source

    ids = []
    for name, policy, levels in (("First", "burn_first", ["medium"]), ("Second", "normal", ["high"])):
        created = await async_client.post("/api/openrouter-accounts", json={"name": name, "apiKey": "secret-test"})
        source_id = created.json()["id"]
        ids.append(source_id)
        updated = await async_client.patch(
            f"/api/openrouter-accounts/{source_id}",
            json={
                "allModels": True,
                "routingPolicy": policy,
                "reasoningRestrictions": {"vendor/test": levels},
            },
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["state"]["selections"] == []
    model = "openrouter/vendor/test"
    assert (await select_responses_model_source(model, None, reasoning_effort="medium"))[0].id == ids[0]
    assert (await select_responses_model_source(model, None, reasoning_effort="high"))[0].id == ids[1]
    assert (await select_responses_model_source(model, None))[0].id == ids[1]
    with pytest.raises(ProxyResponseError) as error:
        await select_responses_model_source(model, None, reasoning_effort="none")
    assert error.value.payload["error"]["code"] == "reasoning_effort_not_allowed"
    response = await async_client.post(
        "/v1/responses", json={"model": model, "input": "hi", "reasoning": {"effort": "none"}}
    )
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "reasoning_effort_not_allowed"
    response = await async_client.post(
        "/v1/chat/completions",
        json={
            "model": model,
            "messages": [{"role": "user", "content": "Hi"}],
            "reasoning_effort": "none",
        },
    )
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "reasoning_effort_not_allowed"
    response = await async_client.post(
        "/v1/responses/compact",
        json={
            "model": model,
            "input": [],
            "reasoning": {"effort": "none"},
        },
    )
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "reasoning_effort_not_allowed"


async def test_websocket_reasoning_rejection_finishes_each_turn(async_client, provider):
    created = await async_client.post("/api/openrouter-accounts", json={"name": "WS", "apiKey": "secret-test"})
    await async_client.patch(
        f"/api/openrouter-accounts/{created.json()['id']}",
        json={
            "allModels": True,
            "reasoningRestrictions": {"vendor/test": ["high"]},
        },
    )
    path = "/backend-api/codex/responses"
    incoming, outgoing = asyncio.Queue(), asyncio.Queue()
    scope = {
        "type": "websocket",
        "asgi": {"version": "3.0"},
        "scheme": "ws",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"user-agent", b"codex_cli_rs/0.157.0")],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
        "subprotocols": [],
    }
    task = asyncio.create_task(async_client._transport.app(scope, incoming.get, outgoing.put))
    try:
        await incoming.put({"type": "websocket.connect"})
        assert (await asyncio.wait_for(outgoing.get(), 5))["type"] == "websocket.accept"
        for _ in range(2):
            await incoming.put(
                {
                    "type": "websocket.receive",
                    "text": json.dumps(
                        {
                            "type": "response.create",
                            "model": "openrouter/vendor/test",
                            "input": "Hi",
                            "reasoning": {"effort": "none"},
                        }
                    ),
                }
            )
            event = json.loads((await asyncio.wait_for(outgoing.get(), 5))["text"])
            assert event["type"] == "error"
            assert event["status"] == 400
            assert event["error"]["code"] == "reasoning_effort_not_allowed"
    finally:
        await incoming.put({"type": "websocket.disconnect", "code": 1000})
        try:
            await asyncio.wait_for(task, 5)
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def test_all_mode_retains_curated_choices_and_applies_priority_after_cooldown(async_client, provider):
    from datetime import timedelta

    from app.core.utils.time import utcnow
    from app.db.models import SourceCooldown

    ids = []
    for name in ("First", "Second", "Reserve"):
        created = await async_client.post("/api/openrouter-accounts", json={"name": name, "apiKey": "secret-test"})
        assert created.status_code == 200, created.text
        assert created.json()["state"]["all_models"] is False
        assert created.json()["routingPolicy"] == "normal"
        ids.append(created.json()["id"])
    for source_id, policy in zip(ids, ("burn_first", "normal", "preserve"), strict=True):
        updated = await async_client.patch(
            f"/api/openrouter-accounts/{source_id}", json={"allModels": True, "routingPolicy": policy}
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["state"]["selections"] == []
    async with SessionLocal() as session:
        sources = list(await session.scalars(select(ModelSource).where(ModelSource.id.in_(ids))))
        # Real capacity: the routed provider's limit, below the model's nominal context.
        assert all(source.models[0].context_window == 500_000 for source in sources)
        assert all(source.models[0].max_output_tokens == 32_000 for source in sources)
        assert (await routing.select_available(session, sources, "openrouter/vendor/test")).id == ids[0]
        session.add(
            SourceCooldown(source_id=ids[0], model="openrouter/vendor/test", until=utcnow() + timedelta(minutes=1))
        )
        await session.commit()
        assert (await routing.select_available(session, sources, "openrouter/vendor/test")).id == ids[1]
        assert (
            await routing.select_available(session, sources, "openrouter/vendor/test", excluded={ids[1]})
        ).id == ids[2]
    capped = [{"model": "vendor/test", "contextWindow": 100000}]
    rejected = await async_client.patch(f"/api/openrouter-accounts/{ids[0]}", json={"selections": capped})
    assert rejected.status_code == 422
    selected = [{"model": "vendor/test"}]
    await async_client.patch(f"/api/openrouter-accounts/{ids[0]}", json={"selections": selected})
    off = await async_client.patch(f"/api/openrouter-accounts/{ids[0]}", json={"allModels": False})
    assert off.json()["state"]["selections"] == selected
    refreshed = await async_client.post(f"/api/openrouter-accounts/{ids[0]}/refresh")
    assert refreshed.json()["state"]["all_models"] is False
    assert refreshed.json()["routingPolicy"] == "burn_first"


@pytest.fixture
def provider(monkeypatch):
    catalog = CatalogResponse.model_validate(
        {
            "data": [
                {
                    "id": "vendor/test",
                    "name": "Test model",
                    "context_length": 1_000_000,
                    "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text"]},
                    "pricing": {"prompt": "0.000001", "completion": "0.000002"},
                    "top_provider": {"context_length": 500_000, "max_completion_tokens": 32000},
                    "supported_parameters": ["tools", "reasoning"],
                    "reasoning": {"mandatory": True, "supported_efforts": None, "default_effort": "high"},
                }
            ]
        }
    )

    async def key_info(self, key):
        if key == "invalid":
            raise OpenRouterError("OpenRouter /key returned HTTP 401")
        return KeyInfo(usage=1, usage_daily=1, usage_weekly=1, usage_monthly=1, is_free_tier=False)

    async def models(self, key):
        return catalog

    monkeypatch.setattr(OpenRouterClient, "key_info", key_info)
    monkeypatch.setattr(OpenRouterClient, "catalog", models)
    return catalog


@pytest.mark.parametrize(
    ("path", "parallel", "status"),
    [
        *(("/v1/responses", True, status) for status in (400, 403, 404)),
        ("/v1/responses", False, 400),
        ("/backend-api/codex/responses", True, 400),
    ],
)
async def test_websocket_parameter_rejection_is_terminal(async_client, provider, path, parallel, status):
    calls = []

    async def upstream(request):
        body = await request.json()
        calls.append(body)
        assert "parallel_tool_calls" not in body
        assert body["provider"] == {"sort": "price", "require_parameters": True}
        return web.json_response({"error": {"code": status, "message": "No endpoints found"}}, status=status)

    async with stub_source_upstreams() as start:
        url = await start(upstream)
        created = await async_client.post("/api/openrouter-accounts", json={"name": "WS", "apiKey": "secret-test"})
        account_id = created.json()["id"]
        await async_client.patch(
            f"/api/openrouter-accounts/{account_id}", json={"selections": [{"model": "vendor/test"}]}
        )
        async with SessionLocal() as session:
            source = await session.get(ModelSource, account_id)
            source.base_url = url
            await session.commit()
        incoming, outgoing = asyncio.Queue(), asyncio.Queue()
        scope = {
            "type": "websocket",
            "asgi": {"version": "3.0"},
            "scheme": "ws",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [(b"user-agent", b"codex_cli_rs/0.157.0")],
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
            "subprotocols": [],
        }
        task = asyncio.create_task(async_client._transport.app(scope, incoming.get, outgoing.put))
        try:
            await incoming.put({"type": "websocket.connect"})
            assert (await asyncio.wait_for(outgoing.get(), 5))["type"] == "websocket.accept"
            # Two rejected turns prove the bridge finishes each turn without wedging the connection.
            for _ in range(2):
                await incoming.put(
                    {
                        "type": "websocket.receive",
                        "text": json.dumps(
                            {
                                "type": "response.create",
                                "model": "openrouter/vendor/test",
                                "input": "Hello",
                                "parallel_tool_calls": parallel,
                            }
                        ),
                    }
                )
                message = await asyncio.wait_for(outgoing.get(), 5)
                assert message["type"] == "websocket.send"
                event = json.loads(message["text"])
                assert event["type"] == "error"
                assert event["status"] == (status if parallel else 400)
                # Mirrors Codex's WrappedWebsocketError string field contract.
                assert event["error"]["code"] == (str(status) if parallel else "unsupported_parameter")
                assert isinstance(event["error"]["message"], str)
                assert event["error"]["type"] == "invalid_request_error"
                if parallel:
                    assert event["error"]["message"] == "No endpoints found"
            assert len(calls) == (2 if parallel else 0)
        finally:
            await incoming.put({"type": "websocket.disconnect", "code": 1000})
            try:
                await asyncio.wait_for(task, 5)
            finally:
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)


async def test_websocket_turn_ends_with_the_providers_mid_stream_error(async_client, provider):
    """Codex waits for its idle timeout on an ``error`` event it does not recognize, so the turn must fail."""
    bodies = []

    async def upstream(request):
        bodies.append(await request.json())
        return web.Response(
            body=b'data: {"type":"response.created","response":{"id":"resp_1"}}\n\n'
            b'{"error":{"code":502,"message":"Provider overloaded"}}\n\n',
            content_type="text/event-stream",
        )

    async with stub_source_upstreams() as start:
        url = await start(upstream)
        created = await async_client.post("/api/openrouter-accounts", json={"name": "WS", "apiKey": "secret-test"})
        account_id = created.json()["id"]
        await async_client.patch(
            f"/api/openrouter-accounts/{account_id}", json={"selections": [{"model": "vendor/test"}]}
        )
        async with SessionLocal() as session:
            source = await session.get(ModelSource, account_id)
            source.base_url = url
            await session.commit()
        incoming, outgoing = asyncio.Queue(), asyncio.Queue()
        path = "/backend-api/codex/responses"
        scope = {
            "type": "websocket",
            "asgi": {"version": "3.0"},
            "scheme": "ws",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [(b"user-agent", b"codex_cli_rs/0.179.0"), (b"originator", b"codex_cli_rs")],
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
            "subprotocols": [],
        }
        task = asyncio.create_task(async_client._transport.app(scope, incoming.get, outgoing.put))
        try:
            await incoming.put({"type": "websocket.connect"})
            assert (await asyncio.wait_for(outgoing.get(), 5))["type"] == "websocket.accept"
            task_input = {
                "type": "function_call_output",
                "id": "fc_task",
                "name": "create_thread",
                "namespace": "codex",
                "output": "Delegated task",
            }
            await incoming.put(
                {
                    "type": "websocket.receive",
                    "text": json.dumps(
                        {"type": "response.create", "model": "openrouter/vendor/test", "input": [task_input]}
                    ),
                }
            )
            event = {"type": ""}
            while event["type"] not in ("error", "response.failed", "response.completed"):
                message = await asyncio.wait_for(outgoing.get(), 5)
                assert message["type"] == "websocket.send", message
                event = json.loads(message["text"])
            assert event["type"] == "response.failed"
            assert event["response"]["error"]["message"] == "Provider overloaded"
            assert bodies[0]["input"] == [
                {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Delegated task"}]}
            ]
        finally:
            await incoming.put({"type": "websocket.disconnect", "code": 1000})
            await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 5)


async def test_account_lifecycle_selection_and_disappearance(async_client, provider):
    created = await async_client.post("/api/openrouter-accounts", json={"name": "Native", "apiKey": "secret-test"})
    assert created.status_code == 200, created.text
    account = created.json()
    assert "secret-test" not in created.text
    assert account["state"]["selections"] == []
    assert account["state"]["credits"] is None
    account_id = account["id"]
    selected = await async_client.patch(
        f"/api/openrouter-accounts/{account_id}",
        json={
            "selections": [{"model": "vendor/test"}],
            "reasoningRestrictions": {"vendor/test": ["high"]},
        },
    )
    assert selected.status_code == 200, selected.text
    assert selected.json()["state"]["selections"][0] == {"model": "vendor/test"}
    original_catalog = provider.data
    provider.data = []
    refreshed = await async_client.post(f"/api/openrouter-accounts/{account_id}/refresh")
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["state"]["selections"][0]["model"] == "vendor/test"
    assert refreshed.json()["state"]["reasoning_restrictions"] == {"vendor/test": ["high"]}
    listed = (await async_client.get("/v1/models")).json()["data"]
    assert "openrouter/vendor/test" not in {item["id"] for item in listed}
    denied = await async_client.post("/v1/responses", json={"model": "openrouter/vendor/test", "input": "Hi"})
    assert denied.status_code == 400, denied.text
    assert denied.json()["error"]["code"] == "model_source_disabled"
    # An atomic dialog save can deselect a missing model and still edit its
    # retained reasoning policy. It remains configurable after that save.
    edited = await async_client.patch(
        f"/api/openrouter-accounts/{account_id}",
        json={
            "selections": [],
            "reasoningRestrictions": {"vendor/test": ["medium"]},
        },
    )
    assert edited.status_code == 200, edited.text
    restored_selection = await async_client.patch(
        f"/api/openrouter-accounts/{account_id}",
        json={
            "selections": [{"model": "vendor/test"}],
        },
    )
    assert restored_selection.status_code == 200, restored_selection.text
    provider.data = original_catalog
    restored = await async_client.post(f"/api/openrouter-accounts/{account_id}/refresh")
    assert restored.json()["state"]["reasoning_restrictions"] == {"vendor/test": ["medium"]}
    listed = (await async_client.get("/v1/models")).json()["data"]
    assert "openrouter/vendor/test" in {item["id"] for item in listed}
    deleted = await async_client.delete(f"/api/openrouter-accounts/{account_id}")
    assert deleted.status_code == 204
    assert (await async_client.get("/api/openrouter-accounts")).json() == {"accounts": []}


async def test_invalid_credentials_do_not_create_account(async_client, provider):
    result = await async_client.post("/api/openrouter-accounts", json={"name": "Invalid", "apiKey": "invalid"})
    assert result.status_code == 400
    assert (await async_client.get("/api/openrouter-accounts")).json() == {"accounts": []}


async def test_credit_monitoring_uses_separate_key_and_retains_stale_snapshot(async_client, provider, monkeypatch):
    async def credits(self, key):
        assert key == "management-secret"
        return CreditInfo(total_credits=100, total_usage=30)

    monkeypatch.setattr(OpenRouterClient, "credits", credits)
    created = await async_client.post(
        "/api/openrouter-accounts",
        json={
            "name": "Monitored",
            "apiKey": "inference-secret",
            "managementKey": "management-secret",
        },
    )
    assert created.status_code == 200, created.text
    assert "secret" not in created.text
    assert created.json()["state"]["credits"] == {"total_credits": 100, "total_usage": 30}
    # Observation times carry UTC so browsers outside UTC display them correctly.
    assert all(
        created.json()["state"][key].endswith("Z")
        for key in ("catalog_updated_at", "key_updated_at", "credits_updated_at")
    )
    account_id = created.json()["id"]

    async def failed(self, key):
        raise OpenRouterError("OpenRouter /credits could not be reached")

    monkeypatch.setattr(OpenRouterClient, "credits", failed)
    refreshed = await async_client.post(f"/api/openrouter-accounts/{account_id}/refresh")
    assert refreshed.json()["state"]["credits"] == created.json()["state"]["credits"]
    assert refreshed.json()["state"]["credits_error"]


async def test_failed_catalog_refresh_retains_selection(async_client, provider, monkeypatch):
    created = await async_client.post("/api/openrouter-accounts", json={"name": "Native", "apiKey": "secret-test"})
    account_id = created.json()["id"]
    await async_client.patch(f"/api/openrouter-accounts/{account_id}", json={"selections": [{"model": "vendor/test"}]})

    async def unavailable(self, key):
        raise OpenRouterError("OpenRouter /models/user could not be reached")

    monkeypatch.setattr(OpenRouterClient, "catalog", unavailable)
    result = await async_client.post(f"/api/openrouter-accounts/{account_id}/refresh")
    assert result.status_code == 200
    state = result.json()["state"]
    assert state["catalog_error"]
    assert state["catalog"][0]["id"] == "vendor/test"
    assert state["selections"][0]["model"] == "vendor/test"


@pytest.mark.parametrize("status", [401, 402, 429, 403, 503])
@pytest.mark.parametrize("scoped", [False, True])
async def test_explicit_rejection_fails_over_before_delivery(async_client, provider, status, scoped):
    calls = []

    async def limited(request):
        calls.append("limited")
        return web.json_response(
            {"error": {"message": "Rate limited", "type": "rate_limit_error"}},
            status=status,
            headers={"Retry-After": "120"},
        )

    async def success(request):
        calls.append("success")
        body = await request.json()
        assert body["model"] == "vendor/test"
        assert body["store"] is False
        assert body["provider"] == {"sort": "price", "require_parameters": True}
        return web.json_response(
            {
                "id": "resp_success",
                "object": "response",
                "status": "completed",
                "output": [],
                "usage": {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12, "cost": 0.001},
            }
        )

    async with stub_source_upstreams() as start:
        source_ids = []
        for name, handler in (("A", limited), ("B", success)):
            created = await async_client.post("/api/openrouter-accounts", json={"name": name, "apiKey": "secret-test"})
            account_id = created.json()["id"]
            source_ids.append(account_id)
            await async_client.patch(
                f"/api/openrouter-accounts/{account_id}", json={"selections": [{"model": "vendor/test"}]}
            )
            url = await start(handler)
            async with SessionLocal() as session:
                source = await session.get(ModelSource, account_id)
                assert source is not None
                source.base_url = url
                await session.commit()
        routing._rotation.clear()
        headers = {}
        if scoped:
            await _enable_api_key_auth(async_client)
            key = await async_client.post(
                "/api/api-keys/", json={"name": "Scoped", "assignedSourceIds": [source_ids[0]]}
            )
            assert key.status_code == 200, key.text
            headers = {"Authorization": f"Bearer {key.json()['key']}"}
        result = await async_client.post(
            "/v1/responses",
            json={"model": "openrouter/vendor/test", "input": "Hi", "stream": False},
            headers=headers,
        )
        if scoped or status in (403, 503):
            assert result.status_code >= 400, result.text
            assert calls == ["limited"]
            return
        assert result.status_code == 200, result.text
        assert calls == ["limited", "success"]
        result = await async_client.post(
            "/v1/responses", json={"model": "openrouter/vendor/test", "input": "Again", "stream": False}
        )
        assert result.status_code == 200, result.text
        assert calls == ["limited", "success", "success"]
        async with SessionLocal() as session:
            costs = list(
                await session.scalars(select(RequestLog.cost_usd).where(RequestLog.model_source_id == source_ids[1]))
            )
            assert costs == [pytest.approx(0.001), pytest.approx(0.001)]


async def test_reasoning_policy_prevents_ineligible_account_failover(async_client, provider):
    calls = []

    async def limited(request):
        calls.append("limited")
        return web.json_response({"error": {"message": "Rate limited"}}, status=429, headers={"Retry-After": "120"})

    async def unexpected(request):
        calls.append("ineligible")
        return web.json_response({"error": {"message": "Must not dispatch"}}, status=500)

    async with stub_source_upstreams() as start:
        for name, effort, handler in (("A", "high", limited), ("B", "medium", unexpected)):
            created = await async_client.post("/api/openrouter-accounts", json={"name": name, "apiKey": "secret-test"})
            source_id = created.json()["id"]
            response = await async_client.patch(
                f"/api/openrouter-accounts/{source_id}",
                json={
                    "selections": [{"model": "vendor/test"}],
                    "reasoningRestrictions": {"vendor/test": [effort]},
                },
            )
            assert response.status_code == 200, response.text
            url = await start(handler)
            async with SessionLocal() as session:
                source = await session.get(ModelSource, source_id)
                source.base_url = url
                await session.commit()
        result = await async_client.post(
            "/v1/responses",
            json={
                "model": "openrouter/vendor/test",
                "input": "Hi",
                "reasoning": {"effort": "high"},
            },
        )
        assert result.status_code == 429, result.text
        assert result.headers["retry-after"] == "120"
        assert calls == ["limited"]
        assert "Routing exclusions (rate_limit: 1)" in result.json()["error"]["message"]
        assert source_id not in result.text


async def test_read_only_account_mutations_denied(async_client, provider, monkeypatch):
    app = async_client._transport.app
    original = auth_dependencies.validate_dashboard_session
    principal = guest_principal()
    monkeypatch.setattr(auth_dependencies, "validate_dashboard_session", AsyncMock(return_value=principal))
    monkeypatch.setitem(app.dependency_overrides, original, lambda: principal)
    result = await async_client.post("/api/openrouter-accounts", json={"name": "Denied", "apiKey": "secret-test"})
    assert result.status_code == 403
    assert result.json()["error"]["code"] == "read_only_access"


async def test_source_history_can_switch_to_native_without_pinning_source_account(async_client):
    headers = {"user-agent": "codex_cli_rs/0.154.0", "session_id": "switch-session"}
    request = Request({"type": "http", "headers": [(key.encode(), value.encode()) for key, value in headers.items()]})
    continuation = SourceContinuation(request, None, "src_old_provider")
    await continuation.expand({"model": "openrouter/vendor/test", "input": [{"role": "user", "content": "Original"}]})
    await continuation.remember(
        {
            "id": "resp_source_switch",
            "status": "completed",
            "output": [
                {
                    "type": "message",
                    "id": "msg_source",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "Answer"}],
                },
            ],
        }
    )
    service = get_proxy_service_for_app(async_client._transport.app)
    prepared = await service._prepare_websocket_response_create_request(
        {
            "type": "response.create",
            "model": "gpt-5.4",
            "input": "Continue",
            "previous_response_id": "resp_source_switch",
        },
        headers=headers,
        codex_session_affinity=True,
        openai_cache_affinity=True,
        sticky_threads_enabled=False,
        openai_cache_affinity_max_age_seconds=300,
        api_key=None,
    )
    assert prepared.request_state.preferred_account_id != "src_old_provider"
    assert prepared.request_state.replay_required_account_id != "src_old_provider"
    assert prepared.request_state.request_text is not None
    payload = json.loads(prepared.request_state.request_text)
    assert not payload.get("previous_response_id")
    assert len(payload["input"]) == 3
    assert "Original" in json.dumps(payload["input"])


async def test_missing_source_history_never_dispatches_incomplete_input(async_client):
    request = Request({"type": "http", "headers": [(b"session_id", b"missing-session")]})
    continuation = SourceContinuation(request, None, "src_provider")
    with pytest.raises(ClientPayloadError, match="resend complete history"):
        await continuation.expand(
            {"model": "openrouter/vendor/test", "previous_response_id": "resp_expired", "input": "Continue"}
        )


async def test_source_turn_supersedes_the_history_it_continued_from(async_client):
    request = Request({"type": "http", "headers": [(b"session_id", b"superseding-session")]})
    message = {"type": "message", "id": "msg_source", "role": "assistant", "content": []}
    first = SourceContinuation(request, None, "src_provider")
    await first.expand({"model": "openrouter/vendor/test", "input": [{"role": "user", "content": "Original"}]})
    await first.remember({"id": "resp_first", "status": "completed", "output": [message]})
    second = SourceContinuation(request, None, "src_provider")
    await second.expand({"model": "openrouter/vendor/test", "previous_response_id": "resp_first", "input": "More"})
    await second.remember({"id": "resp_second", "status": "completed", "output": [message]})
    # A client may discard an incomplete turn and continue from the response before it.
    third = SourceContinuation(request, None, "src_provider", retain_incomplete=True)
    await third.expand({"model": "openrouter/vendor/test", "previous_response_id": "resp_second", "input": "Cut"})
    await third.remember({"id": "resp_third", "status": "incomplete", "output": [message]})

    store = second.store
    remaining = {
        response_id: store._path(second.scope, response_id).stat().st_mtime + store.ttl_seconds - time.time()
        for response_id in ("resp_first", "resp_second", "resp_third")
    }
    assert remaining["resp_first"] == pytest.approx(3600, abs=60)
    assert remaining["resp_second"] == pytest.approx(24 * 3600, abs=60)
    assert remaining["resp_third"] == pytest.approx(24 * 3600, abs=60)
    # A retry of the second turn can still continue from the first.
    assert await store.load(second.scope, "resp_first") is not None


@pytest.mark.parametrize("path", ["/v1/responses", "/backend-api/codex/responses"])
@pytest.mark.parametrize("custom", [False, True])
@pytest.mark.parametrize("reconnect", [False, True])
async def test_websocket_source_tool_continuation(async_client, provider, path, custom, reconnect):
    requests = []
    namespace = "mcp__codex_apps__codex_document_control"
    name = "execute_document_command"

    async def upstream(request):
        body = await request.json()
        requests.append(body)
        alias = body["tools"][0]["name"]
        assert len(alias) <= 64
        assert alias != name
        response_id = f"resp_tool_{len(requests)}"
        output = (
            [{"type": "function_call", "id": "fc_test", "call_id": "call_test", "name": alias, "arguments": "{}"}]
            if len(requests) == 1
            else []
        )
        if custom and output:
            output = [
                {
                    "type": "custom_tool_call",
                    "id": "ct_test",
                    "call_id": "call_test",
                    "name": alias,
                    "input": "lookup test",
                }
            ]
        event = {
            "type": "response.completed",
            "response": {
                "id": response_id,
                "object": "response",
                "status": "completed",
                "output": output,
                "usage": {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12, "cost": 0.001},
            },
        }
        delta = {"type": "response.output_text.delta", "delta": "hello"}
        return web.Response(
            text=f"data: {json.dumps(delta)}\n\ndata: {json.dumps(event)}\n\n", content_type="text/event-stream"
        )

    async with stub_source_upstreams() as start:
        url = await start(upstream)
        created = await async_client.post("/api/openrouter-accounts", json={"name": "WS", "apiKey": "secret-test"})
        account_id = created.json()["id"]
        await async_client.patch(
            f"/api/openrouter-accounts/{account_id}", json={"selections": [{"model": "vendor/test"}]}
        )
        async with SessionLocal() as session:
            source = await session.get(ModelSource, account_id)
            assert source is not None
            source.base_url = url
            await session.commit()

        incoming = asyncio.Queue()
        outgoing = asyncio.Queue()
        scope = {
            "type": "websocket",
            "asgi": {"version": "3.0"},
            "scheme": "ws",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [(b"user-agent", b"codex_cli_rs/0.154.0"), (b"session_id", b"test-openrouter-session")],
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
            "subprotocols": [],
        }
        app = async_client._transport.app
        task = asyncio.create_task(app(scope, incoming.get, outgoing.put))
        try:
            await incoming.put({"type": "websocket.connect"})
            accepted = await asyncio.wait_for(outgoing.get(), 5)
            assert accepted["type"] == "websocket.accept", accepted
            for turn in range(2):
                if turn and reconnect:
                    await incoming.put({"type": "websocket.disconnect", "code": 1000})
                    await asyncio.wait_for(task, 5)
                    incoming = asyncio.Queue()
                    outgoing = asyncio.Queue()
                    task = asyncio.create_task(app(dict(scope), incoming.get, outgoing.put))
                    await incoming.put({"type": "websocket.connect"})
                    accepted = await asyncio.wait_for(outgoing.get(), 5)
                    assert accepted["type"] == "websocket.accept", accepted
                payload = {"type": "response.create", "model": "openrouter/vendor/test", "input": "Hello"}
                payload["tools"] = [
                    {
                        "type": "namespace",
                        "name": namespace,
                        "tools": [
                            {"type": "custom", "name": name, "format": {"type": "text"}}
                            if custom
                            else {"type": "function", "name": name, "parameters": {"type": "object", "properties": {}}},
                        ],
                    }
                ]
                if turn:
                    payload.update(
                        previous_response_id="resp_tool_1",
                        input=[
                            {
                                "type": "custom_tool_call_output" if custom else "function_call_output",
                                "call_id": "call_test",
                                "output": "result",
                            }
                        ],
                    )
                await incoming.put({"type": "websocket.receive", "text": json.dumps(payload)})
                while True:
                    message = await asyncio.wait_for(outgoing.get(), 10)
                    assert message["type"] == "websocket.send", message
                    event = json.loads(message["text"])
                    assert event["type"] not in ("error", "response.failed"), event
                    if event["type"] == "response.completed":
                        if not turn:
                            assert event["response"]["output"][0]["name"] == name
                            assert event["response"]["output"][0]["namespace"] == namespace
                        break
            assert len(requests) == 2
            assert not requests[1].get("previous_response_id")
            assert [item["type"] for item in requests[1]["input"] if "type" in item][-2:] == (
                ["custom_tool_call", "custom_tool_call_output"] if custom else ["function_call", "function_call_output"]
            )
            assert "namespace" not in requests[1]["input"][-2]
            assert requests[1]["input"][-2]["name"] == requests[0]["tools"][0]["name"]
            assert requests[1]["tools"][0]["type"] == ("custom" if custom else "function")
            # The second turn superseded the history it continued from, which keeps an hour.
            store = continuation_store(get_settings().data_dir)
            retained = ReplayScope(None, "test-openrouter-session")
            remaining = [
                store._path(retained, response_id).stat().st_mtime + store.ttl_seconds - time.time()
                for response_id in ("resp_tool_1", "resp_tool_2")
            ]
            assert remaining == [pytest.approx(3600, abs=60), pytest.approx(24 * 3600, abs=60)]
        finally:
            await incoming.put({"type": "websocket.disconnect", "code": 1000})
            try:
                await asyncio.wait_for(task, 5)
            finally:
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        async with SessionLocal() as session:
            logs = list(await session.scalars(select(RequestLog).where(RequestLog.model_source_id == account_id)))
            assert len(logs) == 2
            assert all(log.latency_first_token_ms is not None and log.latency_ms is not None for log in logs)


async def test_websocket_source_messages_carry_phase_into_client_and_replayed_history(async_client, provider):
    requests = []
    plan = {
        "type": "message",
        "id": "msg_plan",
        "role": "assistant",
        "content": [{"type": "output_text", "text": "Plan"}],
    }
    answer = {
        "type": "message",
        "id": "msg_answer",
        "role": "assistant",
        "content": [{"type": "output_text", "text": "Done"}],
    }
    reasoning = {"type": "reasoning", "id": "rs_think", "summary": []}

    async def upstream(request):
        requests.append(await request.json())
        output = [plan, reasoning, answer]
        frames = []
        for index, item in enumerate(output):
            frames.append({"type": "response.output_item.added", "output_index": index, "item": item})
            frames.append({"type": "response.output_item.done", "output_index": index, "item": item})
        frames.append(
            {
                "type": "response.completed",
                "response": {
                    "id": f"resp_phase_{len(requests)}",
                    "object": "response",
                    "status": "completed",
                    "output": output,
                    "usage": {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12, "cost": 0.001},
                },
            }
        )
        text = "".join(f"data: {json.dumps(frame)}\n\n" for frame in frames)
        return web.Response(text=text, content_type="text/event-stream")

    async with stub_source_upstreams() as start:
        url = await start(upstream)
        created = await async_client.post("/api/openrouter-accounts", json={"name": "Phase", "apiKey": "secret-test"})
        account_id = created.json()["id"]
        await async_client.patch(
            f"/api/openrouter-accounts/{account_id}", json={"selections": [{"model": "vendor/test"}]}
        )
        async with SessionLocal() as session:
            source = await session.get(ModelSource, account_id)
            assert source is not None
            source.base_url = url
            await session.commit()

        incoming = asyncio.Queue()
        outgoing = asyncio.Queue()
        scope = {
            "type": "websocket",
            "asgi": {"version": "3.0"},
            "scheme": "ws",
            "path": "/backend-api/codex/responses",
            "raw_path": b"/backend-api/codex/responses",
            "query_string": b"",
            "root_path": "",
            "headers": [(b"user-agent", b"codex_cli_rs/0.154.0"), (b"session_id", b"test-openrouter-phase")],
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
            "subprotocols": [],
        }
        task = asyncio.create_task(async_client._transport.app(scope, incoming.get, outgoing.put))
        try:
            await incoming.put({"type": "websocket.connect"})
            accepted = await asyncio.wait_for(outgoing.get(), 5)
            assert accepted["type"] == "websocket.accept", accepted
            for turn in range(2):
                payload = {"type": "response.create", "model": "openrouter/vendor/test", "input": "Hello"}
                if turn:
                    payload.update(previous_response_id="resp_phase_1", input="Again")
                await incoming.put({"type": "websocket.receive", "text": json.dumps(payload)})
                done_phases = {}
                while True:
                    message = await asyncio.wait_for(outgoing.get(), 10)
                    assert message["type"] == "websocket.send", message
                    event = json.loads(message["text"])
                    assert event["type"] not in ("error", "response.failed"), event
                    if event["type"] == "response.output_item.done":
                        done_phases[event["item"]["id"]] = event["item"].get("phase")
                    if event["type"] == "response.completed":
                        completed = {item["id"]: item.get("phase") for item in event["response"]["output"]}
                        break
                expected = {"msg_plan": "commentary", "rs_think": None, "msg_answer": "final_answer"}
                assert done_phases == expected
                assert completed == expected
            replayed = [item.get("phase") for item in requests[1]["input"] if item.get("type") == "message"]
            assert replayed == ["commentary", "final_answer"]
        finally:
            await incoming.put({"type": "websocket.disconnect", "code": 1000})
            try:
                await asyncio.wait_for(task, 5)
            finally:
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize(
    "path",
    [
        "/v1/responses/compact",
        "/backend-api/codex/responses/compact",
        "/v1/responses",
        "/backend-api/codex/responses",
    ],
)
async def test_source_compaction_uses_selected_provider(async_client, provider, path):
    history = [
        {"role": "user", "content": "EARLIEST: original task"},
        {"role": "user", "content": "MIDDLE: " + "x" * 600_000},
        {"role": "user", "content": [{"type": "input_image", "image_url": "data:image/png;base64,AAAA"}]},
        {"role": "user", "content": "LATEST: final constraint"},
    ]

    async def upstream(request):
        payload = await request.json()
        assert payload["model"] == "vendor/test"
        assert payload["stream"] is True
        assert payload["store"] is False
        assert payload["truncation"] == "disabled"
        assert payload["input"][:-1] == history
        assert payload["input"][-1]["role"] == "user"
        # The conversation's tools and cache key keep its prompt cache; the turn itself may not call them.
        assert payload["tools"] == [{"type": "function", "name": "inspect", "parameters": {"type": "object"}}]
        assert payload["tool_choice"] == "none"
        assert payload["prompt_cache_key"] == "thread-1"
        return await completed_responses_sse(
            request,
            {
                "id": "resp_summary",
                "object": "response",
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "status": "completed",
                        "content": [{"type": "output_text", "text": "Preserved summary"}],
                    }
                ],
                "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
            },
        )

    async with stub_source_upstreams() as start:
        url = await start(upstream)
        created = await async_client.post("/api/openrouter-accounts", json={"name": "Compact", "apiKey": "secret-test"})
        account_id = created.json()["id"]
        await async_client.patch(
            f"/api/openrouter-accounts/{account_id}", json={"selections": [{"model": "vendor/test"}]}
        )
        async with SessionLocal() as session:
            source = await session.get(ModelSource, account_id)
            assert source is not None
            source.base_url = url
            await session.commit()
        request_body = {
            "model": "openrouter/vendor/test",
            "instructions": "Summarize",
            "input": history,
            "tools": [{"type": "function", "name": "inspect", "parameters": {"type": "object"}}],
            "tool_choice": "auto",
            "parallel_tool_calls": True,
            "prompt_cache_key": "thread-1",
        }
        if not path.endswith("/compact"):
            request_body["input"] = [*history, {"type": "compaction_trigger"}]
            request_body["stream"] = False
        result = await async_client.post(path, json=request_body)
        assert result.status_code == 200, result.text
        if path.endswith("/compact"):
            body = result.json()
        else:
            events = [
                json.loads(line[6:])
                for line in result.text.splitlines()
                if line.startswith("data: ") and line[6:] != "[DONE]"
            ]
            body = next(event["response"] for event in events if event["type"] == "response.completed")
        assert body["object"] == ("response.compaction" if path.endswith("/compact") else "response")
        assert decode_codex_lb_compaction_summary(body["output"][0]["encrypted_content"]) == "Preserved summary"
        async with SessionLocal() as session:
            logs = list(await session.scalars(select(RequestLog).where(RequestLog.model_source_id == account_id)))
            assert len(logs) == 1 and logs[0].request_operation == "compaction"
