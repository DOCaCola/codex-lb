"""A model OpenAI offers to no pooled account is refused permanently on every surface.

Codex resumes an old thread by compacting with the thread's previous model. If
that model is gone, only a permanent ``model_not_found`` makes Codex compact with
the newly selected model; a 503 keeps it retrying.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

import app.modules.proxy.service as proxy_module
from app.core.openai.model_registry import get_model_registry
from app.db.models import Account, AccountStatus, RequestLog
from app.db.session import SessionLocal
from app.modules.proxy.account_cache import clear_account_routing_unavailable

pytestmark = pytest.mark.integration

_ACCOUNT_ID = "model_not_offered_account"
_WITHDRAWN = "gpt-5.4"
_ERROR = {
    "message": "OpenAI does not offer the model 'gpt-5.4' to any connected account",
    "type": "invalid_request_error",
    "code": "model_not_found",
    "param": "model",
}
_USER = {"role": "user", "content": [{"type": "input_text", "text": "hello"}]}
_COMPACTION = {"type": "compaction_trigger"}


async def _prepare() -> None:
    async with SessionLocal() as session:
        session.add(
            Account(
                id=_ACCOUNT_ID,
                chatgpt_account_id=_ACCOUNT_ID,
                email="model-not-offered@example.com",
                plan_type="pro",
                access_token_encrypted=b"access",
                refresh_token_encrypted=b"refresh",
                id_token_encrypted=b"id",
                last_refresh=proxy_module.utcnow(),
                status=AccountStatus.ACTIVE,
            )
        )
        await session.commit()
    clear_account_routing_unavailable(_ACCOUNT_ID)
    registry = get_model_registry()
    remaining = registry.get_models_with_fallback()["gpt-5.3-codex"]
    await registry.update(
        {"pro": [remaining]},
        per_account_results={_ACCOUNT_ID: ("pro", [remaining])},
        member_account_plans={_ACCOUNT_ID: "pro"},
    )
    assert registry.is_suppressed_model(_WITHDRAWN)


async def _only_log() -> RequestLog:
    async with SessionLocal() as session:
        return (await session.scalars(select(RequestLog))).one()


def _assert_local_refusal(row: RequestLog) -> None:
    assert row.status == "error"
    assert row.error_code == "model_not_offered"
    assert row.error_message == _ERROR["message"]
    assert row.account_id is None
    assert row.upstream_status_code is None


@pytest.mark.parametrize("path", ["/backend-api/codex/responses", "/v1/responses"])
@pytest.mark.parametrize("anchored", [False, True])
@pytest.mark.parametrize("trailing", [_USER, _COMPACTION], ids=["turn", "compaction"])
def test_websocket_refuses_model_offered_to_no_account(app_instance, monkeypatch, path, anchored, trailing):
    async def owner(self, **kwargs):
        return _ACCOUNT_ID if anchored else None

    monkeypatch.setattr(proxy_module.ProxyService, "_resolve_websocket_previous_response_owner", owner)
    payload = {"type": "response.create", "model": _WITHDRAWN, "input": [_USER, trailing], "stream": True}
    if anchored:
        payload["previous_response_id"] = "resp_before_withdrawal"
    with TestClient(app_instance, client=("127.0.0.1", 50000)) as client:
        assert client.portal is not None
        client.portal.call(_prepare)
        headers = {"host": "localhost", "session_id": "withdrawn-session"}
        with client.websocket_connect(path, headers=headers) as websocket:
            websocket.send_json(payload)
            event = websocket.receive_json()
        assert event["type"] == "error"
        assert event["status"] == 404
        assert event["error"] == _ERROR
        assert client.portal.call(app_instance.state.proxy_service.drain_persistence_tasks, 5.0)
        _assert_local_refusal(client.portal.call(_only_log))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "stream"),
    [
        ("/backend-api/codex/responses", True),
        ("/v1/responses", True),
        ("/v1/responses", False),
        ("/backend-api/codex/responses/compact", False),
        ("/v1/responses/compact", False),
    ],
)
async def test_http_refuses_model_offered_to_no_account(async_client, path, stream):
    await _prepare()
    payload = {"model": _WITHDRAWN, "instructions": "", "input": [_USER]}
    if not path.endswith("compact"):
        payload["stream"] = stream

    response = await async_client.post(path, json=payload)

    if response.status_code == 200:
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: {")]
        assert events[-1]["type"] == "response.failed"
        error = events[-1]["response"]["error"]
    else:
        assert response.status_code == 404
        error = response.json()["error"]
    assert error == _ERROR
    _assert_local_refusal(await _only_log())


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
async def test_chat_completions_refuses_model_offered_to_no_account(async_client, stream):
    await _prepare()

    response = await async_client.post(
        "/v1/chat/completions",
        json={"model": _WITHDRAWN, "stream": stream, "messages": [{"role": "user", "content": "hello"}]},
    )

    assert response.status_code == 404
    assert response.json()["error"] == _ERROR
    _assert_local_refusal(await _only_log())
