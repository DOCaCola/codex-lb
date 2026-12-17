"""Heavy request bodies are prepared off the event loop with unchanged results."""

from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest

from app.core.clients.proxy_websocket import _http_request_from_frame
from app.core.types import JsonValue
from app.core.utils.body_work import HEAVY_BODY_BYTES, is_heavy_body, run_body_work
from app.modules.proxy import service as proxy_service
from tests.unit.test_proxy_utils import _repo_factory, _RequestLogsRecorder
from tests.unit.test_proxy_websocket_model_source_guard import _api_key

_FIRST_TURN: dict[str, JsonValue] = {
    "type": "response.create",
    "model": "gpt-5.1",
    "instructions": "",
    "input": [
        {"role": "user", "content": [{"type": "input_text", "text": "list the files"}]},
        {"type": "function_call", "call_id": "call_0", "name": "shell", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "call_0", "output": "a.txt"},
    ],
}
_FIRST_OUTPUT: list[JsonValue] = [
    {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "shell", "arguments": "{}"},
]
_DELTA_TURN: dict[str, JsonValue] = {
    "type": "response.create",
    "model": "gpt-5.1",
    "instructions": "",
    "previous_response_id": "resp_first",
    "input": [{"type": "function_call_output", "call_id": "call_1", "output": "ok"}],
}


def _service(monkeypatch: pytest.MonkeyPatch) -> proxy_service.ProxyService:
    service = proxy_service.ProxyService(_repo_factory(_RequestLogsRecorder()))
    monkeypatch.setattr(service, "_refresh_websocket_api_key_policy", AsyncMock(return_value=None))
    monkeypatch.setattr(service, "_reserve_websocket_api_key_usage", AsyncMock(return_value=None))
    return service


async def _prepare(
    service: proxy_service.ProxyService,
    frame: dict[str, JsonValue],
    *,
    frame_bytes: int,
    continuity_state: proxy_service._WebSocketContinuityState | None = None,
    api_key: object = None,
):
    return await service._prepare_websocket_response_create_request(
        dict(frame),
        headers={},
        codex_session_affinity=False,
        openai_cache_affinity=True,
        sticky_threads_enabled=False,
        openai_cache_affinity_max_age_seconds=300,
        api_key=cast(proxy_service.ApiKeyData | None, api_key),
        continuity_state=continuity_state,
        frame_bytes=frame_bytes,
    )


async def _continuity_after_first_turn(
    service: proxy_service.ProxyService,
    *,
    frame_bytes: int,
) -> proxy_service._WebSocketContinuityState:
    continuity_state = proxy_service._WebSocketContinuityState()
    first = await _prepare(service, _FIRST_TURN, frame_bytes=frame_bytes, continuity_state=continuity_state)
    first.request_state.completed_output = list(_FIRST_OUTPUT)
    proxy_service._record_websocket_continuity_completion(
        continuity_state,
        request_state=first.request_state,
        response_id="resp_first",
    )
    return continuity_state


def _record_threads(monkeypatch: pytest.MonkeyPatch, target: object, name: str) -> list[int]:
    threads: list[int] = []
    original = getattr(target, name)

    def recording(*args, **kwargs):
        threads.append(threading.get_ident())
        return original(*args, **kwargs)

    monkeypatch.setattr(target, name, recording)
    return threads


def test_a_body_is_heavy_from_the_threshold_up() -> None:
    assert not is_heavy_body(HEAVY_BODY_BYTES - 1)
    assert is_heavy_body(HEAVY_BODY_BYTES)


@pytest.mark.asyncio
async def test_body_work_leaves_the_event_loop_only_when_heavy() -> None:
    loop_thread = threading.get_ident()

    assert await run_body_work(False, threading.get_ident) == loop_thread
    assert await run_body_work(True, threading.get_ident) != loop_thread


@pytest.mark.asyncio
async def test_heavy_frame_is_prepared_in_a_worker_thread_with_the_inline_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _service(monkeypatch)
    threads = _record_threads(monkeypatch, service, "_prepare_response_bridge_request_state")

    inline = await _prepare(service, _FIRST_TURN, frame_bytes=HEAVY_BODY_BYTES - 1)
    heavy = await _prepare(service, _FIRST_TURN, frame_bytes=HEAVY_BODY_BYTES)

    loop_thread = threading.get_ident()
    assert threads[0] == loop_thread
    assert threads[1] != loop_thread
    assert heavy.text_data == inline.text_data
    assert json.loads(heavy.text_data)["input"] == _FIRST_TURN["input"]
    assert heavy.request_state.fresh_upstream_request_text == inline.request_state.fresh_upstream_request_text
    assert heavy.request_state.materialized_input == inline.request_state.materialized_input
    assert heavy.request_state.materialized_input_bytes == HEAVY_BODY_BYTES


@pytest.mark.asyncio
async def test_delta_turn_on_a_heavy_history_builds_its_replay_body_in_a_worker_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _service(monkeypatch)
    light_history = await _continuity_after_first_turn(service, frame_bytes=1_000)
    heavy_history = await _continuity_after_first_turn(service, frame_bytes=HEAVY_BODY_BYTES)
    assert heavy_history.last_completed_history_bytes == HEAVY_BODY_BYTES
    prepare_threads = _record_threads(monkeypatch, service, "_prepare_response_bridge_request_state")
    replay_threads = _record_threads(monkeypatch, proxy_service, "_response_create_text_with_size_guard")

    inline = await _prepare(service, _DELTA_TURN, frame_bytes=200, continuity_state=light_history)
    heavy = await _prepare(service, _DELTA_TURN, frame_bytes=200, continuity_state=heavy_history)

    loop_thread = threading.get_ident()
    # The delta frame itself is small either way; only the history replay is heavy.
    assert prepare_threads == [loop_thread, loop_thread]
    assert replay_threads[0] == loop_thread
    assert replay_threads[1] != loop_thread
    assert heavy.text_data == inline.text_data
    fresh_text = heavy.request_state.fresh_upstream_request_text
    assert fresh_text is not None
    assert fresh_text == inline.request_state.fresh_upstream_request_text
    replayed = json.loads(fresh_text)["input"]
    assert [item.get("call_id") for item in replayed] == [None, "call_0", "call_0", "call_1", "call_1"]
    assert replayed[:3] == _FIRST_TURN["input"]
    assert replayed[-1:] == _DELTA_TURN["input"]
    assert inline.request_state.materialized_input_bytes == 1_200
    assert heavy.request_state.materialized_input_bytes == HEAVY_BODY_BYTES + 200


@pytest.mark.asyncio
async def test_cancelled_heavy_preparation_releases_the_reservation(monkeypatch: pytest.MonkeyPatch) -> None:
    service = proxy_service.ProxyService(_repo_factory(_RequestLogsRecorder()))
    api_key = _api_key()
    reservation = SimpleNamespace(reservation_id="res_heavy", model="gpt-5.1")
    release_usage = AsyncMock()
    monkeypatch.setattr(service, "_refresh_websocket_api_key_policy", AsyncMock(return_value=api_key))
    monkeypatch.setattr(service, "_reserve_websocket_api_key_usage", AsyncMock(return_value=reservation))
    monkeypatch.setattr(service, "_release_websocket_reservation", release_usage)
    started = threading.Event()
    finish = threading.Event()
    original = service._prepare_response_bridge_request_state

    def blocked(*args, **kwargs):
        started.set()
        finish.wait(timeout=5)
        return original(*args, **kwargs)

    monkeypatch.setattr(service, "_prepare_response_bridge_request_state", blocked)

    task = asyncio.create_task(_prepare(service, _FIRST_TURN, frame_bytes=HEAVY_BODY_BYTES, api_key=api_key))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        finish.set()

    release_usage.assert_awaited_once_with(reservation)


@pytest.mark.asyncio
async def test_cancelled_heavy_replay_body_releases_the_reservation(monkeypatch: pytest.MonkeyPatch) -> None:
    service = proxy_service.ProxyService(_repo_factory(_RequestLogsRecorder()))
    api_key = _api_key()
    reservation = SimpleNamespace(reservation_id="res_replay", model="gpt-5.1")
    release_usage = AsyncMock()
    monkeypatch.setattr(service, "_refresh_websocket_api_key_policy", AsyncMock(return_value=api_key))
    monkeypatch.setattr(service, "_reserve_websocket_api_key_usage", AsyncMock(return_value=None))
    heavy_history = await _continuity_after_first_turn(service, frame_bytes=HEAVY_BODY_BYTES)
    monkeypatch.setattr(service, "_reserve_websocket_api_key_usage", AsyncMock(return_value=reservation))
    monkeypatch.setattr(service, "_release_websocket_reservation", release_usage)
    started = threading.Event()
    finish = threading.Event()
    original = proxy_service._response_create_text_with_size_guard

    def blocked(*args, **kwargs):
        started.set()
        finish.wait(timeout=5)
        return original(*args, **kwargs)

    monkeypatch.setattr(proxy_service, "_response_create_text_with_size_guard", blocked)

    task = asyncio.create_task(
        _prepare(service, _DELTA_TURN, frame_bytes=200, continuity_state=heavy_history, api_key=api_key)
    )
    try:
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        finish.set()

    release_usage.assert_awaited_once_with(reservation)


def test_http_request_from_frame_keeps_the_frame_members_and_streams() -> None:
    text = json.dumps({**_FIRST_TURN, "stream": False, "store": False})

    frame, request = _http_request_from_frame(text)

    assert frame.values["type"] == "response.create"
    assert json.loads(frame.encoded["input"]) == _FIRST_TURN["input"]
    assert request.model == "gpt-5.1"
    assert request.stream is True
    assert request.input == _FIRST_TURN["input"]


def test_http_request_from_frame_rejects_a_frame_that_is_not_an_object() -> None:
    with pytest.raises(json.JSONDecodeError):
        _http_request_from_frame("[]")
