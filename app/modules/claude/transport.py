"""Bounded Claude SSE transport, using the shared source connection owner."""

from __future__ import annotations

import contextlib
import logging
import math
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import cast

import aiohttp
from pydantic import ValidationError

from app.core.clients.http import lease_model_source_session
from app.core.clients.proxy import _iter_sse_events
from app.core.clients.stream_errors import StreamEventTooLargeError, StreamIdleTimeoutError
from app.core.clock import REAL_CLOCK, REAL_SCHEDULER, Clock, Scheduler
from app.core.types import JsonValue
from app.core.utils.sse import format_sse_event, parse_sse_data_json
from app.modules.claude.cache_lineage import CACHE_LINEAGE, report_cache_diagnosis
from app.modules.claude.capabilities import served_model_substituted
from app.modules.claude.credentials import ClaudeError
from app.modules.claude.dispatch import PreparedClaudeRequest
from app.modules.claude.failover import classify_refusals
from app.modules.claude.identity import require_current_identity
from app.modules.claude.native import NativeObserver, usage_totals
from app.modules.claude.observations import record_headers
from app.modules.claude.recovery import historical_recovery
from app.modules.claude.refusals import record_refused_response
from app.modules.claude.request import cache_write_ttl
from app.modules.claude.resources import record_origins
from app.modules.claude.responses import ResponsesProjection, Usage
from app.modules.claude.wire import WireBody, encode, send, serialize
from app.modules.model_sources.forwarding import (
    SOURCE_FIRST_FRAME_DEADLINE_SECONDS,
    ModelSourceForwardingError,
    SourceResponsesCompletion,
    SourceResponsesStream,
    SourceStreamTransport,
    SourceStreamUsageParser,
    SourceTimings,
    SourceUsage,
    SourceUsageHolder,
    _open_source_stream,
    _read_error_body,
    _redact_json_value,
    _response_json,
    _source_client_timeout,
    _timeout_error,
    source_stream_idle_seconds,
    unreachable_error,
    wait_out_network_outage,
)

# Anthropic can hold its response headers until it has processed the prompt, so a
# large uncached prompt legitimately outlasts the Responses header deadline. The
# bound follows agent-lb's Anthropic first-byte budget (opencodex: 200 s,
# OmniRoute and sub2api: 600 s); the first-frame and stream-idle bounds still apply.
CLAUDE_HEADER_DEADLINE_SECONDS = 180.0

# Anthropic can accept a stream with 200 and refuse it before any content. These
# errors carry the status the same refusal has on the wire, so recovery treats both alike.
_STARTUP_REFUSAL_STATUS = {"overloaded_error": 529, "rate_limit_error": 429}


def _failure(code: str, message: str) -> ModelSourceForwardingError:
    return ModelSourceForwardingError(
        status_code=502,
        payload={
            "error": {
                "type": "upstream_error",
                "code": code,
                "message": message,
            }
        },
    )


logger = logging.getLogger(__name__)


async def open_responses(
    prepared: PreparedClaudeRequest,
    projection: ResponsesProjection | None,
    *,
    scheduler: Scheduler = REAL_SCHEDULER,
    clock: Clock = REAL_CLOCK,
) -> SourceResponsesStream:
    try:
        return await _open_responses(prepared, projection, scheduler=scheduler, clock=clock)
    except ModelSourceForwardingError as exc:
        if prepared.ingress_body is not None:
            raise
        recovered = historical_recovery(prepared.body, exc, readable_history=prepared.require_complete_history)
        if recovered is None or prepared.budget.remaining == 0:
            raise
    logger.info("claude_signature_recovery source_id=%s attempt=1", prepared.source.id)
    try:
        result = await _open_responses(replace(prepared, body=recovered), projection, scheduler=scheduler, clock=clock)
    except ModelSourceForwardingError:
        logger.info("claude_signature_recovery source_id=%s outcome=rejected", prepared.source.id)
        raise
    logger.info("claude_signature_recovery source_id=%s outcome=stream_opened", prepared.source.id)
    return result


async def _open_responses(
    prepared: PreparedClaudeRequest,
    projection: ResponsesProjection | None,
    *,
    scheduler: Scheduler = REAL_SCHEDULER,
    clock: Clock = REAL_CLOCK,
) -> SourceResponsesStream:
    from app.modules.claude.threads import MessageThread, normalize_thread_error, record_message

    thread = MessageThread.parse(prepared.body) if projection is None else None
    await require_current_identity(prepared.source.id, prepared.identity_generation)
    # SSE is also used for downstream non-stream requests. It provides native
    # liveness pings during long thinking without inventing output progress.
    payload = {**prepared.body, "stream": True}
    prepared.budget.consume()
    secret = prepared.headers["authorization"].removeprefix("Bearer ")
    requested_at = datetime.now(UTC)
    prepared.budget.requested_at = requested_at
    started_at = clock.monotonic()
    holder = SourceUsageHolder()
    native_timing = SourceStreamUsageParser(holder, response_shape="claude", clock=clock, started_at=started_at)

    async def open_stream(body: WireBody) -> tuple[contextlib.AsyncExitStack, aiohttp.ClientResponse]:
        stack, response, _ = await wait_out_network_outage(
            prepared.source,
            lambda: _open_source_stream(
                prepared.source,
                "/v1/messages?beta=true",
                payload,
                encryptor=None,
                prepared_headers=body.headers(prepared.headers),
                prepared_body=body.data,
                header_deadline_seconds=CLAUDE_HEADER_DEADLINE_SECONDS,
                first_frame_deadline_seconds=None,
                scheduler=scheduler,
                clock=clock,
            ),
            scheduler=scheduler,
            clock=clock,
        )
        return stack, response

    plain = prepared.ingress_body if prepared.ingress_body is not None else serialize(payload)
    try:
        stack, response = await send(await encode(plain), prepared.budget, prepared.source.id, open_stream)
    except ModelSourceForwardingError as exc:
        await record_headers(
            prepared.source.id, prepared.credential_generation, exc.upstream_headers, requested_at=requested_at
        )
        safe_error = ModelSourceForwardingError(
            status_code=exc.status_code,
            payload=cast(
                dict[str, JsonValue],
                _redact_json_value(
                    {**exc.payload, "type": "error"} if projection is None else _responses_error(exc), secret
                ),
            ),
            upstream_status_code=exc.upstream_status_code,
            retry_after=exc.retry_after,
            timeout_phase=exc.timeout_phase,
            upstream_headers=exc.upstream_headers,
            pre_dispatch=exc.pre_dispatch,
        )
        raise normalize_thread_error(prepared.body, safe_error) from None
    transport = SourceStreamTransport(stack, scheduler=scheduler)
    cache_ttl = cache_write_ttl(prepared.body)
    native_observer = NativeObserver(holder, cache_ttl=cache_ttl)
    if projection is not None:
        projection.cache_ttl = cache_ttl
    observer = SourceStreamUsageParser(holder, response_shape="responses")
    events = _iter_sse_events(response, source_stream_idle_seconds(), 8 * 1024 * 1024)
    start_usage: JsonValue = None
    start_transformations: JsonValue = None
    start_message_id: JsonValue = None
    start_diagnostics: JsonValue = None
    try:
        await record_headers(
            prepared.source.id, prepared.credential_generation, response.headers, requested_at=requested_at
        )
        startup: list[str] = []
        startup_bytes = 0
        # message_start answers the request. Holding it for a refusal must not fail the
        # stream: from there only the idle bound applies, a full buffer releases it, and a
        # broken stream is reported in-stream with the usage it already carried.
        message_started = False
        held_failure: Exception | None = None
        startup_deadline = clock.monotonic() + SOURCE_FIRST_FRAME_DEADLINE_SECONDS
        while True:
            if message_started:
                try:
                    frame = await anext(events)
                except StopAsyncIteration:
                    break
                except Exception as exc:
                    held_failure = exc
                    break
            else:
                with scheduler.fail_after(startup_deadline - clock.monotonic()):
                    frame = await anext(events)
            native_timing.feed(frame.encode())
            if holder.first_frame_at is None:
                holder.first_frame_at = clock.monotonic()
            startup_bytes += len(frame.encode())
            buffer_full = len(startup) >= 32 or startup_bytes > 64 * 1024
            if buffer_full and not message_started:
                raise _failure("invalid_upstream_response", "Claude SSE startup exceeded its buffer limit")
            startup.append(frame)
            if buffer_full:
                break
            event = parse_sse_data_json(frame)
            if event is None:
                if all(not line.strip() or line.startswith(":") for line in frame.splitlines()):
                    continue
                break
            if event.get("type") == "ping":
                continue
            detail = event.get("error")
            if event.get("type") == "error" and isinstance(detail, dict):
                refusal_status = _STARTUP_REFUSAL_STATUS.get(str(detail.get("type")))
                if refusal_status is not None:
                    refusal = ModelSourceForwardingError(
                        status_code=refusal_status,
                        upstream_status_code=refusal_status,
                        payload=cast(dict[str, JsonValue], _redact_json_value(event, secret)),
                        retry_after=response.headers.get("Retry-After"),
                        upstream_headers=public_headers(response.headers),
                    )
                    if projection is not None:
                        refusal.payload = _responses_error(refusal)
                    raise refusal
            if event.get("type") == "message_start":
                message_started = True
                message = event.get("message")
                if isinstance(message, dict):
                    start_usage = message.get("usage")
                    start_transformations = message.get("input_transformations")
                    start_message_id = message.get("id")
                    start_diagnostics = message.get("diagnostics")
                    served = message.get("model")
                    requested = cast(str, payload["model"])
                    if isinstance(served, str) and served_model_substituted(requested, served):
                        logger.warning(
                            "claude_served_model_substituted source_id=%s conversation_id=%s "
                            "requested_model=%s served_model=%s",
                            prepared.source.id,
                            prepared.conversation_id,
                            requested,
                            served,
                        )
                # Anthropic reports a few output tokens here before it generates anything.
                if isinstance(message, dict) and message.get("content", []) == []:
                    continue
            break
    except BaseException as exc:
        try:
            await events.aclose()
        finally:
            await transport.aclose()
        if isinstance(exc, TimeoutError):
            raise _timeout_error(
                "first_frame",
                prepared.source,
                deadline=SOURCE_FIRST_FRAME_DEADLINE_SECONDS,
                elapsed=clock.monotonic() - started_at,
            ) from exc
        if isinstance(exc, (StopAsyncIteration, StreamIdleTimeoutError)):
            raise _failure("invalid_upstream_response", "Claude did not start an SSE response") from exc
        if isinstance(exc, (aiohttp.ClientError, StreamEventTooLargeError)):
            raise _failure("invalid_upstream_response", "Claude SSE response could not be read") from exc
        raise
    CACHE_LINEAGE.observe(
        conversation_id=prepared.conversation_id,
        session_id=prepared.session_id,
        source_id=prepared.source.id,
        body=prepared.body,
        usage=start_usage,
        transformations=start_transformations,
    )
    report_cache_diagnosis(
        conversation_id=prepared.conversation_id, source_id=prepared.source.id, diagnostics=start_diagnostics
    )

    async def frames() -> AsyncIterator[bytes]:
        try:
            async with contextlib.aclosing(translated_frames()) as translated:
                async for chunk in translated:
                    yield chunk
        except ModelSourceForwardingError:
            # The client keeps output it saw completed; Claude's finished text closes before the error.
            if projection is not None:
                for converted in projection.interrupt():
                    encoded = format_sse_event(converted).encode()
                    observer.feed(encoded)
                    yield encoded
            raise

    async def translated_frames() -> AsyncGenerator[bytes]:
        async def native_frames() -> AsyncGenerator[str]:
            for frame in startup:
                yield frame
            if held_failure is not None:
                raise held_failure
            async for frame in events:
                yield frame

        try:
            startup_remaining = len(startup)
            async with contextlib.aclosing(native_frames()) as native:
                async for frame in native:
                    if startup_remaining:
                        startup_remaining -= 1
                    else:
                        native_timing.feed(frame.encode())
                    event = parse_sse_data_json(frame)
                    if event is None:
                        yield b": keepalive\n\n"
                        continue
                    if event.get("type") == "ping":
                        yield frame.encode() if projection is None else b": keepalive\n\n"
                        continue
                    delta = event.get("delta")
                    if event.get("type") == "message_delta" and isinstance(delta, dict):
                        report_cache_diagnosis(
                            conversation_id=prepared.conversation_id,
                            source_id=prepared.source.id,
                            diagnostics=delta.get("diagnostics"),
                        )

                    safe_event = (
                        cast(dict[str, JsonValue], _redact_json_value(event, secret))
                        if event.get("type") == "error"
                        else event
                    )
                    if projection is None:
                        native_observer.consume(safe_event)
                        if prepared.native_binding is not None:
                            if thread is not None and event.get("type") == "message_start":
                                await record_message(
                                    prepared.native_binding.resource_scope,
                                    prepared.source.id,
                                    safe_event,
                                    identity_generation=prepared.identity_generation,
                                )
                            await record_origins(
                                prepared.native_binding.resource_scope,
                                prepared.source.id,
                                safe_event,
                                identity_generation=prepared.identity_generation,
                            )
                        if event.get("type") == "message_stop":
                            if prepared.diagnostics is not None and isinstance(start_message_id, str):
                                CACHE_LINEAGE.complete_diagnostics(prepared.diagnostics, start_message_id)
                        yield (
                            format_sse_event(safe_event).encode() if event.get("type") == "error" else frame.encode()
                        )
                        if native_observer.stopped:
                            return
                        continue
                    converted_events = projection.consume(safe_event)
                    if event.get("type") == "message_stop" and any(
                        item["type"] in ("response.completed", "response.incomplete") for item in converted_events
                    ):
                        if prepared.diagnostics is not None and isinstance(start_message_id, str):
                            CACHE_LINEAGE.complete_diagnostics(prepared.diagnostics, start_message_id)
                    for converted in converted_events:
                        if converted["type"] == "response.failed" and projection.refused_delivered_output:
                            await record_refused_response(
                                projection.scope.client_scope,
                                projection.response_id,
                                prepared.source.id,
                                identity_generation=prepared.identity_generation,
                            )
                        encoded = format_sse_event(converted).encode()
                        observer.feed(encoded)
                        yield encoded
                    if projection.stopped:
                        return
            raise _failure("model_source_stream_truncated", "Claude stream ended before message_stop")
        except ClaudeError as exc:
            raise _failure("invalid_upstream_response", str(exc)) from exc
        except (ValidationError, StreamEventTooLargeError) as exc:
            raise _failure("invalid_upstream_response", "Claude returned invalid stream metadata") from exc
        except StreamIdleTimeoutError as exc:
            raise _failure("model_source_idle_timeout", "Claude stream exceeded the upstream idle timeout") from exc
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise _failure(
                "model_source_unreachable", f"Claude transport failed before completion: {type(exc).__name__}"
            ) from exc
        finally:
            native_timing.end_timing()
            try:
                await events.aclose()
            finally:
                await transport.aclose()

    return SourceResponsesStream(
        body=frames(),
        usage_holder=holder,
        upstream_status_code=response.status,
        transport=transport,
        upstream_headers=public_headers(response.headers),
        timing_observer=native_timing,
    )


def public_headers(headers: Mapping[str, str]) -> dict[str, str]:
    return {
        key: value
        for key, value in headers.items()
        if key.lower().startswith("anthropic-ratelimit-")
        or key.lower() in {"retry-after", "request-id", "x-should-retry", "cf-ray"}
    }


def _responses_error(error: ModelSourceForwardingError) -> dict[str, JsonValue]:
    """Project provider errors into the Responses client's recovery contract."""
    payload = error.payload
    detail = payload.get("error")
    now = datetime.now(UTC)
    quota = [
        refusal
        for refusal in classify_refusals(error, now=now)
        if refusal.window in {"five_hour", "seven_day", "seven_day_overage_included"}
    ]
    if quota and isinstance(detail, dict):
        projected: dict[str, JsonValue] = {**detail, "type": "usage_limit_reached"}
        if all(refusal.reason != "default" for refusal in quota):
            reset = max(refusal.until for refusal in quota)
            projected["resets_at"] = math.ceil(reset.timestamp())
            projected["resets_in_seconds"] = max(1, math.ceil((reset - now).total_seconds()))
        return {**payload, "error": projected}
    if not isinstance(detail, dict) or detail.get("type") != "invalid_request_error" or "code" in detail:
        return payload
    message = detail.get("message")
    if not isinstance(message, str) or not message.startswith("prompt is too long"):
        return payload
    return {**payload, "error": {**detail, "code": "context_length_exceeded"}}


async def forward_native(
    prepared: PreparedClaudeRequest, *, count_tokens: bool = False, wait_for_network: bool = False
) -> SourceResponsesCompletion:
    """Send a non-streaming Messages request; ``wait_for_network`` holds it through a network outage."""
    try:
        return await _forward_native(prepared, count_tokens=count_tokens, wait_for_network=wait_for_network)
    except ModelSourceForwardingError as exc:
        if prepared.ingress_body is not None:
            raise
        recovered = None if count_tokens else historical_recovery(prepared.body, exc, readable_history=False)
        if recovered is None or prepared.budget.remaining == 0:
            raise
    logger.info("claude_signature_recovery source_id=%s attempt=1", prepared.source.id)
    try:
        result = await _forward_native(replace(prepared, body=recovered), wait_for_network=wait_for_network)
    except ModelSourceForwardingError:
        logger.info("claude_signature_recovery source_id=%s outcome=rejected", prepared.source.id)
        raise
    logger.info("claude_signature_recovery source_id=%s outcome=completed", prepared.source.id)
    return result


async def _forward_native(
    prepared: PreparedClaudeRequest, *, count_tokens: bool = False, wait_for_network: bool = False
) -> SourceResponsesCompletion:
    from app.modules.claude.threads import MessageThread, normalize_thread_error, record_message

    await require_current_identity(prepared.source.id, prepared.identity_generation)

    thread = MessageThread.parse(prepared.body) if not count_tokens else None
    prepared.budget.consume()
    secret = prepared.headers["authorization"].removeprefix("Bearer ")
    requested_at = datetime.now(UTC)
    prepared.budget.requested_at = requested_at
    started_at = REAL_CLOCK.monotonic()

    async def post(body: WireBody) -> tuple[aiohttp.ClientResponse, dict[str, JsonValue] | None]:
        try:
            async with lease_model_source_session() as session:
                async with session.post(
                    prepared.url,
                    headers=body.headers(prepared.headers),
                    data=body.data,
                    timeout=_source_client_timeout(prepared.source),
                    allow_redirects=False,
                ) as response:
                    await record_headers(
                        prepared.source.id, prepared.credential_generation, response.headers, requested_at=requested_at
                    )
                    if response.status >= 400:
                        data = await _read_error_body(response, source=prepared.source, scheduler=REAL_SCHEDULER)
                        raise ModelSourceForwardingError(
                            status_code=response.status,
                            payload=cast(dict[str, JsonValue], _redact_json_value({**data, "type": "error"}, secret)),
                            upstream_status_code=response.status,
                            retry_after=response.headers.get("Retry-After"),
                            upstream_headers=public_headers(response.headers),
                        )
                    return response, await _response_json(response)
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise unreachable_error(prepared.source, exc) from exc

    async def post_when_online(body: WireBody) -> tuple[aiohttp.ClientResponse, dict[str, JsonValue] | None]:
        return await wait_out_network_outage(prepared.source, lambda: post(body))

    plain = prepared.ingress_body if prepared.ingress_body is not None else serialize(prepared.body)
    try:
        try:
            response, data = await send(
                await encode(plain),
                prepared.budget,
                prepared.source.id,
                post_when_online if wait_for_network else post,
            )
        except ModelSourceForwardingError as exc:
            raise normalize_thread_error(prepared.body, exc) from None
        if data is None:
            raise _failure("invalid_upstream_response", "Claude returned invalid JSON")
        if count_tokens:
            count = data.get("input_tokens")
            if not isinstance(count, int) or isinstance(count, bool) or count < 0:
                raise _failure("invalid_upstream_response", "Claude returned an invalid token count")
        elif (
            not isinstance(data.get("content"), list)
            or not isinstance(data.get("stop_reason"), str)
            or not isinstance(data.get("usage"), dict)
        ):
            raise _failure("invalid_upstream_response", "Claude returned an invalid Messages response")
        usage = SourceUsage(0, 0) if count_tokens else usage_totals(Usage.model_validate(data.get("usage", {})))
        duration_ms = round((REAL_CLOCK.monotonic() - started_at) * 1000)
        content = data.get("content")
        generated = (
            not count_tokens
            and isinstance(content, list)
            and any(
                isinstance(block, dict)
                and (
                    bool(block.get("text"))
                    or bool(block.get("thinking"))
                    or (block.get("type") == "tool_use" and bool(block.get("name")))
                )
                for block in content
            )
        )
        if not count_tokens and prepared.native_binding is not None:
            await record_origins(
                prepared.native_binding.resource_scope,
                prepared.source.id,
                data,
                identity_generation=prepared.identity_generation,
            )
            if thread is not None:
                await record_message(
                    prepared.native_binding.resource_scope,
                    prepared.source.id,
                    data,
                    identity_generation=prepared.identity_generation,
                )
        if not count_tokens:
            CACHE_LINEAGE.observe(
                conversation_id=prepared.conversation_id,
                session_id=prepared.session_id,
                source_id=prepared.source.id,
                body=prepared.body,
                usage=data.get("usage"),
                transformations=data.get("input_transformations"),
            )
            report_cache_diagnosis(
                conversation_id=prepared.conversation_id,
                source_id=prepared.source.id,
                diagnostics=data.get("diagnostics"),
            )
        message_id = data.get("id")
        if prepared.diagnostics is not None and isinstance(message_id, str):
            CACHE_LINEAGE.complete_diagnostics(prepared.diagnostics, message_id)
        return SourceResponsesCompletion(
            data,
            usage,
            SourceTimings(duration_ms if generated else None, duration_ms),
            response.status,
            upstream_headers=public_headers(response.headers),
        )
    except ValidationError as exc:
        raise _failure("invalid_upstream_response", "Claude returned invalid usage metadata") from exc
