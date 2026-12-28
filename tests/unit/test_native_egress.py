from __future__ import annotations

import asyncio
import contextlib
import json
import os
import stat
import sys
from pathlib import Path

import anyio
import pytest

import app.core.clients.native_egress as native_egress_module
from app.core.clients.native_egress import (
    NativeEgressError,
    NativeEgressProtocolError,
    NativeEgressRequest,
    NativeEgressTransportError,
    NativeEgressUnavailable,
    NativeSseOptions,
    NativeWebSocketMessage,
    NativeWebSocketRequest,
    NativeWebSocketRoutingMetadata,
    SubprocessNativeEgressClient,
    _transport_error_from_event,
    _websocket_error_from_event,
    close_discovered_native_egress_client,
    discover_native_egress_client,
)
from app.core.clients.proxy_websocket import NativeUpstreamWebSocket
from app.core.clients.stream_errors import StreamEventTooLargeError, StreamIdleTimeoutError

_HELPER_PROTOCOL_PREAMBLE = r"""
import json
import sys


def read_command():
    line = sys.stdin.buffer.readline()
    if not line:
        return None
    command = json.loads(line)
    payload_bytes = command.pop("payload_bytes", None)
    if payload_bytes is not None:
        command["payload"] = sys.stdin.buffer.read(payload_bytes)
    return command


def commands():
    while (command := read_command()) is not None:
        yield command


hello = read_command()
assert hello == {
    "type": "client_hello",
    "min_protocol_version": 1,
    "max_protocol_version": 1,
}
print(json.dumps({
    "type": "server_hello",
    "protocol_version": 1,
    "capabilities": [
        "failure_provenance_v1",
        "framed_payload_v1",
        "http",
        "http2_profile_v1",
        "http_account_pools_v1",
        "http_compact_collect_v1",
        "http_compact_sse_v1",
        "http_sse_v1",
        "http_responses_events_v1",
        "http_responses_completion_v1",
        "websocket",
        "websocket_responses_events_v1",
        "websocket_responses_routing_v1",
        "websocket_close_frame_provenance_v1",
        "websocket_fragmented_send_v1",
        "websocket_ipc_fragments_v1",
        "websocket_send_ack",
    ],
}), flush=True)
"""


def _write_helper(path: Path, source: str) -> None:
    # Run fake helpers on the test interpreter: a version-manager shim on PATH can take longer to start under
    # parallel load than the helper handshake allows.
    if source.startswith("#!/usr/bin/env python3\n"):
        source = source.replace(
            "#!/usr/bin/env python3\n",
            f"#!{sys.executable}\n{_HELPER_PROTOCOL_PREAMBLE}\n",
            1,
        )
    path.write_text(source, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def test_native_websocket_protocol_event_preserves_protocol_error_type() -> None:
    error = _websocket_error_from_event(
        {
            "message": "native websocket protocol failed",
            "failure_phase": "protocol",
            "retryable_same_contract": False,
            "is_tls_verification_failure": False,
            "status": None,
            "headers": [],
            "body": None,
        }
    )

    assert isinstance(error, NativeEgressProtocolError)


@pytest.mark.parametrize("decode", [_transport_error_from_event, _websocket_error_from_event])
@pytest.mark.parametrize("network_failure", ["dns", "route", "connect_timeout", None])
def test_native_connect_failure_keeps_the_reported_network_stage(decode, network_failure: str | None) -> None:
    event = {"message": "connect failed", "failure_phase": "connect", "retryable_same_contract": True}
    if network_failure is not None:
        event["network_failure"] = network_failure

    error = decode(event)

    assert isinstance(error, NativeEgressTransportError)
    assert error.network_failure == network_failure


def _echo_helper_source() -> str:
    return """#!/usr/bin/env python3
import base64
import json
import sys
for command in commands():
    request_id = command["request_id"]
    if command["type"] == "cancel":
        print(json.dumps({"type": "cancelled", "request_id": request_id}), flush=True)
        continue
    assert command["headers"] == [["accept", "text/event-stream"]]
    body = command.get("payload", b"")
    head = {
        "type": "head",
        "request_id": request_id,
        "status": 200,
        "http_version": "HTTP/2.0",
        "headers": [["content-type", "text/event-stream"]],
    }
    print(json.dumps(head), flush=True)
    payload = command["url"].rsplit("/", 1)[-1].encode() + b":" + body
    print(json.dumps({
        "type": "chunk",
        "request_id": request_id,
        "data": base64.b64encode(payload).decode(),
    }), flush=True)
    print(json.dumps({"type": "end", "request_id": request_id}), flush=True)
"""


@pytest.mark.asyncio
async def test_subprocess_native_egress_reuses_process_and_streams_response(tmp_path: Path) -> None:
    helper = tmp_path / "native-helper"
    _write_helper(helper, _echo_helper_source())
    client = SubprocessNativeEgressClient(helper)
    request = NativeEgressRequest(
        account_id=None,
        method="POST",
        url="https://example.test/codex/one",
        headers={"accept": "text/event-stream"},
        body=b"request-body",
    )

    first = await client.request(request)
    process = client._process
    assert first.status == 200
    assert first.http_version == "HTTP/2.0"
    assert first.raw_headers == (("content-type", "text/event-stream"),)
    assert first.headers["Content-Type"] == "text/event-stream"
    assert await first.read() == b"one:request-body"

    second = await client.request(
        NativeEgressRequest(
            account_id=None,
            method="POST",
            url="https://example.test/codex/two",
            headers={"accept": "text/event-stream"},
            body=b"next",
        )
    )
    assert await second.read() == b"two:next"
    assert client._process is process
    assert process is not None and process.returncode is None

    await client.aclose()
    assert process.returncode is not None


@pytest.mark.asyncio
async def test_subprocess_native_egress_sends_the_request_account(tmp_path: Path) -> None:
    helper = tmp_path / "native-helper"
    _write_helper(
        helper,
        """#!/usr/bin/env python3
import base64
import json
for command in commands():
    request_id = command["request_id"]
    print(json.dumps({
        "type": "head",
        "request_id": request_id,
        "status": 200,
        "http_version": "HTTP/2.0",
        "headers": [],
    }), flush=True)
    print(json.dumps({
        "type": "chunk",
        "request_id": request_id,
        "data": base64.b64encode(json.dumps(command["account_id"]).encode()).decode(),
    }), flush=True)
    print(json.dumps({"type": "end", "request_id": request_id}), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    try:
        for account_id in ("acct_a", None):
            response = await client.request(
                NativeEgressRequest(method="GET", url="https://example.test", headers={}, account_id=account_id)
            )
            assert await response.read() == json.dumps(account_id).encode()
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_subprocess_native_egress_rejects_incompatible_helper(tmp_path: Path) -> None:
    helper = tmp_path / "native-helper"
    helper.write_text(
        """#!/usr/bin/env python3
import json
import sys

json.loads(sys.stdin.readline())
print(json.dumps({
    "type": "server_hello",
    "protocol_version": 2,
    "capabilities": [],
}), flush=True)
sys.stdin.read()
""",
        encoding="utf-8",
    )
    helper.chmod(helper.stat().st_mode | stat.S_IXUSR)
    client = SubprocessNativeEgressClient(helper)

    with pytest.raises(NativeEgressProtocolError, match="unsupported protocol version"):
        await client.request(NativeEgressRequest(account_id=None, method="GET", url="https://example.test", headers={}))

    assert client._process is None


@pytest.mark.asyncio
async def test_subprocess_native_egress_rejects_missing_close_provenance(tmp_path: Path) -> None:
    capabilities = sorted(native_egress_module._REQUIRED_NATIVE_CAPABILITIES - {"websocket_close_frame_provenance_v1"})
    helper = tmp_path / "native-helper"
    helper.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "json.loads(sys.stdin.readline())\n"
        "print(json.dumps({'type': 'server_hello', 'protocol_version': 1, "
        f"'capabilities': {capabilities!r}" + "}), flush=True)\n"
        "sys.stdin.read()\n",
        encoding="utf-8",
    )
    helper.chmod(helper.stat().st_mode | stat.S_IXUSR)
    client = SubprocessNativeEgressClient(helper)

    with pytest.raises(NativeEgressProtocolError, match="websocket_close_frame_provenance_v1"):
        await client.request(NativeEgressRequest(account_id=None, method="GET", url="https://example.test", headers={}))

    assert client._process is None


@pytest.mark.asyncio
async def test_subprocess_native_egress_demultiplexes_interleaved_requests(tmp_path: Path) -> None:
    helper = tmp_path / "native-helper"
    _write_helper(
        helper,
        """#!/usr/bin/env python3
import base64
import json
import sys

requests = []
for command in commands():
    if command["type"] == "cancel":
        print(json.dumps({"type": "cancelled", "request_id": command["request_id"]}), flush=True)
        continue
    requests.append(command)
    if len(requests) != 2:
        continue
    for request in reversed(requests):
        print(json.dumps({
            "type": "head", "request_id": request["request_id"], "status": 200,
            "http_version": "HTTP/2.0", "headers": [],
        }), flush=True)
    for request in requests:
        payload = request["url"].rsplit("/", 1)[-1].encode()
        print(json.dumps({
            "type": "chunk", "request_id": request["request_id"],
            "data": base64.b64encode(payload).decode(),
        }), flush=True)
    for request in reversed(requests):
        print(json.dumps({"type": "end", "request_id": request["request_id"]}), flush=True)
    requests.clear()
""",
    )
    client = SubprocessNativeEgressClient(helper)

    left, right = await asyncio.gather(
        client.request(NativeEgressRequest(account_id=None, method="GET", url="https://example.test/left", headers={})),
        client.request(
            NativeEgressRequest(account_id=None, method="GET", url="https://example.test/right", headers={})
        ),
    )
    left_body, right_body = await asyncio.gather(left.read(), right.read())

    assert left_body == b"left"
    assert right_body == b"right"
    await client.aclose()


@pytest.mark.asyncio
async def test_response_close_cancels_only_owned_request(tmp_path: Path) -> None:
    helper = tmp_path / "native-helper"
    _write_helper(
        helper,
        """#!/usr/bin/env python3
import base64
import json
import sys

for command in commands():
    request_id = command["request_id"]
    if command["type"] == "cancel":
        print(json.dumps({"type": "cancelled", "request_id": request_id}), flush=True)
        continue
    print(json.dumps({
        "type": "head", "request_id": request_id, "status": 200,
        "http_version": "HTTP/2.0", "headers": [],
    }), flush=True)
    if command["url"].endswith("/fast"):
        print(json.dumps({
            "type": "chunk", "request_id": request_id,
            "data": base64.b64encode(b"fast").decode(),
        }), flush=True)
        print(json.dumps({"type": "end", "request_id": request_id}), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    slow = await client.request(
        NativeEgressRequest(account_id=None, method="GET", url="https://example.test/slow", headers={})
    )
    process = client._process

    await asyncio.wait_for(slow.aclose(), timeout=2.0)
    fast = await client.request(
        NativeEgressRequest(account_id=None, method="GET", url="https://example.test/fast", headers={})
    )

    assert await fast.read() == b"fast"
    assert client._process is process
    assert process is not None and process.returncode is None
    await client.aclose()


@pytest.mark.asyncio
async def test_helper_death_fails_generation_and_later_request_restarts(tmp_path: Path) -> None:
    helper = tmp_path / "native-helper"
    generation_file = tmp_path / "generation"
    _write_helper(
        helper,
        f"""#!/usr/bin/env python3
import base64
import json
import os
import pathlib
import sys

generation_file = pathlib.Path({str(generation_file)!r})
generation = int(generation_file.read_text()) + 1 if generation_file.exists() else 1
generation_file.write_text(str(generation))
if generation == 1:
    requests = [read_command(), read_command()]
    os._exit(7)
for command in commands():
    request_id = command["request_id"]
    if command["type"] == "cancel":
        print(json.dumps({{"type": "cancelled", "request_id": request_id}}), flush=True)
        continue
    print(json.dumps({{
        "type": "head", "request_id": request_id, "status": 200,
        "http_version": "HTTP/2.0", "headers": [],
    }}), flush=True)
    print(json.dumps({{
        "type": "chunk", "request_id": request_id,
        "data": base64.b64encode(b"restarted").decode(),
    }}), flush=True)
    print(json.dumps({{"type": "end", "request_id": request_id}}), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)

    failures = await asyncio.gather(
        client.request(NativeEgressRequest(account_id=None, method="POST", url="https://example.test/one", headers={})),
        client.request(NativeEgressRequest(account_id=None, method="POST", url="https://example.test/two", headers={})),
        return_exceptions=True,
    )
    assert all(isinstance(result, NativeEgressError) for result in failures)
    old_generation = client._generation

    restarted = await client.request(
        NativeEgressRequest(account_id=None, method="GET", url="https://example.test/restarted", headers={})
    )

    assert await restarted.read() == b"restarted"
    assert client._generation == old_generation + 1
    assert generation_file.read_text() == "2"
    await client.aclose()


@pytest.mark.asyncio
async def test_subprocess_native_egress_rejects_missing_helper(tmp_path: Path) -> None:
    client = SubprocessNativeEgressClient(tmp_path / "missing")

    with pytest.raises(NativeEgressUnavailable):
        await client.request(NativeEgressRequest(account_id=None, method="GET", url="https://example.test", headers={}))


@pytest.mark.asyncio
async def test_subprocess_native_egress_rejects_invalid_first_event(tmp_path: Path) -> None:
    helper = tmp_path / "native-helper"
    _write_helper(
        helper,
        """#!/usr/bin/env python3
import json
import sys
for command in commands():
    if command["type"] == "request":
        print(json.dumps({"type": "chunk", "request_id": command["request_id"], "data": ""}), flush=True)
    else:
        print(json.dumps({"type": "cancelled", "request_id": command["request_id"]}), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)

    with pytest.raises(NativeEgressProtocolError, match="head event"):
        await client.request(NativeEgressRequest(account_id=None, method="GET", url="https://example.test", headers={}))
    await client.aclose()


@pytest.mark.asyncio
async def test_subprocess_native_egress_buffers_json_error_body(tmp_path: Path) -> None:
    helper = tmp_path / "native-helper"
    _write_helper(
        helper,
        """#!/usr/bin/env python3
import base64
import json
import sys
for command in commands():
    request_id = command["request_id"]
    head = {
        "type": "head", "request_id": request_id, "status": 429,
        "http_version": "HTTP/2.0", "headers": [],
    }
    print(json.dumps(head), flush=True)
    body = json.dumps({"error": {"code": "rate_limit_exceeded"}}).encode()
    print(json.dumps({"type": "chunk", "request_id": request_id, "data": base64.b64encode(body).decode()}), flush=True)
    print(json.dumps({"type": "end", "request_id": request_id}), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    response = await client.request(
        NativeEgressRequest(account_id=None, method="GET", url="https://example.test", headers={})
    )

    assert await response.json() == {"error": {"code": "rate_limit_exceeded"}}
    assert await response.read() == b'{"error": {"code": "rate_limit_exceeded"}}'
    await client.aclose()


@pytest.mark.asyncio
async def test_subprocess_native_egress_preserves_helper_failure_provenance(tmp_path: Path) -> None:
    helper = tmp_path / "native-helper"
    _write_helper(
        helper,
        """#!/usr/bin/env python3
import json
import sys
for command in commands():
    print(json.dumps({
        "type": "error",
        "request_id": command["request_id"],
        "message": "native upstream connection failed",
        "failure_phase": "connect",
        "retryable_same_contract": True,
        "is_tls_verification_failure": True,
    }), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)

    with pytest.raises(NativeEgressTransportError) as exc_info:
        await client.request(NativeEgressRequest(account_id=None, method="GET", url="https://example.test", headers={}))

    assert exc_info.value.failure_phase == "connect"
    assert exc_info.value.retryable_same_contract is True
    assert exc_info.value.is_tls_verification_failure is True
    await client.aclose()


@pytest.mark.asyncio
async def test_client_close_is_idempotent_and_prevents_restart(tmp_path: Path) -> None:
    helper = tmp_path / "native-helper"
    _write_helper(helper, _echo_helper_source())
    client = SubprocessNativeEgressClient(helper)
    response = await client.request(
        NativeEgressRequest(
            account_id=None,
            method="GET",
            url="https://example.test/one",
            headers={"accept": "text/event-stream"},
        )
    )
    await response.read()
    process = client._process

    await client.aclose()
    await client.aclose()

    assert process is not None and process.returncode is not None
    with pytest.raises(NativeEgressUnavailable, match="closed"):
        await client.request(
            NativeEgressRequest(
                account_id=None,
                method="GET",
                url="https://example.test/two",
                headers={"accept": "text/event-stream"},
            )
        )


@pytest.mark.asyncio
async def test_buffered_body_burst_reaches_active_consumer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        native_egress_module,
        "_NATIVE_STREAM_QUEUE_BYTES_LIMIT",
        64 * native_egress_module._NATIVE_QUEUED_ITEM_OVERHEAD_BYTES,
    )
    helper = tmp_path / "native-helper"
    _write_helper(
        helper,
        """#!/usr/bin/env python3
import base64
import json
import sys
for command in commands():
    request_id = command["request_id"]
    if command["type"] == "cancel":
        print(json.dumps({"type": "cancelled", "request_id": request_id}), flush=True)
        continue
    events = [{"type": "head", "request_id": request_id, "status": 200,
               "http_version": "HTTP/2.0", "headers": []}]
    for index in range(256):
        events.append({"type": "chunk", "request_id": request_id,
                       "data": base64.b64encode(str(index).encode() + b",").decode()})
    events.append({"type": "end", "request_id": request_id})
    sys.stdout.write("".join(json.dumps(event) + "\\n" for event in events))
    sys.stdout.flush()
""",
    )
    client = SubprocessNativeEgressClient(helper)
    try:
        response = await client.request(
            NativeEgressRequest(
                account_id=None, method="POST", url="https://example.test/responses", headers={}, body=b"{}"
            )
        )
        assert await asyncio.wait_for(response.read(), timeout=2.0) == b"".join(
            str(index).encode() + b"," for index in range(256)
        )
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_client_close_does_not_hang_when_stream_queue_is_full(tmp_path: Path) -> None:
    helper = tmp_path / "native-helper"
    _write_helper(
        helper,
        """#!/usr/bin/env python3
import base64
import json
import sys
for command in commands():
    request_id = command["request_id"]
    if command["type"] == "cancel":
        print(json.dumps({"type": "cancelled", "request_id": request_id}), flush=True)
        continue
    print(json.dumps({
        "type": "head", "request_id": request_id, "status": 200,
        "http_version": "HTTP/2.0", "headers": [],
    }), flush=True)
    if command["url"].endswith("/slow-consumer"):
        # 48 x 1 MiB exceeds the 32 MiB per-request byte budget while staying
        # far below the 4096-event cap: the byte budget is what trips here.
        big = base64.b64encode(b"x" * (1024 * 1024)).decode()
        for _ in range(48):
            print(json.dumps({
                "type": "chunk", "request_id": request_id,
                "data": big,
            }), flush=True)
    else:
        print(json.dumps({
            "type": "chunk", "request_id": request_id,
            "data": base64.b64encode(b"ok").decode(),
        }), flush=True)
    print(json.dumps({"type": "end", "request_id": request_id}), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    stalled = await client.request(
        NativeEgressRequest(account_id=None, method="GET", url="https://example.test/slow-consumer", headers={})
    )
    await asyncio.sleep(0.05)

    healthy = await client.request(
        NativeEgressRequest(account_id=None, method="GET", url="https://example.test/healthy", headers={})
    )

    assert await asyncio.wait_for(healthy.read(), timeout=2.0) == b"ok"
    with pytest.raises(NativeEgressTransportError, match="bounded event queue") as failure:
        await stalled.read()
    assert failure.value.queue_name == "stream_events"

    await asyncio.wait_for(client.aclose(), timeout=2.0)


def test_native_helper_is_discovered_only_by_fixed_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    helper = tmp_path / "codex-lb-native-egress"
    _write_helper(helper, "#!/bin/sh\nexit 0\n")
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ.get('PATH', '')}")
    discover_native_egress_client.cache_clear()

    client = discover_native_egress_client()

    assert client is not None
    assert client.executable == helper
    discover_native_egress_client.cache_clear()


@pytest.mark.asyncio
async def test_close_discovered_helper_awaits_process_and_clears_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    helper = tmp_path / "codex-lb-native-egress"
    _write_helper(helper, _echo_helper_source())
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ.get('PATH', '')}")
    discover_native_egress_client.cache_clear()
    client = discover_native_egress_client()
    assert client is not None
    response = await client.request(
        NativeEgressRequest(
            account_id=None,
            method="GET",
            url="https://example.test/one",
            headers={"accept": "text/event-stream"},
        )
    )
    await response.read()
    process = client._process

    await close_discovered_native_egress_client()

    assert process is not None and process.returncode is not None
    replacement = discover_native_egress_client()
    assert replacement is not None and replacement is not client
    await close_discovered_native_egress_client()


def _websocket_helper_source() -> str:
    return """#!/usr/bin/env python3
import base64
import json
import sys

interpreted = set()
for command in commands():
    request_id = command["request_id"]
    kind = command["type"]
    if kind == "websocket_connect":
        if command.get("interpret_responses"):
            interpreted.add(request_id)
        assert command["headers"] == [["user-agent", "codex-cli"], ["sec-websocket-protocol", "openai"]]
        assert command["ping_interval_ms"] == 20000
        assert command["ping_timeout_ms"] is None
        print(json.dumps({
            "type": "websocket_open", "request_id": request_id, "status": 101,
            "headers": [["sec-websocket-protocol", "openai"]],
        }), flush=True)
    elif kind == "websocket_send_text":
        print(json.dumps({
            "type": "websocket_responses_text" if request_id in interpreted else "websocket_text",
            "request_id": request_id,
            "text": command["payload"].decode() if request_id in interpreted else "echo:" + command["payload"].decode(),
            **({"event_type": "response.text.delta",
                "payload": json.loads(command["payload"].decode()),
                "payload_response_id": "r1", "sequence_number": 17}
               if request_id in interpreted else {}),
        }), flush=True)
        print(json.dumps({
            "type": "websocket_sent", "request_id": request_id,
            "command_id": command["command_id"],
        }), flush=True)
    elif kind == "websocket_send_binary":
        print(json.dumps({
            "type": "websocket_binary", "request_id": request_id,
            "data": base64.b64encode(command["payload"]).decode(),
        }), flush=True)
        print(json.dumps({
            "type": "websocket_sent", "request_id": request_id,
            "command_id": command["command_id"],
        }), flush=True)
    elif kind == "websocket_close":
        print(json.dumps({
            "type": "websocket_sent", "request_id": request_id,
            "command_id": command["command_id"],
        }), flush=True)
        print(json.dumps({
            "type": "websocket_close", "request_id": request_id,
            "code": command["code"], "reason": command["reason"],
            "close_frame_received": False,
        }), flush=True)
    elif kind == "cancel":
        print(json.dumps({"type": "cancelled", "request_id": request_id}), flush=True)
"""


def _burst_websocket_helper_source() -> str:
    return _websocket_helper_source().replace(
        '    elif kind == "websocket_send_text":\n',
        """    elif kind == "websocket_send_text":
        if command["payload"].startswith(b"burst:"):
            count = int(command["payload"].decode().split(":")[1])
            for index in range(count):
                payload = {"type": "response.output_text.delta", "delta": str(index),
                           "response_id": "r1", "sequence_number": index}
                if index == count - 1:
                    payload["type"] = "response.completed"
                print(json.dumps({
                    "type": "websocket_responses_text" if request_id in interpreted else "websocket_text",
                    "request_id": request_id, "text": json.dumps(payload),
                    **({"event_type": payload["type"], "payload": payload,
                        "payload_response_id": "r1", "sequence_number": index}
                       if request_id in interpreted else {}),
                }), flush=True)
            print(json.dumps({"type": "websocket_sent", "request_id": request_id,
                              "command_id": command["command_id"]}), flush=True)
            continue
""",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("interpret", [False, True], ids=["opaque", "interpreted"])
async def test_native_websocket_buffered_burst_preserves_frames_and_acknowledgments(
    tmp_path: Path, interpret: bool
) -> None:
    import json

    helper = tmp_path / "native-helper"
    _write_helper(helper, _burst_websocket_helper_source())
    client = SubprocessNativeEgressClient(helper)
    try:
        websocket = await client.websocket(
            NativeWebSocketRequest(
                url="wss://example.test/codex/responses",
                headers={"user-agent": "codex-cli", "sec-websocket-protocol": "openai"},
                connect_timeout_seconds=2,
                max_message_bytes=1024,
                interpret_responses=interpret,
            )
        )
        # The acknowledgment follows every frame: buffering must not deadlock
        # command progress even before the downstream relay starts draining.
        await asyncio.wait_for(websocket.send_text("burst:2048"), timeout=5)
        # Close acknowledgment must also progress with the burst still queued.
        await asyncio.wait_for(websocket.close(), timeout=2)
        for index in range(2048):
            message = await asyncio.wait_for(websocket.receive(), timeout=2)
            assert message.kind == "text"
            assert message.text is not None
            payload = json.loads(message.text)
            assert payload["delta"] == str(index)
            assert payload["type"] == ("response.completed" if index == 2047 else "response.output_text.delta")
            # Real relays yield to task ownership, locks and downstream sends.
            for _ in range(3):
                await asyncio.sleep(0)
        assert (await websocket.receive()).kind == "close"
        assert not client._streams
        assert websocket._pump_task.done()
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_native_websocket_stalled_burst_fails_only_its_socket(tmp_path: Path) -> None:
    helper = tmp_path / "native-helper"
    _write_helper(helper, _burst_websocket_helper_source())
    client = SubprocessNativeEgressClient(helper)
    request = NativeWebSocketRequest(
        url="wss://example.test/codex/responses",
        headers={"user-agent": "codex-cli", "sec-websocket-protocol": "openai"},
        connect_timeout_seconds=2,
        max_message_bytes=1024,
    )
    try:
        stalled = await client.websocket(request)
        peer = await client.websocket(request)
        process = client._process
        # Each frame is charged its payload plus the per-item overhead, so a
        # budget just above one item lets exactly one frame queue.
        stalled._messages._max_bytes = native_egress_module._NATIVE_QUEUED_ITEM_OVERHEAD_BYTES + 128
        with pytest.raises(NativeEgressTransportError, match="bounded message queue") as failure:
            await asyncio.wait_for(stalled.send_text("burst:3"), timeout=5)
        assert failure.value.failure_phase == "consumer_backpressure"
        await asyncio.wait_for(stalled._pump_task, timeout=3)
        assert stalled._request_id not in client._streams
        assert stalled._messages.queued_bytes == 0
        assert peer._request_id in client._streams
        await peer.send_text("healthy")
        assert (await peer.receive()).text == "echo:healthy"
        assert client._process is process
        await peer.close()
        assert not client._streams
    finally:
        await asyncio.wait_for(client.aclose(), timeout=3)


@pytest.mark.asyncio
@pytest.mark.parametrize("receive_limit", [3, 16])
@pytest.mark.parametrize(
    "kind,field,first,last,expected",
    [
        ("text", "text", "aé", "🙂z", "aé🙂z"),
        ("binary", "data", "AAE=", "AgM=", b"\x00\x01\x02\x03"),
    ],
)
async def test_native_websocket_delivers_one_message_across_ipc_fragments(
    tmp_path: Path, kind: str, field: str, first: str, last: str, expected: str | bytes, receive_limit: int
) -> None:
    helper = tmp_path / "helper"
    _write_helper(
        helper,
        f"""#!/usr/bin/env python3
connect = json.loads(sys.stdin.readline())
request_id = connect["request_id"]
def event(kind, **fields):
    print(json.dumps(dict(type=kind, request_id=request_id, **fields)), flush=True)
event("websocket_open", status=101, headers=[])
event("websocket_{kind}", more=True, {field}={first!r})
command = json.loads(sys.stdin.readline())
event("websocket_sent", command_id=command["command_id"])
event("websocket_{kind}", more=False, {field}={last!r})
for line in sys.stdin:
    pass
""",
    )
    client = SubprocessNativeEgressClient(helper)
    try:
        socket = await client.websocket(
            NativeWebSocketRequest(
                url="ws://example.invalid",
                headers={},
                connect_timeout_seconds=1,
                max_message_bytes=receive_limit,
            )
        )
        await socket.send_text("ready")
        if receive_limit == 3:
            with pytest.raises(NativeEgressProtocolError, match="fragments exceed the receive limit"):
                await asyncio.wait_for(socket.receive(), timeout=1)
            return
        message = await asyncio.wait_for(socket.receive(), timeout=1)
        assert message.kind == kind
        assert getattr(message, field) == expected
    finally:
        await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind,field,partial",
    [
        ("text", "text", "partial"),
        ("binary", "data", "cGFydA=="),
    ],
)
async def test_native_websocket_local_close_between_fragments_discards_partial_message(
    tmp_path: Path, kind: str, field: str, partial: str
) -> None:
    helper = tmp_path / "helper"
    _write_helper(
        helper,
        f"""#!/usr/bin/env python3
connect = read_command()
request_id = connect["request_id"]
def event(kind, **fields):
    print(json.dumps(dict(type=kind, request_id=request_id, **fields)), flush=True)
event("websocket_open", status=101, headers=[])
for command in commands():
    if command["type"] == "websocket_send_text":
        event("websocket_{kind}", more=True, {field}={partial!r})
        event("websocket_sent", command_id=command["command_id"])
    elif command["type"] == "websocket_close":
        event("websocket_sent", command_id=command["command_id"])
        event(
            "websocket_close",
            code=command["code"],
            reason=command["reason"] or None,
            close_frame_received=False,
        )
        break
""",
    )
    client = SubprocessNativeEgressClient(helper)
    try:
        socket = await client.websocket(
            NativeWebSocketRequest(
                url="ws://example.invalid",
                headers={},
                connect_timeout_seconds=1,
                max_message_bytes=1024,
            )
        )
        await asyncio.wait_for(socket.send_text("start"), timeout=1)
        await asyncio.wait_for(socket.close(code=1000, reason="done"), timeout=1)
        assert await asyncio.wait_for(socket.receive(), timeout=1) == NativeWebSocketMessage(
            kind="close",
            close_code=1000,
            close_reason="done",
            close_frame_received=False,
        )
        with pytest.raises(NativeEgressTransportError, match="closed"):
            await asyncio.wait_for(socket.receive(), timeout=1)
    finally:
        await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "interruption",
    [
        {"type": "websocket_close", "code": 1000, "reason": None, "close_frame_received": True},
        {"type": "websocket_binary", "more": False, "data": "AA=="},
    ],
    ids=["unexpected-close", "interleaved-binary"],
)
async def test_native_websocket_rejects_interrupted_fragments(tmp_path: Path, interruption: dict[str, object]) -> None:
    helper = tmp_path / "helper"
    _write_helper(
        helper,
        f"""#!/usr/bin/env python3
connect = json.loads(sys.stdin.readline())
request_id = connect["request_id"]
def event(kind, **fields):
    print(json.dumps(dict(type=kind, request_id=request_id, **fields)), flush=True)
event("websocket_open", status=101, headers=[])
event("websocket_text", more=True, text="partial")
event({interruption["type"]!r}, **{ {k: v for k, v in interruption.items() if k != "type"}!r})
for line in sys.stdin:
    pass
""",
    )
    client = SubprocessNativeEgressClient(helper)
    try:
        socket = await client.websocket(
            NativeWebSocketRequest(
                url="ws://example.invalid",
                headers={},
                connect_timeout_seconds=1,
                max_message_bytes=1024,
            )
        )
        with pytest.raises(NativeEgressProtocolError, match="fragments were interrupted"):
            await asyncio.wait_for(socket.receive(), timeout=1)
    finally:
        await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind,field,partial",
    [
        ("text", "text", "partial"),
        ("binary", "data", "cGFydA=="),
    ],
)
async def test_native_websocket_error_between_fragments_preserves_transport_classification(
    tmp_path: Path, kind: str, field: str, partial: str
) -> None:
    helper = tmp_path / "helper"
    _write_helper(
        helper,
        f"""#!/usr/bin/env python3
connect = json.loads(sys.stdin.readline())
request_id = connect["request_id"]
def event(kind, **fields):
    print(json.dumps(dict(type=kind, request_id=request_id, **fields)), flush=True)
event("websocket_open", status=101, headers=[])
event("websocket_{kind}", more=True, {field}={partial!r})
command = json.loads(sys.stdin.readline())
event(
    "websocket_error",
    command_id=command["command_id"],
    message="websocket send failed",
    failure_phase="websocket_send",
    retryable_same_contract=False,
    status=None,
    headers=[],
    body=None,
)
for line in sys.stdin:
    pass
""",
    )
    client = SubprocessNativeEgressClient(helper)
    try:
        socket = await client.websocket(
            NativeWebSocketRequest(
                url="ws://example.invalid",
                headers={},
                connect_timeout_seconds=1,
                max_message_bytes=1024,
            )
        )
        with pytest.raises(NativeEgressTransportError, match="websocket send failed") as send_exc:
            await asyncio.wait_for(socket.send_text("outbound"), timeout=1)
        assert send_exc.value.failure_phase == "websocket_send"

        with pytest.raises(NativeEgressTransportError, match="websocket send failed") as recv_exc:
            await asyncio.wait_for(socket.receive(), timeout=1)
        assert recv_exc.value.failure_phase == "websocket_send"

        upstream_message = await asyncio.wait_for(NativeUpstreamWebSocket(socket).receive(), timeout=1)
        assert upstream_message.kind == "error"
        assert upstream_message.transport_ended is True
        assert upstream_message.failure_phase == "websocket_send"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_native_websocket_routes_frames_and_send_acknowledgements(tmp_path: Path) -> None:
    helper = tmp_path / "native-helper"
    _write_helper(helper, _websocket_helper_source())
    client = SubprocessNativeEgressClient(helper)
    websocket = await client.websocket(
        NativeWebSocketRequest(
            url="wss://example.test/codex/responses",
            headers={"user-agent": "codex-cli", "sec-websocket-protocol": "openai"},
            connect_timeout_seconds=2,
            max_message_bytes=1024,
        )
    )

    assert websocket.status == 101
    assert websocket.response_header("Sec-WebSocket-Protocol") == "openai"
    text_receive = asyncio.create_task(websocket.receive())
    await websocket.send_text("turn")
    assert await text_receive == NativeWebSocketMessage(kind="text", text="echo:turn")

    binary_receive = asyncio.create_task(websocket.receive())
    await websocket.send_bytes(b"\x00\xff")
    assert await binary_receive == NativeWebSocketMessage(kind="binary", data=b"\x00\xff")

    process = client._process
    await websocket.close(code=1000, reason="done")
    assert await websocket.receive() == NativeWebSocketMessage(
        kind="close",
        close_code=1000,
        close_reason="done",
        close_frame_received=False,
    )
    with pytest.raises(NativeEgressTransportError, match="closed"):
        await asyncio.wait_for(websocket.receive(), timeout=0.1)
    assert client._process is process
    assert process is not None and process.returncode is None
    await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "replacement",
    [
        None,
        ('"payload": json.loads(command["payload"].decode())', '"invalid_payload": None'),
        ('"payload_response_id": "r1"', '"missing_response_id": None'),
        ('"sequence_number": 17', '"missing_sequence_number": None'),
        ('"payload_response_id": "r1"', '"payload_response_id": 17'),
        ('"payload_response_id": "r1"', '"payload_response_id": True'),
        ('"sequence_number": 17', '"sequence_number": True'),
        ('"sequence_number": 17', '"sequence_number": 17.0'),
        ('"sequence_number": 17', '"sequence_number": "17"'),
        ('"sequence_number": 17', '"sequence_number": []'),
    ],
    ids=[
        "valid",
        "missing-payload",
        "missing-id",
        "missing-sequence",
        "int-id",
        "bool-id",
        "bool",
        "float",
        "str",
        "list",
    ],
)
async def test_native_responses_websocket_preserves_interpretation_metadata(
    tmp_path: Path, replacement: tuple[str, str] | None
) -> None:
    helper = tmp_path / "native-helper"
    source = _websocket_helper_source()
    if replacement is not None:
        source = source.replace(*replacement)
    _write_helper(helper, source)
    client = SubprocessNativeEgressClient(helper)
    websocket = await client.websocket(
        NativeWebSocketRequest(
            url="wss://example.test/codex/responses",
            headers={"user-agent": "codex-cli", "sec-websocket-protocol": "openai"},
            connect_timeout_seconds=2,
            max_message_bytes=1024,
            interpret_responses=True,
        )
    )

    process = client._process
    if replacement is not None:
        with pytest.raises(NativeEgressProtocolError, match="Responses websocket event is invalid"):
            await websocket.send_text('{"type":"response.text.delta","delta":"hi"}')
            await websocket.receive()
        assert not client._streams
    else:
        await websocket.send_text('{"type":"response.text.delta","delta":"hi"}')
        assert await websocket.receive() == NativeWebSocketMessage(
            kind="text",
            text='{"type":"response.text.delta","delta":"hi"}',
            responses_interpreted=True,
            event_type="response.text.delta",
            payload={"type": "response.text.delta", "delta": "hi"},
            routing=NativeWebSocketRoutingMetadata("r1", 17),
        )
        await websocket.close()
    peer = await client.websocket(
        NativeWebSocketRequest(
            url="wss://example.test/codex/responses",
            headers={"user-agent": "codex-cli", "sec-websocket-protocol": "openai"},
            connect_timeout_seconds=2,
            max_message_bytes=1024,
        )
    )
    await peer.send_text("healthy")
    assert await peer.receive() == NativeWebSocketMessage(kind="text", text="echo:healthy")
    await peer.close()
    assert client._process is process
    assert client._request_sequence == 2
    assert not client._streams
    await client.aclose()


@pytest.mark.asyncio
async def test_native_websocket_close_is_idempotent_after_peer_close_race(tmp_path: Path) -> None:
    helper = tmp_path / "native-helper"
    _write_helper(
        helper,
        """#!/usr/bin/env python3
import json
import sys

for command in commands():
    request_id = command["request_id"]
    if command["type"] == "websocket_connect":
        print(json.dumps({
            "type": "websocket_open", "request_id": request_id,
            "status": 101, "headers": [],
        }), flush=True)
    elif command["type"] == "websocket_send_text":
        print(json.dumps({
            "type": "websocket_sent", "request_id": request_id,
            "command_id": command["command_id"],
        }), flush=True)
        print(json.dumps({
            "type": "websocket_close", "request_id": request_id,
            "code": 1000, "reason": "peer done",
            "close_frame_received": True,
        }), flush=True)
    elif command["type"] == "websocket_close":
        print(json.dumps({
            "type": "websocket_error", "request_id": request_id,
            "command_id": command["command_id"],
            "message": "native websocket is not active",
            "failure_phase": "setup", "retryable_same_contract": False,
            "is_tls_verification_failure": False,
            "status": None, "headers": [], "body": None,
        }), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    websocket = await client.websocket(
        NativeWebSocketRequest(
            url="wss://example.test/codex/responses",
            headers={},
            connect_timeout_seconds=2,
            max_message_bytes=1024,
        )
    )

    await websocket.send_text("finish")
    peer_close = await websocket.receive()
    assert peer_close == NativeWebSocketMessage(
        kind="close",
        close_code=1000,
        close_reason="peer done",
        close_frame_received=True,
    )
    await websocket.close()
    await websocket.close()
    await client.aclose()


@pytest.mark.asyncio
async def test_native_websocket_connections_are_isolated(tmp_path: Path) -> None:
    helper = tmp_path / "native-helper"
    _write_helper(helper, _websocket_helper_source())
    client = SubprocessNativeEgressClient(helper)
    request = NativeWebSocketRequest(
        url="wss://example.test/codex/responses",
        headers={"user-agent": "codex-cli", "sec-websocket-protocol": "openai"},
        connect_timeout_seconds=2,
        max_message_bytes=1024,
    )
    left, right = await asyncio.gather(client.websocket(request), client.websocket(request))

    left_receive = asyncio.create_task(left.receive())
    right_receive = asyncio.create_task(right.receive())
    await asyncio.gather(left.send_text("left"), right.send_text("right"))

    assert await left_receive == NativeWebSocketMessage(kind="text", text="echo:left")
    assert await right_receive == NativeWebSocketMessage(kind="text", text="echo:right")
    await asyncio.gather(left.close(), right.close())
    await client.aclose()


@pytest.mark.asyncio
async def test_native_websocket_preserves_handshake_denial(tmp_path: Path) -> None:
    helper = tmp_path / "native-helper"
    _write_helper(
        helper,
        """#!/usr/bin/env python3
import base64
import json
import sys
command = read_command()
print(json.dumps({
    "type": "websocket_error", "request_id": command["request_id"],
    "command_id": None, "message": "native websocket handshake failed",
    "failure_phase": "connect", "retryable_same_contract": False,
    "status": 429, "headers": [["content-type", "application/json"]],
    "body": base64.b64encode(b'{"error":{"code":"rate_limit_exceeded"}}').decode(),
}), flush=True)
for command in commands():
    print(json.dumps({"type": "cancelled", "request_id": command["request_id"]}), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)

    with pytest.raises(NativeEgressTransportError) as exc_info:
        await client.websocket(
            NativeWebSocketRequest(
                url="wss://example.test/codex/responses",
                headers={},
                connect_timeout_seconds=2,
                max_message_bytes=1024,
            )
        )

    assert exc_info.value.status_code == 429
    assert exc_info.value.headers == (("content-type", "application/json"),)
    assert exc_info.value.body == b'{"error":{"code":"rate_limit_exceeded"}}'
    await client.aclose()


@pytest.mark.asyncio
async def test_native_websocket_preserves_liveness_timeout_phase(tmp_path: Path) -> None:
    helper = tmp_path / "native-helper"
    _write_helper(
        helper,
        """#!/usr/bin/env python3
import json
import sys
command = read_command()
request_id = command["request_id"]
print(json.dumps({"type": "websocket_open", "request_id": request_id, "status": 101, "headers": []}), flush=True)
print(json.dumps({
    "type": "websocket_error", "request_id": request_id,
    "command_id": None, "message": "native websocket pong timed out",
    "failure_phase": "liveness_timeout", "retryable_same_contract": False,
    "status": None, "headers": [], "body": None,
}), flush=True)
for command in commands():
    print(json.dumps({"type": "cancelled", "request_id": command["request_id"]}), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    websocket = await client.websocket(
        NativeWebSocketRequest(
            url="wss://example.test/codex/responses",
            headers={},
            connect_timeout_seconds=2,
            max_message_bytes=1024,
            ping_interval_seconds=0.02,
            ping_timeout_seconds=0.05,
        )
    )

    with pytest.raises(NativeEgressTransportError) as exc_info:
        await websocket.receive()

    assert exc_info.value.failure_phase == "liveness_timeout"
    assert exc_info.value.failure_detail is None
    await client.aclose()


@pytest.mark.asyncio
async def test_native_websocket_carries_receive_failure_detail(tmp_path: Path) -> None:
    helper = tmp_path / "native-helper"
    _write_helper(
        helper,
        """#!/usr/bin/env python3
import json
import sys
command = read_command()
request_id = command["request_id"]
print(json.dumps({"type": "websocket_open", "request_id": request_id, "status": 101, "headers": []}), flush=True)
print(json.dumps({
    "type": "websocket_error", "request_id": request_id,
    "command_id": None, "message": "native websocket transport failed",
    "failure_phase": "transport", "failure_detail": "protocol_reset_without_closing_handshake",
    "retryable_same_contract": False, "status": None, "headers": [], "body": None,
}), flush=True)
for command in commands():
    print(json.dumps({"type": "cancelled", "request_id": command["request_id"]}), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    websocket = await client.websocket(
        NativeWebSocketRequest(
            url="wss://example.test/codex/responses",
            headers={},
            connect_timeout_seconds=2,
            max_message_bytes=1024,
        )
    )

    with pytest.raises(NativeEgressTransportError) as exc_info:
        await websocket.receive()

    assert exc_info.value.failure_phase == "transport"
    assert exc_info.value.failure_detail == "protocol_reset_without_closing_handshake"
    await client.aclose()


@pytest.mark.asyncio
async def test_native_websocket_helper_death_fails_pending_send_without_replay(tmp_path: Path) -> None:
    helper = tmp_path / "native-helper"
    _write_helper(
        helper,
        """#!/usr/bin/env python3
import json
import os
import sys
command = read_command()
print(json.dumps({
    "type": "websocket_open", "request_id": command["request_id"],
    "status": 101, "headers": [],
}), flush=True)
read_command()
os._exit(9)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    websocket = await client.websocket(
        NativeWebSocketRequest(
            url="wss://example.test/codex/responses",
            headers={},
            connect_timeout_seconds=2,
            max_message_bytes=1024,
        )
    )

    with pytest.raises(NativeEgressError):
        await asyncio.wait_for(websocket.send_text("ambiguous"), timeout=2)

    assert client._generation == 1
    await client.aclose()


@pytest.mark.asyncio
async def test_native_websocket_close_cancels_an_unacknowledged_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = tmp_path / "native-helper"
    seen = tmp_path / "commands.log"
    _write_helper(
        helper,
        f"""#!/usr/bin/env python3
import json
import sys

for command in commands():
    request_id = command["request_id"]
    with open({str(seen)!r}, "a", encoding="utf-8") as log:
        log.write(command["type"] + "\\n")
    if command["type"] == "websocket_connect":
        print(json.dumps({{
            "type": "websocket_open", "request_id": request_id,
            "status": 101, "headers": [],
        }}), flush=True)
    elif command["type"] == "cancel":
        print(json.dumps({{"type": "cancelled", "request_id": request_id}}), flush=True)
    # A send stays unacknowledged, as when the upload is stalled. A close
    # would wait behind it, so it gets no reply either.
""",
    )
    monkeypatch.setattr(native_egress_module, "_NATIVE_WEBSOCKET_COMMAND_TIMEOUT_SECONDS", 0.2)
    client = SubprocessNativeEgressClient(helper)
    websocket = await client.websocket(
        NativeWebSocketRequest(
            url="wss://example.test/codex/responses",
            headers={},
            connect_timeout_seconds=2,
            max_message_bytes=1024,
        )
    )

    with pytest.raises(NativeEgressTransportError, match="acknowledgement timed out"):
        await websocket.send_text("stalled upload")
    assert client._streams

    await asyncio.wait_for(websocket.close(), timeout=1)

    assert seen.read_text(encoding="utf-8").splitlines() == [
        "websocket_connect",
        "websocket_send_text",
        "cancel",
    ]
    assert not client._streams
    await client.aclose()


def _sse_helper_source(events: list[dict[str, object]]) -> str:
    return f"""#!/usr/bin/env python3
import json
import sys
for command in commands():
    request_id = command["request_id"]
    if command["type"] == "cancel":
        print(json.dumps({{"type": "cancelled", "request_id": request_id}}), flush=True)
        continue
    assert command["sse"] == {{"idle_timeout_ms": 1000, "max_event_bytes": 1024,
                              "content_type_aware": False, "collect_compact": False, "interpret_responses": False}}
    print(json.dumps({{"type": "head", "request_id": request_id, "status": 200,
                       "http_version": "HTTP/1.1", "headers": []}}), flush=True)
    for event in {events!r}:
        print(json.dumps({{**event, "request_id": request_id}}), flush=True)
"""


@pytest.mark.asyncio
async def test_native_sse_joins_fragments_and_yields_small_event_bursts(tmp_path: Path) -> None:
    blocks = [f"data: {i}\n\n" for i in range(200)]
    events: list[dict[str, object]] = [
        {"type": "sse", "text": "data: ", "more": True},
        {"type": "sse", "text": "한글\n\n", "more": False},
    ]
    for block in blocks:
        events.append({"type": "sse", "text": block, "more": False})
    events.append({"type": "end"})
    helper = tmp_path / "native-helper"
    _write_helper(helper, _sse_helper_source(events))
    client = SubprocessNativeEgressClient(helper)
    try:
        response = await client.request(
            NativeEgressRequest("GET", "https://example.test", {}, None, sse=NativeSseOptions(1, 1024))
        )
        async with response:
            assert [block async for block in response.iter_sse_events()] == ["data: 한글\n\n", *blocks]
        assert not client._streams
    finally:
        await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("events", "error_type"),
    [
        ([{"type": "chunk", "data": "eA=="}], NativeEgressProtocolError),
        ([{"type": "sse", "text": 4, "more": False}], NativeEgressProtocolError),
        ([{"type": "sse", "text": "x", "more": "false"}], NativeEgressProtocolError),
        ([{"type": "sse", "text": "unfinished", "more": True}, {"type": "end"}], NativeEgressProtocolError),
        ([{"type": "sse_event_too_large", "size_bytes": True, "limit_bytes": 1}], NativeEgressProtocolError),
        ([{"type": "sse_event_too_large", "size_bytes": 1025, "limit_bytes": 1024}], StreamEventTooLargeError),
        ([{"type": "error", "failure_phase": "stream_idle_timeout"}], StreamIdleTimeoutError),
    ],
)
async def test_native_sse_failure_releases_owned_stream(
    tmp_path: Path, events: list[dict[str, object]], error_type: type[Exception]
) -> None:
    helper = tmp_path / "native-helper"
    _write_helper(helper, _sse_helper_source(events))
    client = SubprocessNativeEgressClient(helper)
    try:
        response = await client.request(
            NativeEgressRequest("GET", "https://example.test", {}, None, sse=NativeSseOptions(1, 1024))
        )
        async with response, contextlib.aclosing(response.iter_sse_events()) as stream:
            with pytest.raises(error_type):
                await anext(stream)
        assert not client._streams
        assert client._process is not None and client._process.returncode is None
    finally:
        await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "capability",
    [
        "http_sse_v1",
        "http_compact_sse_v1",
        "http_compact_collect_v1",
        "http_responses_events_v1",
        "http_responses_completion_v1",
        "websocket_responses_routing_v1",
        "framed_payload_v1",
        "http_account_pools_v1",
    ],
)
async def test_native_sse_capability_is_required_before_dispatch(tmp_path: Path, capability: str) -> None:
    helper = tmp_path / "native-helper"
    preamble = _HELPER_PROTOCOL_PREAMBLE.replace(f'        "{capability}",\n', "")
    source = "#!/usr/bin/env python3\n" + preamble + "\nassert read_command() is None\n"
    helper.write_text(source, encoding="utf-8")
    helper.chmod(helper.stat().st_mode | stat.S_IXUSR)
    client = SubprocessNativeEgressClient(helper)
    try:
        with pytest.raises(NativeEgressProtocolError, match=capability):
            await client.request(
                NativeEgressRequest("GET", "https://example.test", {}, None, sse=NativeSseOptions(1, 1024))
            )
        assert client._process is None
        assert not client._streams
    finally:
        await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "events",
    [
        [{"type": "end"}],
        [{"type": "compact", "text": "{", "more": True}, {"type": "end"}],
        [{"type": "compact", "text": "not-json", "more": False}, {"type": "end"}],
        [{"type": "compact", "text": "{}", "more": "false"}],
        [{"type": "compact", "text": "x" * (16 * 1024 + 1), "more": False}],
        [{"type": "compact", "text": "{}", "more": False}] * 2 + [{"type": "end"}],
        [{"type": "sse", "text": "data: {}\n\n", "more": False}],
    ],
)
async def test_native_compact_rejects_broken_result_without_replay(
    tmp_path: Path,
    events: list[dict[str, object]],
) -> None:
    helper = tmp_path / "compact-helper"
    source = _sse_helper_source(events).replace(
        '"content_type_aware": False, "collect_compact": False',
        '"content_type_aware": True, "collect_compact": True',
    )
    _write_helper(helper, source)
    client = SubprocessNativeEgressClient(helper)
    try:
        response = await client.request(
            NativeEgressRequest(
                "POST",
                "https://example.test",
                {},
                None,
                sse=NativeSseOptions(1, 1024, True, True),
            )
        )
        with pytest.raises(NativeEgressProtocolError):
            await asyncio.wait_for(response.compact_result(), timeout=2)
        assert client._request_sequence == 1
        assert not client._streams
    finally:
        await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "options",
    [
        NativeSseOptions(0, 1),
        NativeSseOptions(float("nan"), 1),
        NativeSseOptions(float("inf"), 1),
        NativeSseOptions(1, 0),
        NativeSseOptions(1, True),
        NativeSseOptions(1, 1024, collect_compact=True),
        NativeSseOptions(1, 1024, content_type_aware=True, collect_compact=True, interpret_responses=True),
    ],
)
async def test_native_sse_options_are_validated_before_start(tmp_path: Path, options: NativeSseOptions) -> None:
    helper = tmp_path / "native-helper"
    _write_helper(helper, _sse_helper_source([]))
    client = SubprocessNativeEgressClient(helper)
    try:
        with pytest.raises(ValueError):
            await client.request(NativeEgressRequest("GET", "https://example.test", {}, None, sse=options))
        assert client._process is None
        assert not client._streams
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_native_sse_close_finishes_in_cancelled_scope(tmp_path: Path) -> None:
    helper = tmp_path / "native-helper"
    _write_helper(helper, _sse_helper_source([]))
    client = SubprocessNativeEgressClient(helper)
    try:
        response = await client.request(
            NativeEgressRequest("GET", "https://example.test", {}, None, sse=NativeSseOptions(1, 1024))
        )
        with anyio.CancelScope() as scope:
            scope.cancel()
            await response.aclose()
        assert not client._streams
        assert client._process is not None and client._process.returncode is None
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_native_request_cancelled_before_head_unregisters_stream_in_cancelled_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = tmp_path / "native-helper"
    _write_helper(
        helper,
        """#!/usr/bin/env python3
for command in commands():
    if command["type"] == "cancel":
        print(json.dumps({"type": "cancelled", "request_id": command["request_id"]}), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    sent = asyncio.Event()
    original_send = client._send_command

    async def send(process, generation, command, *, payload=None):
        await original_send(process, generation, command, payload=payload)
        if command.get("type") == "request":
            sent.set()

    monkeypatch.setattr(client, "_send_command", send)
    scope_ready: asyncio.Future[anyio.CancelScope] = asyncio.get_running_loop().create_future()

    async def request() -> None:
        with anyio.CancelScope() as scope:
            scope_ready.set_result(scope)
            await client.request(NativeEgressRequest("POST", "https://example.test", {}, None, timeout_seconds=None))

    task = asyncio.create_task(request())
    try:
        scope = await scope_ready
        await asyncio.wait_for(sent.wait(), timeout=2)
        scope.cancel()
        await asyncio.wait_for(task, timeout=2)
        assert not client._streams
        assert client._process is not None and client._process.returncode is None
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await client.aclose()


def test_bounded_event_queue_trips_on_bytes_and_releases_bytes_on_get(monkeypatch: pytest.MonkeyPatch) -> None:
    # Payload accounting in isolation; the per-item overhead has its own test.
    monkeypatch.setattr(native_egress_module, "_NATIVE_QUEUED_ITEM_OVERHEAD_BYTES", 0)
    queue = native_egress_module._ByteBudgetQueue(max_bytes=10, item_size=native_egress_module._event_payload_size)
    queue.put_nowait({"type": "chunk", "data": "abcd"})
    queue.put_nowait({"type": "sse", "text": "efgh"})
    assert queue.queued_bytes == 8
    # The incoming event counts: 8 queued + 3 would exceed the 10-byte budget.
    with pytest.raises(asyncio.QueueFull):
        queue.put_nowait({"type": "chunk", "data": "klm"})
    queue.put_nowait({"type": "chunk", "data": "ij"})  # exactly 10 bytes fills the budget
    assert queue.queued_bytes == 10
    # Zero-byte terminals at exactly the budget are still accepted.
    queue.put_nowait({"type": "end"})
    queue.put_nowait({"type": "cancelled"})
    assert queue.get_nowait() == {"type": "chunk", "data": "abcd"}
    assert queue.queued_bytes == 6
    with pytest.raises(asyncio.QueueFull):
        queue.put_nowait({"type": "chunk", "data": "wxyz!"})  # 6 + 5 > 10
    queue.put_nowait({"type": "chunk", "data": "wxyz"})  # 6 + 4 == 10
    while not queue.empty():
        queue.get_nowait()
    assert queue.queued_bytes == 0
    queue.put_nowait(RuntimeError("x"))
    assert queue.queued_bytes == 0
    queue.get_nowait()
    # Text payloads are measured in UTF-8 bytes, not code points.
    queue.put_nowait({"type": "sse", "text": "\u00e9\u00e9"})
    assert queue.queued_bytes == 4
    # Interpreted event metadata consumes the same byte budget as its text.
    interpreted = {"type": "responses_event", "text": "hi", "event_type": "\u00e9\u00e9"}
    queue.put_nowait(interpreted)
    assert queue.queued_bytes == 10
    with pytest.raises(asyncio.QueueFull):
        queue.put_nowait(interpreted)
    queue.get_nowait()
    assert queue.get_nowait() == interpreted
    assert queue.queued_bytes == 0
    # WebSocket IPC also embeds the original JSON object. Both copies count.
    websocket_event = {"type": "websocket_responses_text", "text": "{}", "payload": {}, "event_type": None}
    queue.put_nowait(websocket_event)
    queue.put_nowait(websocket_event)
    assert queue.queued_bytes == 8
    with pytest.raises(asyncio.QueueFull):
        queue.put_nowait(websocket_event)
    queue.get_nowait()
    queue.get_nowait()
    assert queue.queued_bytes == 0
    routed_event = {**websocket_event, "payload_response_id": "é", "sequence_number": -17}
    queue.put_nowait(routed_event)
    assert queue.queued_bytes == 9
    with pytest.raises(asyncio.QueueFull):
        queue.put_nowait(websocket_event)
    queue.get_nowait()
    assert queue.queued_bytes == 0
    # A lone event larger than the whole budget is accepted at an empty queue
    # (the SSE event size cap bounds it), so a single big chunk never fails;
    # anything but a zero-byte event is then rejected until it drains.
    big = native_egress_module._ByteBudgetQueue(max_bytes=10, item_size=native_egress_module._event_payload_size)
    big.put_nowait({"type": "chunk", "data": "x" * 64})
    with pytest.raises(asyncio.QueueFull):
        big.put_nowait({"type": "chunk", "data": "y"})
    big.put_nowait({"type": "end"})


def test_bounded_event_queue_charges_per_item_overhead_instead_of_counting_events() -> None:
    overhead = native_egress_module._NATIVE_QUEUED_ITEM_OVERHEAD_BYTES
    queue = native_egress_module._ByteBudgetQueue(
        max_bytes=3 * (overhead + 1), item_size=native_egress_module._event_payload_size
    )
    for _ in range(3):
        queue.put_nowait({"type": "chunk", "data": "x"})
    assert queue.queued_bytes == 3 * (overhead + 1)
    # Many tiny items exhaust the budget through their overhead alone.
    with pytest.raises(asyncio.QueueFull):
        queue.put_nowait({"type": "chunk", "data": "x"})
    # Control and terminal items carry no payload and are never charged.
    for _ in range(10_000):
        queue.put_nowait({"type": "end"})
    assert queue.queued_bytes == 3 * (overhead + 1)
    queue.get_nowait()
    assert queue.queued_bytes == 2 * (overhead + 1)


def test_websocket_message_size_counts_retained_payload_bytes() -> None:
    size = native_egress_module._websocket_message_size
    assert size(NativeWebSocketMessage(kind="text", text="\u00e9\u00e9")) == 4
    # An interpreted Responses message keeps its decoded payload beside the text.
    assert size(NativeWebSocketMessage(kind="text", text="{}", responses_interpreted=True, payload={})) == 4
    assert size(NativeWebSocketMessage(kind="binary", data=b"\x00\xff\x01")) == 3
    assert size(NativeWebSocketMessage(kind="close", close_code=1000, close_reason="done")) == 4
    assert size(NativeWebSocketMessage(kind="close", close_code=1000)) == 0
    assert size(RuntimeError("terminal")) == 0


def test_websocket_send_acknowledgement_wait_grows_with_the_payload() -> None:
    timeout = native_egress_module._websocket_command_timeout_seconds
    base = native_egress_module._NATIVE_WEBSOCKET_COMMAND_TIMEOUT_SECONDS

    assert timeout(None) == base
    assert timeout(b"") == base
    assert timeout(bytes(1024 * 1024)) == base + 1.0
    assert timeout(bytes(64 * 1024 * 1024)) == base + 64.0


def _websocket_burst_helper_source(*, frames: int, frame_text: str, acknowledge: bool) -> str:
    return f"""#!/usr/bin/env python3
import json
import sys

for command in commands():
    request_id = command["request_id"]
    kind = command["type"]
    if kind == "websocket_connect":
        print(json.dumps({{
            "type": "websocket_open", "request_id": request_id, "status": 101, "headers": [],
        }}), flush=True)
    elif kind == "websocket_send_text":
        out = []
        for index in range({frames}):
            text = json.dumps({{"type": "response.output_text.delta", "delta": {frame_text!r}, "n": index}})
            out.append(json.dumps({{
                "type": "websocket_responses_text", "request_id": request_id, "text": text,
                "event_type": "response.output_text.delta", "payload": json.loads(text),
                "payload_response_id": "r1", "sequence_number": index,
            }}))
        if {acknowledge!r}:
            out.append(json.dumps({{
                "type": "websocket_sent", "request_id": request_id, "command_id": command["command_id"],
            }}))
        sys.stdout.write("\\n".join(out) + "\\n")
        sys.stdout.flush()
    elif kind == "websocket_close":
        print(json.dumps({{
            "type": "websocket_sent", "request_id": request_id, "command_id": command["command_id"],
        }}), flush=True)
        print(json.dumps({{
            "type": "websocket_close", "request_id": request_id,
            "code": command["code"], "reason": command["reason"],
        }}), flush=True)
    elif kind == "cancel":
        print(json.dumps({{"type": "cancelled", "request_id": request_id}}), flush=True)
"""


def _responses_websocket_request() -> NativeWebSocketRequest:
    return NativeWebSocketRequest(
        url="wss://example.test/codex/responses",
        headers={},
        connect_timeout_seconds=2,
        max_message_bytes=16 * 1024 * 1024,
        interpret_responses=True,
    )


@pytest.mark.asyncio
async def test_native_websocket_burst_drains_and_acknowledges_while_messages_are_queued(tmp_path: Path) -> None:
    """Upstream can release a whole held-back answer as one burst of thousands
    of deltas before the relay reads. The former 64- and later 4096-message
    caps failed exactly this healthy-but-late consumer."""
    helper = tmp_path / "native-helper"
    _write_helper(helper, _websocket_burst_helper_source(frames=8000, frame_text="delta", acknowledge=True))
    client = SubprocessNativeEgressClient(helper)
    websocket = await client.websocket(_responses_websocket_request())

    # The acknowledgement follows all 8000 messages; it must resolve while
    # every one of them is still waiting for the consumer.
    await asyncio.wait_for(websocket.send_text('{"type":"response.create"}'), timeout=5.0)
    assert websocket._messages.qsize() == 8000

    sequences = [(await websocket.receive()).routing for _ in range(8000)]
    assert sequences == [NativeWebSocketRoutingMetadata("r1", index) for index in range(8000)]
    assert websocket._messages.queued_bytes == 0
    await websocket.close()
    await asyncio.wait_for(client.aclose(), timeout=2.0)


@pytest.mark.asyncio
async def test_native_websocket_stalled_consumer_fails_at_the_message_byte_budget(tmp_path: Path) -> None:
    helper = tmp_path / "native-helper"
    # Each interpreted ~1 MiB frame counts twice (text plus decoded payload),
    # so 24 frames exceed the 32 MiB budget.
    _write_helper(
        helper,
        _websocket_burst_helper_source(frames=24, frame_text="x" * (1024 * 1024), acknowledge=False),
    )
    client = SubprocessNativeEgressClient(helper)
    websocket = await client.websocket(_responses_websocket_request())

    with pytest.raises(NativeEgressTransportError) as send_error:
        await asyncio.wait_for(websocket.send_text('{"type":"response.create"}'), timeout=10.0)
    assert send_error.value.failure_phase == "consumer_backpressure"
    assert send_error.value.queue_name == "websocket_messages"
    with pytest.raises(NativeEgressTransportError) as receive_error:
        await asyncio.wait_for(websocket.receive(), timeout=2.0)
    assert receive_error.value is send_error.value
    await asyncio.wait_for(client.aclose(), timeout=2.0)


@pytest.mark.asyncio
async def test_burst_of_small_events_does_not_trip_the_queue_while_the_consumer_drains(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hundreds of tiny framed deltas buffered in the helper pipe must not fail
    a healthy consumer (the pre-budget 64-event cap did exactly that on a
    saturated event loop, #2167)."""
    monkeypatch.setattr(
        native_egress_module,
        "_NATIVE_STREAM_QUEUE_BYTES_LIMIT",
        64 * native_egress_module._NATIVE_QUEUED_ITEM_OVERHEAD_BYTES,
    )
    helper = tmp_path / "native-helper"
    _write_helper(
        helper,
        """#!/usr/bin/env python3
import base64
import json
import sys
for command in commands():
    request_id = command["request_id"]
    if command["type"] == "cancel":
        print(json.dumps({"type": "cancelled", "request_id": request_id}), flush=True)
        continue
    print(json.dumps({
        "type": "head", "request_id": request_id, "status": 200,
        "http_version": "HTTP/2.0", "headers": [],
    }), flush=True)
    out = []
    for _ in range(2000):
        out.append(json.dumps({
            "type": "chunk", "request_id": request_id,
            "data": base64.b64encode(b"delta").decode(),
        }))
    out.append(json.dumps({"type": "end", "request_id": request_id}))
    sys.stdout.write("\\n".join(out) + "\\n")
    sys.stdout.flush()
""",
    )
    client = SubprocessNativeEgressClient(helper)
    response = await client.request(
        NativeEgressRequest(account_id=None, method="GET", url="https://example.test/burst", headers={})
    )
    body = await asyncio.wait_for(response.read(), timeout=5.0)
    assert body == b"delta" * 2000
    await asyncio.wait_for(client.aclose(), timeout=2.0)


@pytest.mark.asyncio
async def test_response_landing_exactly_on_the_byte_budget_still_completes(tmp_path: Path) -> None:
    """16 chunks of (2 MiB - per-item overhead) base64 payload charge exactly the
    32 MiB budget; the zero-byte ``end`` that follows must still be accepted so
    the complete response is delivered once the consumer drains."""
    assert native_egress_module._NATIVE_QUEUED_ITEM_OVERHEAD_BYTES == 1024
    helper = tmp_path / "native-helper"
    _write_helper(
        helper,
        """#!/usr/bin/env python3
import base64
import json
import sys
for command in commands():
    request_id = command["request_id"]
    if command["type"] == "cancel":
        print(json.dumps({"type": "cancelled", "request_id": request_id}), flush=True)
        continue
    print(json.dumps({
        "type": "head", "request_id": request_id, "status": 200,
        "http_version": "HTTP/2.0", "headers": [],
    }), flush=True)
    chunk = base64.b64encode(b"z" * 1572096).decode()  # 2 MiB - 1 KiB of base64
    assert len(chunk) == 2 * 1024 * 1024 - 1024
    for _ in range(16):
        print(json.dumps({"type": "chunk", "request_id": request_id, "data": chunk}), flush=True)
    print(json.dumps({"type": "end", "request_id": request_id}), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    response = await client.request(
        NativeEgressRequest(account_id=None, method="GET", url="https://example.test/exact", headers={})
    )
    await asyncio.sleep(1.0)  # let the whole body queue up before the consumer reads
    body = await asyncio.wait_for(response.read(), timeout=10.0)
    assert len(body) == 16 * 1572096
    await asyncio.wait_for(client.aclose(), timeout=2.0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "events",
    [
        [{"type": "responses_event", "text": "data: {}\n\n", "more": False}],
        [{"type": "responses_event", "text": "x", "more": False, "event_type": 1, "python_normalization": False}],
        [
            {
                "type": "responses_event",
                "text": "x",
                "more": True,
                "event_type": "response.completed",
                "python_normalization": False,
            }
        ],
        [{"type": "responses_event", "text": "x", "more": False, "event_type": None, "python_normalization": "false"}],
        [
            {
                "type": "responses_event",
                "text": "x",
                "more": False,
                "event_type": "é" * (8 * 1024 + 1),
                "python_normalization": False,
            }
        ],
        [{"type": "responses_event", "text": "x", "more": True, "event_type": None, "python_normalization": True}],
        [
            {
                "type": "responses_event",
                "text": "x" * (16 * 1024 + 1),
                "more": False,
                "event_type": None,
                "python_normalization": False,
            }
        ],
        [
            {
                "type": "responses_event",
                "text": "unfinished",
                "more": True,
                "event_type": None,
                "python_normalization": False,
            },
            {"type": "end"},
        ],
        [{"type": "sse", "text": "data: {}\n\n", "more": False}],
        *[
            [
                {
                    "type": "responses_event",
                    "text": "data: {}\n\n",
                    "more": more,
                    "event_type": kind,
                    "python_normalization": False,
                    "stream_complete": complete,
                }
            ]
            for more, kind, complete in [
                (False, "response.completed", None),
                (False, "response.completed", 1),
                (False, "response.completed", "true"),
                (True, None, True),
                (False, "response.output_text.delta", True),
                (False, "error", True),
            ]
        ],
    ],
)
async def test_interpreted_sse_rejects_invalid_metadata_without_replay(
    tmp_path: Path, events: list[dict[str, object]]
) -> None:
    helper = tmp_path / "native-helper"
    for event in events:
        if event.get("type") == "responses_event":
            event.setdefault("stream_complete", False)
    source = _sse_helper_source(events).replace('"interpret_responses": False', '"interpret_responses": True')
    _write_helper(helper, source)
    client = SubprocessNativeEgressClient(helper)
    try:
        response = await client.request(
            NativeEgressRequest(
                "GET", "https://example.test", {}, None, sse=NativeSseOptions(1, 1024, interpret_responses=True)
            )
        )
        with pytest.raises(NativeEgressProtocolError):
            async for _ in response.iter_sse_events():
                pass
        assert client._request_sequence == 1
        assert not client._streams
    finally:
        await client.aclose()


async def test_native_response_releases_registration_when_cancel_waits_for_write_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = tmp_path / "native-helper"
    _write_helper(helper, _echo_helper_source())
    client = SubprocessNativeEgressClient(helper)
    monkeypatch.setattr(native_egress_module, "_NATIVE_CANCEL_TIMEOUT_SECONDS", 0.03)
    try:
        response = await client.request(
            NativeEgressRequest(
                account_id=None, method="GET", url="https://example.test/slow", headers={"accept": "text/event-stream"}
            )
        )
        process = client._process
        task: asyncio.Task[None] | None = None
        try:
            async with client._write_lock:
                task = asyncio.create_task(response.aclose())
                await asyncio.wait_for(asyncio.shield(task), timeout=0.5)
                assert not client._streams
                assert client._process is process
        finally:
            if task is not None:
                await asyncio.gather(task, return_exceptions=True)
    finally:
        await client.aclose()


async def test_native_request_dispatch_times_out_when_real_helper_stops_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = tmp_path / "native-helper"
    _write_helper(
        helper,
        """#!/usr/bin/env python3
import time
time.sleep(30)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    monkeypatch.setattr(native_egress_module, "_NATIVE_CANCEL_TIMEOUT_SECONDS", 0.05)
    process, _generation = await client._ensure_process()
    task = asyncio.create_task(
        client.request(
            NativeEgressRequest(
                account_id=None, method="POST", url="https://example.test/slow", headers={}, body=b"x" * (1024 * 1024)
            )
        )
    )
    try:
        with pytest.raises(NativeEgressTransportError, match="command dispatch timed out") as exc:
            await asyncio.wait_for(asyncio.shield(task), timeout=1.0)
        assert exc.value.failure_phase == "helper_write"
        assert not exc.value.retryable_same_contract
        assert exc.value.is_dispatch_timeout is True
        assert not client._streams
        await asyncio.wait_for(process.wait(), timeout=1.0)
    finally:
        # Make both the broken and repaired paths reap the synthetic child.
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
        await asyncio.gather(task, return_exceptions=True)
        await client.aclose()


async def test_native_cancel_ack_timeout_is_not_extended_by_more_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = tmp_path / "native-helper"
    _write_helper(
        helper,
        """#!/usr/bin/env python3
import time

request = json.loads(sys.stdin.readline())
request_id = request["request_id"]
print(json.dumps({
    "type": "head", "request_id": request_id, "status": 200,
    "http_version": "HTTP/2.0", "headers": [],
}), flush=True)
assert json.loads(sys.stdin.readline()) == {"type": "cancel", "request_id": request_id}
for _ in range(100):
    print(json.dumps({"type": "chunk", "request_id": request_id, "data": "eA=="}), flush=True)
    time.sleep(0.01)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    monkeypatch.setattr(native_egress_module, "_NATIVE_CANCEL_TIMEOUT_SECONDS", 0.08)
    try:
        response = await client.request(
            NativeEgressRequest(account_id=None, method="GET", url="https://example.test/slow", headers={})
        )
        task = asyncio.create_task(response.aclose())
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=0.6)
            assert not client._streams
        finally:
            await asyncio.gather(task, return_exceptions=True)
    finally:
        await client.aclose()


async def test_native_cancel_request_releases_registration_when_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = tmp_path / "native-helper"
    _write_helper(
        helper,
        """#!/usr/bin/env python3
import time

request = json.loads(sys.stdin.readline())
request_id = request["request_id"]
print(json.dumps({
    "type": "head", "request_id": request_id, "status": 200,
    "http_version": "HTTP/2.0", "headers": [],
}), flush=True)
assert json.loads(sys.stdin.readline()) == {"type": "cancel", "request_id": request_id}
time.sleep(30)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    monkeypatch.setattr(native_egress_module, "_NATIVE_CANCEL_TIMEOUT_SECONDS", 1.0)
    try:
        response = await client.request(
            NativeEgressRequest(account_id=None, method="GET", url="https://example.test/slow", headers={})
        )
        assert client._streams
        task = asyncio.create_task(response.aclose())
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not client._streams
    finally:
        await client.aclose()
