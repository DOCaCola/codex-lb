"""Source compaction streams its summarization turn and keeps the client alive while it runs."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import pytest
from aiohttp import web
from sqlalchemy import select

import app.modules.proxy.api as proxy_api
from app.db.models import RequestLog
from app.db.session import SessionLocal
from tests.integration.model_source_helpers import (
    _AsgiStream,
    _create_model_source,
    completed_responses_sse_frames,
    stub_source_upstreams,
)

pytestmark = pytest.mark.integration

_SUMMARY_RESPONSE: dict[str, Any] = {
    "id": "resp_slow_summary",
    "object": "response",
    "status": "completed",
    "output": [
        {
            "type": "message",
            "role": "assistant",
            "status": "completed",
            "content": [{"type": "output_text", "text": "slow summary"}],
        }
    ],
    "usage": {"input_tokens": 300, "output_tokens": 40, "total_tokens": 340},
}


@pytest.fixture
async def source_upstream():
    async with stub_source_upstreams() as start:
        yield start


@pytest.fixture
def fast_keepalives(monkeypatch):
    settings = proxy_api.get_settings().model_copy(update={"sse_keepalive_interval_seconds": 0.02})
    monkeypatch.setattr(proxy_api, "get_settings", lambda: settings)


def _compaction_body(model: str) -> bytes:
    return json.dumps(
        {
            "model": model,
            "instructions": "work normally",
            "input": [
                {"type": "message", "role": "user", "content": "keep this history"},
                {"type": "compaction_trigger"},
            ],
            "stream": True,
        }
    ).encode()


class _SlowSummary:
    """A source that opens its stream at once and finishes the summary only when released."""

    def __init__(self) -> None:
        self.opened = asyncio.Event()
        self.release = asyncio.Event()
        self.payloads: list[dict[str, Any]] = []
        self.cancelled = 0

    async def handle(self, request: web.Request) -> web.StreamResponse:
        self.payloads.append(await request.json())
        frames = completed_responses_sse_frames(_SUMMARY_RESPONSE)
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        await response.write(frames[0])
        self.opened.set()
        try:
            await self.release.wait()
            for frame in frames[1:]:
                await response.write(frame)
            await response.write_eof()
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        return response


async def _request_log(model: str) -> RequestLog:
    async with SessionLocal() as session:
        return (await session.execute(select(RequestLog).where(RequestLog.model == model))).scalar_one()


@pytest.mark.asyncio
async def test_slow_source_summary_keeps_native_codex_client_alive(async_client, source_upstream, fast_keepalives):
    source = _SlowSummary()
    base_url = await source_upstream(source.handle)
    model = "source-slow-summary"
    await _create_model_source(
        async_client, name="slow-summary", model=model, base_url=base_url, supports_responses=True
    )

    stream = _AsgiStream(
        app=async_client._transport.app,
        path="/backend-api/codex/responses",
        headers={"originator": "codex_cli_rs"},
        body=_compaction_body(model),
    )
    runner = asyncio.create_task(stream.run())
    try:
        await asyncio.wait_for(source.opened.wait(), timeout=5)
        await stream.wait_for_response_start(timeout=5)
        assert stream.status == 200
        await stream.wait_for_text('"type":"codex.keepalive"')
        assert b'"type":"compaction"' not in stream.received()

        source.release.set()
        await asyncio.wait_for(runner, timeout=5)
    finally:
        source.release.set()
        if not runner.done():
            runner.cancel()

    assert source.payloads[0]["stream"] is True
    received = stream.received().decode()
    assert received.index('"type":"codex.keepalive"') < received.index('"type":"compaction"')
    events = [json.loads(line[6:]) for line in received.splitlines() if line.startswith("data: {")]
    completed = next(event for event in events if event["type"] == "response.completed")
    assert completed["response"]["output"][0]["encrypted_content"].startswith("clb1:")
    assert completed["response"]["usage"]["output_tokens"] == 40
    log = await _request_log(model)
    assert (log.status, log.output_tokens) == ("success", 40)


@pytest.mark.asyncio
async def test_client_leaving_during_source_summary_closes_the_source(async_client, source_upstream, fast_keepalives):
    source = _SlowSummary()
    base_url = await source_upstream(source.handle, handler_cancellation=True, shutdown_timeout=1.0)
    model = "source-abandoned-summary"
    await _create_model_source(
        async_client, name="abandoned-summary", model=model, base_url=base_url, supports_responses=True
    )

    stream = _AsgiStream(
        app=async_client._transport.app,
        path="/backend-api/codex/responses",
        headers={"originator": "codex_cli_rs"},
        body=_compaction_body(model),
    )
    runner = asyncio.create_task(stream.run())
    try:
        await asyncio.wait_for(source.opened.wait(), timeout=5)
        await stream.wait_for_text('"type":"codex.keepalive"')
        stream.disconnect()
        await asyncio.wait_for(runner, timeout=5)

        deadline = time.monotonic() + 5
        while source.cancelled == 0 and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        assert source.cancelled == 1, "the source stream was not closed when the client left"
    finally:
        source.release.set()
        if not runner.done():
            runner.cancel()

    log = await _request_log(model)
    assert log.status == "cancelled"


@pytest.mark.asyncio
async def test_source_summary_failure_is_relayed_without_checkpoint(async_client, source_upstream):
    async def failing(request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        failed = {
            "type": "response.failed",
            "response": {
                "id": "resp_failed_summary",
                "status": "failed",
                "error": {"code": "server_error", "message": "provider failed"},
            },
        }
        await response.write(f"event: response.failed\ndata: {json.dumps(failed)}\n\n".encode())
        await response.write_eof()
        return response

    base_url = await source_upstream(failing)
    model = "source-failed-summary"
    await _create_model_source(
        async_client, name="failed-summary", model=model, base_url=base_url, supports_responses=True
    )

    response = await async_client.post(
        "/backend-api/codex/responses",
        content=_compaction_body(model),
        headers={"originator": "codex_cli_rs", "content-type": "application/json"},
    )

    assert response.status_code == 200
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: {")]
    failure = next(event for event in events if event["type"] == "response.failed")
    assert failure["response"]["error"]["message"] == "provider failed"
    assert '"type":"compaction"' not in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("output", "status_code"),
    [
        (_SUMMARY_RESPONSE["output"], 200),
        ([{"type": "function_call", "call_id": "call_1", "name": "inspect", "arguments": "{}"}], 502),
    ],
)
async def test_compact_endpoint_collects_streamed_summary(async_client, source_upstream, output, status_code):
    payloads: list[dict[str, Any]] = []

    async def summary(request: web.Request) -> web.StreamResponse:
        payloads.append(await request.json())
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        for frame in completed_responses_sse_frames({**_SUMMARY_RESPONSE, "output": output}):
            await response.write(frame)
        await response.write_eof()
        return response

    base_url = await source_upstream(summary)
    model = f"source-compact-endpoint-{status_code}"
    await _create_model_source(async_client, name=model, model=model, base_url=base_url, supports_responses=True)

    response = await async_client.post(
        "/backend-api/codex/responses/compact",
        json={"model": model, "instructions": "work", "input": [{"role": "user", "content": "keep this"}]},
    )

    assert payloads[0]["stream"] is True
    assert response.status_code == status_code, response.text
    if status_code == 200:
        body = response.json()
        assert body["object"] == "response.compaction"
        assert body["output"][0]["encrypted_content"].startswith("clb1:")
        assert body["usage"]["output_tokens"] == 40
    else:
        assert response.json()["error"]["code"] == "model_source_compaction_invalid"


_REASONING_ONLY_RESPONSE: dict[str, Any] = {
    **_SUMMARY_RESPONSE,
    "id": "resp_reasoning_only",
    "output": [{"type": "reasoning", "id": "rs_1", "summary": []}],
    "usage": {"input_tokens": 300, "output_tokens": 25, "total_tokens": 325},
}
_TOOL_CALL_RESPONSE: dict[str, Any] = {
    **_SUMMARY_RESPONSE,
    "id": "resp_tool_call",
    "output": [{"type": "function_call", "call_id": "call_1", "name": "inspect", "arguments": "{}"}],
}


class _Answers:
    """A source that answers successive summarization turns with the given responses."""

    def __init__(self, *responses: dict[str, Any]) -> None:
        self.responses = list(responses)
        self.calls = 0

    async def handle(self, request: web.Request) -> web.StreamResponse:
        response = self.responses[self.calls]
        self.calls += 1
        stream = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await stream.prepare(request)
        for frame in completed_responses_sse_frames(response):
            await stream.write(frame)
        await stream.write_eof()
        return stream


async def _request_logs(model: str) -> list[tuple[str, str | None, int | None]]:
    async with SessionLocal() as session:
        rows = (
            await session.execute(select(RequestLog).where(RequestLog.model == model).order_by(RequestLog.id))
        ).scalars()
        return [(row.status, row.error_code, row.output_tokens) for row in rows]


_EMPTY = ("error", "model_source_compaction_empty", 25)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("responses", "rows"),
    [
        ((_REASONING_ONLY_RESPONSE, _SUMMARY_RESPONSE), [_EMPTY, ("success", None, 40)]),
        ((_REASONING_ONLY_RESPONSE, _REASONING_ONLY_RESPONSE), [_EMPTY, _EMPTY]),
        ((_TOOL_CALL_RESPONSE,), [("error", "model_source_compaction_invalid", 40)]),
    ],
)
async def test_streamed_compaction_resends_a_summary_turn_without_text_once(
    async_client, source_upstream, responses, rows
):
    source = _Answers(*responses)
    base_url = await source_upstream(source.handle)
    model = f"source-empty-summary-{len(rows)}-{rows[-1][0]}"
    await _create_model_source(async_client, name=model, model=model, base_url=base_url, supports_responses=True)

    response = await async_client.post(
        "/backend-api/codex/responses",
        content=_compaction_body(model),
        headers={"originator": "codex_cli_rs", "content-type": "application/json"},
    )

    assert response.status_code == 200
    assert source.calls == len(responses)
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: {")]
    errors = [event["error"]["code"] for event in events if event["type"] == "error"]
    if rows[-1][0] == "success":
        assert errors == []
        completed = next(event for event in events if event["type"] == "response.completed")
        assert completed["response"]["output"][0]["encrypted_content"].startswith("clb1:")
    else:
        assert errors == [rows[-1][1]]
        assert '"type":"compaction"' not in response.text
    assert await _request_logs(model) == rows


@pytest.mark.asyncio
async def test_compact_endpoint_resends_a_summary_turn_without_text_once(async_client, source_upstream):
    source = _Answers(_REASONING_ONLY_RESPONSE, _SUMMARY_RESPONSE)
    base_url = await source_upstream(source.handle)
    model = "source-compact-empty-summary"
    await _create_model_source(async_client, name=model, model=model, base_url=base_url, supports_responses=True)

    response = await async_client.post(
        "/backend-api/codex/responses/compact",
        json={"model": model, "instructions": "work", "input": [{"role": "user", "content": "keep this"}]},
    )

    assert response.status_code == 200, response.text
    assert source.calls == 2
    assert response.json()["output"][0]["encrypted_content"].startswith("clb1:")
    assert await _request_logs(model) == [_EMPTY, ("success", None, 40)]
