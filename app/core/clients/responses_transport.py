"""Per-create transport selection behind the Responses connection contract."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine, Mapping
from contextlib import aclosing
from dataclasses import replace

from app.core.clients.proxy import ProxyResponseError
from app.core.clients.proxy_websocket import UpstreamWebSocket, UpstreamWebSocketMessage
from app.core.errors import SYNTHETIC_TRANSPORT_FAILURE_MARKER, synthetic_stream_failure_event
from app.core.openai.subagent_messages import UPSTREAM_NAMESPACE, restore_native_collaboration
from app.core.utils.request_id import get_request_id
from app.core.utils.sse import ParsedSseBlock, parse_sse_data_json, parse_sse_data_json_text

logger = logging.getLogger(__name__)

_HTTP_TERMINAL_EVENT_TYPES = frozenset({"response.completed", "response.failed", "response.incomplete", "error"})


def utf8_size(text: str) -> int:
    """Return the UTF-8 size of ``text`` without encoding an ASCII string.

    ``str.isascii`` reads a flag CPython keeps on every string, so ASCII
    frames (every ``ensure_ascii`` frame the proxy builds) cost no copy.
    """
    return len(text) if text.isascii() else len(text.encode("utf-8"))


def _restore_native_collaboration_message(message: UpstreamWebSocketMessage) -> UpstreamWebSocketMessage:
    """Return the client's collaboration names for one upstream frame."""
    if message.kind != "text" or message.text is None or UPSTREAM_NAMESPACE not in message.text:
        return message
    payload = message.payload if message.payload is not None else parse_sse_data_json_text(message.text)
    restored = restore_native_collaboration(payload) if payload is not None else None
    if not isinstance(restored, dict):
        return message
    return replace(
        message,
        text=json.dumps(restored, separators=(",", ":")),
        payload=restored if message.payload is not None else None,
    )


class ResponsesTransport:
    """Merge HTTP SSE turns and WS events without changing the downstream socket.

    The owner already enforces turn admission and associates response IDs with
    reservations. A one-event queue propagates downstream backpressure to HTTP;
    every producer is owned and joined by close(). No sent turn is retried here.

    The upstream announces its message limit at the WebSocket handshake. A
    connected socket keeps the ceiling ``socket_max_frame_bytes`` reads from
    it. ``predial_max_frame_bytes`` decides whether a socket is worth dialing
    for a frame, and the dialed socket's own ceiling then selects the route.
    It returns ``None`` while no limit is known, and the socket is dialed to
    read it.
    """

    def __init__(
        self,
        websocket: UpstreamWebSocket | None,
        *,
        connect: Callable[[], Awaitable[UpstreamWebSocket]],
        stream_http: Callable[[str], AsyncGenerator[str, None]],
        predial_max_frame_bytes: Callable[[], int | None],
        socket_max_frame_bytes: Callable[[UpstreamWebSocket], int],
    ) -> None:
        self._websocket: UpstreamWebSocket | None = None
        self._websocket_max_frame_bytes: int | None = None
        self._connect = connect
        self._stream_http = stream_http
        self._predial_max_frame_bytes = predial_max_frame_bytes
        self._socket_max_frame_bytes = socket_max_frame_bytes
        self._events: asyncio.Queue[UpstreamWebSocketMessage] = asyncio.Queue(maxsize=1)
        self._tasks: set[asyncio.Task[None]] = set()
        self._reader: asyncio.Task[None] | None = None
        self._closed = False
        self._websocket_ended = False
        self._send_lock = asyncio.Lock()
        self._http_idle = asyncio.Event()
        self._http_idle.set()
        # The single in-flight HTTP turn, so a client interrupt can cancel it.
        self._http_task: asyncio.Task[None] | None = None
        self._http_response_id: str | None = None
        self._http_output: list[object] = []
        self._http_terminal_relayed = False
        if websocket is not None:
            self._adopt(websocket)

    def _adopt(self, websocket: UpstreamWebSocket) -> None:
        self._websocket = websocket
        self._websocket_max_frame_bytes = self._socket_max_frame_bytes(websocket)

    def max_frame_bytes(self) -> int | None:
        """Largest ``response.create`` frame this connection sends over WebSocket.

        The limit of the socket it holds, or the one that decides whether a
        socket is dialed while it holds none. ``None`` means it holds no socket
        and no limit is known, so the next frame dials one.
        """
        if self._websocket_max_frame_bytes is not None:
            return self._websocket_max_frame_bytes
        return self._predial_max_frame_bytes()

    def _within_frame_limit(self, frame_bytes: int) -> bool:
        limit = self.max_frame_bytes()
        return limit is None or frame_bytes <= limit

    def _spawn(self, coroutine: Coroutine[None, None, None]) -> asyncio.Task[None]:
        task = asyncio.create_task(coroutine, name="responses-transport-relay")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _read_websocket(self, websocket: UpstreamWebSocket) -> None:
        try:
            while True:
                message = _restore_native_collaboration_message(await websocket.receive())
                if message.kind in {"close", "closed", "error"}:
                    self._websocket_ended = True
                    # A WS close cannot cancel an independently running HTTP
                    # turn. Let its terminal event settle before retiring the
                    # shared connection in the service relay.
                    await self._http_idle.wait()
                await self._events.put(message)
                if message.kind in {"close", "closed", "error"}:
                    return
        except Exception:
            self._websocket_ended = True
            logger.exception("Responses websocket reader failed")
            await self._http_idle.wait()
            await self._events.put(UpstreamWebSocketMessage(kind="error", error="Upstream websocket read failed"))

    async def _put_http_event(
        self,
        payload: Mapping[str, object],
        *,
        failure_phase: str | None = None,
        failure_detail: str | None = None,
    ) -> None:
        # The relay is the WebSocket client boundary: the internal synthetic
        # transport-failure marker stays on this side, its attribution travels
        # on the message for the request log.
        frame = {key: value for key, value in payload.items() if key != SYNTHETIC_TRANSPORT_FAILURE_MARKER}
        await self._events.put(
            UpstreamWebSocketMessage(
                kind="text",
                text=json.dumps(frame, separators=(",", ":")),
                transport="http",
                failure_phase=failure_phase,
                failure_detail=failure_detail,
            )
        )
        if payload.get("type") in _HTTP_TERMINAL_EVENT_TYPES:
            self._http_terminal_relayed = True

    async def _read_http(self, text: str) -> None:
        self._http_response_id = get_request_id()
        self._http_output = []
        self._http_terminal_relayed = False
        try:
            async with aclosing(self._stream_http(text)) as events:
                async for block in events:
                    payload = parse_sse_data_json(block)
                    if payload is not None:
                        response = payload.get("response")
                        if isinstance(response, dict):
                            event_response_id = response.get("id")
                            if isinstance(event_response_id, str):
                                self._http_response_id = event_response_id
                        if payload.get("type") == "response.output_item.done" and "item" in payload:
                            self._http_output.append(payload["item"])
                        if isinstance(block, ParsedSseBlock):
                            await self._put_http_event(
                                payload,
                                failure_phase=block.failure_phase,
                                failure_detail=block.failure_detail,
                            )
                        else:
                            await self._put_http_event(payload)
        except ProxyResponseError as exc:
            error = exc.payload["error"]
            await self._put_http_event(
                synthetic_stream_failure_event(
                    error.get("code") or "upstream_error",
                    error.get("message") or "Upstream HTTP request failed",
                    error_type=error.get("type") or "server_error",
                    response_id=self._http_response_id,
                    error_param=error.get("param"),
                ),
                failure_phase=exc.failure_phase,
                failure_detail=exc.failure_detail,
            )
        except Exception as exc:
            logger.exception("Responses HTTP relay failed")
            await self._put_http_event(
                synthetic_stream_failure_event(
                    "upstream_reset",
                    "Upstream HTTP stream failed",
                    response_id=self._http_response_id,
                ),
                failure_phase="upstream",
                failure_detail=type(exc).__name__,
            )

    async def interrupt_http(self, response_id: str) -> bool:
        """Interrupt the in-flight HTTP turn the way upstream interrupts a WS turn.

        HTTP has no interrupt frame, so the stream is cancelled locally and the
        turn ends with ``response.incomplete`` (reason ``interrupted``) carrying
        the output items already completed. Returns False, without side
        effects, when that response is not the in-flight HTTP turn or its
        terminal event has already been relayed.
        """
        task = self._http_task
        if task is None or task.done() or self._http_response_id != response_id:
            return False
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        if self._http_terminal_relayed:
            return False
        await self._put_http_event(
            {
                "type": "response.incomplete",
                "response": {
                    "id": response_id,
                    "object": "response",
                    "status": "incomplete",
                    "incomplete_details": {"reason": "interrupted"},
                    "output": list(self._http_output),
                },
            }
        )
        return True

    async def send_text(self, text: str) -> None:
        async with self._send_lock:
            await self._check_send_open()
            frame_bytes = utf8_size(text)
            if self._within_frame_limit(frame_bytes):
                # A socket dialed here announces its own ceiling, which may
                # differ from the one that justified dialing. Decide the route
                # once the socket that would carry the frame is known.
                websocket = await self._connected_websocket()
                if self._within_frame_limit(frame_bytes):
                    # Read before sending, so a close the peer sends during
                    # the upload reaches the owner.
                    if self._reader is None:
                        self._reader = self._spawn(self._read_websocket(websocket))
                    await websocket.send_text(text)
                    return
            # Serialize HTTP turns on this connection. Unlike a native WS
            # send, each HTTP turn allocates a response and producer task.
            await self._http_idle.wait()
            await self._check_send_open()
            logger.info(
                "responses_transport_selected transport=http reason=frame_size bytes=%s limit=%s",
                frame_bytes,
                self.max_frame_bytes(),
            )
            self._http_idle.clear()
            self._http_task = self._spawn(self._read_http(text))
            self._http_task.add_done_callback(lambda _: self._http_idle.set())

    async def _check_send_open(self) -> None:
        if self._closed:
            raise RuntimeError("Responses connection is closed")
        if self._websocket_ended:
            # Do not dispatch another turn behind a pending close event. Wait
            # for the independent HTTP owner before the service retires this
            # connection and retries the still-unsent request.
            await self._http_idle.wait()
            raise RuntimeError("Upstream websocket has closed")

    async def _connected_websocket(self) -> UpstreamWebSocket:
        websocket = self._websocket
        if websocket is None:
            websocket = await self._connect()
            if self._closed:
                await websocket.close()
                raise RuntimeError("Responses connection closed during websocket connect")
            self._adopt(websocket)
        return websocket

    async def send_bytes(self, data: bytes) -> None:
        async with self._send_lock:
            await self._check_send_open()
            websocket = await self._connected_websocket()
            if self._reader is None:
                self._reader = self._spawn(self._read_websocket(websocket))
            await websocket.send_bytes(data)

    async def receive(self) -> UpstreamWebSocketMessage:
        if not self._closed and self._websocket is not None and self._reader is None:
            self._reader = self._spawn(self._read_websocket(self._websocket))
        return await self._events.get()

    def response_header(self, name: str) -> str | None:
        return self._websocket.response_header(name) if self._websocket is not None else None

    def archive_received(self, message: UpstreamWebSocketMessage) -> None:
        # HTTP is archived by stream_responses at its own wire boundary.
        if message.transport == "websocket":
            archive = getattr(self._websocket, "archive_received", None)
            if callable(archive):
                archive(message)

    @property
    def upstream_proxy_route_mode(self) -> str | None:
        return getattr(self._websocket, "upstream_proxy_route_mode", None)

    @property
    def upstream_proxy_pool_id(self) -> str | None:
        return getattr(self._websocket, "upstream_proxy_pool_id", None)

    @property
    def upstream_proxy_endpoint_id(self) -> str | None:
        return getattr(self._websocket, "upstream_proxy_endpoint_id", None)

    @property
    def upstream_proxy_fallback_used(self) -> bool | None:
        return getattr(self._websocket, "upstream_proxy_fallback_used", None)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self._closed = True
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._http_idle.set()
        if self._websocket is not None:
            await self._websocket.close(code=code, reason=reason)
        # Wake an idle receive without allowing a full event queue to block close.
        while not self._events.empty():
            self._events.get_nowait()
        self._events.put_nowait(UpstreamWebSocketMessage(kind="closed", close_code=code, close_reason=reason))
