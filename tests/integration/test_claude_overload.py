import asyncio
import json
import ssl

import aiohttp
import pytest
from aiohttp.client_reqrep import ConnectionKey
from sqlalchemy import select

from app.core.clients.stream_errors import StreamIdleTimeoutError
from app.db.models import ClaudeCooldown, RequestLog
from app.db.session import SessionLocal
from app.modules.claude import transport
from app.modules.model_sources.forwarding import ModelSourceForwardingError, unreachable_error
from app.modules.proxy.source_dispatch import SourceDispatch
from tests.integration.test_claude_inference import MODEL, install_upstream
from tests.integration.test_claude_routing import pool as pool

pytestmark = pytest.mark.integration

# Messages and Responses recover in separate handlers; the second Responses URL proves its own with one case.
FULL_PATHS = ("/v1/messages", "/v1/responses")
CODEX_PATH = "/backend-api/codex/responses"

REFUSALS = {
    "529": (529, "overloaded_error", "0", {}, 1, 2),
    "503_overloaded": (503, "overloaded_error", "0", {}, 1, 2),
    "503_generic": (503, "api_error", "0", {}, 1, 2),
    "500_twice": (500, "api_error", None, {}, 2, 3),
    "declined": (503, "api_error", "0", {"x-should-retry": "false"}, 1, 1),
    "400": (400, "invalid_request_error", None, {}, 1, 1),
    "hint_exceeds_window": (529, "overloaded_error", "120", {}, 1, 1),
    "exhausted": (529, "overloaded_error", "0", {}, 9, 4),
}


@pytest.mark.parametrize(
    "path,status,kind,hint,headers,failures,sends",
    [
        *(pytest.param(path, *case, id=f"{path}-{name}") for path in FULL_PATHS for name, case in REFUSALS.items()),
        pytest.param(CODEX_PATH, *REFUSALS["529"], id=f"{CODEX_PATH}-529"),
    ],
)
async def test_http_transient_refusal_policy(
    async_client, pool, monkeypatch, status, kind, hint, headers, failures, sends, path
):
    captured, closed = install_upstream(monkeypatch)
    monkeypatch.setattr("app.modules.claude.overload.random.uniform", lambda a, b: 0.001)
    original = transport._open_source_stream
    finish = SourceDispatch.finish_with_forwarding_error
    attempts, settled = [], []

    async def settle(self, error):
        await finish(self, error)
        assert self.finished and self._claims_released and self._reservation_done
        settled.append(self.source.id)

    async def send(source, *args, **kwargs):
        if attempts:
            assert settled == attempts
        attempts.append(source.id)
        if len(attempts) <= failures:
            raise ModelSourceForwardingError(
                status_code=status,
                upstream_status_code=status,
                payload={"error": {"type": kind, "message": "busy"}},
                retry_after=hint,
                upstream_headers=headers,
            )
        return await original(source, *args, **kwargs)

    monkeypatch.setattr(SourceDispatch, "finish_with_forwarding_error", settle)
    monkeypatch.setattr(transport, "_open_source_stream", send)
    body = {"model": MODEL, "stream": True}
    body.update(
        {"messages": [{"role": "user", "content": "Hi"}], "max_tokens": 100}
        if path.endswith("messages")
        else {"input": "Hi"}
    )
    response = await async_client.post(path, json=body)
    assert len(attempts) == sends
    assert len(set(attempts)) == 1
    assert len(captured) == len(closed)
    assert response.status_code == (200 if sends > failures else status)
    if response.status_code != 200 and hint is not None:
        assert response.headers["retry-after"] == hint
    async with SessionLocal() as session:
        assert list(await session.scalars(select(ClaudeCooldown))) == []
        refused = list(await session.scalars(select(RequestLog).where(RequestLog.status == "error")))
    assert [log.error_code for log in refused] == [kind] * min(failures, sends)


_KEY = ConnectionKey("api.anthropic.com", 443, True, True, None, None, None)


CONNECT_FAILURES = {
    "dns_recovers": (
        aiohttp.ClientConnectorDNSError(_KEY, OSError(-3, "Temporary failure in name resolution")),
        2,
        3,
        200,
    ),
    "refused_exhausts_budget": (
        aiohttp.ClientConnectorError(_KEY, ConnectionRefusedError(111, "refused")),
        9,
        4,
        502,
    ),
    "tls": (aiohttp.ClientConnectorCertificateError(_KEY, ssl.SSLCertVerificationError("bad cert")), 9, 1, 502),
    "after_dispatch": (aiohttp.ServerDisconnectedError(), 9, 1, 502),
}


@pytest.mark.parametrize(
    "path,failure,failures,sends,status",
    [
        *(
            pytest.param(path, *case, id=f"{path}-{name}")
            for path in FULL_PATHS
            for name, case in CONNECT_FAILURES.items()
        ),
        pytest.param(CODEX_PATH, *CONNECT_FAILURES["dns_recovers"], id=f"{CODEX_PATH}-dns_recovers"),
    ],
)
async def test_pre_dispatch_connect_retry(async_client, pool, monkeypatch, failure, failures, sends, status, path):
    captured, closed = install_upstream(monkeypatch)
    monkeypatch.setattr("app.modules.claude.overload.random.uniform", lambda a, b: 0.001)
    original = transport._open_source_stream
    attempts = []

    async def send(source, *args, **kwargs):
        attempts.append(source.id)
        if len(attempts) <= failures:
            raise unreachable_error(source, failure)
        return await original(source, *args, **kwargs)

    monkeypatch.setattr(transport, "_open_source_stream", send)
    body = {"model": MODEL, "stream": True}
    body.update(
        {"messages": [{"role": "user", "content": "Hi"}], "max_tokens": 100}
        if path.endswith("messages")
        else {"input": "Hi"}
    )
    response = await async_client.post(path, json=body)
    assert len(attempts) == sends
    assert len(set(attempts)) == 1
    assert len(captured) == len(closed)
    assert response.status_code == status
    if status != 200:
        assert f"Claude request failed: {type(failure).__name__}" in response.text
    async with SessionLocal() as session:
        assert list(await session.scalars(select(ClaudeCooldown))) == []


@pytest.mark.parametrize(
    "boundary,retry",
    [
        ("empty", True),
        ("ping", True),
        ("metadata", True),
        ("usage", True),
        ("text", False),
        ("thinking", False),
        ("tool_use", False),
        ("event_limit", False),
        ("byte_limit", False),
        ("malformed", False),
    ],
)
@pytest.mark.parametrize("refusal", ["overloaded_error", "rate_limit_error"])
@pytest.mark.parametrize("path", ["/v1/messages", "/v1/responses"])
async def test_sse_refusal_boundary(async_client, pool, monkeypatch, boundary, retry, refusal, path):
    captured, closed = install_upstream(monkeypatch)
    original = transport._iter_sse_events
    attempts = 0

    async def events(*args):
        nonlocal attempts
        attempts += 1
        if attempts > 1:
            assert len(closed) == 1
            async for frame in original(*args):
                yield frame
            return
        prelude = []
        if boundary == "ping":
            prelude = [{"type": "ping"}]
        elif boundary in {"metadata", "usage", "text", "thinking", "tool_use"}:
            prelude = [
                {
                    "type": "message_start",
                    "message": {
                        "id": "msg_rejected",
                        "usage": {"input_tokens": 10, "output_tokens": 8 if boundary == "usage" else 0},
                    },
                }
            ]
            if boundary in {"text", "thinking", "tool_use"}:
                prelude.append(
                    {
                        "type": "content_block_start",
                        "index": 0,
                        "content_block": {
                            "type": boundary,
                            "text": "",
                            "thinking": "",
                            "id": "tool_1",
                            "name": captured[0][2]["tools"][0]["name"] if boundary == "tool_use" else "test",
                            "input": {},
                        },
                    }
                )
        elif boundary == "event_limit":
            prelude = [{"type": "ping"}] * 33
        elif boundary == "byte_limit":
            yield ":" + "x" * (64 * 1024) + "\n\n"
        elif boundary == "malformed":
            yield 'data: {"type":"content_block_delta"\n\n'
        for event in prelude:
            yield f"data: {json.dumps(event)}\n\n"
        yield f"data: {json.dumps({'type': 'error', 'error': {'type': refusal, 'message': 'busy'}})}\n\n"

    monkeypatch.setattr(transport, "_iter_sse_events", events)
    body = {"model": MODEL, "stream": True}
    body.update(
        {"messages": [{"role": "user", "content": "Hi"}], "max_tokens": 100}
        if path.endswith("messages")
        else {"input": "Hi"}
    )
    if boundary == "tool_use":
        body["tools"] = [
            {"name": "test", "input_schema": {"type": "object", "properties": {}}}
            if path.endswith("messages")
            else {"type": "function", "name": "test", "parameters": {"type": "object", "properties": {}}}
        ]
    response = await async_client.post(path, json=body)
    assert len(captured) == len(closed) == (2 if retry else 1)
    # Overload repeats on the same account; a rate limit moves to another one.
    rotated = retry and refusal == "rate_limit_error"
    assert len({call[0] for call in captured}) == (2 if rotated else 1)
    async with SessionLocal() as session:
        cooldowns = list(await session.scalars(select(ClaudeCooldown)))
    assert [(row.source_id, row.model) for row in cooldowns] == ([(captured[0][0], MODEL)] if rotated else [])
    if retry:
        assert response.status_code == 200
        assert "Hello from Claude" in response.text
        assert "msg_rejected" not in response.text
        assert "busy" not in response.text


@pytest.mark.parametrize("path", ["/v1/messages", "/v1/responses", CODEX_PATH])
async def test_sse_rate_limit_on_every_account_returns_429(async_client, pool, monkeypatch, path):
    captured, closed = install_upstream(monkeypatch)

    async def events(*args):
        yield 'data: {"type":"message_start","message":{"id":"msg_rejected","usage":{"output_tokens":3}}}\n\n'
        yield 'data: {"type":"error","error":{"type":"rate_limit_error","message":"limited"}}\n\n'

    monkeypatch.setattr(transport, "_iter_sse_events", events)
    body = {"model": MODEL, "stream": True}
    body.update(
        {"messages": [{"role": "user", "content": "Hi"}], "max_tokens": 100}
        if path.endswith("messages")
        else {"input": "Hi"}
    )
    response = await async_client.post(path, json=body)
    assert response.status_code == 429, response.text
    assert response.json()["error"]["message"] == "limited"
    assert len(captured) == len(closed) == len({call[0] for call in captured}) == 2


async def test_stalled_startup_closes_without_retry(async_client, pool, monkeypatch):
    captured, closed = install_upstream(monkeypatch)
    monkeypatch.setattr(transport, "SOURCE_FIRST_FRAME_DEADLINE_SECONDS", 0.01)

    async def events(*args):
        yield 'data: {"type":"ping"}\n\n'
        await asyncio.Event().wait()

    monkeypatch.setattr(transport, "_iter_sse_events", events)
    response = await async_client.post("/v1/responses", json={"model": MODEL, "input": "Hi", "stream": True})
    assert response.status_code == 504
    assert response.json()["error"]["code"] == "model_source_timeout"
    assert len(captured) == len(closed) == 1


@pytest.mark.parametrize("delay", ["slow", "pings"])
async def test_held_message_start_never_fails_a_working_stream(async_client, pool, monkeypatch, delay):
    captured, closed = install_upstream(monkeypatch)
    monkeypatch.setattr(transport, "SOURCE_FIRST_FRAME_DEADLINE_SECONDS", 1.0)
    original = transport._iter_sse_events

    async def events(*args):
        async for frame in original(*args):
            yield frame
            if "message_start" not in frame:
                continue
            if delay == "slow":
                await asyncio.sleep(1.2)
            else:
                for _ in range(40):
                    yield 'data: {"type":"ping"}\n\n'

    monkeypatch.setattr(transport, "_iter_sse_events", events)
    response = await async_client.post("/v1/responses", json={"model": MODEL, "input": "Hi", "stream": True})
    assert response.status_code == 200, response.text
    assert "Hello from Claude" in response.text
    assert "response.completed" in response.text
    assert len(captured) == len(closed) == 1


@pytest.mark.parametrize(
    "failure,code",
    [
        (aiohttp.ServerDisconnectedError(), "model_source_unreachable"),
        (StreamIdleTimeoutError(), "model_source_idle_timeout"),
        (None, "model_source_stream_truncated"),
    ],
)
async def test_stream_broken_after_message_start_keeps_cause_and_usage(async_client, pool, monkeypatch, failure, code):
    captured, closed = install_upstream(monkeypatch)
    start = {"type": "message_start", "message": {"id": "msg_1", "usage": {"input_tokens": 10, "output_tokens": 3}}}

    async def events(*args):
        yield f"data: {json.dumps(start)}\n\n"
        if failure is not None:
            raise failure

    monkeypatch.setattr(transport, "_iter_sse_events", events)
    await async_client.post("/v1/responses", json={"model": MODEL, "input": "Hi", "stream": True})
    assert len(captured) == len(closed) == 1
    async with SessionLocal() as session:
        logs = list(await session.scalars(select(RequestLog)))
    assert [(log.status, log.error_code, log.input_tokens) for log in logs] == [("error", code, 10)]
