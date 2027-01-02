from __future__ import annotations

import asyncio
import inspect
import json
import logging
import math
import time
from collections.abc import (
    AsyncGenerator,
    AsyncIterable,
    AsyncIterator,
    Awaitable,
    Callable,
    Coroutine,
    Generator,
    Iterable,
    Iterator,
    Mapping,
)
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from functools import partial
from json import JSONDecodeError
from typing import TYPE_CHECKING, Any, Final, Literal, Protocol, TypeVar, cast
from uuid import uuid4

import anyio

if TYPE_CHECKING:
    from app.modules.antigravity.inference import AntigravityAttempt
    from app.modules.antigravity.recovery import RecoveryState
    from app.modules.claude.chat_replay import ChatHistory
    from app.modules.claude.dispatch import PreparedClaudeRequest
    from app.modules.claude.failover import FailoverState
    from app.modules.claude.inference import ClaudeAttempt
from fastapi import (
    APIRouter,
    Body,
    Depends,
    HTTPException,
    Path,
    Query,
    Request,
    Response,
    Security,
    WebSocket,
)
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.convertors import Convertor, register_url_convertor
from starlette.datastructures import Headers
from starlette.websockets import WebSocketState

from app.core import usage as usage_core
from app.core.auth.dependencies import (
    set_openai_error_format,
    validate_codex_provider_usage_identity,
    validate_proxy_api_key,
    validate_proxy_api_key_authorization,
    validate_required_proxy_api_key,
    validate_required_proxy_api_key_authorization,
    validate_usage_api_key,
)
from app.core.auth.refresh import RefreshError
from app.core.balancer import (
    ACCOUNT_USAGE_LIMIT_REACHED_ERROR_CODE,
)
from app.core.cache.invalidation import NAMESPACE_RESET_CREDITS, bump_cache_invalidation_local
from app.core.clients.files import FileProxyError
from app.core.clients.proxy import (
    CODEX_0150_RESPONSES_WEBSOCKET_WIRE_PROFILE,
    CODEX_LB_REQUIRED_CAPABILITY_HEADER,
    MAX_SSE_EVENT_BYTES,
    CodexControlRequestPrivacyPolicy,
    CodexControlResponse,
    ProxyResponseError,
    _is_native_codex_request,
    _safe_retry_after_header,
)
from app.core.clients.proxy_websocket import (
    REALTIME_LIVE_CALL_ID_ROUTE_REGEX,
    RealtimeWebSocketProtocol,
)
from app.core.clients.rate_limit_reset_credits import (
    ConsumeResetCreditError,
    ResetCreditFetchError,
    ResetCreditItem,
    build_snapshot,
    consume_reset_credit,
    fetch_reset_credits,
)
from app.core.clients.sse_framer import SseEventFramer
from app.core.clients.usage import (
    ConsumeRateLimitResetCreditResponse as UpstreamConsumeRateLimitResetCreditResponse,
)
from app.core.clients.usage import UsageFetchError, consume_rate_limit_reset_credit
from app.core.clock import REAL_CLOCK, REAL_SCHEDULER, Clock, Scheduler, clock_for, scheduler_for
from app.core.config.context_window_overrides import (
    effective_context_window_overrides,
    get_model_context_window_overrides_cache,
)
from app.core.config.dashboard_overrides import with_dashboard_overrides
from app.core.config.settings import get_settings
from app.core.config.settings_cache import get_settings_cache
from app.core.crypto import TokenEncryptor
from app.core.errors import (
    DETERMINISTIC_CLIENT_ERROR_CODES,
    HTTP_BRIDGE_EVENTLESS_TIMEOUT_CODE,
    PREVIOUS_RESPONSE_STREAM_INCOMPLETE_MESSAGE,
    SYNTHETIC_TRANSPORT_FAILURE_CODES,
    SYNTHETIC_TRANSPORT_FAILURE_MARKER,
    TRANSPORT_RETRY_EXHAUSTED_MARKER,
    UPSTREAM_USAGE_LIMIT_CODES,
    OpenAIErrorEnvelope,
    OpenAIErrorParam,
    TransportRetryExhaustedSse,
    is_previous_response_not_found_public_shape,
    normalize_public_error_param,
    openai_error,
    response_failed_event,
    sanitize_public_error_detail,
    synthetic_transport_failure_event,
)
from app.core.exceptions import (
    ProxyAuthError,
    ProxyModelNotAllowed,
    ProxyModelRedirectUnavailable,
    ProxyRateLimitError,
    ProxyReasoningEffortNotAllowed,
    ProxyUpstreamError,
)
from app.core.messages.alias import decode_discovery_alias, discovery_alias
from app.core.messages.envelope import envelope_key, strip_proxy_thinking
from app.core.messages.errors import MessagesRequestError, anthropic_error, anthropic_error_body
from app.core.messages.stream import MessagesStreamProjector
from app.core.messages.tokens import estimate_input_tokens
from app.core.messages.translate import messages_identity, translate_messages_request
from app.core.metrics.prometheus import (
    PROMETHEUS_AVAILABLE,
    bridge_public_contract_error_total,
    stream_keepalive_sent_total,
)
from app.core.middleware.multipart_content_encoding import raise_for_unsupported_multipart_content_encoding
from app.core.multipart import (
    IMAGE_EDITS_MULTIPART_POLICY,
    TRANSCRIPTION_MULTIPART_POLICY,
    bounded_multipart_form,
    read_bounded_upload,
)
from app.core.multipart_fields import (
    optional_text,
    optional_upload,
    ordered_text_items,
    ordered_uploads,
    required_text,
    required_upload,
    uploaded_file_items,
)
from app.core.openai.chat_requests import ChatCompletionsRequest
from app.core.openai.chat_responses import (
    ChatCompletion,
    ChatCompletionResult,
    ChatCompletionUsage,
    chat_completion_from_response,
    collect_chat_completion,
    stream_chat_chunks,
)
from app.core.openai.compaction import (
    encode_codex_lb_compaction_summary,
    lower_opaque_compaction_items_for_model_source,
)
from app.core.openai.compaction_routes import compaction_routes_for
from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.external_task_input import lower_external_task_inputs
from app.core.openai.hidden_models import get_hidden_models_cache
from app.core.openai.model_display_names import get_model_display_names_cache, named_by_slug, named_models
from app.core.openai.model_redirects import (
    ModelRedirectAttribution,
    get_model_redirects_cache,
    get_request_model_redirect,
    model_redirect_inactivity,
    reset_request_model_redirect,
    set_request_model_redirect,
)
from app.core.openai.model_registry import (
    MODEL_SOURCE_KIND_SUBSCRIPTION,
    UpstreamModel,
    get_model_registry,
    is_public_model,
    model_offers_fast_mode,
)
from app.core.openai.models import (
    CompactResponsePayload,
    CompactResponseResult,
    OpenAIError,
    OpenAIResponsePayload,
    OpenAIResponseResult,
    normalize_compaction_item_id,
)
from app.core.openai.models import (
    OpenAIErrorEnvelope as OpenAIErrorEnvelopeModel,
)
from app.core.openai.parsing import classify_event_type, parse_response_payload
from app.core.openai.persistent_reasoning import (
    PERSISTENT_EFFORT,
    client_supports_persistent,
    persistent_harness_complete,
)
from app.core.openai.prediction_modes import PredictionMode, get_model_prediction_modes_cache
from app.core.openai.requests import (
    ResponsesCompactRequest,
    ResponsesRequest,
    extract_input_file_ids,
    normalize_tool_type,
    responses_request_has_explicit_prompt_cache_controls,
    strip_replayed_tool_call_namespaces_from_payload,
    strip_unstored_lookup_item_ids,
)
from app.core.openai.subagent_messages import lower_agent_messages
from app.core.openai.turn_metadata import codex_turn_metadata
from app.core.openai.v1_requests import V1ResponsesCompactRequest, V1ResponsesRequest
from app.core.request_locality import (
    FORWARDED_CHAIN_HEADER_NAMES,
    parse_trusted_proxy_networks,
    resolve_connection_client_ip,
    resolve_request_client_host,
)
from app.core.resilience.overload import is_local_overload_error_code, merge_retry_after_headers
from app.core.runtime_logging import log_error_response
from app.core.socket_peer import raw_socket_peer_host
from app.core.types import JsonValue
from app.core.upstream_proxy import ResolvedUpstreamRoute, UpstreamProxyRouteError, resolve_upstream_route
from app.core.usage.live_snapshots import EVENT_MARKER
from app.core.usage.request_operation import (
    RequestOperation,
    get_request_operation,
    refine_responses_operation,
    reset_request_operation,
    set_request_operation,
)
from app.core.utils.json_guards import is_json_list, is_json_mapping
from app.core.utils.request_id import ensure_request_id, get_request_id
from app.core.utils.shared_future import (
    _await_cleanup_deferring_cancellation as _shared_await_cleanup_deferring_cancellation,
)
from app.core.utils.shared_future import (
    _await_result_deferring_cancellation as _shared_await_result_deferring_cancellation,
)
from app.core.utils.shared_future import (
    _await_task_deferring_cancellation as _shared_await_task_deferring_cancellation,
)
from app.core.utils.shared_future import wait_on_shared_future
from app.core.utils.sse import (
    CODEX_KEEPALIVE_FRAME,
    SSE_KEEPALIVE_FRAME,
    format_sse_event,
    frame_bare_json_error,
    inject_sse_keepalives,
    parse_sse_data_json,
)
from app.core.utils.time import to_utc_naive, utcnow
from app.core.websocket_protocol import max_message_bytes_accept_headers
from app.db.models import Account, AccountStatus, ModelSource
from app.db.session import detach_session_objects, get_background_session
from app.dependencies import ProxyContext, get_proxy_context, get_proxy_websocket_context
from app.modules.accounts.auth_manager import AuthManager
from app.modules.accounts.repository import AccountsRepository
from app.modules.api_keys.repository import ApiKeysRepository
from app.modules.api_keys.service import (
    TRAFFIC_CLASS_OPPORTUNISTIC,
    ApiKeyData,
    ApiKeyInvalidError,
    ApiKeyRateLimitExceededError,
    ApiKeyRequestUsageBudget,
    ApiKeySelfLimitData,
    ApiKeysService,
    ApiKeyUsageReservationData,
    _compute_pooled_credits,
)
from app.modules.firewall.repository import FirewallRepository
from app.modules.firewall.service import FirewallRepositoryPort, FirewallService
from app.modules.model_sources.catalog import (
    default_prediction_mode,
    image_redirect_targets,
    native_redirect_targets,
    source_model_audio_cost_usd,
    source_model_display_name,
    source_model_is_priced,
    source_model_request_overrides,
    source_model_supported_tool_types,
    source_model_supports_reasoning,
    source_models_to_upstream_models,
    source_redirect_targets,
)
from app.modules.model_sources.catalog import (
    is_codex_backend_catalog_model as _is_codex_backend_catalog_model,
)
from app.modules.model_sources.catalog import (
    is_image_only_source_model as _is_image_only_source_model,
)
from app.modules.model_sources.compaction import (
    SourceCompactionEmptyError,
    SourceCompactionResultError,
    build_source_compaction_request,
    extract_completed_source_compaction_summary,
)
from app.modules.model_sources.continuation import SourceContinuation
from app.modules.model_sources.forwarding import (
    ModelSourceForwardingError,
    SourceJsonResult,
    SourceResponsesCompletion,
    SourceTimings,
    SourceUsage,
    SourceUsageHolder,
    forward_chat_completion,
    source_label,
)
from app.modules.model_sources.forwarding import (
    empty_stream_error as source_empty_stream_error,
)
from app.modules.model_sources.forwarding import (
    forward_audio_transcription as forward_source_audio_transcription,
)
from app.modules.model_sources.forwarding import (
    forward_decisions as forward_source_decisions,
)
from app.modules.model_sources.forwarding import (
    forward_embeddings as forward_source_embeddings,
)
from app.modules.model_sources.forwarding import (
    forward_responses as forward_source_responses,
)
from app.modules.model_sources.forwarding import (
    forward_systemone as forward_source_systemone,
)
from app.modules.model_sources.forwarding import (
    stream_chat_completion as stream_source_chat_completion,
)
from app.modules.model_sources.forwarding import (
    stream_responses as stream_source_responses,
)
from app.modules.model_sources.image_parameters import native_image_description, published_image_description
from app.modules.model_sources.instructions import (
    client_reads_instructions_template,
    name_routed_identity,
    routed_base_instructions,
    source_base_instructions,
    without_repeated_instructions,
)
from app.modules.model_sources.projection import strip_source_telemetry
from app.modules.model_sources.repository import ModelSourcesRepository, SourceEndpointCapability
from app.modules.model_sources.selection import (
    allowed_source_ids_for_api_key,
    select_responses_model_source,
    source_model_allowed,
)
from app.modules.model_sources.websocket_fallback import source_websocket_fallback_identities
from app.modules.proxy import affinity as proxy_affinity_module
from app.modules.proxy import service as proxy_service_module
from app.modules.proxy._service.observability import record_http_bridge_routing
from app.modules.proxy._service.support import (
    _bind_propagated_capacity_startup_ready,
    _bind_propagated_capacity_startup_wait,
    _bind_propagated_responses_owner_forward_dispatched,
    _bind_propagated_responses_owner_forward_rejected,
    _bind_propagated_responses_service_cleanup_ready,
    _could_be_blank_html_comment_line,
    _is_reasoning_summary_interleavable_event,
    _reasoning_summary_delta_key,
    _request_log_client_fields,
    _reset_propagated_capacity_startup_ready,
    _reset_propagated_capacity_startup_wait,
    _reset_propagated_responses_owner_forward_dispatched,
    _reset_propagated_responses_owner_forward_rejected,
    _reset_propagated_responses_service_cleanup_ready,
    _strip_blank_html_comment_lines,
)
from app.modules.proxy.account_cache import get_account_selection_cache
from app.modules.proxy.api_key_usage import estimate_api_key_request_usage
from app.modules.proxy.capability_routing import required_capability_metadata_values
from app.modules.proxy.catalog_notes import with_astra_notes_default
from app.modules.proxy.catalog_tag import (
    CatalogScope,
    CatalogTagSource,
    catalog_tag,
    client_has_catalog,
    get_catalog_tag_cache,
    user_agent_client_version,
)
from app.modules.proxy.checkpoint_handoff import (
    HANDOFF_TIMEOUT_SECONDS,
    CheckpointHandoff,
    CheckpointResolver,
    NativeCheckpointOrigin,
)
from app.modules.proxy.checkpoint_history import materialize_source_checkpoints
from app.modules.proxy.downstream_delivery import DeliveryTracedStreamingResponse
from app.modules.proxy.helpers import (
    _apply_error_metadata,
    _openai_error_param,
    _parse_openai_error,
    _rate_limit_details,
)
from app.modules.proxy.http_bridge_forwarding import (
    HTTP_BRIDGE_FRAMED_SSE_MEDIA_TYPE,
    HTTP_BRIDGE_LOCAL_PRE_DISPATCH_REFUSAL_HEADER,
    encode_owner_relay_frame,
    parse_forwarded_request,
)
from app.modules.proxy.images_observability import (
    IMAGE_ROUTE_MODEL_STATE,
    IMAGE_ROUTE_STARTED_AT_STATE,
    IMAGE_ROUTE_STREAM_STATE,
    record_images_route_observability,
)
from app.modules.proxy.messages_projection import messages_response
from app.modules.proxy.native_images import (
    DEFAULT_IMAGE_MODEL,
    image_invalid_request_error,
    native_edit_body,
    public_image_response,
)
from app.modules.proxy.rate_limit_events import RATE_LIMIT_EVENT_TYPE
from app.modules.proxy.rate_limit_events import (
    hide_upstream_quota_for_api_key_clients as _hide_upstream_quota_for_api_key_clients,
)
from app.modules.proxy.replay_store import ApiKeyScope
from app.modules.proxy.request_policy import (
    ModelResolution,
    api_key_enforced_model,
    apply_api_key_enforcement,
    apply_api_key_enforcement_to_chat_payload,
    apply_enforced_service_tier_model_fallback,
    apply_prohibit_fast_mode,
    build_terminal_compact_request,
    enforce_strict_function_tools_format,
    enforce_strict_text_format,
    log_model_redirect,
    model_alias_requests_fast_mode,
    normalize_responses_request_payload,
    normalize_source_reasoning_aliases,
    openai_client_payload_error,
    openai_validation_error,
    resolve_model_alias,
    resolve_request_model,
    resolve_wire_reasoning_effort,
    responses_source_route_excluded,
    restore_source_reasoning_effort,
    sanitize_source_chat_payload,
    strip_terminal_compaction_trigger_input,
    validate_model_access,
    validate_top_level_compaction_trigger_input_shape,
)
from app.modules.proxy.schemas import (
    AccountPoolUsageResponse,
    CodexLbCapabilitiesResponse,
    CodexLbCapability,
    CodexLbUsageResponse,
    CodexModelEntry,
    CodexModelsResponse,
    CodexTruncationPolicy,
    ConsumeRateLimitResetCreditRequest,
    ConsumeRateLimitResetCreditResponse,
    FileCreateRequest,
    ModelListItem,
    ModelListResponse,
    ModelMetadata,
    RateLimitStatusPayload,
    ReasoningLevelSchema,
    V1ResetCreditEntry,
    V1ResetCreditRedeemRequest,
    V1ResetCreditRedeemResponse,
    V1UsageLimitResponse,
    V1UsageResponse,
    WarmupFailedAccount,
    WarmupRequest,
    WarmupResponse,
    WarmupSkippedAccount,
    WarmupSubmittedAccount,
)
from app.modules.proxy.selection_errors import (
    MODEL_NOT_OFFERED,
    USAGE_LIMIT_REACHED,
    selection_failure_response,
    unattempted_selector_headers,
)
from app.modules.proxy.source_admission import try_claim as try_claim_source_admission
from app.modules.proxy.source_dispatch import (
    ABANDON_CLIENT_DISCONNECTED_BEFORE_BODY,
    ABANDON_CLIENT_DISCONNECTED_DURING_OPEN,
    ABANDON_DISPATCH_INTERRUPTED,
    ABANDON_SOURCE_STALL,
    CANCELLED_CLIENT_DISCONNECTED,
    ClientDisconnectedDuringOpen,
    SourceChatStreamOwner,
    SourceDispatch,
    SourceStreamingResponse,
    open_with_disconnect_watch,
    relayed_frame_delivers_content,
    relayed_terminal_kind,
    responses_error_stream,
    settlement_stream,
    source_usage_cost_usd,
)
from app.modules.proxy.tool_call_dedupe import response_id_from_payload
from app.modules.proxy.types import (
    CreditStatusDetailsData,
    RateLimitResetCreditsData,
    RateLimitStatusPayloadData,
    RateLimitWindowSnapshotData,
)
from app.modules.proxy.usage_snapshot import USAGE_SOURCE_KINDS, UsageScope, build_usage_snapshot
from app.modules.rate_limit_reset_credits.api import serialize_reset_credit_redeem
from app.modules.rate_limit_reset_credits.redeem_coordination import RedeemClaimTimeoutError
from app.modules.rate_limit_reset_credits.store import get_rate_limit_reset_credits_store
from app.modules.request_logs.repository import RequestLogsRepository
from app.modules.usage.background_repository import BackgroundUsageRepository
from app.modules.usage.mappers import usage_history_to_window_row
from app.modules.usage.repository import AdditionalUsageRepository, UsageRepository
from app.modules.usage.updater import ResetCreditRedemption, UsageUpdater, capture_reset_credit_baseline

if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)
_T = TypeVar("_T")
_SourceStreamChunkT = TypeVar("_SourceStreamChunkT", bytes, str)

_REASONING_SUMMARY_DELTA_TYPES = frozenset({"response.reasoning_summary_text.delta"})
_REASONING_SUMMARY_DONE_TYPES = frozenset(
    {
        "response.reasoning_summary_text.done",
        "response.reasoning_summary_part.done",
    }
)

_PUBLIC_RESPONSE_OUTPUT_ITEM_TYPES = frozenset(
    {
        "message",
        "compaction",
        "function_call",
        "function_call_output",
        "reasoning",
        "web_search_call",
        "file_search_call",
        "tool_search_output",
        "computer_call",
        "code_interpreter_call",
        "mcp_approval_request",
        "mcp_list_tools",
        "output_image",
    }
)
_PUBLIC_RESPONSE_TEXT_PART_TYPES = frozenset({"output_text", "input_text", "text", "refusal"})
_PUBLIC_RESPONSE_STREAM_TERMINAL_TYPES = frozenset(
    {"response.completed", "response.incomplete", "response.failed", "error"}
)
_PUBLIC_RESPONSES_PRE_CREATED_BUFFER_LIMIT = 64
_SOURCE_LIMITED_STREAM_BUFFER_BYTES = 16 * 1024 * 1024
_PROMPT_CACHE_MODE_HEADER = "X-Codex-LB-Prompt-Cache-Mode"
_SUBSCRIPTION_IMPLICIT_PROMPT_CACHE_MODE = "subscription-implicit"


def _mark_subscription_prompt_cache_fallback(response: Response, payload: ResponsesRequest) -> Response:
    if response.status_code < 400 and responses_request_has_explicit_prompt_cache_controls(payload):
        response.headers[_PROMPT_CACHE_MODE_HEADER] = _SUBSCRIPTION_IMPLICIT_PROMPT_CACHE_MODE
    return response


class _V1ResetCreditFreshCredentials:
    __slots__ = ("access_token_encrypted", "chatgpt_account_id")

    def __init__(self, *, access_token_encrypted: bytes, chatgpt_account_id: str | None) -> None:
        self.access_token_encrypted = access_token_encrypted
        self.chatgpt_account_id = chatgpt_account_id


class _RealtimeLiveCallIdConvertor(Convertor[str]):
    """Case-preserving path segment convertor for installed-app live call ids."""

    regex = REALTIME_LIVE_CALL_ID_ROUTE_REGEX

    def convert(self, value: str) -> str:
        return value

    def to_string(self, value: str) -> str:
        return value


register_url_convertor("realtime_live_call_id", _RealtimeLiveCallIdConvertor())

router = APIRouter(
    prefix="/backend-api/codex",
    tags=["proxy"],
    dependencies=[Security(validate_proxy_api_key), Depends(set_openai_error_format)],
)
realtime_call_router = APIRouter(
    prefix="/backend-api/codex",
    tags=["proxy"],
    dependencies=[Depends(set_openai_error_format)],
)
ws_router = APIRouter(
    prefix="/backend-api/codex",
    tags=["proxy"],
)
wham_router = APIRouter(
    prefix="/backend-api/wham",
    tags=["proxy"],
    dependencies=[Security(validate_proxy_api_key), Depends(set_openai_error_format)],
)
v1_router = APIRouter(
    prefix="/v1",
    tags=["proxy"],
    dependencies=[Security(validate_proxy_api_key), Depends(set_openai_error_format)],
)
v1_ws_router = APIRouter(
    prefix="/v1",
    tags=["proxy"],
)
usage_router = APIRouter(
    tags=["proxy"],
    dependencies=[Depends(set_openai_error_format)],
)
transcribe_router = APIRouter(
    prefix="/backend-api",
    tags=["proxy"],
    dependencies=[Security(validate_proxy_api_key), Depends(set_openai_error_format)],
)
files_router = APIRouter(
    prefix="/backend-api",
    tags=["proxy"],
    dependencies=[Security(validate_proxy_api_key), Depends(set_openai_error_format)],
)
internal_router = APIRouter(
    prefix="/internal/bridge",
    tags=["proxy"],
    dependencies=[Depends(set_openai_error_format)],
)

_TRANSCRIPTION_MODEL = "gpt-4o-transcribe"
_OPENAPI_VALIDATION_ERROR_RESPONSE: Final[dict[str, Any]] = {
    "description": "Validation Error",
    "content": {
        "application/json": {
            "schema": {"$ref": "#/components/schemas/HTTPValidationError"},
        }
    },
}
_BACKEND_TRANSCRIBE_OPENAPI_EXTRA: Final[dict[str, Any]] = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "title": "Body_backend_transcribe_backend_api_transcribe_post",
                    "required": ["file"],
                    "properties": {
                        "file": {
                            "type": "string",
                            "contentMediaType": "application/octet-stream",
                            "title": "File",
                        },
                        "prompt": {
                            "anyOf": [{"type": "string"}, {"type": "null"}],
                            "title": "Prompt",
                        },
                    },
                }
            }
        },
    },
    "responses": {"422": _OPENAPI_VALIDATION_ERROR_RESPONSE},
}
_V1_AUDIO_TRANSCRIPTIONS_OPENAPI_EXTRA: Final[dict[str, Any]] = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "title": "Body_v1_audio_transcriptions_v1_audio_transcriptions_post",
                    "required": ["model", "file"],
                    "properties": {
                        "model": {"type": "string", "title": "Model"},
                        "file": {
                            "type": "string",
                            "contentMediaType": "application/octet-stream",
                            "title": "File",
                        },
                        "prompt": {
                            "anyOf": [{"type": "string"}, {"type": "null"}],
                            "title": "Prompt",
                        },
                    },
                }
            }
        },
    },
    "responses": {"422": _OPENAPI_VALIDATION_ERROR_RESPONSE},
}
_V1_IMAGES_GENERATIONS_OPENAPI_EXTRA: Final[dict[str, Any]] = {
    "requestBody": {
        "required": True,
        "content": {
            "application/json": {
                "schema": {
                    "type": "object",
                    "title": "ImagesGenerationRequest",
                    "description": (
                        "OpenAI Images generation request. Fields other than model and prompt are "
                        "forwarded to the native image endpoint unchanged."
                    ),
                    "required": ["prompt"],
                    "properties": {
                        "model": {"type": "string", "title": "Model", "default": "gpt-image-2"},
                        "prompt": {"type": "string", "title": "Prompt", "minLength": 1},
                        "stream": {"type": "boolean", "title": "Stream"},
                    },
                    "additionalProperties": True,
                }
            }
        },
    },
    "responses": {"422": _OPENAPI_VALIDATION_ERROR_RESPONSE},
}
_V1_IMAGES_EDITS_OPENAPI_EXTRA: Final[dict[str, Any]] = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "title": "Body_v1_images_edits_v1_images_edits_post",
                    "required": ["prompt"],
                    "properties": {
                        "model": {
                            "anyOf": [{"type": "string"}, {"type": "null"}],
                            "title": "Model",
                        },
                        "prompt": {"type": "string", "title": "Prompt"},
                        "image": {
                            "anyOf": [
                                {
                                    "type": "array",
                                    "items": {
                                        "type": "string",
                                        "contentMediaType": "application/octet-stream",
                                    },
                                },
                                {"type": "null"},
                            ],
                            "title": "Image",
                        },
                        "image[]": {
                            "anyOf": [
                                {
                                    "type": "array",
                                    "items": {
                                        "type": "string",
                                        "contentMediaType": "application/octet-stream",
                                    },
                                },
                                {"type": "null"},
                            ],
                            "title": "Image[]",
                        },
                        "mask": {
                            "anyOf": [
                                {
                                    "type": "string",
                                    "contentMediaType": "application/octet-stream",
                                },
                                {"type": "null"},
                            ],
                            "title": "Mask",
                        },
                        "n": {
                            "anyOf": [{"type": "string"}, {"type": "null"}],
                            "title": "N",
                        },
                        "size": {
                            "anyOf": [{"type": "string"}, {"type": "null"}],
                            "title": "Size",
                        },
                        "quality": {
                            "anyOf": [{"type": "string"}, {"type": "null"}],
                            "title": "Quality",
                        },
                        "background": {
                            "anyOf": [{"type": "string"}, {"type": "null"}],
                            "title": "Background",
                        },
                        "output_format": {
                            "anyOf": [{"type": "string"}, {"type": "null"}],
                            "title": "Output Format",
                        },
                        "output_compression": {
                            "anyOf": [{"type": "string"}, {"type": "null"}],
                            "title": "Output Compression",
                        },
                        "moderation": {
                            "anyOf": [{"type": "string"}, {"type": "null"}],
                            "title": "Moderation",
                        },
                        "partial_images": {
                            "anyOf": [{"type": "string"}, {"type": "null"}],
                            "title": "Partial Images",
                        },
                        "stream": {
                            "anyOf": [{"type": "string"}, {"type": "null"}],
                            "title": "Stream",
                        },
                        "input_fidelity": {
                            "anyOf": [{"type": "string"}, {"type": "null"}],
                            "title": "Input Fidelity",
                        },
                        "user": {
                            "anyOf": [{"type": "string"}, {"type": "null"}],
                            "title": "User",
                        },
                    },
                }
            }
        },
    },
    "responses": {"422": _OPENAPI_VALIDATION_ERROR_RESPONSE},
}


@dataclass(frozen=True, slots=True)
class _ParsedTranscriptionMultipart:
    audio_bytes: bytes
    filename: str
    content_type: str | None
    model: str | None
    prompt: str | None
    ordered_text_fields: tuple[tuple[str, str], ...]


_UNAVAILABLE_SELECTION_ERROR_CODES = {
    "no_accounts",
    "no_plan_support_for_model",
    "additional_quota_data_unavailable",
    "quota_exhausted",
    "no_additional_quota_eligible_accounts",
}
_STREAM_STARTUP_ERROR_PROBE_SECONDS = 0.05
_CAPACITY_WAIT_MARKER_GRACE_SECONDS = 0.05
# Keep bridge startup probing above tiny event-loop scheduling jitter:
# PostgreSQL-backed failures may need a DB round trip before the first item.
_HTTP_BRIDGE_STARTUP_ERROR_PROBE_SECONDS = 2.0
_CAPACITY_STARTUP_SIGNAL_DISCOVERY_SECONDS = _HTTP_BRIDGE_STARTUP_ERROR_PROBE_SECONDS
_CHAT_COMPLETIONS_STARTUP_ERROR_PROBE_SECONDS = 2.0
_CURSOR_CHAT_COMPLETIONS_STARTUP_ERROR_PROBE_SECONDS = 15.0
_CURSOR_CONTEXT_LIMIT_SYNTHETIC_USAGE_TOKENS: Final[int] = 1_000_000
_V1_MAX_OUTPUT_TOKEN_OVERRIDES: Final[dict[str, int]] = {
    "gpt-6-astra": 128_000,
    "gpt-6-sol": 128_000,
    "gpt-6-luna": 128_000,
    "gpt-5.4": 128_000,
    "gpt-5.5": 128_000,
    "gpt-5.4-mini": 128_000,
    "gpt-5.3-codex": 128_000,
}


class _CapacityStartupReadyEvent(asyncio.Event):
    """Track when admission became ready so its startup probe cannot reset."""

    def __init__(self, *, clock: Clock = REAL_CLOCK) -> None:
        super().__init__()
        self._clock = clock
        self.set_at: float | None = None

    def set(self) -> None:
        if not self.is_set():
            self.set_at = self._clock.monotonic()
        super().set()

    def clear(self) -> None:
        self.set_at = None
        super().clear()


_OPPORTUNISTIC_RETRY_AFTER_SECONDS = 60
_WARMUP_MODES: Final[frozenset[str]] = frozenset({"normal", "strict", "force"})


def _accepts_event_stream(request: Request) -> bool:
    for value in request.headers.getlist("accept"):
        media_ranges = (part.split(";", 1)[0].strip().lower() for part in value.split(","))
        if "text/event-stream" in media_ranges:
            return True
    return False


def _has_openai_responses_shape(payload: V1ResponsesRequest | Mapping[str, JsonValue]) -> bool:
    if isinstance(payload, Mapping):
        payload_dict = cast("Mapping[str, JsonValue]", payload)
        return (
            ("input" in payload_dict and payload_dict.get("instructions") is None)
            or payload_dict.get("messages") is not None
            or "truncation" in payload_dict
        )

    explicit_fields = payload.model_fields_set
    return (
        ("input" in explicit_fields and payload.instructions is None)
        or payload.messages is not None
        or "truncation" in explicit_fields
    )


def _has_explicit_openai_sdk_marker(request: Request) -> bool:
    for header_name in request.headers:
        normalized_header = header_name.lower()
        if normalized_header.startswith("x-stainless-"):
            return True
    user_agent = request.headers.get("user-agent", "").lower()
    return "openai" in user_agent


def _is_openai_sdk_request(
    request: Request,
    payload: V1ResponsesRequest | Mapping[str, JsonValue] | None = None,
) -> bool:
    if _has_explicit_openai_sdk_marker(request):
        return True
    if _is_native_codex_request(request.headers):
        return False
    if payload is None or not _has_openai_responses_shape(payload):
        return False
    if isinstance(payload, Mapping):
        payload_dict = cast("Mapping[str, JsonValue]", payload)
        return _accepts_event_stream(request) or payload_dict.get("messages") is not None
    return _accepts_event_stream(request) or payload.messages is not None


async def _capture_raw_compaction_trigger_error(request: Request) -> None:
    """Validate top-level compaction triggers before Pydantic normalization.

    The typed request models intentionally hoist trailing system/developer
    messages into ``instructions``. Keep that behavior for runtime parsing and
    OpenAPI, but remember a raw trigger-placement error for the endpoint to
    render after FastAPI has supplied the typed body.
    """
    try:
        raw_payload = await request.json()
    except (JSONDecodeError, UnicodeDecodeError, ValueError):
        return
    if not is_json_mapping(raw_payload):
        return
    try:
        validate_top_level_compaction_trigger_input_shape(raw_payload)
    except ClientPayloadError as exc:
        request.state.compaction_trigger_error = exc


async def _capture_raw_v1_compaction_trigger_error(request: Request) -> None:
    """Reject a V1 compact input whose trigger is not the last top-level item.

    ``V1ResponsesCompactRequest`` hoists trailing system/developer messages into
    ``instructions`` and collapses duplicate terminal triggers, so a trigger
    hidden behind a trailing developer message would otherwise be normalized
    into a valid terminal one. Duplicate terminal triggers stay accepted.
    """
    try:
        raw_payload = await request.json()
    except (JSONDecodeError, UnicodeDecodeError, ValueError):
        return
    if not is_json_mapping(raw_payload):
        return
    input_value = raw_payload.get("input")
    if not is_json_list(input_value):
        return
    trigger_seen = any(is_json_mapping(item) and item.get("type") == "compaction_trigger" for item in input_value)
    terminal_trigger = bool(
        input_value and is_json_mapping(input_value[-1]) and input_value[-1].get("type") == "compaction_trigger"
    )
    if trigger_seen and not terminal_trigger:
        request.state.compaction_trigger_error = ClientPayloadError(
            "compaction_trigger must appear as the final top-level input item",
            param="input",
            code="invalid_request_error",
            error_type="invalid_request_error",
        )


def _raw_compaction_trigger_error(request: Request) -> ClientPayloadError | None:
    error = getattr(request.state, "compaction_trigger_error", None)
    return error if isinstance(error, ClientPayloadError) else None


async def _thread_goal_payload_from_request(request: Request) -> dict[str, JsonValue]:
    if request.method.upper() == "GET":
        return {key: value for key, value in request.query_params.multi_items()}
    try:
        raw = await request.json()
    except (JSONDecodeError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=400, detail="thread goal payload must be valid JSON") from exc
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise HTTPException(status_code=400, detail="thread goal payload must be a JSON object")
    return cast(dict[str, JsonValue], raw)


async def _thread_goal_proxy(
    request: Request,
    operation: str,
    context: ProxyContext,
    api_key: ApiKeyData | None,
) -> Response:
    capability_transport_denial = await _required_capability_http_transport_denial(request, api_key)
    if capability_transport_denial is not None:
        return capability_transport_denial
    payload = await _thread_goal_payload_from_request(request)
    try:
        response = await context.service.thread_goal_request(
            operation,
            payload,
            request.headers,
            method=request.method,
            codex_session_affinity=True,
            api_key=api_key,
        )
    except ProxyResponseError as exc:
        return _logged_error_json_response(request, exc.status_code, exc.payload)
    return JSONResponse(response)


_CODEX_CONTROL_RESPONSE_HEADERS = frozenset(
    {
        "cache-control",
        "content-type",
        "etag",
        "last-modified",
        "location",
        "openai-processing-ms",
        "request-id",
        "x-request-id",
    }
)

# A hard HTTP-bridge circuit is opened only after an ambiguous upstream turn
# failure. The caller must not immediately replay that turn, but it should
# also not have to guess when a new attempt is safe. Advertise a short,
# bounded retry interval on the one-shot 503 response.


def _codex_control_downstream_headers(headers: Mapping[str, str]) -> dict[str, str]:
    return {key: value for key, value in headers.items() if key.lower() in _CODEX_CONTROL_RESPONSE_HEADERS}


def _codex_control_response(response: CodexControlResponse) -> Response:
    return Response(
        content=response.body,
        status_code=response.status_code,
        headers=_codex_control_downstream_headers(response.headers),
    )


def _realtime_call_error_response(request: Request, *, status_code: int) -> JSONResponse:
    return _logged_error_json_response(
        request,
        status_code,
        openai_error(
            "realtime_call_unavailable",
            "Realtime call could not be created",
            error_type="server_error",
        ),
    )


class _CodexControlAdapter(Protocol):
    @property
    def privacy_policy(self) -> CodexControlRequestPrivacyPolicy: ...

    @property
    def success_gate(self) -> Callable[[str, CodexControlResponse], Awaitable[bool]] | None: ...

    async def finalize(
        self,
        request: Request,
        context: ProxyContext,
        response: CodexControlResponse,
    ) -> Response: ...


class _PassthroughCodexControlAdapter:
    privacy_policy: Final = CodexControlRequestPrivacyPolicy.STANDARD
    success_gate: Final[None] = None

    async def finalize(
        self,
        request: Request,
        context: ProxyContext,
        response: CodexControlResponse,
    ) -> Response:
        del request, context
        return _codex_control_response(response)


@dataclass(slots=True)
class _RealtimeCallCodexControlAdapter:
    context: ProxyContext
    api_key: ApiKeyData
    _binding_failure_message: str | None = "Realtime call owner could not be determined"

    @property
    def privacy_policy(self) -> CodexControlRequestPrivacyPolicy:
        return CodexControlRequestPrivacyPolicy.PRIVATE_REALTIME

    @property
    def success_gate(self) -> Callable[[str, CodexControlResponse], Awaitable[bool]]:
        return self._bind_successful_call_owner

    async def _bind_successful_call_owner(
        self,
        account_id: str,
        response: CodexControlResponse,
    ) -> bool:
        if not 200 <= response.status_code < 300:
            self._binding_failure_message = None
            return True
        try:
            bound_call_id = await self.context.service.bind_realtime_call_owner(
                response_headers=response.headers,
                account_id=account_id,
                api_key=self.api_key,
            )
        except asyncio.CancelledError:
            current_task = asyncio.current_task()
            if current_task is None or current_task.cancelling():
                raise
            logger.error("Failed to persist realtime call owner binding")
            self._binding_failure_message = "Realtime call owner binding could not be persisted"
            return False

        except Exception:
            logger.error("Failed to persist realtime call owner binding")
            self._binding_failure_message = "Realtime call owner binding could not be persisted"
            return False
        if bound_call_id is None:
            self._binding_failure_message = "Realtime call response did not include a bindable Location"
            return False
        self._binding_failure_message = None
        return True

    async def finalize(
        self,
        request: Request,
        context: ProxyContext,
        response: CodexControlResponse,
    ) -> Response:
        del context
        if not 200 <= response.status_code < 300:
            return _codex_control_response(response)
        if self._binding_failure_message is not None:
            return _logged_error_json_response(
                request,
                503,
                openai_error(
                    "realtime_call_binding_failed",
                    self._binding_failure_message,
                    error_type="server_error",
                ),
            )
        return _codex_control_response(response)


_PASSTHROUGH_CODEX_CONTROL_ADAPTER = _PassthroughCodexControlAdapter()


def _codex_context_error_response(request: Request, status_code: int) -> JSONResponse:
    return _logged_error_json_response(
        request,
        status_code,
        openai_error("context_backend_unavailable", "Codex context backend is unavailable", error_type="server_error"),
    )


async def _codex_control_proxy(
    request: Request,
    path: str,
    context: ProxyContext,
    api_key: ApiKeyData | None,
    *,
    adapter: _CodexControlAdapter = _PASSTHROUGH_CODEX_CONTROL_ADAPTER,
    enforce_required_capability_transport: bool = True,
) -> Response:
    if enforce_required_capability_transport:
        capability_transport_denial = await _required_capability_http_transport_denial(request, api_key)
        if capability_transport_denial is not None:
            return capability_transport_denial
    try:
        payload = await request.body() if request.method.upper() not in {"GET", "HEAD"} else None
        response = await context.service.codex_control_request(
            path,
            method=request.method,
            payload=payload,
            query_params=list(request.query_params.multi_items()),
            headers=request.headers,
            codex_session_affinity=True,
            api_key=api_key,
            privacy_policy=adapter.privacy_policy,
            success_gate=adapter.success_gate,
            client_ip=resolve_request_client_host(request),
        )
    except ProxyResponseError as exc:
        if adapter.privacy_policy is CodexControlRequestPrivacyPolicy.PRIVATE_REALTIME:
            return _realtime_call_error_response(request, status_code=exc.status_code)
        return _logged_error_json_response(request, exc.status_code, exc.payload)
    except Exception:
        if adapter.privacy_policy is not CodexControlRequestPrivacyPolicy.PRIVATE_REALTIME:
            raise
        logger.warning(
            "Realtime call creation failed before upstream response request_id=%s",
            get_request_id(),
        )
        return _realtime_call_error_response(request, status_code=503)
    return await adapter.finalize(request, context, response)


@router.post("/alpha/history/v2/list_windows")
@router.post("/alpha/history/v2/list_windows/", include_in_schema=False)
@router.post("/alpha/history/v2/list_items")
@router.post("/alpha/history/v2/list_items/", include_in_schema=False)
@router.post("/alpha/history/v2/read_item")
@router.post("/alpha/history/v2/read_item/", include_in_schema=False)
@router.post("/alpha/history/v2/search_contents")
@router.post("/alpha/history/v2/search_contents/", include_in_schema=False)
@router.post("/alpha/notes/v2/thread_hint")
@router.post("/alpha/notes/v2/thread_hint/", include_in_schema=False)
@router.post("/alpha/notes/v2/list_files_by_prefix")
@router.post("/alpha/notes/v2/list_files_by_prefix/", include_in_schema=False)
@router.post("/alpha/notes/v2/read_file")
@router.post("/alpha/notes/v2/read_file/", include_in_schema=False)
@router.post("/alpha/notes/v2/search_contents")
@router.post("/alpha/notes/v2/search_contents/", include_in_schema=False)
@router.post("/alpha/notes/v2/append_to_file")
@router.post("/alpha/notes/v2/append_to_file/", include_in_schema=False)
@router.post("/alpha/notes/v2/write_file")
@router.post("/alpha/notes/v2/write_file/", include_in_schema=False)
async def codex_history_notes(
    request: Request,
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData = Security(validate_required_proxy_api_key),
) -> Response:
    capability_transport_denial = await _required_capability_http_transport_denial(request, api_key)
    if capability_transport_denial is not None:
        return capability_transport_denial
    try:
        response = await context.service.codex_context_request(
            request.url.path.removeprefix("/backend-api/codex/").rstrip("/"),
            payload=await request.body(),
            headers=request.headers,
            query_params=list(request.query_params.multi_items()),
            api_key=api_key,
        )
    except ProxyResponseError as exc:
        return _codex_context_error_response(request, exc.status_code)
    except Exception:
        return _codex_context_error_response(request, 503)
    return _codex_control_response(response)


@router.get("/thread/goal/get")
@router.post("/thread/goal/get")
async def thread_goal_get(
    request: Request,
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    return await _thread_goal_proxy(request, "get", context, api_key)


@router.post("/thread/goal/set")
async def thread_goal_set(
    request: Request,
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    return await _thread_goal_proxy(request, "set", context, api_key)


@router.post("/thread/goal/clear")
async def thread_goal_clear(
    request: Request,
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    return await _thread_goal_proxy(request, "clear", context, api_key)


@router.post("/analytics-events/events")
async def codex_analytics_events(
    request: Request,
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    return await _codex_control_proxy(request, "analytics-events/events", context, api_key)


@router.post("/memories/trace_summarize")
async def codex_memories_trace_summarize(
    request: Request,
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    return await _codex_control_proxy(request, "memories/trace_summarize", context, api_key)


@realtime_call_router.post("/realtime/calls")
async def codex_realtime_calls(
    request: Request,
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData = Security(validate_required_proxy_api_key),
) -> Response:
    return await _codex_control_proxy(
        request,
        "realtime/calls",
        context,
        api_key,
        adapter=_RealtimeCallCodexControlAdapter(context, api_key),
    )


@router.post("/safety/arc")
async def codex_safety_arc(
    request: Request,
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    return await _codex_control_proxy(request, "safety/arc", context, api_key)


@router.post("/alpha/search")
async def codex_alpha_search(
    request: Request,
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    return await _codex_control_proxy(request, "alpha/search", context, api_key)


@router.get("/agent-identities/jwks")
async def codex_agent_identities_jwks(
    request: Request,
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    return await _codex_control_proxy(request, "agent-identities/jwks", context, api_key)


@wham_router.get("/agent-identities/jwks")
async def wham_agent_identities_jwks(
    request: Request,
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    return await _codex_control_proxy(
        request,
        "wham/agent-identities/jwks",
        context,
        api_key,
        enforce_required_capability_transport=False,
    )


@router.post(
    "/responses/",
    include_in_schema=False,
)
@router.post(
    "/responses",
    responses={
        200: {
            "content": {
                "text/event-stream": {
                    "schema": {"type": "string"},
                }
            }
        }
    },
)
async def responses(
    request: Request,
    # ``dict[str, Any]``: the body is ``json.loads`` output that the request
    # models validate right below; re-validating it against the recursive
    # ``JsonValue`` union here only walked the whole tree a second time.
    payload: dict[str, Any] = Body(...),
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    capability_transport_denial = await _required_capability_http_transport_denial(request, api_key, payload=payload)
    if capability_transport_denial is not None:
        return capability_transport_denial
    explicit_openai_sdk_marker = _has_explicit_openai_sdk_marker(request)
    openai_sdk_request = _is_openai_sdk_request(request, payload)
    native_codex_heartbeat = _is_native_codex_request(request.headers) and not explicit_openai_sdk_marker
    openai_compat_payload = _has_openai_responses_shape(payload)
    try:
        validate_top_level_compaction_trigger_input_shape(payload)
        responses_payload = normalize_responses_request_payload(
            payload,
            openai_compat=openai_compat_payload,
        )
    except ClientPayloadError as exc:
        error = openai_client_payload_error(exc)
        return _logged_error_json_response(request, 400, error)
    except ValidationError as exc:
        error = openai_validation_error(exc)
        return _logged_error_json_response(request, 400, error)

    backend_non_streaming_requested = responses_payload.stream is False
    (
        prohibit_fast_mode,
        service_tier_was_enforced,
        pre_normalization_effort,
        raw_source_model,
    ) = await _apply_api_key_enforcement_with_fast_mode_policy(request, responses_payload, api_key)
    try:
        # File pins are structural subscription-only constraints. Terminal
        # compaction participates in source selection so a routed model can
        # summarize its own history. Previous-response ownership is resolved
        # from continuity evidence below, after a viable source candidate exists.
        terminal_compaction = (
            strip_terminal_compaction_trigger_input(
                responses_payload,
                strip_trigger=False,
            )
            is not None
        )
        set_request_operation(
            refine_responses_operation(
                get_request_operation(),
                terminal_compaction=terminal_compaction,
                turn_metadata=codex_turn_metadata(
                    (responses_payload.model_extra or {}).get("client_metadata"), request.headers
                ),
            )
        )
        source_route_excluded = responses_source_route_excluded(
            responses_payload,
            exclude_compaction=False,
        )
    except ClientPayloadError as exc:
        error = openai_client_payload_error(exc)
        return _logged_error_json_response(request, 400, error)
    try:
        source_selection, continuity_suppressed = (
            (None, False)
            if source_route_excluded
            else await _select_responses_model_source_with_continuity(
                request,
                responses_payload,
                context,
                api_key,
                raw_model=raw_source_model,
                # Source compaction always streams its summarization turn.
                require_streaming=terminal_compaction or not backend_non_streaming_requested,
            )
        )
    except ProxyResponseError as exc:
        return _logged_error_json_response(request, exc.status_code, exc.payload)
    source = source_selection[0] if source_selection is not None else None
    if source_selection is not None:
        responses_payload.model = source_selection[1]
    elif not source_route_excluded and not continuity_suppressed:
        # The ordinary lookup itself missed (continuity suppression means an
        # enabled source claimed the model, so the disabled probe must not
        # override the recorded subscription anchor).
        try:
            disabled_denial = await _disabled_model_source_denial(
                request,
                responses_payload.model,
                api_key,
                route="responses",
                raw_model=raw_source_model,
                require_streaming=terminal_compaction or not backend_non_streaming_requested,
                context=context,
                previous_response_id=responses_payload.previous_response_id,
            )
        except ProxyResponseError as exc:
            return _logged_error_json_response(request, exc.status_code, exc.payload)
        if disabled_denial is not None:
            return disabled_denial
    if source is None:
        apply_enforced_service_tier_model_fallback(
            responses_payload,
            service_tier_was_enforced=service_tier_was_enforced,
        )
    if source is not None:
        # Opportunistic admission gates subscription *account* capacity;
        # source-routed requests use no account, so a closed/empty pool must
        # not reject them.
        rate_limit_headers = await _rate_limit_headers_for_source(context, api_key, source, responses_payload.model)
        if terminal_compaction:
            return await _source_synthetic_compaction_response(
                request,
                responses_payload,
                source=source,
                api_key=api_key,
                rate_limit_headers=rate_limit_headers,
                pre_normalization_effort=pre_normalization_effort,
                keepalive_frame=_source_keepalive_frame(
                    enforce_openai_sdk_contract=openai_sdk_request,
                    native_codex_heartbeat=native_codex_heartbeat,
                ),
            )
        if not backend_non_streaming_requested:
            responses_payload.stream = True
        return await _source_responses_response(
            request,
            responses_payload,
            source=source,
            api_key=api_key,
            rate_limit_headers=rate_limit_headers,
            pre_normalization_effort=pre_normalization_effort,
            enforce_openai_sdk_contract=openai_sdk_request,
            native_codex_heartbeat=native_codex_heartbeat,
            context=context,
        )

    if not backend_non_streaming_requested:
        response = await _stream_responses(
            request,
            responses_payload,
            context,
            api_key,
            codex_session_affinity=True,
            openai_cache_affinity=True,
            prefer_http_bridge=True,
            api_key_policy_already_applied=True,
            prohibit_fast_mode=prohibit_fast_mode,
            # The Codex CLI consumes codex.* vendor events and the upstream's
            # native event ordering, while OpenAI SDK clients pointed at this
            # compatibility route need the same SSE contract enforcement as /v1.
            enforce_openai_sdk_contract=openai_sdk_request,
            native_codex_heartbeat=native_codex_heartbeat,
        )
    else:
        response = await _collect_responses(
            request,
            responses_payload,
            context,
            api_key,
            codex_session_affinity=True,
            openai_cache_affinity=True,
            prefer_http_bridge=False,
            api_key_policy_already_applied=True,
            preserve_upstream_stream_mode=True,
            prohibit_fast_mode=prohibit_fast_mode,
        )
    return _mark_subscription_prompt_cache_fallback(response, responses_payload)


@router.get("/opportunistic/admission")
async def opportunistic_admission(
    request: Request,
    model: str | None = None,
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    capability_transport_denial = await _required_capability_http_transport_denial(request, api_key)
    if capability_transport_denial is not None:
        return capability_transport_denial
    requested = model or api_key_enforced_model(api_key)
    resolved = await resolve_request_model(requested, api_key) if requested is not None else None
    denial = await _opportunistic_admission_denial(
        request, context, api_key, model=resolved.model if resolved is not None else None
    )
    if denial is not None:
        return denial
    return JSONResponse({"admitted": True})


@ws_router.websocket("/responses")
async def responses_websocket(
    websocket: WebSocket,
    context: ProxyContext = Depends(get_proxy_websocket_context),
) -> None:
    capability_header_values = _required_capability_values(websocket.headers)
    api_key, denial = await _validate_proxy_websocket_request(
        websocket,
        allow_required_capability=True,
        require_api_key=bool(capability_header_values),
    )
    if denial is not None:
        await websocket.send_denial_response(denial)
        return
    source_fallback_denial = _source_websocket_fallback_denial(websocket, context, api_key)
    if source_fallback_denial is not None:
        await websocket.send_denial_response(source_fallback_denial)
        return
    # Capability routing resolves only on this transport, so a 426 would send
    # the session to an HTTP path that rejects the same capability with 400 —
    # and codex-rs treats the downgrade as session-scoped, so the client never
    # comes back. Keep capability handshakes on the websocket and let the
    # ordinary capability path surface real upstream failures.
    if not capability_header_values:
        transport_denial = await _websocket_upstream_transport_denial(api_key)
        if transport_denial is not None:
            await websocket.send_denial_response(transport_denial)
            return
    turn_state_header_present = proxy_affinity_module._turn_state_header_present(websocket.headers)
    turn_state = proxy_affinity_module.ensure_downstream_turn_state(websocket.headers)
    await websocket.accept(
        headers=[
            *proxy_affinity_module.build_downstream_turn_state_accept_headers(turn_state),
            *max_message_bytes_accept_headers(websocket.scope),
        ]
    )
    forwarded_headers = dict(websocket.headers)
    if not turn_state_header_present and CODEX_0150_RESPONSES_WEBSOCKET_WIRE_PROFILE.synthesized_turn_state_header:
        forwarded_headers["x-codex-turn-state"] = turn_state
    await context.service.proxy_responses_websocket(
        websocket,
        forwarded_headers,
        codex_session_affinity=True,
        openai_cache_affinity=True,
        api_key=api_key,
        client_ip=resolve_request_client_host(websocket),
        synthesized_turn_state=turn_state if not turn_state_header_present else None,
        capability_header_values=capability_header_values,
        catalog_tag_source=_served_catalog_tag_source(api_key, websocket.headers.get("user-agent")),
    )


@v1_router.post(
    "/responses/",
    response_model=OpenAIResponseResult,
    include_in_schema=False,
)
@v1_router.post(
    "/responses",
    response_model=OpenAIResponseResult,
    responses={
        200: {
            "content": {
                "text/event-stream": {
                    "schema": {"type": "string"},
                }
            }
        }
    },
)
async def v1_responses(
    request: Request,
    payload: V1ResponsesRequest = Body(...),
    _raw_trigger_validation: None = Depends(_capture_raw_compaction_trigger_error),
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    capability_transport_denial = await _required_capability_http_transport_denial(request, api_key, payload=payload)
    if capability_transport_denial is not None:
        return capability_transport_denial
    raw_trigger_error = _raw_compaction_trigger_error(request)
    if raw_trigger_error is not None:
        return _logged_error_json_response(request, 400, openai_client_payload_error(raw_trigger_error))
    return await _serve_v1_responses(request, payload, context, api_key)


async def _serve_v1_responses(
    request: Request,
    payload: V1ResponsesRequest,
    context: ProxyContext,
    api_key: ApiKeyData | None,
    *,
    model_resolution: ModelResolution | None = None,
) -> Response:
    """The `/v1/responses` dispatch after ingress parsing; Messages translation shares it."""
    try:
        responses_payload = payload.to_responses_request()
        enforce_strict_text_format(responses_payload)
        enforce_strict_function_tools_format(responses_payload.tools)
    except ClientPayloadError as exc:
        error = openai_client_payload_error(exc)
        return _logged_error_json_response(request, 400, error)
    except ValidationError as exc:
        error = openai_validation_error(exc)
        return _logged_error_json_response(request, 400, error)
    (
        prohibit_fast_mode,
        service_tier_was_enforced,
        pre_normalization_effort,
        raw_source_model,
    ) = await _apply_api_key_enforcement_with_fast_mode_policy(
        request, responses_payload, api_key, model_resolution=model_resolution
    )
    try:
        # Share file-pin exclusions with Codex/WebSocket. Terminal compaction
        # participates in source selection and is synthesized locally for a
        # routed model. Previous-response ownership is resolved from continuity
        # evidence below, after a viable source candidate exists.
        terminal_compaction = (
            strip_terminal_compaction_trigger_input(
                responses_payload,
                strip_trigger=False,
            )
            is not None
        )
        set_request_operation(
            refine_responses_operation(
                get_request_operation(),
                terminal_compaction=terminal_compaction,
                turn_metadata=codex_turn_metadata(
                    (responses_payload.model_extra or {}).get("client_metadata"), request.headers
                ),
            )
        )
        source_route_excluded = responses_source_route_excluded(
            responses_payload,
            exclude_compaction=False,
        )
    except ClientPayloadError as exc:
        error = openai_client_payload_error(exc)
        return _logged_error_json_response(request, 400, error)
    try:
        source_selection, continuity_suppressed = (
            (None, False)
            if source_route_excluded
            else await _select_responses_model_source_with_continuity(
                request,
                responses_payload,
                context,
                api_key,
                raw_model=raw_source_model,
                require_streaming=terminal_compaction or responses_payload.stream is True,
            )
        )
    except ProxyResponseError as exc:
        return _logged_error_json_response(request, exc.status_code, exc.payload)
    source = source_selection[0] if source_selection is not None else None
    if source_selection is not None:
        responses_payload.model = source_selection[1]
    elif not source_route_excluded and not continuity_suppressed:
        # The ordinary lookup itself missed (continuity suppression means an
        # enabled source claimed the model, so the disabled probe must not
        # override the recorded subscription anchor).
        try:
            disabled_denial = await _disabled_model_source_denial(
                request,
                responses_payload.model,
                api_key,
                route="responses",
                raw_model=raw_source_model,
                require_streaming=terminal_compaction or responses_payload.stream is True,
                context=context,
                previous_response_id=responses_payload.previous_response_id,
            )
        except ProxyResponseError as exc:
            return _logged_error_json_response(request, exc.status_code, exc.payload)
        if disabled_denial is not None:
            return disabled_denial
    if source is None:
        apply_enforced_service_tier_model_fallback(
            responses_payload,
            service_tier_was_enforced=service_tier_was_enforced,
        )
    if source is not None:
        # Opportunistic admission gates subscription *account* capacity;
        # source-routed requests use no account, so a closed/empty pool must
        # not reject them.
        rate_limit_headers = await _rate_limit_headers_for_source(context, api_key, source, responses_payload.model)
        if terminal_compaction:
            return await _source_synthetic_compaction_response(
                request,
                responses_payload,
                source=source,
                api_key=api_key,
                rate_limit_headers=rate_limit_headers,
                pre_normalization_effort=pre_normalization_effort,
                keepalive_frame=SSE_KEEPALIVE_FRAME,
            )
        return await _source_responses_response(
            request,
            responses_payload,
            source=source,
            api_key=api_key,
            rate_limit_headers=rate_limit_headers,
            pre_normalization_effort=pre_normalization_effort,
            context=context,
        )
    if responses_payload.stream:
        response = await _stream_responses(
            request,
            responses_payload,
            context,
            api_key,
            codex_session_affinity=False,
            openai_cache_affinity=True,
            prefer_http_bridge=True,
            api_key_policy_already_applied=True,
            prohibit_fast_mode=prohibit_fast_mode,
        )
    else:
        response = await _collect_responses(
            request,
            responses_payload,
            context,
            api_key,
            codex_session_affinity=False,
            openai_cache_affinity=True,
            prefer_http_bridge=True,
            api_key_policy_already_applied=True,
            prohibit_fast_mode=prohibit_fast_mode,
        )
    return _mark_subscription_prompt_cache_fallback(response, responses_payload)


@internal_router.post(
    "/responses",
    include_in_schema=False,
    responses={
        200: {
            "content": {
                "text/event-stream": {
                    "schema": {"type": "string"},
                }
            }
        }
    },
)
async def internal_bridge_responses(
    request: Request,
    payload: ResponsesRequest = Body(...),
    context: ProxyContext = Depends(get_proxy_context),
) -> Response:
    forwarded_request_context, internal_error = parse_forwarded_request(
        request.headers,
        payload=payload,
        current_instance=get_settings().http_responses_session_bridge_instance_id,
    )
    if internal_error is not None or forwarded_request_context is None:
        assert internal_error is not None
        return _logged_error_json_response(request, internal_error.status_code, internal_error.payload)
    api_key, auth_error = await _validate_internal_bridge_api_key(request)
    if auth_error is not None:
        return auth_error
    # Only authenticated, signature-verified internal metadata can replace the
    # ingress operation. The outer ASGI context owns reset after streaming ends.
    set_request_operation(forwarded_request_context.context.request_operation or RequestOperation.UNKNOWN)
    if requested_model := forwarded_request_context.context.requested_model:
        set_request_model_redirect(ModelRedirectAttribution(requested_model, payload.model))
    capability_transport_denial = await _required_capability_http_transport_denial(request, api_key, payload=payload)
    if capability_transport_denial is not None:
        return capability_transport_denial
    if forwarded_request_context.context.signature_version is None:
        try:
            await context.service.validate_http_bridge_legacy_forward_anchor(
                original_affinity_kind=forwarded_request_context.context.original_affinity_kind,
                original_affinity_key=forwarded_request_context.context.original_affinity_key,
                downstream_turn_state=forwarded_request_context.context.downstream_turn_state,
                previous_response_id=payload.previous_response_id,
                api_key=api_key,
            )
        except ProxyResponseError as exc:
            return _logged_error_json_response(request, exc.status_code, exc.payload)
    forward_context = forwarded_request_context.context
    synthesized_turn_state = forward_context.downstream_turn_state_synthesized
    if (
        not synthesized_turn_state
        and forwarded_request_context.authenticated_body
        and forward_context.downstream_turn_state is not None
    ):
        # The origin may only have relayed the first turn. Resolve its echo
        # against the receiving owner's exact API-key-scoped alias.
        synthesized_turn_state = await context.service.http_bridge_turn_state_alias_is_synthesized(
            forward_context.downstream_turn_state,
            api_key.id if api_key is not None else None,
        )
    skip_limit_enforcement = api_key is None or forwarded_request_context.context.reservation is not None
    forwarded_headers = _strip_internal_bridge_headers(request.headers)
    if forwarded_request_context.context.original_request_unanchored:
        forwarded_headers = {
            key: value for key, value in forwarded_headers.items() if key.lower() != "x-codex-turn-state"
        }
    return await _stream_responses(
        request,
        payload,
        context,
        api_key,
        codex_session_affinity=forwarded_request_context.context.codex_session_affinity,
        openai_cache_affinity=True,
        prefer_http_bridge=True,
        api_key_policy_already_applied=True,
        skip_limit_enforcement=skip_limit_enforcement,
        api_key_reservation_override=forwarded_request_context.context.reservation,
        include_rate_limit_headers=False,
        forwarded_request=True,
        forwarded_original_request_unanchored=forwarded_request_context.context.original_request_unanchored,
        forwarded_legacy_signature=forwarded_request_context.context.signature_version is None,
        forwarded_headers=forwarded_headers,
        forwarded_downstream_turn_state=forwarded_request_context.context.downstream_turn_state,
        forwarded_downstream_turn_state_synthesized=synthesized_turn_state,
        forwarded_affinity_kind=forwarded_request_context.context.original_affinity_kind,
        forwarded_affinity_key=forwarded_request_context.context.original_affinity_key,
        forwarded_file_owner_account_id=forwarded_request_context.context.file_owner_account_id,
        forwarded_client_ip=forwarded_request_context.context.client_ip,
        # The OpenAI-SDK contract rewrites (drop ``codex.*``, backfill terminal
        # output, synthesize ``response.created``) MUST be applied by the
        # origin instance — the one that actually responds to the client — so
        # they can honour the original route's ``enforce_openai_sdk_contract``
        # decision. This handler runs on the owner instance after the origin
        # forwarded the request via the internal bridge; if we re-applied them
        # here, a forwarded ``/backend-api/codex/responses`` request would
        # lose ``codex.*`` events (and gain a synthetic ``response.created``)
        # before the origin ever sees the stream. Forward verbatim and let
        # the origin run its own normalization.
        enforce_openai_sdk_contract=False,
        prohibit_fast_mode=await _prohibit_fast_mode_enabled(),
    )


async def _proxy_realtime_live_websocket_route(
    websocket: WebSocket,
    call_id: str,
    context: ProxyContext,
    *,
    protocol: RealtimeWebSocketProtocol,
    query_params: list[tuple[str, str]],
    redacted_path: str,
) -> None:
    _redact_realtime_live_websocket_scope(websocket, path=redacted_path)
    api_key, denial = await _validate_proxy_websocket_request(websocket, require_api_key=True)
    if denial is not None:
        await websocket.send_denial_response(denial)
        return
    assert api_key is not None
    try:
        if protocol is RealtimeWebSocketProtocol.LIVE_V3 and any(key == "call_id" for key, _value in query_params):
            raise ProxyResponseError(
                400,
                openai_error(
                    "invalid_realtime_call_id",
                    "Path-based realtime sidebands must not include a call_id query parameter",
                ),
            )
        await context.service.proxy_realtime_live_websocket(
            websocket,
            call_id,
            dict(websocket.headers),
            query_params,
            protocol=protocol,
            api_key=api_key,
            client_ip=resolve_request_client_host(websocket),
        )
    except ProxyResponseError as exc:
        if websocket.application_state == WebSocketState.CONNECTING:
            await websocket.send_denial_response(JSONResponse(status_code=exc.status_code, content=exc.payload))
        elif websocket.application_state == WebSocketState.CONNECTED:
            await websocket.close(code=1011)
    except Exception:
        logger.error("Realtime live websocket setup failed")
        if websocket.application_state == WebSocketState.CONNECTING:
            await websocket.send_denial_response(
                JSONResponse(
                    status_code=503,
                    content=openai_error(
                        "realtime_live_unavailable",
                        "Realtime live websocket is unavailable",
                        error_type="server_error",
                    ),
                )
            )
        elif websocket.application_state == WebSocketState.CONNECTED:
            await websocket.close(code=1011)


@v1_ws_router.websocket("/live/{call_id:realtime_live_call_id}")
async def v1_live_websocket(
    websocket: WebSocket,
    call_id: str,
    context: ProxyContext = Depends(get_proxy_websocket_context),
) -> None:
    await _proxy_realtime_live_websocket_route(
        websocket,
        call_id,
        context,
        protocol=RealtimeWebSocketProtocol.LIVE_V3,
        query_params=list(websocket.query_params.multi_items()),
        redacted_path="/v1/live/<redacted>",
    )


@ws_router.websocket("/{call_id:realtime_live_call_id}")
async def backend_codex_realtime_live_websocket(
    websocket: WebSocket,
    call_id: str,
    context: ProxyContext = Depends(get_proxy_websocket_context),
) -> None:
    await _proxy_realtime_live_websocket_route(
        websocket,
        call_id,
        context,
        protocol=RealtimeWebSocketProtocol.LIVE_V3,
        query_params=list(websocket.query_params.multi_items()),
        redacted_path="/backend-api/codex/<redacted>",
    )


@v1_ws_router.websocket("/realtime")
async def v1_realtime_websocket(
    websocket: WebSocket,
    context: ProxyContext = Depends(get_proxy_websocket_context),
) -> None:
    query_params = list(websocket.query_params.multi_items())
    call_ids = [value for key, value in query_params if key == "call_id"]
    call_id = call_ids[0] if len(call_ids) == 1 else ""
    await _proxy_realtime_live_websocket_route(
        websocket,
        call_id,
        context,
        protocol=RealtimeWebSocketProtocol.REALTIME_V1_V2,
        query_params=[item for item in query_params if item[0] != "call_id"],
        redacted_path="/v1/realtime",
    )


@v1_ws_router.websocket("/responses")
async def v1_responses_websocket(
    websocket: WebSocket,
    context: ProxyContext = Depends(get_proxy_websocket_context),
) -> None:
    capability_header_values = _required_capability_values(websocket.headers)
    api_key, denial = await _validate_proxy_websocket_request(
        websocket,
        allow_required_capability=True,
        require_api_key=bool(capability_header_values),
    )
    if denial is not None:
        await websocket.send_denial_response(denial)
        return
    source_fallback_denial = _source_websocket_fallback_denial(websocket, context, api_key)
    if source_fallback_denial is not None:
        await websocket.send_denial_response(source_fallback_denial)
        return
    # Capability routing resolves only on this transport, so a 426 would send
    # the session to an HTTP path that rejects the same capability with 400 —
    # and codex-rs treats the downgrade as session-scoped, so the client never
    # comes back. Keep capability handshakes on the websocket and let the
    # ordinary capability path surface real upstream failures.
    if not capability_header_values:
        transport_denial = await _websocket_upstream_transport_denial(api_key)
        if transport_denial is not None:
            await websocket.send_denial_response(transport_denial)
            return
    turn_state_header_present = proxy_affinity_module._turn_state_header_present(websocket.headers)
    turn_state = proxy_affinity_module.ensure_downstream_turn_state(websocket.headers)
    await websocket.accept(
        headers=[
            *proxy_affinity_module.build_downstream_turn_state_accept_headers(turn_state),
            *max_message_bytes_accept_headers(websocket.scope),
        ]
    )
    forwarded_headers = dict(websocket.headers)
    if not turn_state_header_present and CODEX_0150_RESPONSES_WEBSOCKET_WIRE_PROFILE.synthesized_turn_state_header:
        forwarded_headers["x-codex-turn-state"] = turn_state
    await context.service.proxy_responses_websocket(
        websocket,
        forwarded_headers,
        codex_session_affinity=False,
        openai_cache_affinity=True,
        api_key=api_key,
        client_ip=resolve_request_client_host(websocket),
        synthesized_turn_state=turn_state if not turn_state_header_present else None,
        capability_header_values=capability_header_values,
        catalog_tag_source=_served_catalog_tag_source(api_key, websocket.headers.get("user-agent")),
    )


@router.get("/models", response_model=CodexModelsResponse)
async def models(
    request: Request,
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    return await _build_codex_models_response(
        api_key,
        client_version=request.query_params.get("client_version"),
        if_none_match=request.headers.get("if-none-match"),
    )


@router.get("/codex-lb/capabilities", response_model=CodexLbCapabilitiesResponse)
@v1_router.get("/codex-lb/capabilities", response_model=CodexLbCapabilitiesResponse)
async def codex_lb_capabilities(
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> CodexLbCapabilitiesResponse:
    # Resolved relative to a Codex provider base_url, like <base_url>/models.
    # A prediction fork re-sends its parent's history plus a prediction prompt
    # under the parent's prompt-cache key, so each one spends the model's quota
    # or credit. The operator decides per model whether clients may start them
    # on their own, only when the user asks, or not at all.
    native_models = await _operator_available_native_models(get_model_registry().get_models_with_fallback(), api_key)
    prediction_modes = await _prediction_modes(api_key, native_models)
    models_by_mode = {
        mode: sorted(slug for slug, model_mode in prediction_modes.items() if model_mode is mode)
        for mode in PredictionMode
    }
    capabilities = [
        CodexLbCapability(id="composer_predictions", models=models_by_mode[PredictionMode.AUTOMATIC]),
        CodexLbCapability(id="composer_predictions_manual", models=models_by_mode[PredictionMode.ON_DEMAND]),
    ]
    # Usage covers every model a quota pool serves, so a client can tell a thread's pool from its model.
    if not await _hide_upstream_quota_for_api_key_clients(api_key):
        scope = await _usage_scope(api_key, native_models)
        usage_models = [*scope.native_models, *(model.slug for model in scope.source_models)]
        capabilities.append(CodexLbCapability(id="usage", models=sorted(usage_models)))
    return CodexLbCapabilitiesResponse(capabilities=capabilities)


async def _prediction_modes(
    api_key: ApiKeyData | None, native_models: Mapping[str, UpstreamModel]
) -> dict[str, PredictionMode]:
    """The prediction mode of every chat model a key can call from Codex.

    A redirected model follows the model that serves it, whose quota or credit it spends.
    """
    native, sources, _, redirects = await _catalog_redirects(
        {slug: model for slug, model in native_models.items() if _is_codex_backend_catalog_model(model)},
        await _list_enabled_source_catalog_models(api_key, require_responses=True),
        {},
        require_responses=True,
    )
    allowed_models = _allowed_models_for_api_key(api_key)
    exact_source_allowed_models = _exact_source_allowed_models_for_api_key(api_key)
    operator_modes = await get_model_prediction_modes_cache().get()
    modes: dict[str, PredictionMode] = {}
    for model in [*native.values(), *sources]:
        slug = model.slug
        exact = slug not in native and slug not in redirects
        allowed = exact_source_allowed_models if exact else allowed_models
        default = default_prediction_mode(model)
        if default is not None and (allowed is None or slug in allowed):
            modes.setdefault(slug, operator_modes.get(redirects.get(slug, slug), default))
    return modes


# The client's day began at most one calendar day ago; the day daylight saving time ends has 25 hours.
_USAGE_SINCE_MAX_AGE = timedelta(hours=25)


@router.get("/codex-lb/usage", response_model=CodexLbUsageResponse)
@v1_router.get("/codex-lb/usage", response_model=CodexLbUsageResponse)
async def codex_lb_usage(
    since: AwareDatetime = Query(description="Start of the client's day; the server does not know its time zone"),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> CodexLbUsageResponse:
    # Reads stored quota readings only, so desktop clients may poll it.
    if await _hide_upstream_quota_for_api_key_clients(api_key):
        raise HTTPException(status_code=403, detail="Upstream quota is hidden from API-key clients")
    if not timedelta(0) <= utcnow() - to_utc_naive(since) <= _USAGE_SINCE_MAX_AGE:
        raise HTTPException(status_code=400, detail="since must lie within the last 25 hours")
    native_models = await _operator_available_native_models(get_model_registry().get_models_with_fallback(), api_key)
    return await build_usage_snapshot(await _usage_scope(api_key, native_models), api_key=api_key, since=since)


async def _usage_scope(api_key: ApiKeyData | None, native_models: Mapping[str, UpstreamModel]) -> UsageScope:
    """The accounts and pool models a key's usage snapshot covers, after its model allowlist."""
    allowed_models = _allowed_models_for_api_key(api_key)
    allowed_source_models = _exact_source_allowed_models_for_api_key(api_key)
    return UsageScope(
        account_ids=(
            frozenset(api_key.assigned_account_ids)
            if api_key is not None and api_key.account_assignment_scope_enabled
            else None
        ),
        native_models=sorted(slug for slug in native_models if allowed_models is None or slug in allowed_models),
        source_models=[
            model
            for model in await _list_enabled_source_catalog_models(api_key)
            if model.source_kind in USAGE_SOURCE_KINDS
            and (allowed_source_models is None or model.slug in allowed_source_models)
        ],
    )


@v1_router.get("/models", response_model=None)
@v1_router.get("/models/", response_model=None, include_in_schema=False)
async def v1_models(
    request: Request,
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    # Codex clients pointed at this proxy via `openai_base_url` fetch their model
    # catalog from `<base_url>/models` and always append a `client_version` query
    # parameter. They require the Codex catalog shape (`{"models": [...]}`); the
    # OpenAI-compatible list shape fails to parse client-side, and the client
    # silently falls back to its bundled model metadata (stale tool_mode /
    # use_responses_lite flags and context windows). Serve the Codex catalog to
    # Codex clients and keep the OpenAI-compatible shape for everyone else.
    client_version = request.query_params.get("client_version")
    if client_version:
        return await _build_codex_models_response(
            api_key,
            client_version=client_version,
            if_none_match=request.headers.get("if-none-match"),
        )
    # Claude Code's gateway discovery sends `anthropic-version` and needs the Anthropic list.
    if request.headers.get("anthropic-version") is not None:
        return await _build_anthropic_models_response(api_key, now=time.time())
    return await _build_models_response(api_key)


@v1_router.post("/messages")
@v1_router.post("/messages/count_tokens")
async def claude_messages(
    request: Request,
    payload: dict[str, Any] = Body(...),
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    from app.modules.claude.billing import has_signature
    from app.modules.claude.credentials import ClaudeError
    from app.modules.claude.dispatch import ClaudeDispatchPreparer
    from app.modules.claude.repository import ClaudeRepository

    count_tokens = request.url.path.rstrip("/").endswith("/count_tokens")
    ingress_body = await request.body() if has_signature(payload) else None
    native_body = dict(payload)
    requested_model = native_body.get("model")
    if not isinstance(requested_model, str) or not requested_model:
        return JSONResponse(
            anthropic_error_body("invalid_request_error", "model is required"),
            status_code=400,
        )
    try:
        selection = decode_discovery_alias(requested_model)
    except MessagesRequestError as exc:
        return _logged_error_json_response(request, 400, anthropic_error_body("invalid_request_error", str(exc)))
    try:
        resolution = await resolve_request_model(selection.model, api_key, native_claude_ids=True)
    except ProxyModelRedirectUnavailable as exc:
        return _logged_error_json_response(
            request,
            400,
            {"type": "error", "error": {"type": exc.error_type, "code": exc.code, "message": exc.message}},
        )
    except ProxyModelNotAllowed as exc:
        return _logged_error_json_response(
            request, exc.status_code, anthropic_error_body("permission_error", exc.message)
        )
    model = resolution.model
    if redirect := resolution.redirect:
        set_request_model_redirect(redirect)
        log_model_redirect(redirect, request.url.path)
    if selection.fast and not _model_offers_fast_mode(model):
        return _logged_error_json_response(
            request, 400, anthropic_error_body("invalid_request_error", f"Model '{model}' has no Fast Mode")
        )
    if not model.startswith(("anthropic/", "claude-")):
        if ingress_body is not None:
            return _logged_error_json_response(
                request,
                400,
                anthropic_error_body(
                    "invalid_request_error", "Signed Claude requests require native Messages passthrough"
                ),
            )
        return await _messages_with_responses_model(
            request,
            payload,
            resolution,
            context,
            api_key,
            fast=selection.fast,
            reported_model=model if resolution.redirect else requested_model,
            count_tokens=count_tokens,
        )
    model = model if model.startswith("anthropic/") else "anthropic/" + model
    native_body["model"] = model
    strip_proxy_thinking(native_body)
    validate_model_access(api_key, resolution.requested_model if resolution.redirect else model)
    estimate = ResponsesRequest(
        model=model, instructions="", input=json.dumps(native_body), stream=native_body.get("stream") is True
    )
    denial = await _required_capability_http_transport_denial(request, api_key, payload=estimate)
    if denial is not None:
        return denial
    try:
        from app.modules.claude.wire_identity import native_conversation_id

        conversation = native_conversation_id(native_body, request.headers)
        async with get_background_session() as session:
            prepared = await ClaudeDispatchPreparer(ClaudeRepository(session)).prepare(
                native_body,
                api_key,
                conversation_id=conversation,
                incoming_headers=request.headers,
                endpoint="count_tokens" if count_tokens else "messages",
                translated=False,
                ingress_body=ingress_body,
            )
            from app.db.session import detach_session_objects

            detach_session_objects(session)
        return await _dispatch_source_responses_response(
            request,
            estimate,
            source=prepared.source,
            api_key=api_key,
            rate_limit_headers=await _rate_limit_headers_for_request(context, api_key),
            pre_normalization_effort=None,
            context=context,
            native_request=prepared,
            count_tokens=count_tokens,
        )
    except ClaudeError as exc:
        detail = exc.error_detail
        if detail["type"] == "server_error":
            detail["type"] = "api_error"
        return JSONResponse(
            {
                "type": "error",
                "error": detail,
            },
            status_code=exc.status_code,
            headers=exc.messages_response_headers,
        )
    except ModelSourceForwardingError as exc:
        return JSONResponse(
            exc.payload,
            status_code=exc.status_code,
            headers=_source_error_response_headers({}, exc),
        )


async def _messages_with_responses_model(
    request: Request,
    body: dict[str, Any],
    resolution: ModelResolution,
    context: ProxyContext,
    api_key: ApiKeyData | None,
    *,
    fast: bool,
    reported_model: str,
    count_tokens: bool,
) -> Response:
    """Serve a Messages request for a Responses model through the `/v1/responses` dispatch."""
    model = resolution.model
    key = envelope_key()
    try:
        validate_model_access(api_key, resolution.requested_model)
        translated = translate_messages_request(
            body,
            model=model,
            fast=fast,
            identity=messages_identity(body, request.headers),
            envelope_key=key,
            reasoning_levels=await _messages_model_reasoning_levels(model, api_key),
        )
        responses_payload = V1ResponsesRequest.model_validate(translated.payload)
    except MessagesRequestError as exc:
        return _logged_error_json_response(request, 400, anthropic_error_body("invalid_request_error", str(exc)))
    except ValidationError as exc:
        message = exc.errors()[0]["msg"] if exc.errors() else "Invalid request payload"
        return _logged_error_json_response(request, 400, anthropic_error_body("invalid_request_error", message))
    except ProxyModelNotAllowed as exc:
        return _logged_error_json_response(
            request, exc.status_code, anthropic_error_body("permission_error", exc.message)
        )
    if count_tokens:
        # A local estimate: no account selection, API-key reservation or upstream request.
        return JSONResponse({"input_tokens": estimate_input_tokens(translated.payload)})
    try:
        response = await _required_capability_http_transport_denial(
            request, api_key, payload=responses_payload
        ) or await _serve_v1_responses(request, responses_payload, context, api_key, model_resolution=resolution)
    except (ProxyModelNotAllowed, ProxyReasoningEffortNotAllowed, ProxyRateLimitError) as exc:
        status, envelope = anthropic_error(
            exc.status_code, {"code": exc.code, "type": exc.error_type, "message": exc.message}
        )
        return _logged_error_json_response(request, status, envelope)
    projector = MessagesStreamProjector(
        model=model, reported_model=reported_model, tool_names=translated.tool_names, envelope_key=key
    )
    return await messages_response(response, projector, stream=translated.stream, clock=clock_for(context.service))


async def _messages_model_reasoning_levels(model: str, api_key: ApiKeyData | None) -> tuple[str, ...]:
    """The efforts the catalog entry serving `model` supports: a native model, else an enabled source model.

    A model in neither catalog has no levels; dispatch then rejects it as unavailable.
    """
    catalog_model = get_model_registry().get_models_with_fallback().get(model)
    if catalog_model is None:
        catalog_model = next(
            (
                source_model
                for source_model in await _list_enabled_source_catalog_models(api_key, require_responses=True)
                if source_model.slug == model
            ),
            None,
        )
    if catalog_model is None:
        return ()
    return tuple(level.effort for level in catalog_model.supported_reasoning_levels)


@v1_router.get("/models/{model_id:path}", response_model=None)
async def v1_model_retrieve(
    request: Request,
    model_id: str,
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    # Always return the OpenAI-compatible single-model object regardless of
    # `client_version`, matching OpenAI's GET /v1/models/{model} endpoint.
    return await _build_model_response(request, model_id, api_key)


@v1_router.get("/usage", response_model=V1UsageResponse)
async def v1_usage(
    api_key: ApiKeyData = Security(validate_usage_api_key),
) -> V1UsageResponse | JSONResponse:
    usage_sections = _parse_usage_sections(api_key.usage_sections)
    async with get_background_session() as session:
        service = ApiKeysService(ApiKeysRepository(session), usage_repository=UsageRepository(session))
        usage = await service.get_key_usage_summary_for_self(api_key.id)
        aggregate_limits = (
            await _build_aggregate_credit_limits(session, clock=REAL_CLOCK)
            if "upstream_limits" in usage_sections
            else {}
        )
        hide_upstream_limits = await _hide_upstream_quota_for_api_key_clients(api_key)
        account_pool_usage = (
            await _build_account_pool_usage(
                session,
                assigned_account_ids=api_key.assigned_account_ids,
                account_assignment_scope_enabled=api_key.account_assignment_scope_enabled,
            )
            if "account_pool_usage" in usage_sections and not hide_upstream_limits
            else None
        )

    if usage is None:
        raise ProxyAuthError("Invalid API key")

    own_limits = [_to_v1_usage_limit_response(limit) for limit in usage.limits]
    upstream_limits = [] if hide_upstream_limits else _ordered_aggregate_limits(aggregate_limits)

    return V1UsageResponse(
        request_count=usage.request_count,
        total_tokens=usage.total_tokens,
        cached_input_tokens=usage.cached_input_tokens,
        total_cost_usd=usage.total_cost_usd,
        limits=own_limits or upstream_limits,
        upstream_limits=upstream_limits,
        account_pool_usage=account_pool_usage,
    )


def _is_reset_credit_selectable_account(account: Account) -> bool:
    return bool(account.chatgpt_account_id) and account.status not in (
        AccountStatus.DEACTIVATED,
        AccountStatus.PAUSED,
    )


def _eligible_reset_credit_accounts(accounts: list[Account], api_key: ApiKeyData) -> list[Account]:
    if api_key.account_assignment_scope_enabled:
        assigned_ids = {account_id for account_id in api_key.assigned_account_ids if account_id}
        requested_accounts = [account for account in accounts if account.id in assigned_ids]
    else:
        requested_accounts = accounts
    return [account for account in requested_accounts if _is_reset_credit_selectable_account(account)]


def _project_reset_credit_accounts(accounts: list[Account], api_key: ApiKeyData) -> list[tuple[str, str]]:
    eligible_accounts = sorted(
        _eligible_reset_credit_accounts(accounts, api_key),
        key=lambda account: (account.email, account.id),
    )
    return [(account.id, account.email) for account in eligible_accounts]


def _list_available_reset_credits(account_id: str, email: str) -> list[V1ResetCreditEntry]:
    snapshot = get_rate_limit_reset_credits_store().get(account_id)
    if snapshot is None or snapshot.available_count <= 0:
        return []

    available_credits = [credit for credit in snapshot.credits if credit.status == "available"]
    if not available_credits:
        return []

    far_future = datetime.max.replace(tzinfo=timezone.utc)
    ordered_credits = sorted(
        available_credits,
        key=lambda credit: (credit.expires_at or far_future, credit.id),
    )
    return [
        V1ResetCreditEntry(
            account_id=account_id,
            email=email,
            redeem_id=credit.id,
            expired_at=credit.expires_at,
        )
        for credit in ordered_credits
    ]


def _is_reset_credit_account_in_api_key_pool(account: Account | None, api_key: ApiKeyData) -> bool:
    if account is None or not _is_reset_credit_selectable_account(account):
        return False
    if not api_key.account_assignment_scope_enabled:
        return True
    assigned_ids = {account_id for account_id in api_key.assigned_account_ids if account_id}
    return account.id in assigned_ids


def _translate_v1_reset_credit_consume_error(exc: ConsumeResetCreditError) -> HTTPException:
    status_code = exc.status_code if exc.status_code > 0 else 503
    return HTTPException(status_code=status_code, detail=exc.message)


def _translate_v1_reset_credit_fetch_error(exc: ResetCreditFetchError) -> HTTPException:
    status_code = exc.status_code if exc.status_code > 0 else 503
    return HTTPException(status_code=status_code, detail=exc.message)


async def _fetch_authoritative_reset_credit(
    *,
    account_id: str,
    redeem_id: str,
    access_token: str,
    chatgpt_account_id: str | None,
    route: ResolvedUpstreamRoute | None,
) -> ResetCreditItem | None:
    """Resolve a redeem_id against a live upstream fetch when the local snapshot misses.

    A replica-local snapshot can be empty (fresh replica) or stale (peer
    redeemed), so upstream is authoritative before returning a 409. The fresh
    snapshot replaces whatever this replica had cached either way.
    """
    try:
        credits_response = await fetch_reset_credits(
            access_token,
            chatgpt_account_id,
            route=route,
            allow_direct_egress=route is None,
        )
    except ResetCreditFetchError as exc:
        raise _translate_v1_reset_credit_fetch_error(exc) from exc
    await get_rate_limit_reset_credits_store().set(account_id, build_snapshot(credits_response))
    if credits_response.available_count <= 0:
        return None
    for credit in credits_response.credits:
        if credit.id == redeem_id and credit.status == "available":
            return credit
    return None


def _should_invalidate_v1_reset_credit_snapshot_on_consume_error(exc: ConsumeResetCreditError) -> bool:
    return exc.status_code == 409


def _translate_v1_reset_credit_refresh_error(exc: RefreshError) -> HTTPException:
    if exc.is_permanent:
        get_account_selection_cache().invalidate()
    return HTTPException(
        status_code=409,
        detail=f"Reset credit redeem could not refresh account credentials: {exc.message}",
    )


@asynccontextmanager
async def _serialize_v1_reset_credit_redeem(account_id: str, *, session: AsyncSession) -> AsyncGenerator[None]:
    """Serialize the v1 redeem section, mapping claim contention to the OpenAI envelope.

    The shared serializer raises ``RedeemClaimTimeoutError`` on SQLite claim
    contention; on this surface that must surface as an ``HTTPException`` so
    the ``/v1/*`` handler renders the OpenAI error envelope instead of the
    dashboard one.
    """
    try:
        async with serialize_reset_credit_redeem(account_id, session=session):
            yield
    except RedeemClaimTimeoutError as exc:
        raise HTTPException(
            status_code=409,
            detail="Another reset credit redemption is already in progress for this account",
        ) from exc


@asynccontextmanager
async def _v1_reset_credit_accounts_refresh_scope() -> AsyncGenerator[AccountsRepository]:
    async with get_background_session() as session:
        yield AccountsRepository(session)


async def _ensure_v1_reset_credit_account_fresh(account_id: str) -> _V1ResetCreditFreshCredentials:
    async with get_background_session() as session:
        repo = AccountsRepository(session)
        account = await repo.get_by_id(account_id)
        # An account marked for background deletion is already deleted from
        # every consumer's point of view (its credentials are wiped).
        if account is None or account.delete_requested_at is not None:
            raise HTTPException(status_code=404, detail="Account not found")
        auth_manager = AuthManager(
            repo,
            refresh_repo_factory=_v1_reset_credit_accounts_refresh_scope,
        )
        refreshed = await auth_manager.ensure_fresh(account, force=False)
        return _V1ResetCreditFreshCredentials(
            access_token_encrypted=refreshed.access_token_encrypted,
            chatgpt_account_id=refreshed.chatgpt_account_id,
        )


@usage_router.get("/v1/reset-credit", response_model=list[V1ResetCreditEntry])
async def v1_reset_credit(
    api_key: ApiKeyData = Security(validate_usage_api_key),
) -> list[V1ResetCreditEntry]:
    async with get_background_session() as session:
        accounts = await AccountsRepository(session).list_accounts(refresh_existing=True)
        eligible_accounts = _project_reset_credit_accounts(accounts, api_key)

    response: list[V1ResetCreditEntry] = []
    for account_id, account_email in eligible_accounts:
        response.extend(_list_available_reset_credits(account_id, account_email))
    return response


@usage_router.post(
    "/v1/reset-credit",
    response_model=V1ResetCreditRedeemResponse,
)
async def v1_redeem_reset_credit(
    request: Request,
    payload: V1ResetCreditRedeemRequest,
    api_key: ApiKeyData = Security(validate_usage_api_key),
    context: ProxyContext = Depends(get_proxy_context),
) -> V1ResetCreditRedeemResponse | JSONResponse:
    capability_transport_denial = await _required_capability_http_transport_denial(request, api_key)
    if capability_transport_denial is not None:
        return capability_transport_denial
    async with get_background_session() as session:
        account = await AccountsRepository(session).get_by_id(payload.account_id)
        # A pending-deletion account is gone (credentials wiped): treat it
        # exactly like an account outside the pool. ``getattr`` because pool
        # membership tests stub the account with plain namespaces.
        if account is not None and getattr(account, "delete_requested_at", None) is not None:
            account = None
        if not _is_reset_credit_account_in_api_key_pool(account, api_key):
            raise HTTPException(status_code=403, detail="Account is outside the API key pool")
        if account is None:
            raise HTTPException(status_code=403, detail="Account is outside the API key pool")
        account_id = account.id

        async with _serialize_v1_reset_credit_redeem(account_id, session=session):
            try:
                route = await _resolve_reset_credit_route(session, account_id)
            except UpstreamProxyRouteError as exc:
                raise HTTPException(status_code=503, detail="Unable to resolve upstream proxy route") from exc
            try:
                redeem_credentials = await _ensure_v1_reset_credit_account_fresh(account_id)
            except RefreshError as exc:
                raise _translate_v1_reset_credit_refresh_error(exc) from exc
            access_token = TokenEncryptor().decrypt(redeem_credentials.access_token_encrypted)
            # Re-validate against upstream AFTER winning the cross-replica claim
            # rather than trusting the replica-local snapshot. A peer replica may
            # have redeemed this redeem_id while we waited for the claim, and our
            # cached snapshot can still show it as available until the
            # invalidation poll clears it; consuming from the stale cache would
            # send a second upstream consume for an already-redeemed credit.
            credit = await _fetch_authoritative_reset_credit(
                account_id=account_id,
                redeem_id=payload.redeem_id,
                access_token=access_token,
                chatgpt_account_id=redeem_credentials.chatgpt_account_id,
                route=route,
            )
            if credit is None:
                raise HTTPException(status_code=409, detail="Requested reset credit is unavailable")
            redeem_started_at = clock_for(context.service).time()
            baseline = await capture_reset_credit_baseline(BackgroundUsageRepository(), account_id)
            try:
                result = await consume_reset_credit(
                    access_token,
                    redeem_credentials.chatgpt_account_id,
                    credit.id,
                    route=route,
                    allow_direct_egress=route is None,
                )
            except ConsumeResetCreditError as exc:
                if _should_invalidate_v1_reset_credit_snapshot_on_consume_error(exc):
                    await get_rate_limit_reset_credits_store().invalidate(account_id)
                    await bump_cache_invalidation_local(NAMESPACE_RESET_CREDITS)
                raise _translate_v1_reset_credit_consume_error(exc) from exc
            await get_rate_limit_reset_credits_store().invalidate(account_id)
            await bump_cache_invalidation_local(NAMESPACE_RESET_CREDITS)
            try:
                redemption = (
                    ResetCreditRedemption(started_at=redeem_started_at, baseline_reset_at=baseline)
                    if result.code == "reset" and result.windows_reset > 0
                    else None
                )
                await _refresh_usage_after_v1_reset_credit_redeem(account_id, redemption)
            except Exception:
                logger.warning(
                    "V1 reset credit consume succeeded but usage refresh failed account_id=%s",
                    account_id,
                    exc_info=True,
                )
            redeemed_at = result.credit.redeemed_at if result.credit else None
            return V1ResetCreditRedeemResponse(
                code=result.code,
                windows_reset=result.windows_reset,
                redeemed_at=redeemed_at,
            )


async def _resolve_reset_credit_route(session: AsyncSession, account_id: str) -> ResolvedUpstreamRoute | None:
    return await resolve_upstream_route(
        session,
        account_id=account_id,
        operation="reset_credits_consume",
        scope="account",
    )


async def _refresh_usage_after_v1_reset_credit_redeem(
    account_id: str, redemption: ResetCreditRedemption | None
) -> None:
    async with get_background_session() as session:
        account = await AccountsRepository(session).get_by_id(account_id)
        if account is None:
            logger.warning(
                "V1 reset credit consume succeeded but account disappeared before usage refresh account_id=%s",
                account_id,
            )
            return
        usage_updater = UsageUpdater(
            UsageRepository(session),
            AccountsRepository(session),
            AdditionalUsageRepository(session),
        )
        refreshed = await usage_updater.wake_and_refresh(account, reset_credit_redemption=redemption)
    if refreshed:
        get_account_selection_cache().invalidate()
        return
    logger.warning(
        "V1 reset credit consume succeeded but usage refresh returned no update account_id=%s",
        account_id,
    )


async def _run_v1_warmup(
    request: Request,
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = None,
    *,
    mode: str,
) -> Response:
    capability_transport_denial = await _required_capability_http_transport_denial(request, api_key)
    if capability_transport_denial is not None:
        return capability_transport_denial
    if mode not in _WARMUP_MODES:
        return _logged_error_json_response(
            request,
            400,
            openai_error(
                "invalid_request_error",
                "Invalid warmup mode. Supported values: normal, strict, force.",
                error_type="invalid_request_error",
            ),
        )

    try:
        result = await context.service.warmup(mode=mode, headers=request.headers, api_key=api_key)
    except ValueError as exc:
        return _logged_error_json_response(
            request,
            400,
            openai_error(
                "invalid_request_error",
                str(exc),
                error_type="invalid_request_error",
            ),
        )

    response = WarmupResponse(
        mode=result.mode,
        total_accounts=result.total_accounts,
        submitted=[
            WarmupSubmittedAccount(
                account_id=entry.account_id,
                request_id=entry.request_id,
                model=entry.model,
            )
            for entry in result.submitted
        ],
        skipped=[
            WarmupSkippedAccount(
                account_id=entry.account_id,
                reason=entry.reason,
            )
            for entry in result.skipped
        ],
        failed=[
            WarmupFailedAccount(
                account_id=entry.account_id,
                error_code=entry.error_code,
                error_message=entry.error_message,
            )
            for entry in result.failed
        ],
    )
    return JSONResponse(content=response.model_dump(mode="json"))


@v1_router.post("/warmup", response_model=WarmupResponse)
async def v1_warmup(
    request: Request,
    payload: WarmupRequest = Body(...),
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    return await _run_v1_warmup(
        request,
        context,
        api_key,
        mode=payload.mode.strip().lower(),
    )


@v1_router.post("/warmup/{mode}", response_model=WarmupResponse)
async def v1_warmup_by_mode(
    request: Request,
    mode: str,
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    return await _run_v1_warmup(
        request,
        context,
        api_key,
        mode=mode.strip().lower(),
    )


def _ordered_aggregate_limits(aggregate_limits: dict[str, V1UsageLimitResponse]) -> list[V1UsageLimitResponse]:
    return [limit for window in ("5h", "7d", "monthly") if (limit := aggregate_limits.get(window)) is not None]


def _parse_usage_sections(raw: str) -> set[str]:
    if not raw or not raw.strip():
        return set()
    return {s.strip() for s in raw.split(",") if s.strip()}


async def _build_account_pool_usage(
    session: AsyncSession,
    *,
    assigned_account_ids: list[str],
    account_assignment_scope_enabled: bool,
) -> AccountPoolUsageResponse | None:
    from app.modules.api_keys.repository import ApiKeysRepository

    repo = ApiKeysRepository(session)
    usage_repo = UsageRepository(session)
    if account_assignment_scope_enabled:
        all_accounts = await repo.list_accounts_by_ids(assigned_account_ids)
        usage_account_ids: list[str] | None = assigned_account_ids
    else:
        all_accounts = await repo.list_all_accounts()
        usage_account_ids = None

    primary_usage = await usage_repo.latest_by_account("primary", account_ids=usage_account_ids)
    secondary_usage = await usage_repo.latest_by_account("secondary", account_ids=usage_account_ids)

    data = _compute_pooled_credits(
        assigned_account_ids=assigned_account_ids,
        all_accounts=all_accounts,
        primary_usage=primary_usage,
        secondary_usage=secondary_usage,
        account_assignment_scope_enabled=account_assignment_scope_enabled,
    )
    return AccountPoolUsageResponse(
        primary=data.remaining_percent_primary,
        secondary=data.remaining_percent_secondary,
    )


def _to_v1_usage_limit_response(limit: ApiKeySelfLimitData) -> V1UsageLimitResponse:
    return V1UsageLimitResponse(
        limit_type=limit.limit_type,
        limit_window=limit.limit_window,
        max_value=limit.max_value,
        current_value=limit.current_value,
        remaining_value=limit.remaining_value,
        model_filter=limit.model_filter,
        reset_at=limit.reset_at.isoformat() + "Z",
        source=limit.source,
    )


async def _build_codex_usage_payload_for_api_key(api_key: ApiKeyData) -> RateLimitStatusPayloadData:
    async with get_background_session() as session:
        service = ApiKeysService(ApiKeysRepository(session))
        usage = await service.get_key_usage_summary_for_self(api_key.id)

    if usage is None:
        raise ProxyAuthError("Invalid API key")

    key_limits = [_to_v1_usage_limit_response(limit) for limit in usage.limits]
    primary_credit_limit = _select_codex_usage_limit(key_limits, "5h") or _select_codex_usage_limit(key_limits, "daily")
    secondary_credit_limit = _select_codex_usage_limit(key_limits, "7d") or _select_codex_usage_limit(
        key_limits, "weekly"
    )
    monthly_credit_limit = _select_codex_usage_limit(key_limits, "monthly")

    return RateLimitStatusPayloadData(
        plan_type="api_key",
        rate_limit=_rate_limit_details(
            _codex_usage_window_snapshot(primary_credit_limit),
            _codex_usage_window_snapshot(secondary_credit_limit),
            _codex_usage_window_snapshot(monthly_credit_limit),
        ),
        credits=_codex_usage_credit_snapshot(primary_credit_limit, secondary_credit_limit, monthly_credit_limit),
    )


async def _apply_api_key_enforcement_with_fast_mode_policy(
    request: Request,
    payload: ResponsesRequest | ResponsesCompactRequest,
    api_key: ApiKeyData | None,
    *,
    prohibit_fast_mode: bool | None = None,
    model_resolution: ModelResolution | None = None,
) -> tuple[bool, bool, str | None, str]:
    if prohibit_fast_mode is None:
        prohibit_fast_mode = await _prohibit_fast_mode_enabled()
    resolution = model_resolution or getattr(request.state, "model_resolution", None)
    if resolution is None:
        resolution = await resolve_request_model(payload.model, api_key)
    if redirect := resolution.redirect:
        if get_request_model_redirect() is None:
            set_request_model_redirect(redirect)
            log_model_redirect(redirect, "websocket" if request.scope.get("source_websocket") else request.url.path)
    enforcement = apply_api_key_enforcement(
        payload,
        api_key,
        prohibit_fast_mode=prohibit_fast_mode,
        compaction_routes=await compaction_routes_for(payload),
        model_resolution=resolution,
    )
    validate_model_access(api_key, resolution.requested_model if resolution.redirect else payload.model)
    raw = resolution.raw_source_model
    if payload.model != resolution.model or (prohibit_fast_mode and model_alias_requests_fast_mode(raw)):
        raw = payload.model
    return (
        prohibit_fast_mode,
        enforcement.service_tier_was_enforced,
        enforcement.pre_normalization_reasoning_effort,
        raw,
    )


async def _prohibit_fast_mode_enabled() -> bool:
    settings = await get_settings_cache().get()
    return bool(getattr(settings, "prohibit_fast_mode", False))


def _model_offers_fast_mode(model: str) -> bool:
    entry = get_model_registry().get_models_with_fallback().get(model)
    return entry is not None and model_offers_fast_mode(entry)


async def _rate_limit_headers_for_request(
    context: ProxyContext,
    api_key: ApiKeyData | None,
) -> dict[str, str]:
    if await _hide_upstream_quota_for_api_key_clients(api_key):
        return {}
    return await context.service.rate_limit_headers()


async def _rate_limit_headers_for_source(
    context: ProxyContext,
    api_key: ApiKeyData | None,
    source: ModelSource,
    model: str,
) -> dict[str, str]:
    """A source turn reports its provider's subscription pool; sources without one report nothing."""

    if source.kind != "claude" or await _hide_upstream_quota_for_api_key_clients(api_key):
        return {}
    return await context.service.claude_rate_limit_headers(model)


async def _release_reservation_deferring_cancellation(
    reservation: ApiKeyUsageReservationData,
) -> None:
    await _await_cleanup_deferring_cancellation(_release_reservation(reservation))


async def _await_result_deferring_cancellation(awaitable: Awaitable[_T]) -> tuple[_T, bool]:
    """Finish an owned awaitable despite repeated cancellation and report whether cancellation arrived."""

    result, cancellation = await _shared_await_result_deferring_cancellation(awaitable)
    return result, cancellation is not None


async def _await_cleanup_deferring_cancellation(awaitable: Awaitable[object]) -> None:
    """Finish a required cleanup operation despite repeated cancellation delivery."""

    await _shared_await_cleanup_deferring_cancellation(awaitable)


async def _rate_limit_headers_with_reservation_cleanup(
    context: ProxyContext,
    api_key: ApiKeyData | None,
    owned_reservation: ApiKeyUsageReservationData | None,
    *,
    reservation_cleanup: _ResponsesReservationCleanup | None = None,
) -> dict[str, str]:
    try:
        return await _rate_limit_headers_for_request(context, api_key)
    except BaseException:
        if reservation_cleanup is not None:
            await reservation_cleanup.release(action="rate limit headers")
        elif owned_reservation is not None:
            try:
                await _release_reservation_deferring_cancellation(owned_reservation)
            except (Exception, asyncio.CancelledError):
                logger.warning(
                    "Failed to release API key reservation after rate-limit header failure",
                    exc_info=True,
                )
        raise


@dataclass(slots=True)
class _ResponsesReservationCleanup:
    owns_reservation: bool
    reservation: ApiKeyUsageReservationData | None
    scheduler: _ResponsesCleanupScheduler | None
    request_id: str
    released: bool = False

    async def release(self, *, action: str) -> None:
        if not self.owns_reservation or self.released:
            return
        self.released = True
        await _release_reservation_best_effort(
            self.reservation,
            action=action,
            scheduler=self.scheduler,
            request_id=self.request_id,
        )


class _ResponsesCleanupScheduler(Protocol):
    def _schedule_cancel_safe_cleanup(
        self,
        coro: Coroutine[Any, Any, None],
        *,
        action: str,
        request_id: str,
    ) -> asyncio.Task[None]: ...


def _responses_origin_may_release_reservation(
    *,
    service_cleanup_ready_event: asyncio.Event,
    owner_forward_dispatched_event: asyncio.Event | None = None,
    owner_forward_rejected_event: asyncio.Event | None = None,
) -> bool:
    if service_cleanup_ready_event.is_set():
        return False
    if owner_forward_dispatched_event is None or not owner_forward_dispatched_event.is_set():
        return True
    return owner_forward_rejected_event is not None and owner_forward_rejected_event.is_set()


def _responses_cleanup_scheduler(service: object) -> _ResponsesCleanupScheduler | None:
    if callable(getattr(service, "_schedule_cancel_safe_cleanup", None)):
        return cast(_ResponsesCleanupScheduler, service)
    return None


async def _guard_chat_bridge_reservation(
    stream: AsyncIterator[str],
    *,
    reservation: ApiKeyUsageReservationData | None,
    service: object,
) -> AsyncIterator[str]:
    cleanup = _ResponsesReservationCleanup(
        owns_reservation=True,
        reservation=reservation,
        scheduler=_responses_cleanup_scheduler(service),
        request_id=ensure_request_id(),
    )
    ready, dispatched, rejected = asyncio.Event(), asyncio.Event(), asyncio.Event()

    @contextmanager
    def settlement_signals() -> Generator[None]:
        ready_token = _bind_propagated_responses_service_cleanup_ready(ready)
        dispatched_token = _bind_propagated_responses_owner_forward_dispatched(dispatched)
        rejected_token = _bind_propagated_responses_owner_forward_rejected(rejected)
        try:
            yield
        finally:
            _reset_propagated_responses_owner_forward_rejected(rejected_token)
            _reset_propagated_responses_owner_forward_dispatched(dispatched_token)
            _reset_propagated_responses_service_cleanup_ready(ready_token)

    try:
        while True:
            # Startup probes and response consumers can run in different tasks.
            # Never retain a ContextVar token across a yield to either caller.
            with settlement_signals():
                try:
                    line = await anext(stream)
                except StopAsyncIteration:
                    break
            yield line
    finally:
        with anyio.CancelScope(shield=True), settlement_signals():
            await _close_responses_stream_best_effort(stream, action="chat bridge")
            if _responses_origin_may_release_reservation(
                service_cleanup_ready_event=ready,
                owner_forward_dispatched_event=dispatched,
                owner_forward_rejected_event=rejected,
            ):
                await cleanup.release(action="chat bridge")


def _select_codex_usage_limit(
    limits: list[V1UsageLimitResponse],
    window: str,
) -> V1UsageLimitResponse | None:
    candidates = [
        limit
        for limit in limits
        if limit.limit_window == window and limit.model_filter is None and limit.limit_type == "credits"
    ]
    return candidates[0] if candidates else None


def _codex_usage_window_snapshot(limit: V1UsageLimitResponse | None) -> RateLimitWindowSnapshotData | None:
    if limit is None or limit.max_value <= 0:
        return None
    reset_at = datetime.fromisoformat(limit.reset_at.replace("Z", "+00:00"))
    reset_epoch = int(reset_at.timestamp())
    now_epoch = int(time.time())
    used_percent = max(0, min(100, int((limit.current_value / limit.max_value) * 100)))
    window_seconds = {"5h": 18000, "daily": 86400, "7d": 604800, "weekly": 604800, "monthly": 2592000}.get(
        limit.limit_window
    )
    return RateLimitWindowSnapshotData(
        used_percent=used_percent,
        limit_window_seconds=window_seconds,
        reset_after_seconds=max(0, reset_epoch - now_epoch),
        reset_at=reset_epoch,
    )


def _codex_usage_credit_snapshot(
    primary_limit: V1UsageLimitResponse | None,
    secondary_limit: V1UsageLimitResponse | None,
    monthly_limit: V1UsageLimitResponse | None = None,
) -> CreditStatusDetailsData | None:
    preferred = monthly_limit or secondary_limit or primary_limit
    if preferred is None or preferred.limit_type != "credits":
        return None
    return CreditStatusDetailsData(
        has_credits=preferred.remaining_value > 0,
        unlimited=False,
        balance=str(preferred.remaining_value),
        approx_local_messages=None,
        approx_cloud_messages=None,
    )


def _codex_usage_reset_credits_from_request(request: Request) -> RateLimitResetCreditsData | None:
    usage_payload = getattr(request.state, "codex_usage_identity_payload", None)
    summary = getattr(usage_payload, "rate_limit_reset_credits", None)
    if summary is None:
        return None
    return RateLimitResetCreditsData(available_count=max(0, int(summary.available_count or 0)))


def _attach_codex_usage_reset_credits(
    payload: RateLimitStatusPayloadData,
    request: Request,
) -> RateLimitStatusPayloadData:
    reset_credits = _codex_usage_reset_credits_from_request(request)
    if reset_credits is None:
        return payload
    return replace(payload, rate_limit_reset_credits=reset_credits)


async def _build_aggregate_credit_limits(session: AsyncSession, *, clock: Clock) -> dict[str, V1UsageLimitResponse]:
    usage_repository = UsageRepository(session)
    primary_latest = await usage_repository.latest_by_account(window="primary")
    secondary_latest = await usage_repository.latest_by_account(window="secondary")
    monthly_latest = await usage_repository.latest_by_account(window="monthly")

    account_ids = primary_latest.keys() | secondary_latest.keys() | monthly_latest.keys()
    if not account_ids:
        return {}

    accounts = await _load_accounts_by_id(session, account_ids)
    account_map = {account.id: account for account in accounts}
    primary_rows = []
    secondary_rows = []
    monthly_rows = []
    for account in accounts:
        primary = primary_latest.get(account.id)
        secondary = secondary_latest.get(account.id)
        monthly = monthly_latest.get(account.id)
        if monthly is not None and usage_core.monthly_usage_is_current(account.plan_type, primary, secondary, monthly):
            monthly_rows.append(usage_history_to_window_row(monthly))
            primary = usage_core.current_usage_with_long_window(primary, monthly)
            secondary = usage_core.current_usage_with_long_window(secondary, monthly)
        if primary is not None:
            primary_rows.append(usage_history_to_window_row(primary))
        if secondary is not None:
            secondary_rows.append(usage_history_to_window_row(secondary))

    primary_rows, secondary_rows = usage_core.normalize_weekly_only_rows(primary_rows, secondary_rows)
    limits: dict[str, V1UsageLimitResponse] = {}

    now_epoch = int(clock.time())
    for window_key, rows, label in (
        ("primary", primary_rows, "5h"),
        ("secondary", secondary_rows, "7d"),
        ("monthly", monthly_rows, "monthly"),
    ):
        if not rows:
            continue
        current_rows = usage_core.expire_elapsed_window_rows(rows, now_epoch=now_epoch)
        summary = usage_core.summarize_usage_window(current_rows, account_map, window_key)
        max_value = max(0, int(round(summary.capacity_credits or 0.0)))
        if max_value <= 0:
            continue
        if summary.reset_at is None:
            continue
        current_value = max(0, min(int(round(summary.used_credits or 0.0)), max_value))
        limits[label] = V1UsageLimitResponse(
            limit_type="credits",
            limit_window=label,
            max_value=max_value,
            current_value=current_value,
            remaining_value=max(0, max_value - current_value),
            model_filter=None,
            reset_at=datetime.fromtimestamp(summary.reset_at, tz=timezone.utc).isoformat().replace("+00:00", "Z"),
            source="aggregate",
        )

    return limits


async def _load_accounts_by_id(session: AsyncSession, account_ids: set[str]) -> list[Account]:
    if not account_ids:
        return []
    result = await session.execute(
        select(Account).where(
            Account.id.in_(account_ids),
            Account.status.notin_((AccountStatus.DEACTIVATED, AccountStatus.PAUSED)),
        )
    )
    return list(result.scalars().all())


@transcribe_router.post("/transcribe", openapi_extra=_BACKEND_TRANSCRIBE_OPENAPI_EXTRA)
async def backend_transcribe(
    request: Request,
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> JSONResponse:
    capability_transport_denial = await _required_capability_http_transport_denial(request, api_key)
    if capability_transport_denial is not None:
        return capability_transport_denial
    multipart = await _parse_transcription_multipart(request, require_model=False)
    return await _transcribe_request(
        request=request,
        multipart=multipart,
        context=context,
        api_key=api_key,
    )


# Synthetic ``model`` strings used for API-key limit accounting +
# request-log filtering on the file upload protocol. They never reach
# upstream -- this is a proxy-internal name only.
_FILES_CREATE_LIMIT_MODEL: Final = "files-create"
_FILES_FINALIZE_LIMIT_MODEL: Final = "files-finalize"


@files_router.post("/files")
async def backend_files_create(
    request: Request,
    payload: FileCreateRequest = Body(...),
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> JSONResponse:
    """Forward a `POST /backend-api/files` upload registration to upstream.

    Accepts ``{file_name, file_size, use_case}`` and returns the upstream
    JSON verbatim (typically ``{file_id, upload_url}``) so callers can
    PUT the bytes directly to the SAS upload URL without going through
    the proxy. The 16 MiB websocket ceiling on ``/responses`` does not
    apply here -- upstream caps file size at 512 MiB which we enforce in
    ``FileCreateRequest``.
    """
    capability_transport_denial = await _required_capability_http_transport_denial(request, api_key)
    if capability_transport_denial is not None:
        return capability_transport_denial
    reservation = await _enforce_request_limits(
        api_key,
        request_model=_FILES_CREATE_LIMIT_MODEL,
        request_service_tier=None,
        request_is_metadata=True,
    )
    try:
        result = await context.service.create_file(
            payload.model_dump(mode="json", exclude_none=True),
            request.headers,
            api_key=api_key,
        )
    except FileProxyError as exc:
        error = _parse_error_envelope(exc.payload)
        return _logged_error_json_response(
            request,
            exc.status_code,
            error.model_dump(mode="json", exclude_none=True),
        )
    except ProxyResponseError as exc:
        error = _parse_error_envelope(exc.payload)
        return _logged_error_json_response(
            request,
            exc.status_code,
            error.model_dump(mode="json", exclude_none=True),
        )
    finally:
        await _release_reservation(reservation)
    return JSONResponse(content=result)


@files_router.post("/files/{file_id}/uploaded")
async def backend_files_finalize(
    request: Request,
    file_id: str = Path(..., min_length=1),
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> JSONResponse:
    """Forward a `POST /backend-api/files/{file_id}/uploaded` finalize call.

    The upstream contract returns ``{status: success|retry|failed,
    download_url, file_name, mime_type, ...}``. ``service.finalize_file``
    polls upstream for up to 30 s while ``status == "retry"``; we return
    the final payload verbatim so the caller sees what upstream saw.
    """
    capability_transport_denial = await _required_capability_http_transport_denial(request, api_key)
    if capability_transport_denial is not None:
        return capability_transport_denial
    reservation = await _enforce_request_limits(
        api_key,
        request_model=_FILES_FINALIZE_LIMIT_MODEL,
        request_service_tier=None,
        request_is_metadata=True,
    )
    try:
        result = await context.service.finalize_file(
            file_id,
            request.headers,
            api_key=api_key,
        )
    except FileProxyError as exc:
        error = _parse_error_envelope(exc.payload)
        return _logged_error_json_response(
            request,
            exc.status_code,
            error.model_dump(mode="json", exclude_none=True),
        )
    except ProxyResponseError as exc:
        error = _parse_error_envelope(exc.payload)
        return _logged_error_json_response(
            request,
            exc.status_code,
            error.model_dump(mode="json", exclude_none=True),
        )
    finally:
        await _release_reservation(reservation)
    return JSONResponse(content=result)


@v1_router.post(
    "/audio/transcriptions",
    openapi_extra=_V1_AUDIO_TRANSCRIPTIONS_OPENAPI_EXTRA,
)
async def v1_audio_transcriptions(
    request: Request,
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    capability_transport_denial = await _required_capability_http_transport_denial(request, api_key)
    if capability_transport_denial is not None:
        return capability_transport_denial
    multipart = await _parse_transcription_multipart(request, require_model=True)
    assert multipart.model is not None
    model = multipart.model
    source = await _select_audio_transcriptions_model_source(model, api_key)
    if source is not None:
        validate_model_access(api_key, model)
        rate_limit_headers = await _rate_limit_headers_for_request(context, api_key)
        return await _source_audio_transcription_response(
            request=request,
            model=model,
            multipart=multipart,
            source=source,
            api_key=api_key,
            rate_limit_headers=rate_limit_headers,
        )
    if model != _TRANSCRIPTION_MODEL:
        return _logged_error_json_response(
            request,
            status_code=400,
            content=_openai_invalid_transcription_model_error(model),
        )
    return await _transcribe_request(
        request=request,
        multipart=multipart,
        context=context,
        api_key=api_key,
    )


class V1EmbeddingsRequest(BaseModel):
    """OpenAI-compatible embeddings request.

    Only ``model`` and ``input`` are validated; other OpenAI params
    (``encoding_format``, ``dimensions``, ``user``, …) pass through to the
    model source verbatim.
    """

    model_config = ConfigDict(extra="allow")

    model: str
    input: str | list[str] | list[int] | list[list[int]]


class V1DecisionsRequest(BaseModel):
    """OpenAI Decisions API request (``POST /v1/decisions``).

    Only the presence of ``model`` (the routing key), ``input`` and
    ``questions`` is validated here; their contents and every other field
    (``safety_identifier``, …) pass through to the model source verbatim, and
    the source owns the full schema.
    """

    model_config = ConfigDict(extra="allow")

    model: str
    input: str | list[JsonValue]
    questions: list[JsonValue]


class V1SystemOneRequest(BaseModel):
    """vLLM structured-decision request (``POST /v1/systemone``).

    vLLM treats ``model`` as optional because a server hosts one model; the
    proxy requires it because it is the routing key across sources. ``state``
    and ``questions`` are required as upstream requires them; everything passes
    through verbatim.
    """

    model_config = ConfigDict(extra="allow")

    model: str
    state: JsonValue
    questions: dict[str, JsonValue]


@v1_router.post("/embeddings")
async def v1_embeddings(
    request: Request,
    payload: V1EmbeddingsRequest = Body(...),
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    return await _source_endpoint_request(
        request,
        payload=payload,
        model=payload.model,
        capability="embeddings",
        forward=forward_source_embeddings,
        context=context,
        api_key=api_key,
    )


@v1_router.post("/decisions")
async def v1_decisions(
    request: Request,
    payload: V1DecisionsRequest = Body(...),
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    return await _source_endpoint_request(
        request,
        payload=payload,
        model=payload.model,
        capability="decisions",
        forward=forward_source_decisions,
        context=context,
        api_key=api_key,
    )


@v1_router.post("/systemone")
async def v1_systemone(
    request: Request,
    payload: V1SystemOneRequest = Body(...),
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    return await _source_endpoint_request(
        request,
        payload=payload,
        model=payload.model,
        capability="systemone",
        forward=forward_source_systemone,
        context=context,
        api_key=api_key,
    )


async def _source_endpoint_request(
    request: Request,
    *,
    payload: BaseModel,
    model: str,
    capability: SourceEndpointCapability,
    forward: Callable[[ModelSource, dict[str, JsonValue]], Awaitable[SourceJsonResult]],
    context: ProxyContext,
    api_key: ApiKeyData | None,
) -> Response:
    """Serve a JSON endpoint that only opted-in model sources implement.

    Embeddings, decisions and structured decisions have no subscription-backed
    fallback: a model no enabled capable source serves is ``model_not_found``.
    """

    capability_transport_denial = await _required_capability_http_transport_denial(request, api_key, payload=payload)
    if capability_transport_denial is not None:
        return capability_transport_denial
    rate_limit_headers = await _rate_limit_headers_for_request(context, api_key)
    source = await _select_endpoint_model_source(model, api_key, capability)
    if source is None:
        return _logged_error_json_response(
            request,
            status_code=404,
            content=openai_error(
                "model_not_found",
                f"The model '{model}' does not exist or no enabled model source supports {capability} for it",
                error_type="invalid_request_error",
            ),
            headers=rate_limit_headers,
        )
    validate_model_access(api_key, model)
    return await _source_endpoint_response(
        request=request,
        model=model,
        payload=payload,
        source=source,
        capability=capability,
        forward=forward,
        api_key=api_key,
        rate_limit_headers=rate_limit_headers,
    )


@v1_router.post(
    "/images/generations",
    response_model=None,
    openapi_extra=_V1_IMAGES_GENERATIONS_OPENAPI_EXTRA,
)
async def v1_images_generations(
    request: Request,
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    started_at: float = getattr(request.state, IMAGE_ROUTE_STARTED_AT_STATE)
    try:
        body: object = json.loads(await request.body())
    except (ValueError, UnicodeDecodeError):
        body = None
    requested_model = body.get("model") if isinstance(body, dict) else None
    stream = isinstance(body, dict) and body.get("stream") is True
    capability_transport_denial = await _required_capability_http_transport_denial(request, api_key)
    if capability_transport_denial is not None:
        _record_required_capability_image_transport_denial(
            request,
            route="generations",
            model=requested_model if isinstance(requested_model, str) else None,
            stream=stream,
        )
        return capability_transport_denial
    if body is None:
        record_images_route_observability(
            route="generations",
            model=None,
            stream=False,
            status=400,
            outcome="invalid_request",
            started_at=started_at,
        )
        return _logged_error_json_response(
            request,
            400,
            image_invalid_request_error("Expected a JSON request body.", param="prompt"),
        )
    if isinstance(body, dict) and isinstance(requested_model, str | None):
        effective_model = api_key_enforced_model(api_key) or requested_model or DEFAULT_IMAGE_MODEL
        if effective_model.startswith("openrouter/"):
            from app.modules.openrouter.images import image_response

            body["model"] = effective_model
            return await image_response(request, body, api_key, operation="generations")
    return await public_image_response(
        request,
        context,
        api_key,
        operation="generations",
        body=body,
        started_at=started_at,
    )


def _coerce_image_form_stream_for_observability(stream: str | None) -> bool:
    if stream is None:
        return False
    return stream.strip().lower() == "true"


def _record_required_capability_image_transport_denial(
    request: Request,
    *,
    route: Literal["generations", "edits"],
    model: str | None,
    stream: bool,
) -> None:
    started_at = getattr(request.state, IMAGE_ROUTE_STARTED_AT_STATE, None)
    if not isinstance(started_at, float):
        started_at = time.perf_counter()
    record_images_route_observability(
        route=route,
        model=model,
        stream=stream,
        status=400,
        outcome="invalid_request",
        started_at=started_at,
    )


def _images_edit_invalid_request_response(
    request: Request,
    *,
    message: str,
    param: str,
    model: str | None,
    stream: bool,
    started_at: float,
) -> JSONResponse:
    record_images_route_observability(
        route="edits",
        model=model,
        stream=stream,
        status=400,
        outcome="invalid_request",
        started_at=started_at,
    )
    return _logged_error_json_response(request, 400, image_invalid_request_error(message, param=param))


@v1_router.post(
    "/images/edits",
    response_model=None,
    openapi_extra=_V1_IMAGES_EDITS_OPENAPI_EXTRA,
)
async def v1_images_edits(
    request: Request,
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    capability_transport_denial = await _required_capability_http_transport_denial(request, api_key)
    if capability_transport_denial is not None:
        _record_required_capability_image_transport_denial(
            request,
            route="edits",
            model=None,
            stream=False,
        )
        return capability_transport_denial
    started_at: float = getattr(request.state, IMAGE_ROUTE_STARTED_AT_STATE)
    raise_for_unsupported_multipart_content_encoding(request)

    async with bounded_multipart_form(request, IMAGE_EDITS_MULTIPART_POLICY) as form:
        model = optional_text(form, "model")
        observability_stream = _coerce_image_form_stream_for_observability(optional_text(form, "stream"))
        setattr(request.state, IMAGE_ROUTE_MODEL_STATE, model)
        setattr(request.state, IMAGE_ROUTE_STREAM_STATE, observability_stream)
        required_text(form, "prompt")

        file_items = uploaded_file_items(form)
        unknown_file = next(
            (field for field, _upload in file_items if field not in {"image", "image[]", "mask"}),
            None,
        )
        if unknown_file is not None:
            return _images_edit_invalid_request_response(
                request,
                message=f"Unknown file field '{unknown_file}'.",
                param=unknown_file,
                model=model,
                stream=observability_stream,
                started_at=started_at,
            )

        merged_images = ordered_uploads(form, ("image", "image[]"))
        if len(merged_images) > 16:
            return _images_edit_invalid_request_response(
                request,
                message="At most 16 image parts are allowed.",
                param="image",
                model=model,
                stream=observability_stream,
                started_at=started_at,
            )
        if not merged_images:
            return _images_edit_invalid_request_response(
                request,
                message="At least one ``image`` (or ``image[]``) multipart part is required.",
                param="image",
                model=model,
                stream=observability_stream,
                started_at=started_at,
            )

        mask_values = form.getlist("mask")
        if len(mask_values) > 1:
            return _images_edit_invalid_request_response(
                request,
                message="At most one mask part is allowed.",
                param="mask",
                model=model,
                stream=observability_stream,
                started_at=started_at,
            )
        mask = optional_upload(form, "mask")

        images_payload: list[tuple[bytes, str | None]] = []
        for upload in merged_images:
            data = await read_bounded_upload(
                upload,
                max_bytes=IMAGE_EDITS_MULTIPART_POLICY.max_file_bytes,
                param="image",
            )
            if not data:
                return _images_edit_invalid_request_response(
                    request,
                    message="image part is empty",
                    param="image",
                    model=model,
                    stream=observability_stream,
                    started_at=started_at,
                )
            images_payload.append((data, upload.content_type))

        mask_payload: tuple[bytes, str | None] | None = None
        if mask is not None:
            mask_data = await read_bounded_upload(
                mask,
                max_bytes=IMAGE_EDITS_MULTIPART_POLICY.max_file_bytes,
                param="mask",
            )
            if not mask_data:
                return _images_edit_invalid_request_response(
                    request,
                    message="mask part is empty",
                    param="mask",
                    model=model,
                    stream=observability_stream,
                    started_at=started_at,
                )
            mask_payload = (mask_data, mask.content_type)

        text_fields = ordered_text_items(form)

    effective_model = api_key_enforced_model(api_key) or model or DEFAULT_IMAGE_MODEL
    if effective_model.startswith("openrouter/"):
        from app.modules.openrouter.images import image_response

        image_form = dict(text_fields)
        image_form["model"] = effective_model
        return await image_response(
            request,
            image_form,
            api_key,
            operation="edits",
            images=images_payload,
            has_mask=mask_payload is not None,
        )
    return await public_image_response(
        request,
        context,
        api_key,
        operation="edits",
        body=native_edit_body(text_fields, images_payload, mask_payload),
        started_at=started_at,
    )


@router.post("/images/generations", response_model=None, include_in_schema=False)
async def codex_images_generations(
    request: Request,
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    from app.modules.proxy.native_images import native_image_response

    return await native_image_response(request, context, api_key, operation="generations")


@router.post("/images/edits", response_model=None, include_in_schema=False)
async def codex_images_edits(
    request: Request,
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    from app.modules.proxy.native_images import native_image_response

    return await native_image_response(request, context, api_key, operation="edits")


@v1_router.post("/images/variations", include_in_schema=False)
async def v1_images_variations(
    request: Request,
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    # ``api_key`` is captured purely so the standard
    # ``Security(validate_proxy_api_key)`` dependency runs and rejects
    # unauthenticated callers with the same policy as every other
    # /v1/images/* route (and the rest of /v1). Without it, this
    # endpoint would return a public 404 even when proxy API-key auth
    # is enabled, which is an inconsistent auth surface.
    del api_key
    return _logged_error_json_response(
        request,
        status_code=404,
        content=openai_error(
            "not_found_error",
            "/v1/images/variations is not supported by codex-lb. Use /v1/images/edits with an explicit prompt instead.",
            error_type="invalid_request_error",
        ),
    )


async def _build_codex_models_response(
    api_key: ApiKeyData | None,
    *,
    client_version: str | None,
    if_none_match: str | None,
) -> Response:
    reservation = await _enforce_request_limits(
        api_key,
        request_model=None,
        request_service_tier=None,
    )
    try:
        response = await _build_codex_models_response_body(api_key, client_version=client_version)
        tag = catalog_tag(bytes(response.body))
        get_catalog_tag_cache().record(_catalog_scope(api_key, client_version), tag)
        if client_has_catalog(if_none_match, tag):
            response = Response(status_code=304)
        response.headers["ETag"] = tag
        response.headers["Cache-Control"] = "private, no-cache"
        response.headers["Vary"] = "Authorization"
        return response
    finally:
        if reservation is not None:
            await _release_reservation_deferring_cancellation(reservation)


def _catalog_scope(api_key: ApiKeyData | None, client_version: str | None) -> CatalogScope:
    return CatalogScope(
        api_key_id=api_key.id if api_key is not None else None,
        persistent_client=client_supports_persistent(client_version),
        reads_instructions_template=client_reads_instructions_template(client_version),
    )


def _served_catalog_tag_source(api_key: ApiKeyData | None, user_agent: str | None) -> CatalogTagSource | None:
    """The tag of the catalog this WebSocket client gets from ``/models``."""
    client_version = user_agent_client_version(user_agent)
    if client_version is None:
        # Which catalog this client is served is unknown, so there is no tag to announce.
        return None

    async def build() -> bytes:
        current_key = None
        if api_key is not None:
            # The key's model policy may have changed since this connection's handshake.
            async with get_background_session() as session:
                current_key = await ApiKeysService(ApiKeysRepository(session)).get_key_by_id(api_key.id)
        response = await _build_codex_models_response_body(current_key, client_version=client_version)
        return bytes(response.body)

    async def source() -> str | None:
        try:
            return await get_catalog_tag_cache().get(_catalog_scope(api_key, client_version), build)
        except Exception:
            # The tag only saves a download; the turn that carries it must go on.
            logger.warning("codex_catalog_tag_unavailable", exc_info=True)
            return None

    return source


async def _build_codex_models_response_body(
    api_key: ApiKeyData | None,
    *,
    client_version: str | None,
) -> Response:
    persistent_client = client_supports_persistent(client_version)
    allowed_models = _allowed_models_for_api_key(api_key)
    exact_source_allowed_models = _exact_source_allowed_models_for_api_key(api_key)
    visibility_allowed_models = _codex_model_visibility_allowed_models(api_key)
    auto_enable_astra_notes = api_key is not None and api_key.auto_enable_astra_notes
    context_window_overrides = await _effective_context_window_overrides()
    hidden_models = await get_hidden_models_cache().get()

    registry = get_model_registry()
    models = await _operator_available_native_models(registry.get_models_with_fallback(), api_key)
    metadata_models = registry.get_models_for_metadata()
    source_models = [
        model
        for model in await _list_enabled_source_catalog_models(api_key, require_responses=True)
        # OpenAI's monthly API credit does not cover Codex usage; API-key models serve /v1 only.
        if model.raw.get("supports_streaming") is True and model.source_kind != "openai_apikey"
    ]
    models, source_models, context_window_overrides, redirects = await _catalog_redirects(
        models, source_models, context_window_overrides, require_responses=True
    )
    names = await get_model_display_names_cache().get()
    models = named_by_slug(models, names)
    metadata_models = named_by_slug(metadata_models, names)
    source_models = named_models(source_models, names)
    visible_source_models = []
    for source_model in source_models:
        if visibility_allowed_models is None and not _source_catalog_model_allowed(
            source_model, redirects, allowed_models, exact_source_allowed_models
        ):
            continue
        visible_source_models.append(source_model)
    visible_source_models.sort(
        key=lambda model: (
            _SOURCE_KIND_ORDER.get(model.source_kind or "", len(_SOURCE_KIND_ORDER)),
            _effective_source_codex_visibility(
                model,
                visibility_allowed_models=visibility_allowed_models,
                exact_source_allowed_models=(
                    allowed_models if model.slug in redirects else exact_source_allowed_models
                ),
            )
            != "list",
        )
    )
    source_model_slugs = {
        model.slug
        for model in visible_source_models
        if _effective_source_codex_visibility(
            model,
            visibility_allowed_models=visibility_allowed_models,
            exact_source_allowed_models=allowed_models if model.slug in redirects else exact_source_allowed_models,
        )
        == "list"
    }

    if not models and not metadata_models and not source_models:
        return JSONResponse(content=CodexModelsResponse(models=[], data=[]).model_dump(mode="json"))

    # Every key sees the same routed prompt: it derives from the unscoped
    # native catalog, not from the models this key may list.
    routed_instructions = routed_base_instructions(
        model for model in registry.get_models_with_fallback().values() if _is_codex_backend_catalog_model(model)
    )
    if routed_instructions is None:
        if visible_source_models:
            logger.warning(
                "codex_catalog_routed_instructions_unavailable source_models=%d",
                len(visible_source_models),
            )
        routed_instructions = ""

    entries: list[CodexModelEntry] = []
    data: list[ModelListItem] = []
    seen_slugs: set[str] = set()
    for slug, model in models.items():
        if not _is_codex_backend_catalog_model(model):
            continue
        if visibility_allowed_models is None:
            if allowed_models is not None and slug not in allowed_models:
                continue
            entry = _to_codex_model_entry(
                model,
                persistent_client=persistent_client,
                context_window_overrides=context_window_overrides,
                visibility="hide" if slug in hidden_models else None,
                auto_enable_astra_notes=auto_enable_astra_notes,
            )
            entries.append(entry)
            seen_slugs.add(slug)
            if is_public_model(model, allowed_models) and entry.visibility == "list":
                data.append(
                    _to_model_list_item(
                        slug,
                        model,
                        created=_model_list_created_at(model),
                        context_window_overrides=context_window_overrides,
                    )
                )
            continue
        entry = _to_codex_model_entry(
            model,
            persistent_client=persistent_client,
            context_window_overrides=context_window_overrides,
            visibility="list" if slug in visibility_allowed_models and slug not in hidden_models else "hide",
            auto_enable_astra_notes=auto_enable_astra_notes,
        )
        entries.append(entry)
        seen_slugs.add(slug)
        if is_public_model(model, allowed_models) and entry.visibility == "list":
            data.append(
                _to_model_list_item(
                    slug,
                    model,
                    created=_model_list_created_at(model),
                    context_window_overrides=context_window_overrides,
                )
            )
    for slug, model in metadata_models.items():
        if (
            slug in redirects
            or slug in models
            or slug in source_model_slugs
            or not _is_codex_backend_catalog_model(model)
        ):
            continue
        if visibility_allowed_models is None and allowed_models is not None and slug not in allowed_models:
            continue
        entries.append(
            _to_codex_model_entry(
                model,
                persistent_client=persistent_client,
                visibility="hide",
                context_window_overrides=context_window_overrides,
            )
        )
        seen_slugs.add(slug)
    source_entries_start = len(entries)
    source_priority_start = max((entry.priority for entry in entries), default=-1) + 1
    for model in visible_source_models:
        if model.slug in seen_slugs:
            continue
        if visibility_allowed_models is None:
            entry = _to_codex_model_entry(
                model,
                persistent_client=persistent_client,
                context_window_overrides=context_window_overrides,
                visibility="hide" if model.slug in hidden_models else None,
                base_instructions=source_base_instructions(model, routed_instructions),
            )
            entries.append(entry)
            seen_slugs.add(model.slug)
            if model.supported_in_api and entry.visibility == "list":
                data.append(
                    _to_model_list_item(
                        model.slug,
                        model,
                        created=_model_list_created_at(model),
                        context_window_overrides=context_window_overrides,
                    )
                )
            continue
        entry = _to_codex_model_entry(
            model,
            persistent_client=persistent_client,
            context_window_overrides=context_window_overrides,
            visibility=(
                "hide"
                if model.slug in hidden_models
                else _effective_source_codex_visibility(
                    model,
                    visibility_allowed_models=visibility_allowed_models,
                    exact_source_allowed_models=(
                        allowed_models if model.slug in redirects else exact_source_allowed_models
                    ),
                )
            ),
            base_instructions=source_base_instructions(model, routed_instructions),
        )
        entries.append(entry)
        seen_slugs.add(model.slug)
        if model.supported_in_api and entry.visibility == "list":
            data.append(
                _to_model_list_item(
                    model.slug,
                    model,
                    created=_model_list_created_at(model),
                    context_window_overrides=context_window_overrides,
                )
            )
    # Codex sorts by priority, not response order. Keep native priorities intact.
    for priority, entry in enumerate(entries[source_entries_start:], start=source_priority_start):
        entry.priority = priority
    content = CodexModelsResponse(models=entries, data=data).model_dump(mode="json")
    if client_reads_instructions_template(client_version):
        content["models"] = [without_repeated_instructions(entry) for entry in content["models"]]
    return JSONResponse(content=content)


async def _build_models_response(api_key: ApiKeyData | None) -> Response:
    reservation = await _enforce_request_limits(
        api_key,
        request_model=None,
        request_service_tier=None,
    )
    try:
        return await _build_models_response_body(api_key)
    finally:
        if reservation is not None:
            await _release_reservation_deferring_cancellation(reservation)


async def _build_model_response(
    request: Request,
    model_id: str,
    api_key: ApiKeyData | None,
) -> Response:
    reservation = await _enforce_request_limits(
        api_key,
        request_model=None,
        request_service_tier=None,
    )
    try:
        return await _build_model_response_body(request, model_id, api_key)
    finally:
        if reservation is not None:
            await _release_reservation_deferring_cancellation(reservation)


async def _build_v1_model_items(
    api_key: ApiKeyData | None,
) -> list[ModelListItem]:
    allowed_models = _allowed_models_for_api_key(api_key)
    exact_source_allowed_models = _exact_source_allowed_models_for_api_key(api_key)
    context_window_overrides = await _effective_context_window_overrides()
    hidden_models = await get_hidden_models_cache().get()

    registry = get_model_registry()
    models = await _operator_available_native_models(registry.get_models_with_fallback(), api_key)
    source_models = await _list_enabled_source_catalog_models(api_key)
    models, source_models, context_window_overrides, redirects = await _catalog_redirects(
        models, source_models, context_window_overrides
    )
    names = await get_model_display_names_cache().get()
    models = named_by_slug(models, names)
    source_models = named_models(source_models, names)

    if not models and not source_models:
        return []

    items: list[ModelListItem] = []
    seen_slugs: set[str] = set()
    for slug, model in models.items():
        if slug in hidden_models or not is_public_model(model, allowed_models):
            continue
        items.append(
            _to_model_list_item(
                slug,
                model,
                created=_model_list_created_at(model),
                context_window_overrides=context_window_overrides,
            )
        )
        seen_slugs.add(slug)
    for model in source_models:
        if model.slug in seen_slugs or model.slug in hidden_models:
            continue
        if not _source_catalog_model_allowed(model, redirects, allowed_models, exact_source_allowed_models):
            continue
        items.append(
            _to_model_list_item(
                model.slug,
                model,
                created=_model_list_created_at(model),
                context_window_overrides=context_window_overrides,
            )
        )
        seen_slugs.add(model.slug)
    if DEFAULT_IMAGE_MODEL not in hidden_models and (allowed_models is None or DEFAULT_IMAGE_MODEL in allowed_models):
        native_image = await _native_image_list_item(redirects)
        if native_image is not None:
            items.append(native_image)
    return items


async def _build_models_response_body(
    api_key: ApiKeyData | None,
) -> Response:
    items = await _build_v1_model_items(api_key)
    return JSONResponse(content=_dump_v1_models_response(ModelListResponse(data=items)))


async def _build_model_response_body(
    request: Request,
    model_id: str,
    api_key: ApiKeyData | None,
) -> Response:
    items = await _build_v1_model_items(api_key)
    item = next((candidate for candidate in items if candidate.id == model_id), None)
    if item is None:
        return _logged_error_json_response(
            request,
            status_code=404,
            content=openai_error(
                "model_not_found",
                f"The model '{model_id}' does not exist",
                error_type="invalid_request_error",
            ),
        )
    return JSONResponse(content=_dump_v1_model_item(item))


async def _native_image_list_item(redirects: Mapping[str, str]) -> ModelListItem | None:
    """The image model Codex's image backend requests, described as the model that serves it."""
    target = redirects.get(DEFAULT_IMAGE_MODEL)
    if target is None:
        return _image_list_item(
            DEFAULT_IMAGE_MODEL,
            native_image_description(DEFAULT_IMAGE_MODEL),
            input_modalities=["text", "image"],
            supports_streaming=True,
            created=0,
        )
    model = (await image_redirect_targets()).get(target)
    if model is None:
        # An inactive redirect fails the request, so the alias is not offered.
        return None
    return _image_list_item(
        DEFAULT_IMAGE_MODEL,
        published_image_description(model),
        input_modalities=list(model.input_modalities),
        supports_streaming=model.raw.get("supports_streaming", False),
        created=_model_list_created_at(model),
    )


def _image_list_item(
    slug: str,
    image: dict[str, JsonValue],
    *,
    input_modalities: list[str],
    supports_streaming: JsonValue,
    created: int,
) -> ModelListItem:
    return ModelListItem.model_validate(
        {
            "id": slug,
            "created": created,
            "owned_by": "codex-lb",
            "api_types": ["images"],
            "capabilities": {
                "input_modalities": input_modalities,
                "output_modalities": ["image"],
                "supports_streaming": supports_streaming,
            },
            "image": image,
        }
    )


_ANTHROPIC_LIST_PROVIDERS: Final[Mapping[str, str]] = {
    MODEL_SOURCE_KIND_SUBSCRIPTION: "OpenAI account",
    "openai_apikey": "OpenAI API",
    "claude": "Claude account",
    "antigravity": "Antigravity account",
    "openrouter": "OpenRouter",
}
# Subscription providers list after OpenAI's own models, then other sources.
_SOURCE_KIND_ORDER: Final[Mapping[str, int]] = {"claude": 0, "antigravity": 1}
# Sources whose adapter expands local history: they never continue an upstream response by ID, so any
# account of the pool can serve the next turn.
_STATELESS_ADAPTER_KINDS: Final = frozenset({"openrouter", "openai_apikey", "claude", "antigravity"})
# Sources whose adapter translates Responses itself: tools, namespaces and item IDs stay intact.
_TRANSLATING_ADAPTER_KINDS: Final = frozenset({"claude", "antigravity"})
# A source summarization turn that completed without summary text; the compaction resends it once.
_SOURCE_COMPACTION_EMPTY_CODE: Final = "model_source_compaction_empty"
# Tool types the Antigravity adapter declares; web_search runs as the native CLI's search_web.
_ANTIGRAVITY_TOOL_TYPES: Final = frozenset({"custom", "namespace", "tool_search", "web_search"})


async def _build_anthropic_models_response(api_key: ApiKeyData | None, *, now: float) -> Response:
    reservation = await _enforce_request_limits(
        api_key,
        request_model=None,
        request_service_tier=None,
    )
    try:
        return await _build_anthropic_models_response_body(api_key, now=now)
    finally:
        if reservation is not None:
            await _release_reservation_deferring_cancellation(reservation)


async def _build_anthropic_models_response_body(api_key: ApiKeyData | None, *, now: float) -> Response:
    """The models `/v1/messages` can serve for this key, in Anthropic's list shape (Claude Code discovery)."""
    allowed_models = _allowed_models_for_api_key(api_key)
    exact_source_allowed_models = _exact_source_allowed_models_for_api_key(api_key)
    context_window_overrides = await _effective_context_window_overrides()
    hidden_models = await get_hidden_models_cache().get()
    created_at = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    native_models = await _operator_available_native_models(get_model_registry().get_models_with_fallback(), api_key)
    source_models = [
        model
        for model in await _list_enabled_source_catalog_models(api_key, require_responses=True)
        if model.raw.get("supports_streaming") is True
    ]
    native_models, source_models, context_window_overrides, redirects = await _catalog_redirects(
        native_models, source_models, context_window_overrides, require_responses=True
    )
    names = await get_model_display_names_cache().get()
    native_models = named_by_slug(native_models, names)
    source_models = named_models(source_models, names)
    listed = [model for model in native_models.values() if is_public_model(model, allowed_models)]
    source_models = [
        model
        for model in source_models
        if model.slug not in native_models
        and _source_catalog_model_allowed(model, redirects, allowed_models, exact_source_allowed_models)
    ]
    listed.extend(
        sorted(
            source_models,
            key=lambda model: _SOURCE_KIND_ORDER.get(model.source_kind or "", len(_SOURCE_KIND_ORDER)),
        )
    )
    # Claude Code has no visibility field; the list is its picker, so catalog-hidden
    # and operator-hidden models stay out.
    listed = [model for model in listed if _model_visibility(model) == "list" and model.slug not in hidden_models]
    # Claude Code can only pick a model, so Fast is a sibling row; it is omitted where it would have no effect.
    fast_rows = not await _prohibit_fast_mode_enabled() and (api_key is None or api_key.enforced_service_tier is None)

    data: list[dict[str, JsonValue]] = []
    for model in listed:
        claude = model.source_kind == "claude"
        model_id = (
            model.slug
            if model.slug in redirects
            else model.slug.removeprefix("anthropic/")
            if claude
            else discovery_alias(model.slug)
        )
        entry: dict[str, JsonValue] = {
            "type": "model",
            "id": model_id,
            "display_name": model.display_name,
            "description": (
                f"{_ANTHROPIC_LIST_PROVIDERS.get(model.source_kind, 'OpenAI-compatible source')} via codex-lb"
            ),
            "created_at": created_at,
            "max_input_tokens": _resolved_context_window(model, context_window_overrides),
        }
        max_tokens = _v1_max_output_tokens(model)
        if max_tokens is not None:
            entry["max_tokens"] = max_tokens
        data.append(entry)
        if fast_rows and model.slug in native_models and model_offers_fast_mode(model):
            data.append(
                {
                    **entry,
                    "id": discovery_alias(model.slug, fast=True),
                    "display_name": f"{model.display_name} · Fast",
                    "description": f"{entry['description']} · Fast",
                }
            )
    return JSONResponse(
        content={
            "data": data,
            "has_more": False,
            "first_id": data[0]["id"] if data else None,
            "last_id": data[-1]["id"] if data else None,
        }
    )


async def _catalog_redirects(
    native_models: dict[str, UpstreamModel],
    source_models: list[UpstreamModel],
    overrides: Mapping[str, int],
    *,
    require_responses: bool = False,
) -> tuple[dict[str, UpstreamModel], list[UpstreamModel], Mapping[str, int], dict[str, str]]:
    redirects = await get_model_redirects_cache().get()
    if not redirects:
        return native_models, source_models, overrides, redirects
    # Availability, API-key assignment and list visibility do not define the
    # metadata of the model selected by a redirect. Filter the alias itself.
    native_targets = native_redirect_targets()
    source_targets = await source_redirect_targets(require_responses=require_responses)
    targets = {**source_targets, **native_targets}
    native = {slug: model for slug, model in native_models.items() if slug not in redirects}
    sources = [model for model in source_models if model.slug not in redirects]
    windows = {slug: window for slug, window in overrides.items() if slug not in redirects}
    for source, target in redirects.items():
        if model_redirect_inactivity(target, redirects, targets) is not None:
            continue
        original = targets.get(source)
        model = targets[target]
        raw = {**model.raw, "visibility": "list"}
        if "id" in raw:
            raw["id"] = source
        alias = replace(model, slug=source, display_name=original.display_name if original else source, raw=raw)
        if target in native_targets:
            native[source] = alias
        else:
            sources.append(alias)
        if target in overrides:
            windows[source] = overrides[target]
    return native, sources, windows, redirects


async def _operator_available_native_models(
    models: dict[str, UpstreamModel],
    api_key: ApiKeyData | None,
) -> dict[str, UpstreamModel]:
    from app.core.plan_types import account_plan_matches_allowed
    from app.modules.proxy.account_cache import is_account_model_allowed

    async with get_background_session() as session:
        accounts = await AccountsRepository(session).list_accounts()
        detach_session_objects(session)
    if not accounts and not (api_key and api_key.account_assignment_scope_enabled):
        return models
    if api_key and api_key.account_assignment_scope_enabled:
        accounts = [account for account in accounts if account.id in api_key.assigned_account_ids]
    registry = get_model_registry()
    available = {}
    for slug, model in models.items():
        owners = registry.account_ids_for_model(slug)
        candidates = [
            account
            for account in accounts
            if (owners is None or account.id in owners)
            and account_plan_matches_allowed(account.plan_type, model.available_in_plans)
        ]
        if any(is_account_model_allowed(account, slug) for account in candidates):
            available[slug] = model
    return available


async def _list_enabled_source_catalog_models(
    api_key: ApiKeyData | None,
    *,
    require_responses: bool = False,
) -> list[UpstreamModel]:
    async with get_background_session() as session:
        sources = await ModelSourcesRepository(session).list_enabled_sources()
        # ``close_session`` rolls back the read transaction, which would
        # expire the loaded rows; detach them so their attributes stay
        # readable after this session boundary.
        detach_session_objects(session)
    if require_responses:
        sources = [source for source in sources if source.supports_responses]
    assigned_source_ids = _allowed_source_ids_for_api_key(api_key)
    if assigned_source_ids is not None:
        sources = [source for source in sources if source.id in assigned_source_ids]
    models = source_models_to_upstream_models(sources)
    return [model for model in models if not require_responses or not _is_image_only_source_model(model)]


def _strip_null_model_metadata_fields(payload: dict[str, JsonValue]) -> dict[str, JsonValue]:
    metadata = payload.get("metadata")
    if isinstance(metadata, dict):
        for key in ("additional_speed_tiers", "service_tiers", "default_service_tier"):
            if metadata.get(key) is None:
                metadata.pop(key, None)
    return payload


def _dump_v1_model_item(item: ModelListItem) -> dict[str, JsonValue]:
    return _strip_null_model_metadata_fields(item.model_dump(mode="json"))


def _dump_v1_models_response(response: ModelListResponse) -> dict[str, JsonValue]:
    payload = response.model_dump(mode="json")
    for item in payload["data"]:
        if isinstance(item, dict):
            _strip_null_model_metadata_fields(item)
    return payload


def _allowed_models_for_api_key(api_key: ApiKeyData | None) -> set[str] | None:
    allowed_models = _canonical_model_set(api_key.allowed_models) if api_key and api_key.allowed_models else None
    if enforced := api_key_enforced_model(api_key):
        forced = {_canonical_model_slug(enforced)}
        return forced if allowed_models is None else (allowed_models & forced)
    return allowed_models


def _exact_source_allowed_models_for_api_key(api_key: ApiKeyData | None) -> set[str] | None:
    if api_key is None:
        return None
    allowed_models = set(api_key.allowed_models) if api_key.allowed_models else None
    if enforced := api_key_enforced_model(api_key):
        forced = {enforced}
        return forced if allowed_models is None else (allowed_models & forced)
    return allowed_models


def _source_catalog_model_allowed(
    model: UpstreamModel,
    redirects: Mapping[str, str],
    allowed_models: set[str] | None,
    exact_source_allowed_models: set[str] | None,
) -> bool:
    if model.slug not in redirects and exact_source_allowed_models is not None:
        return model.slug in exact_source_allowed_models
    return is_public_model(model, allowed_models)


def _canonical_model_set(models: Iterable[str]) -> set[str]:
    return {_canonical_model_slug(model) for model in models}


def _canonical_model_slug(model: str) -> str:
    return resolve_model_alias(model) or model


def _to_model_list_item(
    slug: str, model: UpstreamModel, *, created: int, context_window_overrides: Mapping[str, int]
) -> ModelListItem:
    if _is_image_only_source_model(model):
        return _image_list_item(
            slug,
            published_image_description(model),
            input_modalities=list(model.input_modalities),
            supports_streaming=model.raw.get("supports_streaming", False),
            created=created,
        )
    context_window = _resolved_context_window(model, context_window_overrides)
    return ModelListItem.model_validate(
        {
            "id": slug,
            "created": created,
            "owned_by": "codex-lb",
            "metadata": _to_model_metadata(model, context_window=context_window),
            "api_types": ["chat_completions"],
            "capabilities": _v1_model_capabilities(model, context_window=context_window),
            "context_length": context_window,
            "contextLength": context_window,
            "max_output_tokens": _v1_max_output_tokens(model),
            "maxOutputTokens": _v1_max_output_tokens(model),
            "supports_reasoning": _v1_supports_reasoning(model),
            "supportsReasoning": _v1_supports_reasoning(model),
            "supports_images": _v1_supports_vision(model),
            "supportsImages": _v1_supports_vision(model),
            "supports_vision": _v1_supports_vision(model),
            "supportsVision": _v1_supports_vision(model),
        }
    )


def _model_list_created_at(model: UpstreamModel) -> int:
    for key in ("created", "created_at", "createdAt"):
        raw_value = model.raw.get(key)
        if isinstance(raw_value, int) and not isinstance(raw_value, bool):
            return raw_value
        if isinstance(raw_value, float) and math.isfinite(raw_value):
            return int(raw_value)
    return 0


def _codex_model_visibility_allowed_models(api_key: ApiKeyData | None) -> set[str] | None:
    if api_key is None or not api_key.apply_to_codex_model or not api_key.allowed_models:
        return None
    return _allowed_models_for_api_key(api_key)


_CODEX_WIRE_REASONING_EFFORTS = frozenset({"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"})


def _codex_model_truncation_policy(model: UpstreamModel) -> CodexTruncationPolicy:
    if "truncation_policy" in model.raw:
        try:
            return CodexTruncationPolicy.model_validate(model.raw["truncation_policy"])
        except ValidationError:
            pass
    mode = "bytes" if model.slug == "gpt-5.2" else "tokens"
    return CodexTruncationPolicy(mode=mode, limit=10_000)


def _codex_model_experimental_supported_tools(model: UpstreamModel) -> list[str]:
    tools = model.raw.get("experimental_supported_tools")
    if not is_json_list(tools):
        return []
    return [tool for tool in tools if isinstance(tool, str)]


def _codex_wire_reasoning_levels(model: UpstreamModel, *, persistent_client: bool) -> list[ReasoningLevelSchema]:
    # Persistent is a mode, not an ordered level: offered only to clients with its
    # harness and only when the entry carries the instructions and turn budget.
    offer_persistent = persistent_client and persistent_harness_complete(model)
    return [
        ReasoningLevelSchema(effort=level.effort, description=level.description)
        for level in model.supported_reasoning_levels
        if level.effort in _CODEX_WIRE_REASONING_EFFORTS or (offer_persistent and level.effort == PERSISTENT_EFFORT)
    ]


def _codex_wire_default_reasoning_level(model: UpstreamModel) -> str | None:
    default = model.default_reasoning_level
    if default in _CODEX_WIRE_REASONING_EFFORTS:
        return default
    return None


def _to_codex_model_entry(
    model: UpstreamModel,
    *,
    persistent_client: bool,
    context_window_overrides: Mapping[str, int],
    visibility: str | None = None,
    base_instructions: str | None = None,
    auto_enable_astra_notes: bool = False,
) -> CodexModelEntry:
    raw = model.raw
    reasoning_levels = _codex_wire_reasoning_levels(model, persistent_client=persistent_client)

    extra: dict[str, JsonValue] = {}
    skip_keys = {
        "slug",
        "display_name",
        "description",
        "base_instructions",
        "default_reasoning_level",
        "supported_reasoning_levels",
        "supported_in_api",
        "priority",
        "minimal_client_version",
        "supports_reasoning_summaries",
        "support_verbosity",
        "default_verbosity",
        "supports_parallel_tool_calls",
        "context_window",
        "input_modalities",
        "available_in_plans",
        "prefer_websockets",
        "visibility",
        "truncation_policy",
        "experimental_supported_tools",
    }
    for key, value in raw.items():
        if key not in skip_keys and isinstance(value, (bool, int, float, str, type(None), list, Mapping)):
            extra[key] = value

    # If context_window is overridden, also override max_context_window to match
    effective_cw = _resolved_context_window(model, context_window_overrides)
    if effective_cw != model.context_window and "max_context_window" in extra:
        extra["max_context_window"] = effective_cw

    entry = CodexModelEntry(
        slug=model.slug,
        display_name=model.display_name,
        description=model.description,
        base_instructions=model.base_instructions if base_instructions is None else base_instructions,
        default_reasoning_level=_codex_wire_default_reasoning_level(model),
        supported_reasoning_levels=reasoning_levels,
        supported_in_api=model.supported_in_api,
        priority=model.priority,
        minimal_client_version=model.minimal_client_version,
        supports_reasoning_summaries=model.supports_reasoning_summaries,
        support_verbosity=model.support_verbosity,
        default_verbosity=model.default_verbosity,
        supports_parallel_tool_calls=model.supports_parallel_tool_calls,
        context_window=effective_cw,
        input_modalities=list(model.input_modalities),
        available_in_plans=sorted(model.available_in_plans),
        prefer_websockets=model.prefer_websockets,
        visibility=visibility or _model_visibility(model),
        # Codex deserializes the complete catalog atomically. Repair legacy
        # bootstrap/retained metadata at this final wire boundary so one hidden
        # entry cannot invalidate otherwise-current live model metadata.
        truncation_policy=_codex_model_truncation_policy(model),
        experimental_supported_tools=_codex_model_experimental_supported_tools(model),
        **extra,
    )
    return with_astra_notes_default(entry) if auto_enable_astra_notes else entry


async def _effective_context_window_overrides() -> Mapping[str, int]:
    # M4 model catalogue: resolved once per catalog build, outside the per-model
    # loops. Dashboard rows (cached snapshot, settings-namespace invalidation)
    # win per slug over the deprecated CODEX_LB_MODEL_CONTEXT_WINDOW_OVERRIDES
    # entry; a slug with neither has no override.
    dashboard = await get_model_context_window_overrides_cache().get()
    return effective_context_window_overrides(dashboard, get_settings().model_context_window_overrides)


def _resolved_context_window(model: UpstreamModel, overrides: Mapping[str, int]) -> int:
    # An explicit operator context-window override is an assertion about the usable
    # input budget, so it must also reach the generic OpenAI-compatible fields
    # (`context_length`, `contextLength`, `capabilities.context_length`, and
    # `metadata.input_context_window`). Generic clients read those rather than
    # `metadata.context_window` and would otherwise cap themselves at the
    # un-overridden upstream budget while Codex-native clients use the wider window.
    # The override is clamped to the model's ceiling (`context_window_ceiling`) so it
    # can never advertise more input than the backend sanctions — the same clamp the
    # Codex client applies to `model_context_window` in config.toml.
    #
    # This is the single resolution point for the reported window: the Codex-native
    # `context_window`/`max_context_window` rewrite, `metadata.context_window`, and
    # every input-budget field all share this one value, so an override above the
    # backend ceiling can never split one model into two contradictory budgets.
    override = overrides.get(model.slug)
    if override is None:
        return model.context_window
    ceiling = context_window_ceiling(model)
    return override if ceiling is None else min(override, ceiling)


def context_window_ceiling(model: UpstreamModel) -> int | None:
    """Largest window an operator override may advertise, or ``None`` when unknown.

    Source models (Claude, OpenRouter, OpenAI-compatible) carry their real
    capacity as ``max_context_window``. Subscription models are bounded only
    when upstream declares a ceiling above ``context_window``: bootstrap entries
    synthesize ``max_context_window == context_window`` purely so Codex clients
    can parse them, and that parseability default is not a real ceiling.
    """
    max_context_window = model.raw.get("max_context_window")
    if not isinstance(max_context_window, int) or isinstance(max_context_window, bool):
        return None
    if model.source_kind != MODEL_SOURCE_KIND_SUBSCRIPTION or max_context_window > model.context_window:
        return max_context_window
    return None


async def list_model_catalogue() -> list[UpstreamModel]:
    """Models currently offered to clients, for the Settings model catalogue, under their provider names."""
    registry = get_model_registry()
    native = await _operator_available_native_models(registry.get_models_with_fallback(), None)
    models = [
        model
        for model in native.values()
        if _is_codex_backend_catalog_model(model) and _model_visibility(model) == "list"
    ]
    seen = {model.slug for model in models}
    for model in await _list_enabled_source_catalog_models(None):
        if model.slug not in seen:
            models.append(model)
            seen.add(model.slug)
    return models


def _v1_max_output_tokens(model: UpstreamModel) -> int | None:
    raw_value = model.raw.get("max_output_tokens")
    if isinstance(raw_value, int):
        return raw_value
    return _V1_MAX_OUTPUT_TOKEN_OVERRIDES.get(model.slug)


def _v1_model_capabilities(model: UpstreamModel, *, context_window: int) -> dict[str, JsonValue]:
    supports_streaming_raw = model.raw.get("supports_streaming")
    supports_streaming = supports_streaming_raw if isinstance(supports_streaming_raw, bool) else True
    return {
        "context_length": context_window,
        "max_output_tokens": _v1_max_output_tokens(model),
        "supports_reasoning": _v1_supports_reasoning(model),
        "supports_images": _v1_supports_vision(model),
        "supportsImages": _v1_supports_vision(model),
        "supports_vision": _v1_supports_vision(model),
        "supports_tool_use": model.supports_parallel_tool_calls,
        "supports_streaming": supports_streaming,
        "input_modalities": list(model.input_modalities),
        "output_modalities": ["text"],
    }


def _v1_supports_reasoning(model: UpstreamModel) -> bool:
    if bool(model.supported_reasoning_levels) or model.supports_reasoning_summaries:
        return True
    # Source models whose operator declared no levels and no summary support
    # opt in via raw metadata instead, so /v1/models reflects reality.
    return model.raw.get("supports_reasoning") is True


def _v1_supports_vision(model: UpstreamModel) -> bool:
    return "image" in model.input_modalities


def _model_visibility(model: UpstreamModel) -> str:
    visibility = model.raw.get("visibility")
    return visibility if isinstance(visibility, str) else "list"


def _effective_source_codex_visibility(
    model: UpstreamModel,
    *,
    visibility_allowed_models: set[str] | None,
    exact_source_allowed_models: set[str] | None,
) -> str:
    raw_visibility = _model_visibility(model)
    if raw_visibility != "list":
        return raw_visibility
    if (
        visibility_allowed_models is not None
        and exact_source_allowed_models is not None
        and model.slug not in exact_source_allowed_models
    ):
        return "hide"
    return "list"


def _to_model_metadata(model: UpstreamModel, *, context_window: int) -> ModelMetadata:
    return ModelMetadata(
        display_name=model.display_name,
        description=model.description,
        context_window=context_window,
        input_context_window=context_window,
        max_output_tokens=_v1_max_output_tokens(model),
        input_modalities=list(model.input_modalities),
        supported_reasoning_levels=[
            ReasoningLevelSchema(effort=rl.effort, description=rl.description)
            for rl in model.supported_reasoning_levels
        ],
        default_reasoning_level=model.default_reasoning_level,
        supports_reasoning_summaries=model.supports_reasoning_summaries,
        support_verbosity=model.support_verbosity,
        default_verbosity=model.default_verbosity,
        prefer_websockets=model.prefer_websockets,
        supports_parallel_tool_calls=model.supports_parallel_tool_calls,
        supported_in_api=model.supported_in_api,
        minimal_client_version=model.minimal_client_version,
        priority=model.priority,
        additional_speed_tiers=_raw_string_list(model.raw, "additional_speed_tiers"),
        service_tiers=_raw_object_list(model.raw, "service_tiers"),
        default_service_tier=_raw_optional_string(model.raw, "default_service_tier"),
    )


def _raw_string_list(raw: Mapping[str, JsonValue], key: str) -> list[str] | None:
    value = raw.get(key)
    if not isinstance(value, list):
        return None
    return [item for item in value if isinstance(item, str)]


def _raw_object_list(raw: Mapping[str, JsonValue], key: str) -> list[dict[str, JsonValue]] | None:
    value = raw.get(key)
    if not isinstance(value, list):
        return None
    return [dict(cast(Mapping[str, JsonValue], item)) for item in value if isinstance(item, Mapping)]


def _raw_optional_string(raw: Mapping[str, JsonValue], key: str) -> str | None:
    value = raw.get(key)
    return value if isinstance(value, str) else None


@v1_router.post("/chat/completions/", include_in_schema=False)
@v1_router.post(
    "/chat/completions",
    response_model=ChatCompletionResult,
    responses={
        200: {
            "content": {
                "text/event-stream": {
                    "schema": {"type": "string"},
                }
            }
        }
    },
)
async def v1_chat_completions(
    request: Request,
    payload: ChatCompletionsRequest = Body(...),
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    capability_transport_denial = await _required_capability_http_transport_denial(request, api_key)
    if capability_transport_denial is not None:
        return capability_transport_denial
    cursor_compat_client = _is_cursor_compat_client(request, api_key)

    rate_limit_headers = await _rate_limit_headers_for_request(context, api_key)
    tool_media_candidate = any(
        is_json_mapping(message)
        and message.get("role") == "tool"
        and isinstance(content := message.get("content"), list)
        and any(is_json_mapping(part) and part.get("type") in {"image_url", "input_image"} for part in content)
        for message in payload.messages or []
    )
    try:
        responses_shaped_payload = not payload.messages and payload.input is not None
        if not responses_shaped_payload:
            # Validate strict function tool schemas against the *original* request
            # ``tools`` list before ``to_responses_request()`` runs. The chat
            # normalizer (``_normalize_chat_tools``) silently drops invalid
            # entries (non-dict tools, function tools with missing/empty
            # ``name``), so validating the normalized output would surface
            # ``tools[i].function.parameters`` with an ``i`` that no longer maps
            # to the client's inbound payload. Using ``payload.tools`` keeps the
            # error envelope's ``param`` aligned with what the client sent.
            enforce_strict_function_tools_format(
                payload.tools,
                param_template="tools[{index}].function.parameters",
                nested=True,
            )
        responses_payload = payload.to_responses_request(allow_nontext_tool_content=tool_media_candidate)
        enforce_strict_text_format(responses_payload)
        if responses_shaped_payload:
            enforce_strict_function_tools_format(responses_payload.tools)
    except ClientPayloadError as exc:
        error = openai_client_payload_error(exc)
        return _logged_error_json_response(request, 400, error, headers=rate_limit_headers)
    except ValidationError as exc:
        error = openai_validation_error(exc)
        return _logged_error_json_response(request, 400, error, headers=rate_limit_headers)
    # Claude Chat uses the enforced Responses payload and restores the caller's
    # source reasoning effort at dispatch; direct Chat sources still shape the
    # original Chat payload separately.
    (
        prohibit_fast_mode,
        service_tier_was_enforced,
        pre_normalization_effort,
        effective_model,
    ) = await _apply_api_key_enforcement_with_fast_mode_policy(request, responses_payload, api_key)
    source_route_attempted = not responses_shaped_payload and payload.messages is not None
    try:
        source_selection = (
            await _select_chat_model_source(
                responses_payload.model,
                api_key,
                raw_model=effective_model,
                require_streaming=payload.stream is True,
                reasoning_effort=responses_payload.routing_reasoning_effort,
            )
            if source_route_attempted
            else None
        )
    except ProxyResponseError as exc:
        return _logged_error_json_response(request, exc.status_code, exc.payload, headers=rate_limit_headers)
    source = source_selection[0] if source_selection is not None else None
    request_model = source_selection[1] if source_selection is not None else responses_payload.model
    if tool_media_candidate and (source is None or source.kind != "claude"):
        try:
            payload.to_responses_request()
        except ClientPayloadError as exc:
            return _logged_error_json_response(
                request, 400, openai_client_payload_error(exc), headers=rate_limit_headers
            )
    if source is None and source_route_attempted:
        # Before any reservation is taken, so a refusal strands nothing.
        disabled_denial = await _disabled_model_source_denial(
            request,
            responses_payload.model,
            api_key,
            route="chat",
            raw_model=effective_model,
            require_streaming=payload.stream is True,
            headers=rate_limit_headers,
        )
        if disabled_denial is not None:
            return disabled_denial
        candidates = (
            (effective_model,) if get_request_model_redirect() is not None else (effective_model, payload.model)
        )
        claude_candidates = [candidate for candidate in dict.fromkeys(candidates) if candidate.startswith("anthropic/")]
        if claude_candidates:
            async with get_background_session() as session:
                repository = ModelSourcesRepository(session)
                claude_model_exists = False
                for candidate in claude_candidates:
                    if await repository.has_claude_model(candidate):
                        claude_model_exists = True
                        break
        else:
            claude_model_exists = False
        if claude_model_exists:
            return _logged_error_json_response(
                request,
                403,
                openai_error(
                    "model_source_not_allowed",
                    "No authorized Claude account serves this model for the API key",
                    error_type="permission_error",
                ),
                headers=rate_limit_headers,
            )
    if source is None:
        # The Codex backend rejects Chat penalty controls (opencodex #9975).
        try:
            payload.reject_penalties(provider="Codex")
        except ClientPayloadError as exc:
            return _logged_error_json_response(
                request, 400, openai_client_payload_error(exc), headers=rate_limit_headers
            )
        apply_enforced_service_tier_model_fallback(
            responses_payload,
            service_tier_was_enforced=service_tier_was_enforced,
        )
        # Opportunistic admission gates subscription *account* capacity;
        # source-routed requests use no account, so a closed/empty pool must
        # not reject them.
        admission_denial = await _opportunistic_admission_denial(
            request, context, api_key, model=responses_payload.model
        )
        if admission_denial is not None:
            return admission_denial
    bridge_active = (
        await _http_bridge_active_for_request(responses_payload, request.headers, api_key, preferred=True)
        if source is None
        else False
    )
    if source is not None and source.kind in _TRANSLATING_ADAPTER_KINDS:
        try:
            payload.apply_adapter_controls(responses_payload, provider=source_label(source))
            from app.modules.claude.chat_replay import ChatHistory

            # Claude restores its signed thinking for Chat clients; Antigravity continues an unsigned
            # tool turn with the skip-validator sentinel (Gemini) or with thinking off (Claude wire).
            chat_history = (
                ChatHistory.from_messages(payload.messages) if source.kind == "claude" and payload.messages else None
            )
        except ClientPayloadError as exc:
            return _logged_error_json_response(
                request, 400, openai_client_payload_error(exc), headers=rate_limit_headers
            )
        responses_payload.model = request_model
        responses_payload.stream = bool(payload.stream)
        if chat_history is not None:
            responses_payload.input = chat_history.items
        return await _source_responses_response(
            request,
            responses_payload,
            source=source,
            api_key=api_key,
            rate_limit_headers=rate_limit_headers,
            pre_normalization_effort=pre_normalization_effort,
            context=context,
            chat_projection=True,
            chat_history=chat_history,
            chat_include_usage=bool(payload.stream_options and payload.stream_options.include_usage),
        )
    reservation = await _enforce_request_limits(
        api_key,
        request_model=request_model,
        request_service_tier=responses_payload.service_tier,
        request_usage_budget=estimate_api_key_request_usage(responses_payload),
        request_model_priced=source_model_is_priced(source, request_model) if source is not None else None,
    )
    if source is not None:
        return await _source_chat_completion_response(
            request,
            payload,
            source=source,
            model=request_model,
            api_key=api_key,
            allowed_reasoning_effort=(
                responses_payload._codex_lb_client_reasoning_effort
                if api_key is not None and api_key.allowed_reasoning_efforts is not None
                else None
            ),
            reservation=reservation,
            rate_limit_headers=rate_limit_headers,
            prohibit_fast_mode=prohibit_fast_mode,
        )
    responses_payload.stream = True
    if bridge_active:
        downstream_turn_state = proxy_affinity_module.ensure_http_downstream_turn_state(request.headers)
        rate_limit_headers = {
            **rate_limit_headers,
            **proxy_affinity_module.build_downstream_turn_state_response_headers(downstream_turn_state),
        }
        stream = context.service.stream_http_responses(
            responses_payload,
            request.headers,
            codex_session_affinity=False,
            propagate_http_errors=True,
            openai_cache_affinity=True,
            api_key=api_key,
            api_key_reservation=reservation,
            suppress_text_done_events=True,
            client_ip=resolve_request_client_host(request),
            downstream_turn_state=downstream_turn_state,
            http_bridge_active=True,
        )
        stream = _guard_chat_bridge_reservation(stream, reservation=reservation, service=context.service)
    else:
        stream = context.service.stream_responses(
            responses_payload,
            request.headers,
            codex_session_affinity=False,
            propagate_http_errors=True,
            openai_cache_affinity=True,
            api_key=api_key,
            api_key_reservation=reservation,
            suppress_text_done_events=True,
            client_ip=resolve_request_client_host(request),
        )
    startup_probe_timeout = (
        _CURSOR_CHAT_COMPLETIONS_STARTUP_ERROR_PROBE_SECONDS
        if cursor_compat_client
        else _CHAT_COMPLETIONS_STARTUP_ERROR_PROBE_SECONDS
    )
    turn_scheduler = scheduler_for(context.service)
    turn_clock = clock_for(context.service)
    capacity_wait_event = asyncio.Event()
    capacity_ready_event = _CapacityStartupReadyEvent(clock=turn_clock)
    capacity_wait_token = _bind_propagated_capacity_startup_wait(capacity_wait_event)
    capacity_ready_token = _bind_propagated_capacity_startup_ready(capacity_ready_event)
    try:
        stream, startup_error = await _probe_chat_stream_startup_error(
            stream,
            timeout_seconds=startup_probe_timeout,
            capacity_wait_event=capacity_wait_event,
            capacity_ready_event=capacity_ready_event,
            scheduler=turn_scheduler,
            clock=turn_clock,
        )
    finally:
        _reset_propagated_capacity_startup_ready(capacity_ready_token)
        _reset_propagated_capacity_startup_wait(capacity_wait_token)
    if startup_error is not None:
        if cursor_compat_client and _is_context_length_startup_error(startup_error):
            if not bridge_active:
                await _release_reservation(reservation)
            if payload.stream:
                return _cursor_context_limit_usage_stream(
                    payload,
                    headers=rate_limit_headers,
                )
            return _cursor_context_limit_usage_completion(
                payload,
                headers=rate_limit_headers,
            )
        return _stream_startup_error_response(request, startup_error, headers=rate_limit_headers)
    if payload.stream:
        stream_options = payload.stream_options
        include_usage = cursor_compat_client or bool(stream_options and stream_options.include_usage)
        chat_stream = stream_chat_chunks(
            _stream_proxy_errors_as_response_failed(stream),
            model=responses_payload.model,
            include_usage=include_usage,
        )
        if cursor_compat_client:
            chat_stream = _stream_with_cursor_usage_fallback(chat_stream, payload)
        return StreamingResponse(
            inject_sse_keepalives(
                chat_stream,
                with_dashboard_overrides(get_settings()).sse_keepalive_interval_seconds,
                on_keepalive=lambda: _record_stream_keepalive("chat_completions"),
            ),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", **rate_limit_headers},
        )

    try:
        try:
            first = await stream.__anext__()
        except StopAsyncIteration:
            first = None
        except ProxyResponseError as exc:
            return _logged_error_json_response(request, exc.status_code, exc.payload, headers=rate_limit_headers)

        result = await collect_chat_completion(
            _prepend_first(first, stream),
            model=responses_payload.model,
        )
    finally:
        await _aclose_stream(stream)
    if isinstance(result, OpenAIErrorEnvelopeModel):
        status_code, envelope = _mask_previous_response_not_found_error(result)
        return _logged_error_json_response(
            request,
            status_code,
            content=envelope.model_dump(mode="json", exclude_none=True),
            headers=rate_limit_headers,
        )
    if cursor_compat_client and isinstance(result, ChatCompletion):
        _apply_cursor_usage_fallback(result, payload, source="non_stream")
    return JSONResponse(
        content=result.model_dump(mode="json", exclude_none=True),
        status_code=200,
        headers=rate_limit_headers,
    )


async def _select_chat_model_source(
    model: str,
    api_key: ApiKeyData | None,
    *,
    raw_model: str | None = None,
    require_streaming: bool = False,
    only_disabled: bool = False,
    reasoning_effort: str | None = None,
) -> tuple[ModelSource, str] | None:
    """Resolve ``model`` to a Chat Completions-capable model source, if any.

    ``only_disabled`` mirrors :func:`select_responses_model_source`: every rule
    stays the same except the enabled-state filter, which is inverted, so the
    result names the source the request would have used had it not been
    switched off.
    """
    assigned_source_ids = _allowed_source_ids_for_api_key(api_key)
    exact_allowed_models = set(api_key.allowed_models) if api_key and api_key.allowed_models else None
    candidates = [candidate for candidate in (raw_model, model) if candidate]
    if not candidates:
        return None
    deduped_candidates = list(dict.fromkeys(candidates))
    registry_models = get_model_registry().get_models_with_fallback()
    async with get_background_session() as session:
        repository = ModelSourcesRepository(session)
        for candidate in deduped_candidates:
            if not source_model_allowed(candidate, exact_allowed_models, get_request_model_redirect()):
                continue
            subscription_model = registry_models.get(candidate)
            if assigned_source_ids is None and subscription_model is not None:
                continue
            source = await repository.find_chat_source_for_model(
                candidate,
                allowed_source_ids=assigned_source_ids,
                require_streaming=require_streaming,
                only_disabled=only_disabled,
                reasoning_effort=reasoning_effort,
            )
            if source is not None:
                break
        else:
            source = None
        # ``close_session`` rolls back the read transaction, which would
        # expire the loaded row; detach it so the forwarding path can read
        # its attributes after this session boundary.
        detach_session_objects(session)
        return (source, candidate) if source is not None else None


async def _select_responses_model_source(
    model: str,
    api_key: ApiKeyData | None,
    *,
    raw_model: str | None = None,
    require_streaming: bool = False,
    only_disabled: bool = False,
    reasoning_effort: str | None = None,
) -> tuple[ModelSource, str] | None:
    # Shared with the WebSocket path so both transports agree on which models
    # belong to a model source.
    return await select_responses_model_source(
        model,
        api_key,
        raw_model=raw_model,
        require_streaming=require_streaming,
        only_disabled=only_disabled,
        reasoning_effort=reasoning_effort,
    )


async def _select_responses_model_source_with_continuity(
    request: Request,
    payload: ResponsesRequest,
    context: ProxyContext,
    api_key: ApiKeyData | None,
    *,
    raw_model: str | None = None,
    require_streaming: bool = False,
) -> tuple[tuple[ModelSource, str] | None, bool]:
    """Select a source when the request has no subscription continuity constraint.

    Returns ``(selection, continuity_suppressed)``. ``continuity_suppressed``
    is ``True`` when a recorded subscription owner, retired/unresolved
    turn-state anchor, or ``previous_response_id`` pins the turn to the
    subscription transport instead of an enabled model source. Callers use it
    to tell that case apart from a genuine lookup miss: only a genuine miss may
    consult the disabled-source denial, because a continuity-suppressed turn
    is owned by the subscription transport, which resolves its continuity.
    """
    turn_state = proxy_affinity_module._sticky_key_from_turn_state_header(request.headers)
    source_selection = await _select_responses_model_source(
        payload.model,
        api_key,
        raw_model=raw_model,
        require_streaming=require_streaming,
        reasoning_effort=payload.routing_reasoning_effort,
    )
    if source_selection is not None and source_selection[0].kind in _STATELESS_ADAPTER_KINDS:
        # An explicitly selected provider model cannot run on the previous
        # subscription account. Its stateless adapter must expand retained
        # history or request a complete resend, never preserve a native anchor
        # or a subscription turn-state owner.
        return source_selection, False
    requires_opaque_anchored_turn_state_check = (
        payload.previous_response_id is not None
        and turn_state is not None
        and not proxy_affinity_module._is_synthesized_turn_state(turn_state)
    )
    if source_selection is None and not requires_opaque_anchored_turn_state_check:
        if _source_probe_is_guaranteed_miss(api_key, payload.model, raw_model=raw_model):
            return None, False
        disabled = await _select_responses_model_source(
            payload.model,
            api_key,
            raw_model=raw_model,
            require_streaming=require_streaming,
            only_disabled=True,
        )
        if disabled is None:
            return None, False

    if turn_state is not None:
        owner, durable_lookup = await context.service._lookup_turn_state_owner(
            turn_state=turn_state,
            api_key=api_key,
            include_latest=True,
        )
        continuity_abandoned = (
            durable_lookup is not None and getattr(durable_lookup, "continuity_abandoned", False) is True
        )
        if owner is not None and not continuity_abandoned:
            payload._codex_lb_turn_state_owner_account_id = owner
            payload._codex_lb_turn_state_owner_lookup_completed = True
            return None, True
        if continuity_abandoned:
            payload._codex_lb_turn_state_owner_lookup_completed = True
            return None, True
        if durable_lookup is not None or not proxy_affinity_module._is_synthesized_turn_state(turn_state):
            # The bridge applies the full continuity policy, including retired
            # owners, request aliases and fresh reattaches. An opaque unresolved
            # token or an unretired ownerless durable record must not enter
            # source routing or bypass the direct-path guard.
            if durable_lookup is not None and not continuity_abandoned:
                payload._codex_lb_turn_state_owner_required = True
            elif requires_opaque_anchored_turn_state_check:
                turn_state_owner_account_id = await context.service._resolve_compact_turn_state_owner(
                    turn_state=turn_state,
                    api_key=api_key,
                    fail_on_missing=True,
                )
                payload._codex_lb_turn_state_owner_account_id = turn_state_owner_account_id
                payload._codex_lb_turn_state_owner_lookup_completed = True
            return None, True
        # Preserve the _resolve_compact_turn_state_owner hook for callers/tests
        # that resolve a synthesized turn-state owner via that seam.
        turn_state_owner_account_id = await context.service._resolve_compact_turn_state_owner(
            turn_state=turn_state,
            api_key=api_key,
            fail_on_missing=False,
        )
        payload._codex_lb_turn_state_owner_account_id = turn_state_owner_account_id
        payload._codex_lb_turn_state_owner_lookup_completed = True
        if turn_state_owner_account_id is not None:
            return None, True
    if source_selection is None or payload.previous_response_id is None:
        return source_selection, False
    owner_account_id = await context.service._resolve_websocket_previous_response_owner(
        previous_response_id=payload.previous_response_id,
        api_key=api_key,
        session_id=proxy_affinity_module._owner_lookup_session_id_from_headers(request.headers),
        surface="http_source_route",
    )
    if owner_account_id is not None:
        return None, True
    return source_selection, False


async def _recorded_subscription_continuity_owner(
    headers: Mapping[str, str],
    *,
    previous_response_id: str | None,
    api_key: ApiKeyData | None,
    service: proxy_service_module.ProxyService,
) -> str | None:
    """Return the subscription account a turn state or ``previous_response_id`` is recorded on."""
    turn_state = proxy_affinity_module._sticky_key_from_turn_state_header(headers)
    if turn_state is not None:
        turn_state_owner_account_id = await service._resolve_compact_turn_state_owner(
            turn_state=turn_state,
            api_key=api_key,
            fail_on_missing=not proxy_affinity_module._is_synthesized_turn_state(turn_state),
            allow_retired_owner_recovery=True,
        )
        if turn_state_owner_account_id is not None:
            return turn_state_owner_account_id
    if previous_response_id is None:
        return None
    return await service._resolve_websocket_previous_response_owner(
        previous_response_id=previous_response_id,
        api_key=api_key,
        session_id=proxy_affinity_module._owner_lookup_session_id_from_headers(headers),
        surface="http_source_route",
    )


def _source_probe_is_guaranteed_miss(
    api_key: ApiKeyData | None,
    model: str,
    *,
    raw_model: str | None = None,
) -> bool:
    """True when every source-lookup candidate is a subscription-registry slug.

    Mirrors the subscription-registry precedence rule inside the lookups: an
    unscoped key never source-routes a registry slug, so every candidate would
    be skipped and the probe is a guaranteed miss. Answering without a query
    keeps the extra background session off the ordinary subscription hot path,
    where the denial helpers run on every request whose model no source
    claims.
    """
    if _allowed_source_ids_for_api_key(api_key) is not None:
        return False
    registry_models = get_model_registry().get_models_with_fallback()
    candidates = [candidate for candidate in (raw_model, model) if candidate]
    return bool(candidates) and all(candidate in registry_models for candidate in candidates)


async def _disabled_model_source_denial(
    request: Request,
    model: str,
    api_key: ApiKeyData | None,
    *,
    route: Literal["chat", "responses"],
    raw_model: str | None = None,
    require_streaming: bool = False,
    headers: Mapping[str, str] | None = None,
    context: ProxyContext | None = None,
    previous_response_id: str | None = None,
) -> JSONResponse | None:
    """Refuse a request whose model source exists but is switched off.

    Called only after the ordinary lookup missed. A miss has two very different
    causes that the routing code cannot otherwise tell apart: the model belongs
    to nobody, or it belongs to a model source (or a source model) an operator
    disabled. Only the first may fall through to subscription selection --
    handing a source-owned slug to a ChatGPT account produces
    ``The '<model>' model is not supported when using Codex with a ChatGPT
    account.``, which burns the account's health signal and tells the operator
    nothing about the source they switched off.

    Returns ``None`` when no disabled source claims the model, leaving every
    other request on its existing path.
    """
    if _source_probe_is_guaranteed_miss(api_key, model, raw_model=raw_model):
        return None
    selection = (
        await _select_responses_model_source(
            model,
            api_key,
            raw_model=raw_model,
            require_streaming=require_streaming,
            only_disabled=True,
        )
        if route == "responses"
        else await _select_chat_model_source(
            model,
            api_key,
            raw_model=raw_model,
            require_streaming=require_streaming,
            only_disabled=True,
        )
    )
    if selection is None:
        return None
    if (
        route == "responses"
        and context is not None
        and await _recorded_subscription_continuity_owner(
            request.headers,
            previous_response_id=previous_response_id,
            api_key=api_key,
            service=context.service,
        )
        is not None
    ):
        return None
    source, matched_model = selection
    # The source name is operator-facing configuration, not a client-visible
    # identifier, so the envelope names the model and the condition only.
    reason = "is disabled" if not source.is_enabled else "has that model disabled"
    error = openai_error(
        "model_source_disabled",
        f"The model '{matched_model}' is served by an OpenAI-compatible model source that {reason}. "
        "Enable the source and its model in codex-lb, or request a different model.",
        error_type="invalid_request_error",
    )
    return _logged_error_json_response(request, 400, error, headers=headers)


async def _select_endpoint_model_source(
    model: str,
    api_key: ApiKeyData | None,
    capability: SourceEndpointCapability,
) -> ModelSource | None:
    assigned_source_ids = _allowed_source_ids_for_api_key(api_key)
    exact_allowed_models = _exact_source_allowed_models_for_api_key(api_key)
    if exact_allowed_models is not None and model not in exact_allowed_models:
        return None
    async with get_background_session() as session:
        source = await ModelSourcesRepository(session).find_endpoint_source_for_model(
            model,
            capability=capability,
            allowed_source_ids=assigned_source_ids,
        )
        detach_session_objects(session)
        return source


async def _select_audio_transcriptions_model_source(model: str, api_key: ApiKeyData | None) -> ModelSource | None:
    assigned_source_ids = _allowed_source_ids_for_api_key(api_key)
    exact_allowed_models = _exact_source_allowed_models_for_api_key(api_key)
    if exact_allowed_models is not None and model not in exact_allowed_models:
        return None
    if assigned_source_ids is None and model == _TRANSCRIPTION_MODEL:
        return None
    async with get_background_session() as session:
        source = await ModelSourcesRepository(session).find_audio_transcriptions_source_for_model(
            model,
            allowed_source_ids=assigned_source_ids,
        )
        detach_session_objects(session)
        return source


def _allowed_source_ids_for_api_key(api_key: ApiKeyData | None) -> set[str] | None:
    return allowed_source_ids_for_api_key(api_key)


async def _parse_transcription_multipart(
    request: Request,
    *,
    require_model: bool,
) -> _ParsedTranscriptionMultipart:
    raise_for_unsupported_multipart_content_encoding(request)
    async with bounded_multipart_form(request, TRANSCRIPTION_MULTIPART_POLICY) as form:
        model = required_text(form, "model") if require_model else None
        file = required_upload(form, "file")
        prompt = optional_text(form, "prompt")
        audio_bytes = await read_bounded_upload(
            file,
            max_bytes=TRANSCRIPTION_MULTIPART_POLICY.max_file_bytes,
            param="file",
        )
        return _ParsedTranscriptionMultipart(
            audio_bytes=audio_bytes,
            filename=file.filename or "audio.wav",
            content_type=file.content_type,
            model=model,
            prompt=prompt,
            ordered_text_fields=tuple(ordered_text_items(form, excluded_fields=("file",))),
        )


async def _source_endpoint_response(
    *,
    request: Request,
    model: str,
    payload: BaseModel,
    source: ModelSource,
    capability: SourceEndpointCapability,
    forward: Callable[[ModelSource, dict[str, JsonValue]], Awaitable[SourceJsonResult]],
    api_key: ApiKeyData | None,
    rate_limit_headers: Mapping[str, str],
) -> Response:
    reservation = await _enforce_request_limits(
        api_key,
        request_model=model,
        request_service_tier=None,
        request_model_priced=source_model_is_priced(source, model),
    )
    # ``exclude_unset`` keeps field presence: explicit nulls reach the source,
    # omitted fields stay absent.
    outbound = payload.model_dump(exclude_unset=True)
    outbound["model"] = model
    try:
        result = await forward(source, outbound)
    except asyncio.CancelledError:
        release_exc: BaseException | None = None
        if reservation is not None:
            try:
                await _release_reservation_deferring_cancellation(reservation)
            except BaseException as exc:
                release_exc = exc
        if release_exc is not None:
            logger.warning(
                "Failed to release source %s reservation after request cancellation source_id=%s model=%s",
                capability,
                source.id,
                model,
                exc_info=release_exc,
            )
        raise
    except ModelSourceForwardingError as exc:
        await _release_reservation(reservation)
        await _log_source_chat_completion(
            request,
            source=source,
            api_key=api_key,
            model=model,
            status="error",
            error_code=_source_error_code(exc.payload),
            error_message=_source_error_message(exc.payload),
            upstream_status_code=exc.upstream_status_code,
        )
        return _logged_error_json_response(
            request, exc.status_code, exc.payload, headers=_source_error_response_headers(rate_limit_headers, exc)
        )
    if result.usage is None and _reservation_requires_usage(reservation):
        await _release_reservation(reservation)
        error = openai_error(
            "usage_unavailable",
            f"{source_label(source)} {capability} response did not include token usage for a limited API key",
            error_type="server_error",
        )
        await _log_source_chat_completion(
            request,
            source=source,
            api_key=api_key,
            model=model,
            status="error",
            error_code="usage_unavailable",
            error_message=f"source {capability} response missing token usage",
            upstream_status_code=result.upstream_status_code,
        )
        return _logged_error_json_response(request, 502, error, headers=rate_limit_headers)
    settled = await _settle_source_reservation(
        reservation,
        source=source,
        model=model,
        usage=result.usage,
    )
    if not settled:
        await _log_source_chat_completion(
            request,
            source=source,
            api_key=api_key,
            model=model,
            status="error",
            error_code="usage_settlement_failed",
            error_message="source usage settlement failed",
            upstream_status_code=result.upstream_status_code,
        )
        return _logged_error_json_response(
            request,
            502,
            _source_usage_settlement_failed_error(source),
            headers=rate_limit_headers,
        )
    await _log_source_chat_completion(
        request,
        source=source,
        api_key=api_key,
        model=model,
        status="success",
        usage=result.usage,
        upstream_status_code=result.upstream_status_code,
    )
    return JSONResponse(content=result.payload, headers=dict(rate_limit_headers))


async def _source_audio_transcription_response(
    *,
    request: Request,
    model: str,
    multipart: _ParsedTranscriptionMultipart,
    source: ModelSource,
    api_key: ApiKeyData | None,
    rate_limit_headers: Mapping[str, str],
) -> Response:
    reservation = await _enforce_request_limits(
        api_key,
        request_model=model,
        request_service_tier=None,
        request_model_priced=source_model_is_priced(source, model, include_audio=True),
    )
    try:
        result = await forward_source_audio_transcription(
            source,
            audio_bytes=multipart.audio_bytes,
            filename=multipart.filename,
            content_type=multipart.content_type,
            fields=list(multipart.ordered_text_fields),
        )
    except asyncio.CancelledError:
        release_exc: BaseException | None = None
        if reservation is not None:
            try:
                await _release_reservation_deferring_cancellation(reservation)
            except BaseException as exc:
                release_exc = exc
        if release_exc is not None:
            logger.warning(
                "Failed to release source audio transcription reservation after request cancellation "
                "source_id=%s model=%s",
                source.id,
                model,
                exc_info=release_exc,
            )
        raise
    except ModelSourceForwardingError as exc:
        await _release_reservation(reservation)
        await _log_source_chat_completion(
            request,
            source=source,
            api_key=api_key,
            model=model,
            status="error",
            error_code=_source_error_code(exc.payload),
            error_message=_source_error_message(exc.payload),
            upstream_status_code=exc.upstream_status_code,
        )
        return _logged_error_json_response(
            request, exc.status_code, exc.payload, headers=_source_error_response_headers(rate_limit_headers, exc)
        )

    # ASR billing prefers audio duration: when the source model has a
    # per-minute rate and the response carries a duration, settle cost from
    # the duration with zero tokens. Only when there is no usable duration
    # cost do we fall back to token usage (and fail closed for limited keys
    # if neither is available).
    audio_cost_usd = (
        source_model_audio_cost_usd(source, model, result.audio_seconds) if result.audio_seconds is not None else None
    )
    if audio_cost_usd is not None:
        settle_usage: SourceUsage | None = SourceUsage(input_tokens=0, output_tokens=0)
        cost_override: float | None = audio_cost_usd
    else:
        settle_usage = result.usage
        cost_override = None
        audio_only_without_token_pricing = not source_model_is_priced(
            source, model, include_audio=False
        ) and source_model_is_priced(source, model, include_audio=True)
        if (result.usage is None or audio_only_without_token_pricing) and _reservation_requires_usage(reservation):
            await _release_reservation(reservation)
            error = openai_error(
                "usage_unavailable",
                f"{source_label(source)} transcription response did not include token usage "
                "or a usable duration for a limited API key",
                error_type="server_error",
            )
            await _log_source_chat_completion(
                request,
                source=source,
                api_key=api_key,
                model=model,
                status="error",
                error_code="usage_unavailable",
                error_message="source transcription response missing token usage and duration cost",
                upstream_status_code=result.upstream_status_code,
            )
            return _logged_error_json_response(request, 502, error, headers=rate_limit_headers)

    settled = await _settle_source_reservation(
        reservation,
        source=source,
        model=model,
        usage=settle_usage,
        cost_usd_override=cost_override,
    )
    if not settled:
        await _log_source_chat_completion(
            request,
            source=source,
            api_key=api_key,
            model=model,
            status="error",
            error_code="usage_settlement_failed",
            error_message="source usage settlement failed",
            upstream_status_code=result.upstream_status_code,
        )
        return _logged_error_json_response(
            request,
            502,
            _source_usage_settlement_failed_error(source),
            headers=rate_limit_headers,
        )
    await _log_source_chat_completion(
        request,
        source=source,
        api_key=api_key,
        model=model,
        status="success",
        usage=settle_usage,
        timings=result.timings,
        cost_usd_override=cost_override,
        upstream_status_code=result.upstream_status_code,
    )
    headers = dict(rate_limit_headers)
    if result.content_type is not None:
        headers["content-type"] = result.content_type
    return Response(content=result.body, status_code=200, headers=headers)


async def _source_synthetic_compaction_response(
    request: Request,
    payload: ResponsesRequest,
    *,
    source: ModelSource,
    api_key: ApiKeyData | None,
    rate_limit_headers: Mapping[str, str],
    pre_normalization_effort: str | None,
    keepalive_frame: str,
    context: ProxyContext | None = None,
) -> Response:
    try:
        compact_payload = build_terminal_compact_request(payload)
        if compact_payload is None:
            raise RuntimeError("source compaction requires a terminal compaction trigger")
    except ClientPayloadError as exc:
        return _logged_error_json_response(request, 400, openai_client_payload_error(exc), headers=rate_limit_headers)
    return await _source_compaction_response(
        request,
        compact_payload,
        source=source,
        api_key=api_key,
        rate_limit_headers=rate_limit_headers,
        pre_normalization_effort=pre_normalization_effort,
        context=context,
        keepalive_frame=keepalive_frame,
    )


async def _source_compaction_response(
    request: Request,
    payload: ResponsesCompactRequest,
    *,
    source: ModelSource,
    api_key: ApiKeyData | None,
    rate_limit_headers: Mapping[str, str],
    pre_normalization_effort: str | None,
    context: ProxyContext | None,
    keepalive_frame: str | None,
) -> Response:
    """Summarize ``payload`` on ``source`` and answer with a proxy compaction checkpoint.

    The summarization turn streams from the source; the dispatch projects it
    into the checkpoint below its settlement (``_source_compaction_projection``).
    With ``keepalive_frame`` the client receives an SSE stream that carries
    that frame while the summary is generated, so its idle timer does not
    expire during a long generation; ``None`` answers the compact endpoint
    with its JSON envelope. A client that leaves either way closes the source
    stream. A turn that completes without summary text is resent once.
    """
    try:
        resolve_checkpoint = _source_checkpoint_resolver(request, api_key, context)
        if source.kind in _STATELESS_ADAPTER_KINDS:
            expanded = await SourceContinuation(request, api_key, source.id).expand(
                payload.model_dump(mode="json", exclude_none=True), resolve=resolve_checkpoint
            )
            payload = ResponsesCompactRequest.model_validate(expanded)
        else:
            expanded = await materialize_source_checkpoints(
                payload.model_dump(mode="json", exclude_none=True),
                api_key,
                resolve=resolve_checkpoint,
            )
            payload = ResponsesCompactRequest.model_validate(expanded)
        # Claude's cached prefix includes the tool choice.
        source_request = build_source_compaction_request(
            payload, keep_tool_choice=source.kind in _TRANSLATING_ADAPTER_KINDS
        )
    except ClientPayloadError as exc:
        return _logged_error_json_response(request, 400, openai_client_payload_error(exc), headers=rate_limit_headers)
    except ProxyResponseError as exc:
        retry_after = _safe_retry_after_header({"Retry-After": exc.retry_after_header})
        headers = {**rate_limit_headers, **({"Retry-After": retry_after} if retry_after is not None else {})}
        return _logged_error_json_response(request, exc.status_code, exc.payload, headers=headers)

    async def summarize() -> Response:
        return await _source_responses_response(
            request,
            source_request,
            source=source,
            api_key=api_key,
            rate_limit_headers=rate_limit_headers,
            pre_normalization_effort=pre_normalization_effort,
            context=context,
            require_complete_history=True,
            source_compaction=True,
        )

    source_response = await summarize()
    if not isinstance(source_response, SourceStreamingResponse):
        return source_response
    if keepalive_frame is None:
        return await _collected_source_compaction_response(request, source_response, summarize, rate_limit_headers)
    settings = with_dashboard_overrides(get_settings())
    return SourceStreamingResponse(
        inject_sse_keepalives(
            _source_compaction_frames(source_response, summarize),
            settings.sse_keepalive_interval_seconds,
            keepalive_frame=keepalive_frame,
            on_keepalive=lambda: _record_stream_keepalive("responses_source_compaction"),
        ),
        owner=source_response.owner,
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            **rate_limit_headers,
        },
    )


@dataclass(frozen=True, slots=True)
class _SourceCompactionOutcome:
    """The first terminal of a source summarization stream, as relayed by the public wrapper."""

    response: Mapping[str, JsonValue] | None = None
    failure_frame: str | None = None


@dataclass(frozen=True, slots=True)
class _SourceCompactionCheckpoint:
    response_id: str
    item: dict[str, JsonValue]
    usage: JsonValue


async def _collect_source_compaction(body: AsyncIterable[bytes | str | memoryview[int]]) -> _SourceCompactionOutcome:
    """Drain a source summarization stream; its settlement completes with the source's EOF."""

    terminal: str | None = None
    async for block in _iter_source_sse_event_blocks(body):
        if terminal is None and relayed_terminal_kind(block) is not None:
            terminal = block
    if terminal is None:
        return _SourceCompactionOutcome()
    if relayed_terminal_kind(terminal) in ("failed", "error"):
        return _SourceCompactionOutcome(failure_frame=terminal)
    event = parse_sse_data_json(terminal)
    response = event.get("response") if event is not None else None
    return _SourceCompactionOutcome(response=response if is_json_mapping(response) else None)


def _source_compaction_checkpoint(outcome: _SourceCompactionOutcome) -> _SourceCompactionCheckpoint:
    """Turn a completed summarization response into the proxy's compaction item."""

    if outcome.response is None:
        raise SourceCompactionResultError("source compaction ended without a completed response")
    summary = extract_completed_source_compaction_summary(outcome.response)
    response_id = outcome.response.get("id")
    return _SourceCompactionCheckpoint(
        response_id=response_id if isinstance(response_id, str) and response_id else f"resp_{uuid4().hex}",
        item={
            "id": f"cmp_{uuid4().hex}",
            "type": "compaction",
            "status": "completed",
            "encrypted_content": encode_codex_lb_compaction_summary(summary),
        },
        usage=outcome.response.get("usage"),
    )


def _source_compaction_invalid_error(exc: SourceCompactionResultError) -> OpenAIErrorEnvelope:
    code = (
        _SOURCE_COMPACTION_EMPTY_CODE
        if isinstance(exc, SourceCompactionEmptyError)
        else "model_source_compaction_invalid"
    )
    return openai_error(code, str(exc), error_type="upstream_error")


async def _source_compaction_projection(body: AsyncIterator[str]) -> AsyncIterator[str]:
    """The dispatch's summarization turn as the proxy checkpoint, or the failure the client receives instead.

    It runs below ``settlement_stream``, so the request log records what the
    client receives: a summary the proxy rejects is relayed as an ``error``
    and settled as one, while the row keeps the usage the source billed.
    Nothing reaches the client before the summary is complete.
    """

    try:
        outcome = await _collect_source_compaction(body)
    finally:
        await _aclose_stream(body)
    if outcome.failure_frame is not None:
        yield outcome.failure_frame
        return
    try:
        checkpoint = _source_compaction_checkpoint(outcome)
    except SourceCompactionResultError as exc:
        logger.warning("source_compaction_invalid request_id=%s reason=%s", get_request_id(), exc)
        error = _source_compaction_invalid_error(exc)["error"]
        yield format_sse_event(cast(dict[str, JsonValue], {"type": "error", "status": 502, "error": error}))
        return
    async for frame in _synthetic_compaction_response_stream(
        checkpoint.item, response_id=checkpoint.response_id, usage=checkpoint.usage
    ):
        yield frame


def _is_empty_source_compaction(frame: str) -> bool:
    event = parse_sse_data_json(frame)
    error = event.get("error") if event is not None and event.get("type") == "error" else None
    return is_json_mapping(error) and error.get("code") == _SOURCE_COMPACTION_EMPTY_CODE


def _source_response_error_frame(response: Response) -> str | None:
    """A non-streaming dispatch answer as the stream's ``error`` event; ``None`` for a client that already left."""

    if response.status_code < 400:
        return None
    event: dict[str, JsonValue] = {"type": "error", "status": response.status_code, **json.loads(bytes(response.body))}
    retry_after = _safe_retry_after_header(response.headers)
    if retry_after is not None:
        event["headers"] = {"retry-after": retry_after}
    return format_sse_event(event)


async def _source_compaction_frames(
    first: SourceStreamingResponse, summarize: Callable[[], Awaitable[Response]]
) -> AsyncIterator[str]:
    """The client's compaction stream: silent while the source generates, then the checkpoint or the failure.

    The client sees nothing but keepalives before the projected checkpoint, so a
    turn without summary text is resent once without duplicating output; each
    attempt is its own dispatch with its own request-log row.
    """

    body = first.body_iterator
    retry: Response | None = None
    try:
        frames = [frame async for frame in _iter_source_sse_event_blocks(body)]
        if frames and _is_empty_source_compaction(frames[-1]):
            await _aclose_stream(body)
            logger.info("source_compaction_empty_retry request_id=%s", get_request_id())
            retry = await summarize()
            if isinstance(retry, SourceStreamingResponse):
                frames = [frame async for frame in _iter_source_sse_event_blocks(retry.body_iterator)]
            else:
                error_frame = _source_response_error_frame(retry)
                frames = [error_frame] if error_frame is not None else []
        for frame in frames:
            yield frame
    finally:
        await _aclose_stream(body)
        if isinstance(retry, SourceStreamingResponse):
            await retry.owner.finalize_transport()


async def _collect_source_compaction_attempt(
    request: Request, source_response: SourceStreamingResponse
) -> _SourceCompactionOutcome | None:
    """One attempt's projected outcome for the compact endpoint; ``None`` when the client left."""

    owner = source_response.owner
    assert isinstance(owner, SourceDispatch)
    try:
        return await open_with_disconnect_watch(
            request, owner, _collect_source_compaction(source_response.body_iterator)
        )
    except ClientDisconnectedDuringOpen:
        return None
    finally:
        await owner.finalize_transport()


async def _collected_source_compaction_response(
    request: Request,
    source_response: SourceStreamingResponse,
    summarize: Callable[[], Awaitable[Response]],
    rate_limit_headers: Mapping[str, str],
) -> Response:
    """The compact endpoint's JSON envelope, collected from the projected summarization turn (resent once if empty)."""

    outcome = await _collect_source_compaction_attempt(request, source_response)
    if outcome is not None and outcome.failure_frame is not None and _is_empty_source_compaction(outcome.failure_frame):
        logger.info("source_compaction_empty_retry request_id=%s", get_request_id())
        retry = await summarize()
        if not isinstance(retry, SourceStreamingResponse):
            return retry
        outcome = await _collect_source_compaction_attempt(request, retry)
    if outcome is None:
        return Response()
    if outcome.failure_frame is not None:
        # The relayed failure terminal: a typed ``error`` event (carrying the
        # proxy's status when it serialized a forwarding failure) or
        # ``response.failed`` with the error on its response.
        event = parse_sse_data_json(outcome.failure_frame)
        assert event is not None
        status = event.get("status")
        failure = event.get("response") if event.get("type") == "response.failed" else event
        return _logged_error_json_response(
            request,
            status if isinstance(status, int) else 502,
            _parse_error_envelope(failure),
            headers=rate_limit_headers,
        )
    response = outcome.response
    assert response is not None  # The projection ends every attempt with the checkpoint or a failure.
    return JSONResponse(
        content={
            "id": response.get("id"),
            "object": "response.compaction",
            "output": response.get("output"),
            "usage": response.get("usage"),
        },
        headers=rate_limit_headers,
    )


async def _source_responses_response(
    request: Request,
    payload: ResponsesRequest,
    *,
    source: ModelSource,
    api_key: ApiKeyData | None,
    rate_limit_headers: Mapping[str, str],
    pre_normalization_effort: str | None,
    enforce_openai_sdk_contract: bool = True,
    native_codex_heartbeat: bool = False,
    context: ProxyContext | None = None,
    chat_projection: bool = False,
    chat_history: ChatHistory | None = None,
    chat_include_usage: bool = False,
    require_complete_history: bool = False,
    source_compaction: bool = False,
) -> Response:
    from app.core.routing_diagnostics import RoutingExclusion, explain_unavailable
    from app.modules.model_sources.pooled_accounts import (
        BILLING_EXHAUSTION_CODES,
        POOLED_KINDS,
        cooldown_remaining,
        record_failure,
    )

    if source.kind == "openai_apikey" and request.url.path.startswith(router.prefix + "/"):
        return _logged_error_json_response(
            request,
            400,
            openai_error(
                "unsupported_model",
                "OpenAI API models are served on /v1 only; OpenAI's API credit does not cover Codex usage.",
                error_type="invalid_request_error",
            ),
            headers=rate_limit_headers,
        )
    attempted: set[str] = set()
    exclusions: list[RoutingExclusion] = []
    while True:
        attempted.add(source.id)
        remaining = await cooldown_remaining(source.id, payload.model) if source.kind in POOLED_KINDS else 0
        if remaining:
            exclusions.append("cooldown")
            error = ModelSourceForwardingError(
                status_code=429,
                payload=cast(
                    dict[str, JsonValue],
                    openai_error(
                        "rate_limit_exceeded", f"{source_label(source)} account is cooling down; retry later."
                    ),
                ),
                retry_after=str(remaining),
            )
        else:
            try:
                return await _dispatch_source_responses_response(
                    request,
                    payload,
                    source=source,
                    api_key=api_key,
                    rate_limit_headers=rate_limit_headers,
                    pre_normalization_effort=pre_normalization_effort,
                    enforce_openai_sdk_contract=enforce_openai_sdk_contract,
                    native_codex_heartbeat=native_codex_heartbeat,
                    context=context,
                    chat_projection=chat_projection,
                    chat_history=chat_history,
                    chat_include_usage=chat_include_usage,
                    require_complete_history=require_complete_history,
                    source_compaction=source_compaction,
                )
            except ModelSourceForwardingError as exc:
                error = exc
                # Only explicit provider rejections permit another account; an
                # in-stream refusal before any output is the account's HTTP 429.
                # Network failures may have already caused paid generation.
                refusal_status = 429 if exc.in_stream_refusal else exc.upstream_status_code
                if source.kind not in POOLED_KINDS or refusal_status not in (401, 402, 429):
                    return _logged_error_json_response(
                        request,
                        exc.status_code,
                        exc.payload,
                        headers=_source_error_response_headers(rate_limit_headers, exc),
                    )
                detail = exc.payload.get("error")
                code = detail.get("code") if isinstance(detail, dict) else None
                code = code if isinstance(code, str) else None
                await record_failure(source.id, payload.model, refusal_status, exc.retry_after, code)
                rejection_reasons: dict[int, RoutingExclusion] = {
                    401: "authentication",
                    402: "balance",
                    429: "rate_limit",
                }
                exclusions.append("balance" if code in BILLING_EXHAUSTION_CODES else rejection_reasons[refusal_status])
        try:
            selected = await select_responses_model_source(
                payload.model,
                api_key,
                require_streaming=bool(payload.stream),
                excluded_source_ids=attempted,
                reasoning_effort=payload.routing_reasoning_effort,
            )
        except ProxyResponseError:
            # A remaining account that rejects this effort cannot recover the
            # provider refusal. Preserve the original status and retry headers.
            selected = None
        if selected is None or selected[0].kind != source.kind:
            detail = error.payload.get("error")
            message = detail.get("message") if isinstance(detail, dict) else None
            if isinstance(detail, dict) and isinstance(message, str):
                error.payload = {
                    **error.payload,
                    "error": {
                        **detail,
                        "message": explain_unavailable(message, exclusions),
                    },
                }
            return _logged_error_json_response(
                request,
                error.status_code,
                error.payload,
                headers=_source_error_response_headers(rate_limit_headers, error),
            )
        source = selected[0]


async def _dispatch_source_responses_response(
    request: Request,
    payload: ResponsesRequest,
    *,
    source: ModelSource,
    api_key: ApiKeyData | None,
    rate_limit_headers: Mapping[str, str],
    pre_normalization_effort: str | None,
    enforce_openai_sdk_contract: bool = True,
    native_codex_heartbeat: bool = False,
    context: ProxyContext | None = None,
    native_request: PreparedClaudeRequest | None = None,
    count_tokens: bool = False,
    chat_projection: bool = False,
    chat_history: ChatHistory | None = None,
    chat_include_usage: bool = False,
    require_complete_history: bool = False,
    source_compaction: bool = False,
) -> Response:
    from app.modules.claude.admission import ClaudeCapacityBusy
    from app.modules.claude.failover import (
        FailoverState,
        classify_refusals,
        is_authentication_failure,
        is_oauth_organization_refusal,
        record_oauth_organization_refusal,
        record_refusals,
        recover_authentication,
    )
    from app.modules.claude.overload import is_transient_refusal, retry_delay, upstream_header, wait_for_retry

    if source.kind == "antigravity":
        return await _dispatch_antigravity_responses_response(
            request,
            payload,
            source=source,
            api_key=api_key,
            rate_limit_headers=rate_limit_headers,
            pre_normalization_effort=pre_normalization_effort,
            enforce_openai_sdk_contract=enforce_openai_sdk_contract,
            native_codex_heartbeat=native_codex_heartbeat,
            context=context,
            chat_projection=chat_projection,
            chat_include_usage=chat_include_usage,
            require_complete_history=require_complete_history,
            source_compaction=source_compaction,
        )
    recovery = FailoverState() if source.kind == "claude" else None
    recovery_clock = clock_for(context.service) if context is not None else REAL_CLOCK
    recovery_scheduler = scheduler_for(context.service) if context is not None else REAL_SCHEDULER
    recovery_deadline = recovery_clock.monotonic() + min(10.0, float(source.timeout_seconds or 10))
    while True:
        if recovery is not None and recovery.last_error is not None and await request.is_disconnected():
            return Response()
        remaining = recovery.budget.remaining if recovery else 0
        try:
            return await _dispatch_source_responses_attempt(
                request,
                payload,
                source=source,
                api_key=api_key,
                rate_limit_headers=rate_limit_headers,
                pre_normalization_effort=pre_normalization_effort,
                enforce_openai_sdk_contract=enforce_openai_sdk_contract,
                native_codex_heartbeat=native_codex_heartbeat,
                context=context,
                native_request=native_request,
                count_tokens=count_tokens,
                chat_projection=chat_projection,
                chat_history=chat_history,
                chat_include_usage=chat_include_usage,
                require_complete_history=require_complete_history,
                source_compaction=source_compaction,
                claude_recovery=recovery,
            )
        except ClaudeCapacityBusy as exc:
            assert recovery is not None
            if exc.source_id in recovery.excluded or recovery.retry_source_id is not None:
                raise
            recovery.excluded.add(exc.source_id)
            recovery.last_error = exc
            logger.info("claude_capacity_reselect source_id=%s", exc.source_id)
            continue
        except ModelSourceForwardingError as exc:
            if recovery is None or recovery.stream_opened or recovery.budget.remaining == remaining:
                raise
            if exc.pre_dispatch or is_transient_refusal(exc):
                if recovery.budget.remaining == 0:
                    raise
                delay = retry_delay(
                    exc,
                    recovery.transient_retries,
                    now=recovery_clock.now(),
                    available=recovery_deadline - recovery_clock.monotonic(),
                )
                if delay is None:
                    raise
                recovery.transient_retries += 1
                recovery.last_error = exc
                recovery.retry_source_id = recovery.source_id
                logger.info(
                    "claude_transient_retry source_id=%s status=%s attempt=%d delay_ms=%d request_id=%s",
                    recovery.source_id,
                    exc.upstream_status_code or "connect",
                    recovery.transient_retries,
                    int(delay * 1000),
                    upstream_header(exc, "request-id"),
                )
                if not await wait_for_retry(request, delay, clock=recovery_clock, scheduler=recovery_scheduler):
                    return Response()
                if recovery_clock.monotonic() >= recovery_deadline:
                    raise
                continue
            if is_authentication_failure(exc):
                recovery.last_error = exc
                if await request.is_disconnected():
                    return Response()
                await recover_authentication(
                    recovery,
                    payload.model,
                    api_key,
                    reasoning_effort=native_request.reasoning_effort
                    if native_request is not None
                    else payload.routing_reasoning_effort,
                )
                if recovery.budget.remaining == 0:
                    raise
                await anyio.lowlevel.checkpoint()
                continue
            if is_oauth_organization_refusal(exc):
                assert recovery.source_id is not None and recovery.credential_generation is not None
                await record_oauth_organization_refusal(recovery.source_id, recovery.credential_generation)
                recovery.excluded.add(recovery.source_id)
                recovery.retry_source_id = None
                recovery.last_error = exc
                if recovery.budget.remaining == 0:
                    raise
                await anyio.lowlevel.checkpoint()
                continue
            refusals = classify_refusals(exc, now=datetime.now(timezone.utc))
            if not refusals:
                raise
            assert recovery.source_id is not None
            # The attempt helper has already settled and released admission.
            await record_refusals(
                recovery.source_id,
                payload.model,
                refusals,
                requested_at=recovery.budget.requested_at,
                credential_generation=recovery.credential_generation,
            )
            recovery.excluded.add(recovery.source_id)
            recovery.retry_source_id = None
            recovery.last_error = exc
            if recovery.budget.remaining == 0:
                raise
            await anyio.lowlevel.checkpoint()


async def _dispatch_antigravity_responses_response(
    request: Request,
    payload: ResponsesRequest,
    *,
    source: ModelSource,
    api_key: ApiKeyData | None,
    rate_limit_headers: Mapping[str, str],
    pre_normalization_effort: str | None,
    enforce_openai_sdk_contract: bool,
    native_codex_heartbeat: bool,
    context: ProxyContext | None,
    chat_projection: bool,
    chat_include_usage: bool,
    require_complete_history: bool,
    source_compaction: bool,
) -> Response:
    """Antigravity's bounded recovery loop; each attempt reselects within the conversation's pool."""
    from app.modules.antigravity.recovery import RecoveryState, plan_retry
    from app.modules.claude.overload import wait_for_retry

    recovery = RecoveryState()
    clock = clock_for(context.service) if context is not None else REAL_CLOCK
    scheduler = scheduler_for(context.service) if context is not None else REAL_SCHEDULER
    while True:
        try:
            return await _dispatch_source_responses_attempt(
                request,
                payload,
                source=source,
                api_key=api_key,
                rate_limit_headers=rate_limit_headers,
                pre_normalization_effort=pre_normalization_effort,
                enforce_openai_sdk_contract=enforce_openai_sdk_contract,
                native_codex_heartbeat=native_codex_heartbeat,
                context=context,
                chat_projection=chat_projection,
                chat_include_usage=chat_include_usage,
                require_complete_history=require_complete_history,
                source_compaction=source_compaction,
                antigravity_recovery=recovery,
            )
        except ModelSourceForwardingError as exc:
            delay = await plan_retry(recovery, exc)
            if delay is None:
                raise
            if not await wait_for_retry(request, delay, clock=clock, scheduler=scheduler):
                return Response()


async def _dispatch_source_responses_attempt(
    request: Request,
    payload: ResponsesRequest,
    *,
    source: ModelSource,
    api_key: ApiKeyData | None,
    rate_limit_headers: Mapping[str, str],
    pre_normalization_effort: str | None,
    enforce_openai_sdk_contract: bool = True,
    native_codex_heartbeat: bool = False,
    context: ProxyContext | None = None,
    native_request: PreparedClaudeRequest | None = None,
    count_tokens: bool = False,
    claude_recovery: FailoverState | None = None,
    chat_projection: bool = False,
    chat_history: ChatHistory | None = None,
    chat_include_usage: bool = False,
    require_complete_history: bool = False,
    antigravity_recovery: RecoveryState | None = None,
    source_compaction: bool = False,
) -> Response:
    """Serve a Responses request from an OpenAI-compatible model source.

    Every dispatched attempt is owned by one ``SourceDispatch``: the bulkhead
    claim is taken before the API-key reservation so a saturated source answers
    ``503 model_source_busy`` with nothing owned, the source open is raced
    against the client disconnecting, and the settlement generator is the
    outermost body layer for limited and unlimited keys alike (live streaming;
    limited keys settle at an estimate when usage is missing).
    """

    preserve_native_failure_lifecycle = not enforce_openai_sdk_contract and _is_native_codex_request(request.headers)
    # This is the first point where the request is known to be served by a
    # model source rather than a subscription account, so it is the only place
    # the reasoning-effort workaround can be undone safely.
    restore_source_reasoning_effort(
        payload,
        source,
        pre_normalization_effort=pre_normalization_effort,
    )
    from app.modules.antigravity.errors import AntigravityError
    from app.modules.claude.credentials import ClaudeError
    from app.modules.claude.inference import prepare_responses as prepare_claude_responses

    claude_attempt = None
    antigravity_attempt: AntigravityAttempt | None = None
    continuation = (
        SourceContinuation(
            request,
            api_key,
            source.id,
            retain_incomplete=source.kind in _TRANSLATING_ADAPTER_KINDS and not chat_projection,
        )
        if source.kind in _STATELESS_ADAPTER_KINDS
        else None
    )
    if native_request is not None:
        continuation = None
    try:
        resolve_checkpoint = _source_checkpoint_resolver(request, api_key, context)
        if continuation is not None:
            expanded = await continuation.expand(payload.model_dump_for_forwarding(), resolve=resolve_checkpoint)
            payload = payload.model_copy(
                update={"input": expanded.get("input"), "previous_response_id": None, "store": False}
            )
        elif native_request is None:
            expanded = await materialize_source_checkpoints(
                payload.model_dump_for_forwarding(), api_key, resolve=resolve_checkpoint
            )
            payload = payload.model_copy(update={"input": expanded.get("input")})
        source_payload = (
            _shape_source_responses_payload(
                payload, source, api_key=api_key, require_complete_history=require_complete_history
            )
            if native_request is None
            else native_request.body
        )
        if native_request is not None:
            from app.modules.claude.inference import ClaudeAttempt

            if claude_recovery is not None and claude_recovery.last_error is not None:
                from app.db.session import detach_session_objects
                from app.modules.claude.dispatch import ClaudeDispatchPreparer
                from app.modules.claude.repository import ClaudeRepository

                async with get_background_session() as session:
                    native_request = await ClaudeDispatchPreparer(ClaudeRepository(session)).prepare(
                        native_request.logical_body,
                        api_key,
                        conversation_id=native_request.conversation_id,
                        incoming_headers=request.headers,
                        endpoint="count_tokens" if count_tokens else "messages",
                        translated=False,
                        excluded_source_ids=frozenset(claude_recovery.excluded),
                        owner_source_id=claude_recovery.retry_source_id,
                        ingress_body=native_request.ingress_body,
                    )
                    detach_session_objects(session)
                source = native_request.source
            claude_attempt = ClaudeAttempt(native_request, None)
        elif source.kind == "claude":
            assert continuation is not None
            claude_attempt = await prepare_claude_responses(
                request,
                source_payload,
                api_key,
                continuation,
                excluded_source_ids=frozenset(claude_recovery.excluded) if claude_recovery else frozenset(),
                retry_source_id=claude_recovery.retry_source_id if claude_recovery else None,
                chat_reasoning=chat_projection,
                chat_history=chat_history,
                require_complete_history=require_complete_history,
            )
            source = claude_attempt.prepared.source
        elif source.kind == "antigravity":
            from app.modules.antigravity.inference import prepare_responses as prepare_antigravity_responses

            assert continuation is not None and antigravity_recovery is not None
            antigravity_attempt = await prepare_antigravity_responses(
                source_payload,
                api_key,
                continuation,
                antigravity_recovery,
                chat_reasoning=chat_projection,
                require_complete_history=require_complete_history,
            )
            source = antigravity_attempt.prepared.source
            if antigravity_recovery.excluded:
                logger.info(
                    "antigravity_account_failover source_id=%s excluded_count=%d sends=%d",
                    source.id,
                    len(antigravity_recovery.excluded),
                    antigravity_recovery.sends,
                )
        if claude_attempt is not None and claude_recovery is not None:
            claude_attempt = replace(
                claude_attempt, prepared=replace(claude_attempt.prepared, budget=claude_recovery.budget)
            )
            if native_request is not None:
                native_request = claude_attempt.prepared
            claude_recovery.source_id = source.id
            claude_recovery.credential_generation = claude_attempt.prepared.credential_generation
            if claude_recovery.excluded:
                logger.info(
                    "claude_account_failover source_id=%s excluded_count=%d sends_remaining=%d",
                    source.id,
                    len(claude_recovery.excluded),
                    claude_recovery.budget.remaining,
                )
        # Validate before acquiring usage or admission; forwarding owns projection.
        from app.modules.model_sources.provider_projection import project_request

        project_request(source, source_payload, responses=True)
    except ClientPayloadError as exc:
        return _logged_error_json_response(request, 400, openai_client_payload_error(exc), headers=rate_limit_headers)
    except ProxyResponseError as exc:
        retry_after = _safe_retry_after_header({"Retry-After": exc.retry_after_header})
        headers = {**rate_limit_headers, **({"Retry-After": retry_after} if retry_after is not None else {})}
        return _logged_error_json_response(request, exc.status_code, exc.payload, headers=headers)
    except ClaudeError as exc:
        from app.modules.claude.threads import ThreadNotFound

        # Bound state keeps the owner's original refusal; a thread replay
        # request is the one outcome the client can act on instead.
        if (
            claude_recovery is not None
            and claude_recovery.last_error is not None
            and not isinstance(exc, ThreadNotFound)
        ):
            raise claude_recovery.last_error from exc
        return _logged_error_json_response(
            request,
            exc.status_code,
            {"error": exc.responses_error_detail},
            headers={**rate_limit_headers, **exc.response_headers},
        )
    except AntigravityError as exc:
        # A pool emptied by recovery reports the rejection that emptied it.
        if antigravity_recovery is not None and antigravity_recovery.last_error is not None:
            raise antigravity_recovery.last_error from exc
        return _logged_error_json_response(
            request,
            exc.status_code,
            {"error": exc.responses_error_detail},
            headers={**rate_limit_headers, **exc.response_headers},
        )
    claims = try_claim_source_admission(source)
    if claims is None:
        if claude_recovery is not None:
            from app.modules.claude.admission import ClaudeCapacityBusy

            raise ClaudeCapacityBusy(source.id)
        return _logged_error_json_response(
            request,
            503,
            _model_source_busy_error(source),
            headers={**rate_limit_headers, "Retry-After": "1"},
        )
    try:
        # Inside the route-helper latch: the budget serializer can raise
        # (a lone surrogate in the body) and a claimed slot must never outlive
        # the request that claimed it.
        if claude_attempt is not None and claude_attempt.prepared.native_binding is not None:
            await claude_attempt.prepared.native_binding.commit(source.id)
        admission_budget = estimate_api_key_request_usage(payload)
        requested_effort: str | None = None
        upstream_effort: str | None = None
        upstream_thinking_mode: str | None = None
        upstream_thinking_budget: int | None = None
        if source.kind == "claude" and claude_attempt is not None:
            if native_request is not None:
                requested_output = native_request.logical_body.get("output_config")
                effort = requested_output.get("effort") if isinstance(requested_output, dict) else None
                if isinstance(effort, str):
                    requested_effort = effort
            else:
                requested_effort = payload._codex_lb_client_reasoning_effort
                if requested_effort is None and (api_key is None or api_key.enforced_reasoning_effort is None):
                    reasoning_value = source_payload.get("reasoning")
                    reasoning_effort = reasoning_value.get("effort") if isinstance(reasoning_value, dict) else None
                    if isinstance(reasoning_effort, str):
                        requested_effort = reasoning_effort
            upstream_output = claude_attempt.prepared.body.get("output_config")
            effort = upstream_output.get("effort") if isinstance(upstream_output, dict) else None
            if isinstance(effort, str):
                upstream_effort = effort
            # Record what was sent, not a guessed effective value: an absent
            # ``thinking`` block runs adaptive on newer models and no thinking on
            # older ones, and the effort default is model-dependent too, so both
            # stay NULL when the upstream body leaves them to the API default.
            thinking_value = claude_attempt.prepared.body.get("thinking")
            if isinstance(thinking_value, dict):
                mode = thinking_value.get("type")
                budget = thinking_value.get("budget_tokens")
                upstream_thinking_mode = mode if isinstance(mode, str) else None
                upstream_thinking_budget = budget if isinstance(budget, int) and not isinstance(budget, bool) else None
        if antigravity_attempt is not None:
            requested_effort = antigravity_attempt.prepared.requested_effort
            upstream_effort = antigravity_attempt.prepared.effort
        reservation = await _enforce_request_limits(
            api_key,
            request_model=payload.model,
            request_service_tier=payload.service_tier,
            request_usage_budget=admission_budget,
            request_model_priced=source_model_is_priced(source, payload.model),
        )
        owner = SourceDispatch(
            request=request,
            source=source,
            model=payload.model,
            api_key=api_key,
            reservation=reservation,
            claims=claims,
            admission_budget=admission_budget,
            requested_service_tier=payload.service_tier,
            requested_reasoning_effort=requested_effort,
            plan_type=(
                claude_attempt.prepared.plan_type
                if claude_attempt is not None
                else antigravity_attempt.prepared.plan_type
                if antigravity_attempt is not None
                else None
            ),
            upstream_reasoning_effort=upstream_effort,
            upstream_thinking_mode=upstream_thinking_mode,
            upstream_thinking_budget_tokens=upstream_thinking_budget,
            count_tokens=count_tokens,
            cleanup_scheduler=_responses_cleanup_scheduler(context.service) if context is not None else None,
            scheduler=scheduler_for(context.service) if context is not None else REAL_SCHEDULER,
            clock=clock_for(context.service) if context is not None else REAL_CLOCK,
            settle_reservation=_settle_source_reservation,
            release_reservation=_release_reservation,
        )
        claims.transfer_to(owner)
    except BaseException:
        claims.release_if_unowned()
        raise
    try:
        if claude_attempt is not None:
            from app.modules.claude.session import record_admission

            await record_admission(source.id)
        if payload.stream:
            await open_with_disconnect_watch(
                request,
                owner,
                _open_owned_source_stream(
                    owner, source_payload, claude_attempt=claude_attempt, antigravity_attempt=antigravity_attempt
                ),
            )
            stream = owner.stream
            if claude_recovery is not None:
                claude_recovery.stream_opened = True
            if antigravity_recovery is not None:
                antigravity_recovery.stream_opened = True
            if stream is None:
                raise RuntimeError("model source open completed without assigning the stream")
            if native_request is not None:
                from app.modules.claude.native import native_frames

                public_body = native_frames(stream.body)
            else:
                public_body = _wrap_source_responses_public_stream(
                    stream.body,
                    request_model=payload.model,
                    enforce_openai_sdk_contract=enforce_openai_sdk_contract,
                    native_codex_heartbeat=native_codex_heartbeat,
                    preserve_native_failure_lifecycle=preserve_native_failure_lifecycle,
                )
            if continuation is not None:
                public_body = continuation.stream(public_body)
            if source_compaction:
                public_body = _source_compaction_projection(public_body)
            if chat_projection:
                public_body = inject_sse_keepalives(
                    stream_chat_chunks(
                        _chat_source_response_errors(public_body),
                        model=payload.model,
                        include_usage=chat_include_usage,
                    ),
                    with_dashboard_overrides(get_settings()).sse_keepalive_interval_seconds,
                    on_keepalive=lambda: _record_stream_keepalive("chat_completions"),
                )
            if native_request is not None:
                from app.modules.claude.native import delivers_content, native_error_stream, terminal_kind

                body = native_error_stream(
                    settlement_stream(
                        owner, public_body, terminal_classifier=terminal_kind, content_classifier=delivers_content
                    )
                )
            else:
                body = settlement_stream(
                    owner,
                    public_body,
                    terminal_classifier=_chat_source_terminal_kind if chat_projection else relayed_terminal_kind,
                    content_classifier=(
                        _chat_source_delivers_content if chat_projection else relayed_frame_delivers_content
                    ),
                )
                if not chat_projection:
                    body = responses_error_stream(body, scheduler=owner.scheduler)
            return SourceStreamingResponse(
                body,
                owner=owner,
                headers={
                    "Cache-Control": "no-cache, no-transform",
                    "X-Accel-Buffering": "no",
                    **rate_limit_headers,
                    **stream.upstream_headers,
                },
            )
        if native_request is not None:
            from app.modules.claude.transport import forward_native

            result = await open_with_disconnect_watch(
                request, owner, forward_native(native_request, count_tokens=count_tokens, wait_for_network=True)
            )
        elif claude_attempt is not None:
            from app.modules.claude.inference import collect_response

            await open_with_disconnect_watch(
                request, owner, _open_owned_source_stream(owner, source_payload, claude_attempt=claude_attempt)
            )
            assert owner.stream is not None
            if claude_recovery is not None:
                claude_recovery.stream_opened = True
            result = await open_with_disconnect_watch(request, owner, collect_response(owner.stream))
        elif antigravity_attempt is not None:
            from app.modules.antigravity.inference import collect_response as collect_antigravity_response

            await open_with_disconnect_watch(
                request,
                owner,
                _open_owned_source_stream(owner, source_payload, antigravity_attempt=antigravity_attempt),
            )
            assert owner.stream is not None and antigravity_recovery is not None
            antigravity_recovery.stream_opened = True
            result = await open_with_disconnect_watch(request, owner, collect_antigravity_response(owner.stream))
        else:
            result = await open_with_disconnect_watch(request, owner, forward_source_responses(source, source_payload))
        if continuation is not None:
            await continuation.remember(result.payload)
        if chat_projection:
            completion = chat_completion_from_response(result.payload, payload.model)
            if isinstance(completion, OpenAIErrorEnvelopeModel):
                error = completion.error
                assert error is not None
                await owner.finish(
                    status="error",
                    error_code=error.code,
                    error_message=error.message,
                    usage=result.usage,
                    timings=result.timings,
                    upstream_status_code=result.upstream_status_code,
                )
                return _logged_error_json_response(
                    request,
                    502,
                    completion.model_dump(mode="json", exclude_none=True),
                    headers=rate_limit_headers,
                )
            result = replace(result, payload=completion.model_dump(mode="json", exclude_none=True))
        return await _finish_non_stream_source_dispatch(
            request, owner, result, rate_limit_headers={**rate_limit_headers, **result.upstream_headers}
        )
    except ModelSourceForwardingError as exc:
        await owner.finish_with_forwarding_error(exc)
        if owner.settlement_failed:
            return _logged_error_json_response(
                request, 502, _source_usage_settlement_failed_error(source), headers=rate_limit_headers
            )
        raise
    except ClientDisconnectedDuringOpen as exc:
        await owner.abandon(ABANDON_SOURCE_STALL if exc.stall else ABANDON_CLIENT_DISCONNECTED_DURING_OPEN)
        return Response()
    except BaseException:
        await owner.abandon(ABANDON_DISPATCH_INTERRUPTED)
        raise


async def _open_owned_source_stream(
    owner: SourceDispatch,
    source_payload: dict[str, JsonValue],
    *,
    claude_attempt: ClaudeAttempt | None = None,
    antigravity_attempt: AntigravityAttempt | None = None,
) -> None:
    """Open the source stream for ``owner``; assigning ``owner.stream`` is the coroutine's last statement."""

    if antigravity_attempt is not None:
        from app.modules.antigravity.transport import open_responses as open_antigravity_responses

        owner.stream = await open_antigravity_responses(
            antigravity_attempt, scheduler=owner.scheduler, clock=owner.clock
        )
        return
    if claude_attempt is not None:
        from app.modules.claude.transport import open_responses

        owner.stream = await open_responses(
            claude_attempt.prepared, claude_attempt.response, scheduler=owner.scheduler, clock=owner.clock
        )
        return
    stream = await stream_source_responses(
        owner.source,
        source_payload,
        scheduler=owner.scheduler,
        clock=owner.clock,
    )
    owner.stream = stream


def _chat_source_terminal_kind(frame: str | None) -> str | None:
    if frame is None:
        return None
    event = parse_sse_data_json(frame)
    if event is None:
        return None
    if "error" in event:
        return "error"
    choices = event.get("choices")
    if isinstance(choices, list) and choices:
        choice = choices[0]
        if isinstance(choice, dict) and isinstance(choice.get("finish_reason"), str):
            return "completed"
    return None


async def _chat_source_response_errors(stream: AsyncIterator[str]) -> AsyncIterator[str]:
    """Turn an upstream failure after response start into a Chat SSE error."""

    try:
        try:
            async for frame in stream:
                yield frame
        except ModelSourceForwardingError as exc:
            error = exc.payload.get("error")
            if is_json_mapping(error):
                error_payload = dict(error)
            else:
                error_payload = cast(
                    dict[str, JsonValue],
                    openai_error(
                        _source_error_code(exc.payload) or "upstream_error",
                        _source_error_message(exc.payload) or "Upstream error",
                        error_type="upstream_error",
                    )["error"],
                )
            yield format_sse_event(cast(dict[str, JsonValue], {"type": "error", "error": error_payload}))
    finally:
        if inspect.isasyncgen(stream):
            await stream.aclose()


def _chat_source_delivers_content(frame: str | None) -> bool:
    if frame is None:
        return False
    event = parse_sse_data_json(frame)
    if event is None:
        return False
    choices = event.get("choices")
    return isinstance(choices, list) and bool(choices)


def _shape_source_responses_payload(
    payload: ResponsesRequest,
    source: ModelSource,
    *,
    api_key: ApiKeyData | None,
    require_complete_history: bool = False,
) -> dict[str, JsonValue]:
    """Project the client body onto what the source may see (telemetry stripped, reasoning aliases resolved)."""

    source_payload = lower_agent_messages(strip_source_telemetry(payload.model_dump_for_forwarding()))
    instructions = source_payload.get("instructions")
    if isinstance(instructions, str):
        source_payload["instructions"] = name_routed_identity(
            instructions, source_model_display_name(source, payload.model)
        )
    lower_opaque_compaction_items_for_model_source(source_payload)
    preserve_materialized_provider_alias = payload._codex_lb_provider_reasoning_effort_materialized and (
        api_key is None or (api_key.enforced_reasoning_effort is None and api_key.allowed_reasoning_efforts is None)
    )
    if preserve_materialized_provider_alias:
        reasoning = source_payload.get("reasoning")
        if isinstance(reasoning, dict):
            reasoning = {key: value for key, value in reasoning.items() if key != "effort"}
            if reasoning:
                source_payload["reasoning"] = reasoning
            else:
                source_payload.pop("reasoning")
    if api_key is not None and (
        api_key.enforced_reasoning_effort is not None
        or (api_key.allowed_reasoning_efforts is not None and payload._codex_lb_client_reasoning_effort is not None)
    ):
        normalize_source_reasoning_aliases(source_payload)
    request_reasoning_effort = (
        payload._codex_lb_request_reasoning_effort
        if payload._codex_lb_configuration_update_effort is not None
        else (payload._codex_lb_request_reasoning_effort or payload._codex_lb_client_reasoning_effort)
    )
    source_reasoning_effort = (
        api_key.enforced_reasoning_effort
        if api_key is not None and api_key.enforced_reasoning_effort is not None
        else request_reasoning_effort
    )
    if source_reasoning_effort is not None and not preserve_materialized_provider_alias:
        source_reasoning_effort = resolve_wire_reasoning_effort(source_reasoning_effort)
        reasoning = source_payload.get("reasoning")
        if isinstance(reasoning, dict):
            source_payload["reasoning"] = {
                **reasoning,
                "effort": source_reasoning_effort,
            }
        else:
            source_payload["reasoning"] = {"effort": source_reasoning_effort}
    if source.kind not in _STATELESS_ADAPTER_KINDS:
        strip_replayed_tool_call_namespaces_from_payload(source_payload)
    source_payload["stream"] = bool(payload.stream)
    _apply_source_response_request_overrides(
        source_payload,
        source_model_request_overrides(source, payload.model),
        protected_keys=(
            _SOURCE_COMPACTION_OVERRIDE_PROTECTED_KEYS
            if require_complete_history
            else _SOURCE_RESPONSE_OVERRIDE_PROTECTED_KEYS
        ),
    )
    if source.kind != "claude":
        _drop_unsupported_source_response_tools(
            source_payload,
            supported_tool_types=source_model_supported_tool_types(source, payload.model)
            | (_ANTIGRAVITY_TOOL_TYPES if source.kind == "antigravity" else frozenset()),
        )
    if source.kind not in _TRANSLATING_ADAPTER_KINDS:
        if source.kind in _STATELESS_ADAPTER_KINDS:
            source_payload = lower_external_task_inputs(source_payload)
        # Claude item IDs link local authenticated search replay, not OpenAI
        # store lookups. Its adapter never forwards these IDs to Anthropic.
        source_payload = strip_unstored_lookup_item_ids(source_payload)
    return source_payload


async def _finish_non_stream_source_dispatch(
    request: Request,
    owner: SourceDispatch,
    result: SourceResponsesCompletion,
    *,
    rate_limit_headers: Mapping[str, str],
) -> Response:
    response_id = result.payload.get("id")
    owner.source_response_id = response_id if isinstance(response_id, str) and response_id else None
    if result.usage is None and _reservation_requires_usage(owner.reservation):
        await owner.finish(
            status="error",
            error_code="usage_unavailable",
            error_message="source response missing usage",
            upstream_status_code=result.upstream_status_code,
        )
        error = openai_error(
            "usage_unavailable",
            f"{source_label(owner.source)} response did not include usage for a limited API key",
            error_type="server_error",
        )
        return _logged_error_json_response(request, 502, error, headers=rate_limit_headers)
    if await request.is_disconnected():
        await owner.finish(
            status="cancelled",
            error_code=CANCELLED_CLIENT_DISCONNECTED,
            error_message="client disconnected before the model-source response was sent",
            usage=result.usage,
            timings=result.timings,
            upstream_status_code=result.upstream_status_code,
        )
        return Response()
    await owner.finish(
        status="success",
        usage=result.usage,
        timings=result.timings,
        upstream_status_code=result.upstream_status_code,
    )
    if owner.settlement_failed:
        return _logged_error_json_response(
            request,
            502,
            _source_usage_settlement_failed_error(owner.source),
            headers=rate_limit_headers,
        )
    return JSONResponse(content=result.payload, status_code=200, headers=rate_limit_headers)


def _source_error_response_headers(
    rate_limit_headers: Mapping[str, str],
    exc: ModelSourceForwardingError,
) -> dict[str, str]:
    """Merge the source's own ``Retry-After`` into the pre-open error headers (honest passthrough, I8)."""

    headers = dict(rate_limit_headers)
    headers.update(exc.upstream_headers)
    if exc.retry_after:
        headers["Retry-After"] = exc.retry_after
    return headers


def _model_source_busy_error(source: ModelSource) -> OpenAIErrorEnvelope:
    return openai_error(
        "model_source_busy",
        f"{source_label(source)} is at its configured concurrency limit",
        error_type="upstream_error",
    )


# Keys that source_request_overrides must never clobber: the routed model slug
# is owned by source selection, and the stream flag drives SSE-vs-JSON response
# handling on the proxy side.
_SOURCE_RESPONSE_OVERRIDE_PROTECTED_KEYS = frozenset({"model", "stream"})
_SOURCE_COMPACTION_OVERRIDE_PROTECTED_KEYS = _SOURCE_RESPONSE_OVERRIDE_PROTECTED_KEYS | frozenset(
    {
        "input",
        "instructions",
        "tools",
        "tool_choice",
        "parallel_tool_calls",
        "text",
        "truncation",
        "store",
        "previous_response_id",
        "conversation",
    }
)


def _apply_source_response_request_overrides(
    payload: dict[str, JsonValue],
    overrides: Mapping[str, JsonValue],
    *,
    protected_keys: frozenset[str] = _SOURCE_RESPONSE_OVERRIDE_PROTECTED_KEYS,
) -> None:
    for key, value in overrides.items():
        if key in protected_keys:
            continue
        if key == "options" and isinstance(value, Mapping):
            existing_options = payload.get("options")
            merged_options = dict(existing_options) if isinstance(existing_options, Mapping) else {}
            merged_options.update(value)
            payload["options"] = merged_options
            continue
        payload[key] = value


def _source_tool_type_supported(tool_type: JsonValue | None, supported_tool_types: frozenset[str]) -> bool:
    if tool_type == "function":
        return True
    return isinstance(tool_type, str) and tool_type in supported_tool_types


def _normalize_source_allowed_tool_choice_aliases(payload: dict[str, JsonValue]) -> None:
    """Normalize legacy tool-type aliases nested under ``allowed_tools``.

    Request validation normalizes the ``tools`` list and the top-level
    ``tool_choice`` type (``web_search_preview`` -> ``web_search``) but leaves
    entries nested under an ``allowed_tools`` choice untouched. Sources that
    reject the legacy alias or validate the forced choice against the
    (normalized) tools list would fail such requests, so source-bound payloads
    always get the same alias normalization applied to the nested entries.
    """
    tool_choice = payload.get("tool_choice")
    if not is_json_mapping(tool_choice):
        return
    if tool_choice.get("type") != "allowed_tools":
        return
    allowed = tool_choice.get("tools")
    if not is_json_list(allowed):
        return
    normalized_allowed: list[JsonValue] = []
    changed = False
    for entry in allowed:
        if is_json_mapping(entry):
            entry_type = entry.get("type")
            if isinstance(entry_type, str):
                normalized_type = normalize_tool_type(entry_type)
                if normalized_type != entry_type:
                    entry = {**entry, "type": normalized_type}
                    changed = True
        normalized_allowed.append(entry)
    if not changed:
        return
    updated_choice: dict[str, JsonValue] = dict(tool_choice)
    updated_choice["tools"] = normalized_allowed
    payload["tool_choice"] = updated_choice


# Maps hosted tool types to the Responses ``include`` prefixes that only make
# sense while that tool is present (see _RESPONSES_INCLUDE_ALLOWLIST in
# app.core.openai.requests). When the source filter drops a hosted tool, the
# matching include entries must be pruned with it: sources that validate
# ``include`` would otherwise reject the request the filter just repaired.
# Non-tool-specific entries (``reasoning.*``, ``message.*``) are never pruned.
_SOURCE_TOOL_INCLUDE_PREFIXES: dict[str, tuple[str, ...]] = {
    "web_search": ("web_search_call.",),
    "file_search": ("file_search_call.",),
    "code_interpreter": ("code_interpreter_call.",),
    "computer_use": ("computer_call_output.",),
    "computer_use_preview": ("computer_call_output.",),
}


def _prune_source_tool_specific_includes(payload: dict[str, JsonValue], dropped_tool_types: frozenset[str]) -> None:
    prefixes = tuple(
        prefix for tool_type in dropped_tool_types for prefix in _SOURCE_TOOL_INCLUDE_PREFIXES.get(tool_type, ())
    )
    if not prefixes:
        return
    include = payload.get("include")
    if not is_json_list(include):
        return
    kept_include: list[JsonValue] = [
        entry for entry in include if not (isinstance(entry, str) and entry.startswith(prefixes))
    ]
    if len(kept_include) == len(include):
        return
    if not kept_include:
        payload.pop("include", None)
        return
    payload["include"] = kept_include


def _drop_unsupported_source_response_tools(
    payload: dict[str, JsonValue],
    *,
    supported_tool_types: frozenset[str],
) -> None:
    _normalize_source_allowed_tool_choice_aliases(payload)
    tools = payload.get("tools")
    if not is_json_list(tools):
        return
    kept_tools: list[JsonValue] = []
    kept_types: set[str] = set()
    dropped_types: set[str] = set()
    for tool in tools:
        if not is_json_mapping(tool):
            continue
        tool_type = tool.get("type")
        if not _source_tool_type_supported(tool_type, supported_tool_types):
            if isinstance(tool_type, str):
                dropped_types.add(normalize_tool_type(tool_type))
            continue
        kept_tools.append(tool)
        if isinstance(tool_type, str):
            kept_types.add(tool_type)
    if len(kept_tools) == len(tools):
        return
    _prune_source_tool_specific_includes(payload, frozenset(dropped_types))
    if not kept_tools:
        payload.pop("tools", None)
        payload.pop("tool_choice", None)
        payload.pop("parallel_tool_calls", None)
        return
    payload["tools"] = kept_tools
    _drop_dangling_source_tool_choice(payload, frozenset(kept_types))


def _drop_dangling_source_tool_choice(payload: dict[str, JsonValue], kept_types: frozenset[str]) -> None:
    """Keep tool_choice consistent with the tools that survived filtering.

    A forced tool_choice that references a dropped hosted tool (for example
    ``{"type": "web_search"}``) would make the source reject the request, so it
    falls back to the provider default by removing the key. ``function``-typed
    choices always stay: function tools are never dropped by the filter.

    Entries under ``allowed_tools`` carry the same tool-type alias
    normalization as the ``tools`` list by the time this runs (see
    ``_normalize_source_allowed_tool_choice_aliases``), so a legacy-alias
    forced choice keeps matching the normalized tool it targets.
    """
    tool_choice = payload.get("tool_choice")
    if not is_json_mapping(tool_choice):
        return
    choice_type = tool_choice.get("type")
    if choice_type == "function":
        return
    if choice_type == "allowed_tools":
        allowed = tool_choice.get("tools")
        if not is_json_list(allowed):
            return
        kept_allowed: list[JsonValue] = [
            entry
            for entry in allowed
            if is_json_mapping(entry) and _source_tool_type_supported(entry.get("type"), kept_types)
        ]
        if len(kept_allowed) == len(allowed):
            return
        if not kept_allowed:
            payload.pop("tool_choice", None)
            return
        updated_choice: dict[str, JsonValue] = dict(tool_choice)
        updated_choice["tools"] = kept_allowed
        payload["tool_choice"] = updated_choice
        return
    if not _source_tool_type_supported(choice_type, kept_types):
        payload.pop("tool_choice", None)


async def _source_chat_completion_response(
    request: Request,
    payload: ChatCompletionsRequest,
    *,
    source: ModelSource,
    model: str,
    api_key: ApiKeyData | None,
    allowed_reasoning_effort: str | None = None,
    reservation: ApiKeyUsageReservationData | None,
    rate_limit_headers: Mapping[str, str],
    prohibit_fast_mode: bool = False,
) -> Response:
    source_payload = payload.model_dump(mode="json", exclude_none=True)
    source_payload["model"] = model
    source_payload["stream"] = bool(payload.stream)
    apply_api_key_enforcement_to_chat_payload(
        source_payload,
        api_key,
        allowed_reasoning_effort=allowed_reasoning_effort,
        materialize_allowed_reasoning_effort=allowed_reasoning_effort is not None,
    )
    apply_prohibit_fast_mode(source_payload, prohibit_fast_mode=prohibit_fast_mode)
    sanitize_source_chat_payload(
        source_payload,
        allow_reasoning=source_model_supports_reasoning(source, model),
    )

    if payload.stream:
        stream_options = source_payload.get("stream_options")
        if isinstance(stream_options, dict):
            stream_options["include_usage"] = True
        else:
            source_payload["stream_options"] = {"include_usage": True}
        try:
            stream = await stream_source_chat_completion(source, source_payload)
        except ModelSourceForwardingError as exc:
            await _release_reservation(reservation)
            await _log_source_chat_completion(
                request,
                source=source,
                api_key=api_key,
                model=model,
                status="error",
                error_code=_source_error_code(exc.payload),
                error_message=_source_error_message(exc.payload),
                upstream_status_code=exc.upstream_status_code,
            )
            return _logged_error_json_response(
                request, exc.status_code, exc.payload, headers=_source_error_response_headers(rate_limit_headers, exc)
            )
        except asyncio.CancelledError:
            release_exc: BaseException | None = None
            if reservation is not None:
                try:
                    await _release_reservation_deferring_cancellation(reservation)
                except BaseException as exc:
                    release_exc = exc
            await _await_cleanup_deferring_cancellation(
                _log_source_chat_completion(
                    request,
                    source=source,
                    api_key=api_key,
                    model=model,
                    status="cancelled",
                    error_code="client_disconnected",
                    error_message="client disconnected during source stream setup",
                )
            )
            if release_exc is not None:
                logger.warning(
                    "Failed to release source stream setup reservation after client disconnect source_id=%s model=%s",
                    source.id,
                    model,
                    exc_info=release_exc,
                )
            raise
        except BaseException:
            if reservation is not None:
                await _release_reservation_deferring_cancellation(reservation)
            raise
        if _reservation_requires_usage(reservation):
            return await _buffered_limited_source_chat_stream_response(
                request,
                source=source,
                api_key=api_key,
                model=model,
                reservation=reservation,
                stream=stream.body,
                usage_holder=stream.usage_holder,
                upstream_status_code=stream.upstream_status_code,
                rate_limit_headers=rate_limit_headers,
            )
        # The settlement generator owns the outcome once Starlette iterates the
        # body; the transport owner covers the one await before that (the
        # response start), where a departing client would otherwise leave the
        # upstream response, the pooled lease and the reservation to garbage
        # collection (``SourceChatStreamOwner``).
        owner = SourceChatStreamOwner(
            stream=stream,
            on_abandoned_before_body=partial(
                _abandon_source_chat_stream_before_body,
                request,
                source=source,
                api_key=api_key,
                model=model,
                reservation=reservation,
            ),
        )
        body = _source_chat_stream_with_settlement(
            stream.body,
            usage_holder=stream.usage_holder,
            upstream_status_code=stream.upstream_status_code,
            request=request,
            source=source,
            api_key=api_key,
            model=model,
            reservation=reservation,
            owner=owner,
        )
        return SourceStreamingResponse(
            body,
            owner=owner,
            headers={"Cache-Control": "no-cache", **rate_limit_headers},
        )

    try:
        result = await forward_chat_completion(source, source_payload)
    except ModelSourceForwardingError as exc:
        await _release_reservation(reservation)
        await _log_source_chat_completion(
            request,
            source=source,
            api_key=api_key,
            model=model,
            status="error",
            error_code=_source_error_code(exc.payload),
            error_message=_source_error_message(exc.payload),
            upstream_status_code=exc.upstream_status_code,
        )
        return _logged_error_json_response(
            request, exc.status_code, exc.payload, headers=_source_error_response_headers(rate_limit_headers, exc)
        )
    except asyncio.CancelledError:
        release_exc: BaseException | None = None
        if reservation is not None:
            try:
                await _release_reservation_deferring_cancellation(reservation)
            except BaseException as exc:
                release_exc = exc
        await _await_cleanup_deferring_cancellation(
            _log_source_chat_completion(
                request,
                source=source,
                api_key=api_key,
                model=model,
                status="cancelled",
                error_code="client_disconnected",
                error_message="client disconnected during source request setup",
            )
        )
        if release_exc is not None:
            logger.warning(
                "Failed to release source request setup reservation after client disconnect source_id=%s model=%s",
                source.id,
                model,
                exc_info=release_exc,
            )
        raise
    except BaseException:
        if reservation is not None:
            await _release_reservation_deferring_cancellation(reservation)
        raise

    if result.usage is None and _reservation_requires_usage(reservation):
        await _release_reservation(reservation)
        error = openai_error(
            "usage_unavailable",
            f"{source_label(source)} response did not include usage for a limited API key",
            error_type="server_error",
        )
        await _log_source_chat_completion(
            request,
            source=source,
            api_key=api_key,
            model=model,
            status="error",
            error_code="usage_unavailable",
            error_message="source response missing usage",
            upstream_status_code=result.upstream_status_code,
        )
        return _logged_error_json_response(request, 502, error, headers=rate_limit_headers)

    settled, settlement_deferred_cancellation = await _await_result_deferring_cancellation(
        _settle_source_reservation(reservation, source=source, model=model, usage=result.usage)
    )
    if settlement_deferred_cancellation:
        await _await_cleanup_deferring_cancellation(
            _log_source_chat_completion(
                request,
                source=source,
                api_key=api_key,
                model=model,
                status="cancelled",
                usage=result.usage,
                timings=result.timings,
                error_code="client_disconnected",
                error_message="client disconnected during source usage settlement",
                upstream_status_code=result.upstream_status_code,
            )
        )
        raise asyncio.CancelledError
    if not settled:
        _, log_deferred_cancellation = await _await_result_deferring_cancellation(
            _log_source_chat_completion(
                request,
                source=source,
                api_key=api_key,
                model=model,
                status="error",
                error_code="usage_settlement_failed",
                error_message="source usage settlement failed",
                upstream_status_code=result.upstream_status_code,
            )
        )
        if log_deferred_cancellation:
            raise asyncio.CancelledError
        return _logged_error_json_response(
            request,
            502,
            _source_usage_settlement_failed_error(source),
            headers=rate_limit_headers,
        )
    _, log_deferred_cancellation = await _await_result_deferring_cancellation(
        _log_source_chat_completion(
            request,
            source=source,
            api_key=api_key,
            model=model,
            status="success",
            usage=result.usage,
            timings=result.timings,
            upstream_status_code=result.upstream_status_code,
        )
    )
    if log_deferred_cancellation:
        raise asyncio.CancelledError
    return JSONResponse(content=result.payload, status_code=200, headers=rate_limit_headers)


async def _buffered_limited_source_chat_stream_response(
    request: Request,
    *,
    source: ModelSource,
    api_key: ApiKeyData | None,
    model: str,
    reservation: ApiKeyUsageReservationData | None,
    stream: AsyncIterator[bytes],
    usage_holder: SourceUsageHolder,
    upstream_status_code: int,
    rate_limit_headers: Mapping[str, str],
) -> Response:
    chunks: list[bytes] = []
    total_bytes = 0
    buffer_limit_exceeded = False
    try:
        async for chunk in stream:
            total_bytes += len(chunk)
            if total_bytes > _SOURCE_LIMITED_STREAM_BUFFER_BYTES:
                buffer_limit_exceeded = True
                break
            chunks.append(chunk)
        if not chunks and not buffer_limit_exceeded:
            # The source closed before its first chunk and nothing reached
            # the client: the open's own verdict, before any byte (decision 50).
            raise source_empty_stream_error(source, upstream_status_code)
        if buffer_limit_exceeded:
            # Returning while the generator is suspended at a yield would keep
            # the leased upstream session/response open until GC finalizes the
            # abandoned generator; close it deterministically.
            await _aclose_stream(stream)
            await _release_reservation(reservation)
            error = openai_error(
                "source_stream_buffer_limit_exceeded",
                f"{source_label(source)} stream exceeded the limited-key accounting buffer",
                error_type="server_error",
            )
            await _log_source_chat_completion(
                request,
                source=source,
                api_key=api_key,
                model=model,
                status="error",
                error_code="source_stream_buffer_limit_exceeded",
                error_message="source stream buffer limit exceeded",
            )
            return _logged_error_json_response(request, 502, error, headers=rate_limit_headers)
    except asyncio.CancelledError as cancel_exc:
        # Starlette cancels this task when the downstream client disconnects;
        # CancelledError is a BaseException, so without this branch the
        # reservation would stay charged until stale-reservation cleanup.
        close_exc: BaseException | None = None
        release_exc: BaseException | None = None
        try:
            await _await_cleanup_deferring_cancellation(_aclose_stream(stream))
        except BaseException as exc:
            close_exc = exc
        if reservation is not None:
            try:
                await _release_reservation_deferring_cancellation(reservation)
            except BaseException as exc:
                release_exc = exc
        await _await_cleanup_deferring_cancellation(
            _log_source_chat_completion(
                request,
                source=source,
                api_key=api_key,
                model=model,
                status="cancelled",
                usage=usage_holder.usage,
                timings=usage_holder.timings,
                error_code="client_disconnected",
                error_message="client disconnected during source stream buffering",
            )
        )
        if release_exc is not None:
            logger.warning(
                "Failed to release buffered source stream reservation after client disconnect source_id=%s model=%s",
                source.id,
                model,
                exc_info=release_exc,
            )
        if close_exc is not None:
            raise close_exc
        raise cancel_exc
    except ModelSourceForwardingError as exc:
        # Post-open failures only (idle timeout, transport loss, the
        # empty-stream verdict above): a source ``Retry-After`` rides a
        # pre-open 4xx/5xx, which the open site answers before this handler
        # exists, so these errors never carry one and there is nothing to
        # merge into the headers here (``test_body_phase_errors_carry_no_retry_after``).
        await _release_reservation(reservation)
        await _log_source_chat_completion(
            request,
            source=source,
            api_key=api_key,
            model=model,
            status="error",
            error_code=_source_error_code(exc.payload),
            error_message=_source_error_message(exc.payload),
            upstream_status_code=exc.upstream_status_code,
        )
        return _logged_error_json_response(request, exc.status_code, exc.payload, headers=rate_limit_headers)
    except Exception as exc:
        await _release_reservation(reservation)
        error = openai_error(
            "model_source_stream_error",
            f"{source_label(source)} stream failed",
            error_type="server_error",
        )
        await _log_source_chat_completion(
            request,
            source=source,
            api_key=api_key,
            model=model,
            status="error",
            error_code="model_source_stream_error",
            error_message=exc.__class__.__name__,
        )
        return _logged_error_json_response(request, 502, error, headers=rate_limit_headers)

    if usage_holder.usage is None:
        await _release_reservation(reservation)
        error = openai_error(
            "usage_unavailable",
            f"{source_label(source)} stream did not include usage for a limited API key",
            error_type="server_error",
        )
        await _log_source_chat_completion(
            request,
            source=source,
            api_key=api_key,
            model=model,
            status="error",
            error_code="usage_unavailable",
            error_message="source stream missing usage",
        )
        return _logged_error_json_response(request, 502, error, headers=rate_limit_headers)

    settled, settlement_deferred_cancellation = await _await_result_deferring_cancellation(
        _settle_source_reservation(reservation, source=source, model=model, usage=usage_holder.usage)
    )
    if settlement_deferred_cancellation:
        await _await_cleanup_deferring_cancellation(
            _log_source_chat_completion(
                request,
                source=source,
                api_key=api_key,
                model=model,
                status="cancelled",
                usage=usage_holder.usage,
                timings=usage_holder.timings,
                error_code="client_disconnected",
                error_message="client disconnected during source stream usage settlement",
            )
        )
        raise asyncio.CancelledError
    if not settled:
        _, log_deferred_cancellation = await _await_result_deferring_cancellation(
            _log_source_chat_completion(
                request,
                source=source,
                api_key=api_key,
                model=model,
                status="error",
                error_code="usage_settlement_failed",
                error_message="source usage settlement failed",
            )
        )
        if log_deferred_cancellation:
            raise asyncio.CancelledError
        return _logged_error_json_response(
            request,
            502,
            _source_usage_settlement_failed_error(source),
            headers=rate_limit_headers,
        )
    _, log_deferred_cancellation = await _await_result_deferring_cancellation(
        _log_source_chat_completion(
            request,
            source=source,
            api_key=api_key,
            model=model,
            status="success",
            usage=usage_holder.usage,
            timings=usage_holder.timings,
        )
    )
    if log_deferred_cancellation:
        raise asyncio.CancelledError

    async def body() -> AsyncIterator[bytes]:
        for chunk in chunks:
            yield chunk

    return StreamingResponse(
        body(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", **rate_limit_headers},
    )


async def _iter_source_sse_event_blocks(
    stream: AsyncIterable[bytes | str | memoryview[int]],
    *,
    max_event_bytes: int | None = None,
) -> AsyncGenerator[str, None]:
    """Reassemble chunked source bytes into SSE event blocks for public shaping.

    Framing is ``SseEventFramer``'s, the same the source usage parser applies
    to these bytes, bounded by ``MAX_SSE_EVENT_BYTES`` unless overridden.
    A bare JSON error is framed as an event, as the usage parser reads it.
    """
    framer = SseEventFramer(max_event_bytes if max_event_bytes is not None else MAX_SSE_EVENT_BYTES)
    iterator: AsyncIterator[bytes | str | memoryview[int]] | None = None
    try:
        iterator = stream.__aiter__()
        async for chunk in iterator:
            if not chunk:
                continue
            if isinstance(chunk, memoryview):
                raw = chunk.tobytes()
            elif isinstance(chunk, str):
                raw = chunk.encode("utf-8")
            else:
                raw = chunk
            for event in framer.feed(raw):
                yield frame_bare_json_error(event.decode("utf-8", errors="replace"))
        tail = framer.finish()
        if tail is not None:
            yield frame_bare_json_error(tail.decode("utf-8", errors="replace"))
    finally:
        try:
            if iterator is not None:
                await _aclose_stream(iterator)
        finally:
            if iterator is not stream:
                await _aclose_stream(stream)


async def _replace_rate_limit_events(
    stream: AsyncIterator[str],
    rate_limit_event: Callable[[dict[str, JsonValue]], Awaitable[dict[str, JsonValue] | None]],
) -> AsyncIterator[str]:
    """Swap each upstream ``codex.rate_limits`` event for the pool's, or withhold it."""

    try:
        async for event_block in stream:
            if EVENT_MARKER in event_block:
                payload = _parse_sse_payload(event_block)
                if payload is not None and payload.get("type") == RATE_LIMIT_EVENT_TYPE:
                    pool_event = await rate_limit_event(payload)
                    if pool_event is not None:
                        yield format_sse_event(pool_event)
                    continue
            yield event_block
    finally:
        await _close_responses_stream_best_effort(stream, action="rate limit relay")


async def _withhold_source_rate_limit_event(_payload: dict[str, JsonValue]) -> dict[str, JsonValue] | None:
    """Model sources report pool usage through response headers, never upstream events."""

    return None


async def _source_errors_as_failures(stream: AsyncIterator[str]) -> AsyncIterator[str]:
    """Give native Codex a source's stream error as ``response.failed``.

    The Codex client ignores a stream ``error`` event whose code it does not recognize and skips a typeless
    one, so over WebSocket the turn would wait for its idle timeout without ever showing the reason.
    """
    try:
        async for event_block in stream:
            if '"error"' in event_block:
                payload = _parse_sse_payload(event_block)
                if payload is not None and classify_event_type(payload) == "error":
                    yield format_sse_event(_public_response_failed_payload_from_error(payload))
                    continue
            yield event_block
    finally:
        await _close_responses_stream_best_effort(stream, action="source error projection")


def _source_keepalive_frame(*, enforce_openai_sdk_contract: bool, native_codex_heartbeat: bool) -> str:
    """Native Codex clients get the typed ``codex.keepalive`` event (their idle timer ignores SSE comments)."""

    if native_codex_heartbeat or not enforce_openai_sdk_contract:
        return CODEX_KEEPALIVE_FRAME
    return SSE_KEEPALIVE_FRAME


async def _wrap_source_responses_public_stream(
    stream: AsyncIterable[bytes | str | memoryview[int]],
    *,
    request_model: str | None = None,
    enforce_openai_sdk_contract: bool = True,
    native_codex_heartbeat: bool = False,
    preserve_native_failure_lifecycle: bool = False,
) -> AsyncIterator[str]:
    """Normalize and keep source-routed Responses SSE proxy-timeout friendly.

    Account-backed ``_stream_responses`` already reassembles, normalizes, and
    injects keepalives. Source-routed Responses previously forwarded raw
    upstream byte chunks and could idle out through front-door proxies.

    Transport-aware: public OpenAI SDK clients get contract enforcement and
    comment keepalives; native Codex clients keep ``codex.*`` events and
    ``codex.keepalive`` framing like the subscription path.
    """
    keepalive_frame = _source_keepalive_frame(
        enforce_openai_sdk_contract=enforce_openai_sdk_contract,
        native_codex_heartbeat=native_codex_heartbeat,
    )
    use_codex_keepalive = keepalive_frame == CODEX_KEEPALIVE_FRAME
    settings = with_dashboard_overrides(get_settings())
    event_blocks = _iter_source_sse_event_blocks(stream)
    source_events = _replace_rate_limit_events(event_blocks, _withhold_source_rate_limit_event)
    if not enforce_openai_sdk_contract:
        source_events = _source_errors_as_failures(source_events)
    normalized = _normalize_public_responses_stream(
        source_events,
        request_model=request_model,
        enforce_openai_sdk_contract=enforce_openai_sdk_contract,
        forward_unparseable_data=True,
        preserve_native_failure_lifecycle=preserve_native_failure_lifecycle,
    )
    keepalive_stream = (
        normalized
        if preserve_native_failure_lifecycle
        else inject_sse_keepalives(
            normalized,
            settings.sse_keepalive_interval_seconds,
            keepalive_frame=keepalive_frame,
            on_keepalive=lambda: _record_stream_keepalive("responses_source"),
        )
    )
    outbound: AsyncIterator[str] = keepalive_stream
    if use_codex_keepalive and not preserve_native_failure_lifecycle:
        outbound = _prepend_initial_sse_heartbeat(
            keepalive_stream,
            keepalive_frame,
            request_id=get_request_id(),
            route_family="responses_source",
        )
    try:
        async for chunk in outbound:
            yield chunk
    finally:
        # Deterministic cascade: outer stream first, then any layers it may not
        # have closed when the client disconnects mid-flight.
        try:
            await _aclose_stream(outbound)
        finally:
            if outbound is not keepalive_stream:
                try:
                    await _aclose_stream(keepalive_stream)
                finally:
                    try:
                        await _aclose_stream(normalized)
                    finally:
                        try:
                            await _aclose_stream(event_blocks)
                        finally:
                            # ``aclose()`` on a never-started async generator
                            # skips its ``finally`` blocks, so the eagerly
                            # opened source body must be closed directly when
                            # teardown happens before iteration starts (e.g. a
                            # native client disconnecting right after the
                            # initial heartbeat).
                            await _aclose_stream(stream)
            else:
                try:
                    await _aclose_stream(normalized)
                finally:
                    try:
                        await _aclose_stream(event_blocks)
                    finally:
                        await _aclose_stream(stream)


async def _source_chat_stream_with_settlement(
    stream: AsyncIterator[_SourceStreamChunkT],
    *,
    usage_holder: SourceUsageHolder,
    upstream_status_code: int,
    request: Request,
    source: ModelSource,
    api_key: ApiKeyData | None,
    model: str,
    reservation: ApiKeyUsageReservationData | None,
    owner: SourceChatStreamOwner | None = None,
) -> AsyncIterator[_SourceStreamChunkT]:
    if owner is not None:
        # From here on this generator owns the outcome (reservation and row)
        # through its own except/finally paths; the owner's transport finalizer
        # only steps in for a body that never started.
        owner.body_started = True
    status = "success"
    error_code: str | None = None
    error_message: str | None = None
    terminal_disconnect: BaseException | None = None
    row_upstream_status_code: int | None = None
    chunk_relayed = False
    try:
        try:
            async for chunk in stream:
                chunk_relayed = True
                yield chunk
        except (asyncio.CancelledError, GeneratorExit) as exc:
            # A protocol terminal can be forwarded before the source's SSE
            # trailer or transport EOF. Clients are allowed to close as soon
            # as they receive that terminal; settle it like natural completion
            # instead of misclassifying the request as a mid-stream cancel.
            successful_terminal_seen = usage_holder.successful_terminal_seen
            if not successful_terminal_seen:
                status = "cancelled"
                error_code = "client_disconnected"
                error_message = "client disconnected before stream completed"
            close_exc: BaseException | None = None
            try:
                await _await_cleanup_deferring_cancellation(_aclose_stream(stream))
            except BaseException as stream_close_exc:
                close_exc = stream_close_exc
            if not successful_terminal_seen:
                if reservation is not None:
                    await _release_reservation_deferring_cancellation(reservation)
                if close_exc is not None:
                    raise close_exc
                raise
            if close_exc is not None:
                logger.warning(
                    "Failed to close completed source stream after downstream disconnect source_id=%s model=%s",
                    source.id,
                    model,
                    exc_info=close_exc,
                )
            terminal_disconnect = exc
        except ModelSourceForwardingError as exc:
            status = "error"
            error_code = _source_error_code(exc.payload)
            error_message = _source_error_message(exc.payload)
            await _release_reservation(reservation)
            raise
        except Exception as exc:
            status = "error"
            error_code = "model_source_stream_error"
            error_message = exc.__class__.__name__
            await _release_reservation(reservation)
            raise

        settled, settlement_deferred_cancellation = await _await_result_deferring_cancellation(
            _settle_source_reservation(reservation, source=source, model=model, usage=usage_holder.usage)
        )
        if settlement_deferred_cancellation:
            status = "cancelled"
            error_code = "client_disconnected"
            error_message = "client disconnected during source usage settlement"
            raise asyncio.CancelledError
        if not settled:
            status = "error"
            error_code = "usage_settlement_failed"
            error_message = "source usage settlement failed"
        if usage_holder.usage is None and _reservation_requires_usage(reservation):
            status = "error"
            error_code = "usage_unavailable"
            error_message = "source stream missing usage"
            logger.warning(
                "source stream completed without usage for limited API key source_id=%s key_id=%s model=%s",
                source.id,
                api_key.id if api_key else None,
                model,
            )
        if terminal_disconnect is not None:
            raise terminal_disconnect
        if not chunk_relayed:
            # The source closed before its first chunk. The client already
            # holds the ``200``, so the body ended as the clean empty stream
            # ``main`` relayed (the reservation was released above with no
            # usage); the row keeps the open's verdict (decision 50).
            verdict = source_empty_stream_error(source, upstream_status_code)
            status = "error"
            error_code = _source_error_code(verdict.payload)
            error_message = _source_error_message(verdict.payload)
            row_upstream_status_code = verdict.upstream_status_code
    finally:
        await _await_cleanup_deferring_cancellation(
            _log_source_chat_completion(
                request,
                source=source,
                api_key=api_key,
                model=model,
                status=status,
                usage=usage_holder.usage,
                timings=usage_holder.timings,
                error_code=error_code,
                error_message=error_message,
                upstream_status_code=row_upstream_status_code,
            )
        )


async def _abandon_source_chat_stream_before_body(
    request: Request,
    *,
    source: ModelSource,
    api_key: ApiKeyData | None,
    model: str,
    reservation: ApiKeyUsageReservationData | None,
) -> None:
    """A chat stream body that never started: release the reservation and record the abandoned attempt.

    Runs from ``SourceChatStreamOwner.finalize_transport`` (which already
    defers cancellation and has closed the source transport) when the client
    left between the route returning and the response start, so the
    settlement generator that normally owns both steps never ran. The row is
    the same ``cancelled`` classification the Responses owner writes for this
    window (``client_disconnected_before_body``) and stays out of every
    error-rate numerator (#1552).
    """

    release_exc: Exception | None = None
    if reservation is not None:
        try:
            await _release_reservation(reservation)
        except Exception as exc:
            release_exc = exc
    await _log_source_chat_completion(
        request,
        source=source,
        api_key=api_key,
        model=model,
        status="cancelled",
        error_code=ABANDON_CLIENT_DISCONNECTED_BEFORE_BODY,
        error_message="client disconnected before the source stream body started",
    )
    if release_exc is not None:
        logger.warning(
            "Failed to release source stream reservation after client disconnect before body source_id=%s model=%s",
            source.id,
            model,
            exc_info=release_exc,
        )


async def _stream_responses(
    request: Request,
    payload: ResponsesRequest,
    context: ProxyContext,
    api_key: ApiKeyData | None,
    *,
    codex_session_affinity: bool = False,
    openai_cache_affinity: bool = False,
    suppress_text_done_events: bool = False,
    prefer_http_bridge: bool = False,
    skip_limit_enforcement: bool = False,
    api_key_reservation_override: ApiKeyUsageReservationData | None = None,
    include_rate_limit_headers: bool = True,
    forwarded_request: bool = False,
    forwarded_original_request_unanchored: bool = False,
    forwarded_legacy_signature: bool = False,
    forwarded_headers: Mapping[str, str] | None = None,
    forwarded_downstream_turn_state: str | None = None,
    forwarded_downstream_turn_state_synthesized: bool = False,
    forwarded_affinity_kind: str | None = None,
    forwarded_affinity_key: str | None = None,
    forwarded_file_owner_account_id: str | None = None,
    forwarded_client_ip: str | None = None,
    enforce_openai_sdk_contract: bool = True,
    native_codex_heartbeat: bool = False,
    api_key_policy_already_applied: bool = False,
    prohibit_fast_mode: bool = False,
) -> Response:
    # Owner-forwarded payloads have already passed API-key enforcement,
    # account-catalog fallback, reservation, and signing on the origin
    # instance. Re-validate the key's other policy here, but retain the
    # signed effective tier: an owner with an older/staler model snapshot must
    # not re-add a tier that the origin authoritatively removed.
    forwarded_effective_service_tier = payload.service_tier if forwarded_request else None
    service_tier_was_enforced = False
    if not forwarded_request and not api_key_policy_already_applied:
        _, service_tier_was_enforced, _, _ = await _apply_api_key_enforcement_with_fast_mode_policy(
            request, payload, api_key, prohibit_fast_mode=prohibit_fast_mode
        )
    if forwarded_request:
        payload.service_tier = forwarded_effective_service_tier
    else:
        apply_enforced_service_tier_model_fallback(
            payload,
            service_tier_was_enforced=service_tier_was_enforced,
        )
    apply_prohibit_fast_mode(payload, prohibit_fast_mode=prohibit_fast_mode)
    redirect = get_request_model_redirect()
    validate_model_access(api_key, redirect.requested_model if redirect else payload.model)
    admission_denial = await _opportunistic_admission_denial(request, context, api_key, model=payload.model)
    if admission_denial is not None:
        return admission_denial
    owns_reservation = api_key_reservation_override is None
    reservation = (
        api_key_reservation_override
        if skip_limit_enforcement
        else await _enforce_request_limits(
            api_key,
            request_model=payload.model,
            request_service_tier=payload.service_tier,
            request_usage_budget=estimate_api_key_request_usage(payload),
        )
    )
    reservation_cleanup = _ResponsesReservationCleanup(
        owns_reservation=owns_reservation,
        reservation=reservation,
        scheduler=_responses_cleanup_scheduler(context.service),
        request_id=ensure_request_id(),
    )
    responses_service_cleanup_ready_event = asyncio.Event()
    responses_owner_forward_dispatched_event = asyncio.Event()
    responses_owner_forward_rejected_event = asyncio.Event()

    rate_limit_headers = (
        await _rate_limit_headers_with_reservation_cleanup(
            context,
            api_key,
            reservation if owns_reservation else None,
            reservation_cleanup=reservation_cleanup if owns_reservation else None,
        )
        if include_rate_limit_headers
        else {}
    )
    effective_headers = forwarded_headers or request.headers
    preserve_native_failure_lifecycle = not enforce_openai_sdk_contract and _is_native_codex_request(effective_headers)
    bridge_active = await _http_bridge_active_for_request(
        payload,
        effective_headers,
        api_key,
        preferred=prefer_http_bridge,
        policy_already_applied=forwarded_request,
    )
    client_ip = forwarded_client_ip if forwarded_request else resolve_request_client_host(request)
    downstream_turn_state = (
        forwarded_downstream_turn_state
        if bridge_active and forwarded_downstream_turn_state is not None
        else proxy_affinity_module.ensure_http_downstream_turn_state(effective_headers)
        if bridge_active
        else None
    )
    # Forwarded requests carry signed provenance; origin requests leave the
    # flag unset so the bridge classifies a client-echoed turn-state from the
    # recorded alias instead of from header presence alone.
    downstream_turn_state_synthesized: bool | None = (
        forwarded_downstream_turn_state_synthesized if forwarded_request and downstream_turn_state is not None else None
    )
    turn_state_headers = (
        proxy_affinity_module.build_downstream_turn_state_response_headers(downstream_turn_state)
        if downstream_turn_state is not None
        else {}
    )
    turn_scheduler = scheduler_for(context.service)
    turn_clock = clock_for(context.service)
    capacity_wait_event = asyncio.Event()
    capacity_ready_event = _CapacityStartupReadyEvent(clock=turn_clock)
    payload.stream = True
    selector_refusal_headers: dict[str, str] = {}
    selector_proof_allowed = not bridge_active and not forwarded_request

    def build_response_stream() -> AsyncIterator[str]:
        if prefer_http_bridge:
            return context.service.stream_http_responses(
                payload,
                effective_headers,
                codex_session_affinity=codex_session_affinity,
                propagate_http_errors=True,
                openai_cache_affinity=openai_cache_affinity,
                api_key=api_key,
                api_key_reservation=reservation,
                suppress_text_done_events=suppress_text_done_events,
                downstream_turn_state=downstream_turn_state,
                downstream_turn_state_synthesized=downstream_turn_state_synthesized,
                forwarded_request=forwarded_request,
                forwarded_original_request_unanchored=forwarded_original_request_unanchored,
                forwarded_legacy_signature=forwarded_legacy_signature,
                forwarded_affinity_kind=forwarded_affinity_kind,
                forwarded_affinity_key=forwarded_affinity_key,
                forwarded_file_owner_account_id=forwarded_file_owner_account_id,
                client_ip=client_ip,
                enforce_openai_sdk_contract=enforce_openai_sdk_contract,
                http_bridge_active=bridge_active,
                capacity_startup_wait_event=capacity_wait_event,
                capacity_startup_ready_event=capacity_ready_event,
            )
        return context.service.stream_responses(
            payload,
            request.headers,
            codex_session_affinity=codex_session_affinity,
            propagate_http_errors=True,
            openai_cache_affinity=openai_cache_affinity,
            api_key=api_key,
            api_key_reservation=reservation,
            suppress_text_done_events=suppress_text_done_events,
            client_ip=client_ip,
            enforce_openai_sdk_contract=enforce_openai_sdk_contract,
        )

    probed_source = build_response_stream()
    startup_handoff_tasks: list[asyncio.Task[str]] = []
    capacity_wait_token = _bind_propagated_capacity_startup_wait(capacity_wait_event)
    capacity_ready_token = _bind_propagated_capacity_startup_ready(capacity_ready_event)
    responses_owner_forward_dispatched_token = _bind_propagated_responses_owner_forward_dispatched(
        responses_owner_forward_dispatched_event
    )
    responses_owner_forward_rejected_token = _bind_propagated_responses_owner_forward_rejected(
        responses_owner_forward_rejected_event
    )
    responses_cleanup_ready_token = _bind_propagated_responses_service_cleanup_ready(
        responses_service_cleanup_ready_event
    )
    try:
        try:
            stream, startup_error = await _probe_stream_startup_error(
                probed_source,
                convert_event_errors=bridge_active and enforce_openai_sdk_contract,
                selector_refusal_headers=selector_refusal_headers if selector_proof_allowed else None,
                timeout_seconds=(
                    _HTTP_BRIDGE_STARTUP_ERROR_PROBE_SECONDS
                    if prefer_http_bridge
                    else _STREAM_STARTUP_ERROR_PROBE_SECONDS
                ),
                capacity_wait_event=capacity_wait_event,
                capacity_ready_event=capacity_ready_event,
                handoff_task_sink=startup_handoff_tasks,
                service_cleanup_ready_event=(
                    responses_service_cleanup_ready_event if forwarded_request and reservation is not None else None
                ),
                scheduler=turn_scheduler,
                clock=turn_clock,
            )
        finally:
            _reset_propagated_responses_service_cleanup_ready(responses_cleanup_ready_token)
            _reset_propagated_responses_owner_forward_rejected(responses_owner_forward_rejected_token)
            _reset_propagated_responses_owner_forward_dispatched(responses_owner_forward_dispatched_token)
            _reset_propagated_capacity_startup_ready(capacity_ready_token)
            _reset_propagated_capacity_startup_wait(capacity_wait_token)
    except BaseException:
        if _responses_origin_may_release_reservation(
            service_cleanup_ready_event=responses_service_cleanup_ready_event,
            owner_forward_dispatched_event=responses_owner_forward_dispatched_event,
            owner_forward_rejected_event=responses_owner_forward_rejected_event,
        ):
            await reservation_cleanup.release(action="responses startup")
        raise
    if selector_proof_allowed and isinstance(startup_error, ProxyResponseError):
        selector_refusal_headers.update(unattempted_selector_headers(startup_error))
    if startup_error is not None:
        startup_error_code = (
            _startup_error_details(startup_error)[0] if isinstance(startup_error, ProxyResponseError) else None
        )
        native_transport_startup_failure = (
            preserve_native_failure_lifecycle
            and isinstance(startup_error, ProxyResponseError)
            and startup_error_code
            in {"stream_incomplete", "stream_idle_timeout", "upstream_request_timeout", "upstream_unavailable"}
            # A refusal the proxy raised itself before any upstream frame left
            # the process is not a transport failure, so it keeps the ordinary
            # error response instead of being replayed into the committed body
            # as a terminated stream (issue #2364).
            and not startup_error.local_pre_dispatch_refusal
        )
        if native_transport_startup_failure:
            assert isinstance(startup_error, ProxyResponseError)

            # Native Codex clients own the transport failure lifecycle: replay
            # the startup error inside the stream so the terminal event shape
            # matches a failure observed after the probe.
            async def _raise_startup_error() -> AsyncIterator[str]:
                raise startup_error
                yield ""  # pragma: no cover

            stream = _raise_startup_error()
        else:
            if _responses_origin_may_release_reservation(
                service_cleanup_ready_event=responses_service_cleanup_ready_event,
                owner_forward_dispatched_event=responses_owner_forward_dispatched_event,
                owner_forward_rejected_event=responses_owner_forward_rejected_event,
            ):
                await reservation_cleanup.release(action="responses startup error")
            return _stream_startup_error_response(
                request,
                startup_error,
                headers={
                    **rate_limit_headers,
                    **_owner_forward_local_refusal_headers(startup_error, forwarded_request=forwarded_request),
                    **selector_refusal_headers,
                },
            )
    framed_owner_relay = (
        forwarded_request
        and preserve_native_failure_lifecycle
        and request.headers.get("accept") == HTTP_BRIDGE_FRAMED_SSE_MEDIA_TYPE
    )
    stream = _normalize_public_responses_stream(
        _replace_rate_limit_events(
            _stream_response_error_events(
                stream,
                owns_reservation=owns_reservation,
                reservation=reservation,
                reservation_cleanup=reservation_cleanup,
                responses_service_cleanup_ready_event=responses_service_cleanup_ready_event,
                responses_owner_forward_dispatched_event=responses_owner_forward_dispatched_event,
                responses_owner_forward_rejected_event=responses_owner_forward_rejected_event,
                preserve_native_failure_lifecycle=preserve_native_failure_lifecycle,
            ),
            lambda event: context.service.openai_rate_limit_event(event, api_key),
        ),
        request_model=payload.model,
        enforce_openai_sdk_contract=enforce_openai_sdk_contract,
        preserve_native_failure_lifecycle=preserve_native_failure_lifecycle,
        allow_confirmed_transport_give_up=not forwarded_request or framed_owner_relay,
    )
    service_stream = stream
    use_codex_keepalive = native_codex_heartbeat or not enforce_openai_sdk_contract
    keepalive_frame = CODEX_KEEPALIVE_FRAME if use_codex_keepalive else SSE_KEEPALIVE_FRAME
    if use_codex_keepalive and not preserve_native_failure_lifecycle:
        stream = _prepend_initial_sse_heartbeat(
            stream,
            keepalive_frame,
            request_id=get_request_id(),
            route_family="responses",
        )
    if not preserve_native_failure_lifecycle:
        stream = inject_sse_keepalives(
            stream,
            with_dashboard_overrides(get_settings()).sse_keepalive_interval_seconds,
            keepalive_frame=keepalive_frame,
            on_keepalive=lambda: _record_stream_keepalive("responses"),
        )
    media_type = "text/event-stream"
    body = stream
    if framed_owner_relay:
        media_type = HTTP_BRIDGE_FRAMED_SSE_MEDIA_TYPE
        body = (encode_owner_relay_frame(block) async for block in stream)
    # Close the body wrappers before the source so any keepalive pull settles
    # first. The probe can start the source before the normalizer ever runs.
    startup_handoff = _guard_responses_startup_handoff(
        startup_task=startup_handoff_tasks[0] if startup_handoff_tasks else None,
        streams_to_close=(probed_source, service_stream, stream, body),
        reservation_cleanup=reservation_cleanup,
        responses_service_cleanup_ready_event=responses_service_cleanup_ready_event,
        responses_owner_forward_dispatched_event=responses_owner_forward_dispatched_event,
        responses_owner_forward_rejected_event=responses_owner_forward_rejected_event,
    )
    return DeliveryTracedStreamingResponse(
        body,
        surface="responses",
        body_context=startup_handoff,
        media_type=media_type,
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            **turn_state_headers,
            **rate_limit_headers,
            **selector_refusal_headers,
        },
    )


def _strip_internal_bridge_headers(headers: Mapping[str, str]) -> dict[str, str]:
    return {key: value for key, value in headers.items() if not key.lower().startswith("x-codex-bridge-")}


def _owner_forward_local_refusal_headers(
    error: ProxyResponseError | OpenAIErrorEnvelopeModel,
    *,
    forwarded_request: bool,
) -> dict[str, str]:
    """Mark an owner instance's error response as a local pre-dispatch refusal.

    The origin instance rebuilds the error from the status and the body, and
    the body cannot express the difference between a refusal the owner raised
    before any upstream frame was sent and a transport failure it observed —
    both are `stream_incomplete`. Without this marker the origin's own native
    Codex transport-failure lifecycle aborts the committed body, which is
    issue #2364 one hop further out. Only forwarded requests carry it: the
    header belongs to the internal bridge contract, not to the public API.
    """

    if not forwarded_request or not isinstance(error, ProxyResponseError):
        return {}
    if not error.local_pre_dispatch_refusal:
        return {}
    return {HTTP_BRIDGE_LOCAL_PRE_DISPATCH_REFUSAL_HEADER: "1"}


async def _http_bridge_active_for_request(
    payload: ResponsesRequest,
    headers: Mapping[str, str],
    api_key: ApiKeyData | None,
    *,
    preferred: bool,
    policy_already_applied: bool = False,
) -> bool:
    base_settings = proxy_service_module.get_settings()
    if not preferred or not base_settings.http_responses_session_bridge_enabled:
        record_http_bridge_routing(stage="admission", reason="bridge_disabled" if preferred else "route_disabled")
        return False
    if policy_already_applied:
        # The origin already made the authoritative policy decision before
        # forwarding to this bridge owner.
        return True
    dashboard_settings = await proxy_service_module.get_settings_cache().get()
    return proxy_service_module._http_bridge_allowed_by_transport_policy(
        payload,
        headers,
        api_key=api_key,
        dashboard_settings=dashboard_settings,
        base_settings=base_settings,
    )


def _source_checkpoint_resolver(
    request: Request, api_key: ApiKeyData | None, context: ProxyContext | None
) -> CheckpointResolver:
    _, _, conversation_id = _request_log_client_fields(request.headers)

    async def conversation_model(scope: ApiKeyScope) -> str | None:
        if conversation_id is None:
            return None
        async with get_background_session() as session:
            return await RequestLogsRepository(session).latest_native_model_for_conversation(
                conversation_id, api_key_id=scope.api_key_id
            )

    async def generate(origin: NativeCheckpointOrigin, checkpoint: dict[str, JsonValue]) -> dict[str, JsonValue]:
        from app.core.openai.compaction import COMPACTION_PROMPT
        from app.core.utils.request_id import reset_request_id, set_request_id

        native_context = context if context is not None else get_proxy_context(request)
        # Mutable client affinity/continuation headers belong to the destination
        # turn, not this auxiliary native request. Native checkpoints are not
        # bound to their producing account, so ordinary selection routes it.
        native_request = Request(
            {**request.scope, "headers": [(b"content-type", b"application/json")]}, receive=request.receive
        )
        native_payload = ResponsesRequest.model_validate(
            {
                "model": origin.model,
                "input": [checkpoint, {"role": "user", "content": COMPACTION_PROMPT}],
                "instructions": "Prepare a faithful provider-switch handoff. Preserve exact constraints, decisions, "
                "important evidence and unresolved work. Omit transport details, redundant chatter and obsolete plans. "
                "Do not invent missing facts or execute tools.",
                "tools": [],
                "store": False,
                "stream": True,
                "truncation": "disabled",
                "max_output_tokens": 12000,
            }
        )
        native_request_id = f"handoff_{uuid4().hex}"
        logger.info(
            "compaction_handoff_native_request request_id=%s native_request_id=%s", get_request_id(), native_request_id
        )
        token = set_request_id(native_request_id)
        operation_token = set_request_operation(RequestOperation.CHECKPOINT_HANDOFF)
        model_redirect_token = set_request_model_redirect(None)
        try:
            try:
                result = await scheduler_for(native_context.service).wait_for(
                    _collect_responses(
                        native_request,
                        native_payload,
                        native_context,
                        api_key,
                        api_key_policy_already_applied=True,
                        request_log_conversation_id=conversation_id,
                    ),
                    timeout=HANDOFF_TIMEOUT_SECONDS,
                )
            except TimeoutError as exc:
                raise ProxyResponseError(
                    504,
                    openai_error(
                        "compaction_handoff_timeout",
                        "The native provider did not complete checkpoint handoff in time.",
                    ),
                ) from exc
            body = json.loads(bytes(result.body))
            if result.status_code != 200:
                raise ProxyResponseError(result.status_code, body)
            if not isinstance(body, dict):
                raise ProxyResponseError(
                    502, openai_error("compaction_handoff_invalid", "Invalid native handoff response.")
                )
            return body
        finally:
            reset_request_model_redirect(model_redirect_token)
            reset_request_operation(operation_token)
            reset_request_id(token)

    return CheckpointHandoff(api_key, generate, conversation_model).resolve


async def _collect_responses(
    request: Request,
    payload: ResponsesRequest,
    context: ProxyContext,
    api_key: ApiKeyData | None,
    *,
    codex_session_affinity: bool = False,
    openai_cache_affinity: bool = False,
    suppress_text_done_events: bool = False,
    prefer_http_bridge: bool = False,
    api_key_policy_already_applied: bool = False,
    preserve_upstream_stream_mode: bool = False,
    prohibit_fast_mode: bool = False,
    request_log_conversation_id: str | None = None,
) -> Response:
    service_tier_was_enforced = False
    if not api_key_policy_already_applied:
        # The replaced effort is discarded: this path uses subscription
        # accounts, so the backend-hang rewrite must stick.
        _, service_tier_was_enforced, _, _ = await _apply_api_key_enforcement_with_fast_mode_policy(
            request,
            payload,
            api_key,
            prohibit_fast_mode=prohibit_fast_mode,
        )
    apply_enforced_service_tier_model_fallback(
        payload,
        service_tier_was_enforced=service_tier_was_enforced,
    )
    redirect = get_request_model_redirect()
    validate_model_access(api_key, redirect.requested_model if redirect else payload.model)
    admission_denial = await _opportunistic_admission_denial(request, context, api_key, model=payload.model)
    if admission_denial is not None:
        return admission_denial
    reservation = await _enforce_request_limits(
        api_key,
        request_model=payload.model,
        request_service_tier=payload.service_tier,
        request_usage_budget=estimate_api_key_request_usage(payload),
    )
    reservation_cleanup = _ResponsesReservationCleanup(
        owns_reservation=True,
        reservation=reservation,
        scheduler=_responses_cleanup_scheduler(context.service),
        request_id=ensure_request_id(),
    )
    responses_service_cleanup_ready_event = asyncio.Event()
    responses_owner_forward_dispatched_event = asyncio.Event()
    responses_owner_forward_rejected_event = asyncio.Event()

    rate_limit_headers = await _rate_limit_headers_with_reservation_cleanup(
        context,
        api_key,
        reservation,
        reservation_cleanup=reservation_cleanup,
    )
    bridge_active = await _http_bridge_active_for_request(
        payload,
        request.headers,
        api_key,
        preferred=prefer_http_bridge,
    )
    downstream_turn_state = (
        proxy_affinity_module.ensure_http_downstream_turn_state(request.headers) if bridge_active else None
    )
    client_ip = resolve_request_client_host(request)
    turn_state_headers = (
        proxy_affinity_module.build_downstream_turn_state_response_headers(downstream_turn_state)
        if downstream_turn_state is not None
        else {}
    )
    upstream_stream_false = preserve_upstream_stream_mode and payload.stream is False
    if not preserve_upstream_stream_mode:
        payload.stream = True
    if prefer_http_bridge:
        stream = context.service.stream_http_responses(
            payload,
            request.headers,
            codex_session_affinity=codex_session_affinity,
            propagate_http_errors=True,
            openai_cache_affinity=openai_cache_affinity,
            api_key=api_key,
            api_key_reservation=reservation,
            suppress_text_done_events=suppress_text_done_events,
            downstream_turn_state=downstream_turn_state,
            client_ip=client_ip,
            http_bridge_active=bridge_active,
        )
    else:
        stream = context.service.stream_responses(
            payload,
            request.headers,
            codex_session_affinity=codex_session_affinity,
            propagate_http_errors=True,
            openai_cache_affinity=openai_cache_affinity,
            api_key=api_key,
            api_key_reservation=reservation,
            suppress_text_done_events=suppress_text_done_events,
            client_ip=client_ip,
            request_log_conversation_id=request_log_conversation_id,
        )
    captured_turn_state_headers: dict[str, str] = {}
    selector_refusal_headers: dict[str, str] = {}
    responses_owner_forward_dispatched_token = _bind_propagated_responses_owner_forward_dispatched(
        responses_owner_forward_dispatched_event
    )
    responses_owner_forward_rejected_token = _bind_propagated_responses_owner_forward_rejected(
        responses_owner_forward_rejected_event
    )
    responses_cleanup_ready_token = _bind_propagated_responses_service_cleanup_ready(
        responses_service_cleanup_ready_event
    )
    try:
        response_payload = await _collect_responses_payload(
            stream,
            captured_turn_state_headers=captured_turn_state_headers,
            captured_selector_refusal_headers=selector_refusal_headers if not bridge_active else None,
            upstream_stream_false=upstream_stream_false,
        )
    except asyncio.CancelledError:
        if _responses_origin_may_release_reservation(
            service_cleanup_ready_event=responses_service_cleanup_ready_event,
            owner_forward_dispatched_event=responses_owner_forward_dispatched_event,
            owner_forward_rejected_event=responses_owner_forward_rejected_event,
        ):
            await reservation_cleanup.release(action="responses collection cancellation")
        raise
    except ProxyResponseError as exc:
        if not bridge_active:
            selector_refusal_headers.update(unattempted_selector_headers(exc))
        if _responses_origin_may_release_reservation(
            service_cleanup_ready_event=responses_service_cleanup_ready_event,
            owner_forward_dispatched_event=responses_owner_forward_dispatched_event,
            owner_forward_rejected_event=responses_owner_forward_rejected_event,
        ):
            await reservation_cleanup.release(action="responses collection error")
        error = _parse_error_envelope(exc.payload)
        status_code, error = _mask_previous_response_not_found_error(
            error,
            default_status=exc.status_code,
        )
        return _logged_error_json_response(
            request,
            status_code,
            error.model_dump(mode="json", exclude_none=True),
            headers={**captured_turn_state_headers, **rate_limit_headers, **selector_refusal_headers},
        )
    except BaseException:
        if _responses_origin_may_release_reservation(
            service_cleanup_ready_event=responses_service_cleanup_ready_event,
            owner_forward_dispatched_event=responses_owner_forward_dispatched_event,
            owner_forward_rejected_event=responses_owner_forward_rejected_event,
        ):
            await reservation_cleanup.release(action="responses collection")
        raise
    finally:
        _reset_propagated_responses_service_cleanup_ready(responses_cleanup_ready_token)
        _reset_propagated_responses_owner_forward_rejected(responses_owner_forward_rejected_token)
        _reset_propagated_responses_owner_forward_dispatched(responses_owner_forward_dispatched_token)
    if isinstance(response_payload, OpenAIResponsePayload):
        if response_payload.status == "failed":
            error_payload = _error_envelope_from_response(response_payload.error)
            status_code, error_payload = _mask_previous_response_not_found_error(error_payload)
            return _logged_error_json_response(
                request,
                status_code,
                error_payload.model_dump(mode="json", exclude_none=True),
                headers={
                    **turn_state_headers,
                    **captured_turn_state_headers,
                    **rate_limit_headers,
                    **selector_refusal_headers,
                },
            )
        return JSONResponse(
            content=response_payload.model_dump(mode="json", exclude_none=True),
            headers={
                **turn_state_headers,
                **captured_turn_state_headers,
                **rate_limit_headers,
                **selector_refusal_headers,
            },
        )
    status_code, response_payload = _mask_previous_response_not_found_error(response_payload)
    return _logged_error_json_response(
        request,
        status_code,
        response_payload.model_dump(mode="json", exclude_none=True),
        headers={**turn_state_headers, **captured_turn_state_headers, **rate_limit_headers, **selector_refusal_headers},
    )


@router.post(
    "/responses/compact",
    response_model=CompactResponseResult,
)
async def responses_compact(
    request: Request,
    payload: ResponsesCompactRequest = Body(...),
    _raw_trigger_validation: None = Depends(_capture_raw_compaction_trigger_error),
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    capability_transport_denial = await _required_capability_http_transport_denial(request, api_key, payload=payload)
    if capability_transport_denial is not None:
        return capability_transport_denial
    raw_trigger_error = _raw_compaction_trigger_error(request)
    if raw_trigger_error is not None:
        return _logged_error_json_response(request, 400, openai_client_payload_error(raw_trigger_error))
    return await _compact_responses(
        request,
        payload,
        context,
        api_key,
        codex_session_affinity=True,
        openai_cache_affinity=True,
        prohibit_fast_mode=await _prohibit_fast_mode_enabled(),
    )


@v1_router.post(
    "/responses/compact",
    response_model=CompactResponseResult,
)
async def v1_responses_compact(
    request: Request,
    payload: V1ResponsesCompactRequest = Body(...),
    _raw_trigger_validation: None = Depends(_capture_raw_v1_compaction_trigger_error),
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Security(validate_proxy_api_key),
) -> Response:
    capability_transport_denial = await _required_capability_http_transport_denial(request, api_key, payload=payload)
    if capability_transport_denial is not None:
        return capability_transport_denial
    raw_trigger_error = _raw_compaction_trigger_error(request)
    if raw_trigger_error is not None:
        return _logged_error_json_response(request, 400, openai_client_payload_error(raw_trigger_error))
    try:
        compact_payload = payload.to_compact_request()
    except ClientPayloadError as exc:
        error = openai_client_payload_error(exc)
        return _logged_error_json_response(request, 400, error)
    except ValidationError as exc:
        error = openai_validation_error(exc)
        return _logged_error_json_response(request, 400, error)
    return await _compact_responses(
        request,
        compact_payload,
        context,
        api_key,
        codex_session_affinity=False,
        openai_cache_affinity=True,
        prohibit_fast_mode=await _prohibit_fast_mode_enabled(),
    )


async def _compact_model_source(
    request: Request,
    payload: ResponsesCompactRequest,
    context: ProxyContext,
    api_key: ApiKeyData | None,
    raw_model: str | None,
) -> ModelSource | None:
    if _source_probe_is_guaranteed_miss(api_key, payload.model, raw_model=raw_model):
        return None
    # Match ordinary Responses. Inspect the original history before any native
    # compaction trimming, even when the file's pin has expired.
    if extract_input_file_ids(payload.input):
        return None
    selection = await select_responses_model_source(
        payload.model,
        api_key,
        raw_model=raw_model,
        require_streaming=True,
        reasoning_effort=payload.routing_reasoning_effort,
    )
    if selection is None:
        disabled = await select_responses_model_source(
            payload.model,
            api_key,
            raw_model=raw_model,
            require_streaming=True,
            only_disabled=True,
        )
        if disabled is None:
            return None
    elif selection[0].kind in _STATELESS_ADAPTER_KINDS:
        # The explicit provider switch materializes portable history in
        # _source_compaction_response before any provider dispatch.
        return selection[0]

    # The native compact service reconciles all pins and conflicts. Even a
    # disabled generic source must yield to a registered subscription owner.
    previous_id = getattr(payload, "previous_response_id", None)
    if isinstance(previous_id, str) and previous_id.strip():
        owner = await context.service._resolve_websocket_previous_response_owner(
            previous_response_id=previous_id.strip(),
            api_key=api_key,
            session_id=proxy_affinity_module._owner_lookup_session_id_from_headers(request.headers),
            surface="compact_source_route",
        )
        if owner is not None:
            return None
    turn_state = proxy_affinity_module._sticky_key_from_turn_state_header(request.headers)
    if turn_state is not None:
        owner = await context.service._resolve_compact_turn_state_owner(
            turn_state=turn_state,
            api_key=api_key,
            fail_on_missing=not proxy_affinity_module._is_synthesized_turn_state(turn_state),
        )
        if owner is not None:
            return None
    if selection is None:
        raise ProxyResponseError(
            400,
            openai_error("model_source_disabled", "The model source is disabled.", error_type="invalid_request_error"),
        )
    return selection[0]


async def _compact_responses(
    request: Request,
    payload: ResponsesCompactRequest,
    context: ProxyContext,
    api_key: ApiKeyData | None,
    codex_session_affinity: bool = False,
    openai_cache_affinity: bool = False,
    prohibit_fast_mode: bool = False,
) -> Response:
    (
        _,
        tier_enforced,
        pre_normalization_effort,
        raw_source_model,
    ) = await _apply_api_key_enforcement_with_fast_mode_policy(
        request,
        payload,
        api_key,
        prohibit_fast_mode=prohibit_fast_mode,
    )
    apply_enforced_service_tier_model_fallback(
        payload,
        service_tier_was_enforced=tier_enforced,
    )
    try:
        source = await _compact_model_source(request, payload, context, api_key, raw_source_model)
    except ProxyResponseError as exc:
        return _logged_error_json_response(request, exc.status_code, exc.payload)
    if source is not None:
        return await _source_compaction_response(
            request,
            payload,
            source=source,
            api_key=api_key,
            rate_limit_headers={},
            pre_normalization_effort=pre_normalization_effort,
            context=context,
            keepalive_frame=None,
        )
    try:
        request_usage_budget = estimate_api_key_request_usage(payload)
    except ClientPayloadError as exc:
        error = openai_client_payload_error(exc)
        return _logged_error_json_response(request, 400, error)
    admission_denial = await _opportunistic_admission_denial(
        request,
        context,
        api_key,
        model=payload.model,
        lease_kind="response_create",
    )
    if admission_denial is not None:
        return admission_denial
    reservation = await _enforce_request_limits(
        api_key,
        request_model=payload.model,
        request_service_tier=_compact_request_service_tier(payload),
        request_usage_budget=request_usage_budget,
    )

    reservation_cleanup = _ResponsesReservationCleanup(
        owns_reservation=True,
        reservation=reservation,
        scheduler=_responses_cleanup_scheduler(context.service),
        request_id=ensure_request_id(),
    )
    responses_service_cleanup_ready_event = asyncio.Event()
    rate_limit_headers = await _rate_limit_headers_with_reservation_cleanup(
        context,
        api_key,
        reservation,
        reservation_cleanup=reservation_cleanup,
    )
    responses_cleanup_ready_token = _bind_propagated_responses_service_cleanup_ready(
        responses_service_cleanup_ready_event
    )
    try:
        result = await context.service.compact_responses(
            payload,
            request.headers,
            codex_session_affinity=codex_session_affinity,
            openai_cache_affinity=openai_cache_affinity,
            api_key=api_key,
            api_key_reservation=reservation,
            client_ip=resolve_request_client_host(request),
        )
    except NotImplementedError:
        error = OpenAIErrorEnvelopeModel(
            error=OpenAIError(
                message="responses/compact is not implemented",
                type="server_error",
                code="not_implemented",
            )
        )
        return _logged_error_json_response(
            request,
            501,
            error.model_dump(mode="json", exclude_none=True),
            headers=rate_limit_headers,
        )
    except ProxyResponseError as exc:
        error = _parse_error_envelope(exc.payload)
        status_code, error = _mask_previous_response_not_found_error(error, default_status=exc.status_code)
        return _logged_error_json_response(
            request,
            status_code,
            error.model_dump(mode="json", exclude_none=True),
            headers=rate_limit_headers,
        )
    finally:
        _reset_propagated_responses_service_cleanup_ready(responses_cleanup_ready_token)
        if _responses_origin_may_release_reservation(service_cleanup_ready_event=responses_service_cleanup_ready_event):
            await reservation_cleanup.release(action="compact response")
    result_payload = result.model_dump(mode="json", exclude_none=True)
    if codex_session_affinity:
        result_payload = _normalize_codex_remote_compaction_v2_result(result, result_payload)
    return JSONResponse(
        content=result_payload,
        headers=rate_limit_headers,
    )


def _normalize_codex_remote_compaction_v2_result(
    payload: CompactResponsePayload,
    result_payload: dict[str, JsonValue],
) -> dict[str, JsonValue]:
    compaction_item = _compact_response_output_item(payload)
    if compaction_item is None:
        return result_payload
    normalized = dict(result_payload)
    normalized["output"] = [compaction_item]
    return normalized


def _compact_response_output_item(payload: CompactResponsePayload) -> dict[str, JsonValue] | None:
    extra = payload.model_extra or {}
    output = getattr(payload, "output", None)
    if output is None:
        output = extra.get("output")
    if isinstance(output, list):
        for raw_item in output:
            item = _json_mapping_from_model_or_mapping(raw_item)
            if item is None:
                continue
            item_type = item.get("type")
            if isinstance(item_type, str) and item_type in {"compaction", "compaction_summary"}:
                normalized_item = _normalize_compaction_output_item(item)
                if normalized_item is not None:
                    return normalized_item
    summary = getattr(payload, "compaction_summary", None)
    if summary is None:
        summary = extra.get("compaction_summary")
    summary_mapping = _json_mapping_from_model_or_mapping(summary)
    if summary_mapping is not None:
        return _normalize_compaction_output_item(summary_mapping)
    return None


def _normalize_compaction_output_item(item: Mapping[str, JsonValue]) -> dict[str, JsonValue] | None:
    encrypted_content = item.get("encrypted_content")
    if not isinstance(encrypted_content, str):
        return None

    normalized: dict[str, JsonValue] = {
        "type": "compaction",
        "encrypted_content": encrypted_content,
    }
    item_id = normalize_compaction_item_id(item.get("id"))
    if item_id is not None:
        normalized["id"] = item_id
    status = item.get("status")
    if isinstance(status, str) and status.strip():
        normalized["status"] = status
    return normalized


def _json_mapping_from_model_or_mapping(value: object) -> Mapping[str, JsonValue] | None:
    if is_json_mapping(value):
        return value
    if hasattr(value, "model_dump"):
        dumped = cast(Any, value).model_dump(mode="json", exclude_none=True)
        if is_json_mapping(dumped):
            return dumped
    return None


async def _synthetic_compaction_response_stream(
    compact_item: Mapping[str, JsonValue],
    *,
    response_id: str,
    usage: object | None,
) -> AsyncIterator[str]:
    item = dict(compact_item)
    item.setdefault("status", "completed")
    completed_response: dict[str, JsonValue] = {
        "id": response_id,
        "object": "response",
        "status": "completed",
        "output": [item],
    }
    usage_mapping = _json_mapping_from_model_or_mapping(usage)
    if usage_mapping is not None:
        completed_response["usage"] = dict(usage_mapping)
    yield format_sse_event(
        {
            "type": "response.created",
            "sequence_number": 0,
            "response": {
                "id": response_id,
                "object": "response",
                "status": "in_progress",
                "output": [],
            },
        }
    )
    yield format_sse_event(
        {
            "type": "response.output_item.added",
            "sequence_number": 1,
            "output_index": 0,
            "item": {
                **item,
                "status": "in_progress",
            },
        }
    )
    yield format_sse_event(
        {
            "type": "response.output_item.done",
            "sequence_number": 2,
            "output_index": 0,
            "item": item,
        }
    )
    yield format_sse_event(
        {
            "type": "response.completed",
            "sequence_number": 3,
            "response": completed_response,
        }
    )
    yield "data: [DONE]\n\n"


async def _transcribe_request(
    *,
    request: Request,
    multipart: _ParsedTranscriptionMultipart,
    context: ProxyContext,
    api_key: ApiKeyData | None,
) -> JSONResponse:
    validate_model_access(api_key, _TRANSCRIPTION_MODEL)
    reservation = await _enforce_request_limits(
        api_key,
        request_model=_TRANSCRIPTION_MODEL,
        request_service_tier=None,
    )
    rate_limit_headers = await _rate_limit_headers_with_reservation_cleanup(context, api_key, reservation)
    cancellation_handled = False

    async def release_reservation() -> bool:
        async def attempt_release() -> BaseException | None:
            try:
                await _release_reservation(reservation)
            except BaseException as exc:
                return exc
            return None

        release_exc, cancellation_deferred = await _await_result_deferring_cancellation(attempt_release())
        if release_exc is not None:
            if not cancellation_deferred:
                raise release_exc
            logger.warning(
                "Failed to release subscription transcription reservation after request cancellation model=%s",
                _TRANSCRIPTION_MODEL,
                exc_info=release_exc,
            )
        return cancellation_deferred

    try:
        result = await context.service.transcribe(
            audio_bytes=multipart.audio_bytes,
            filename=multipart.filename,
            content_type=multipart.content_type,
            prompt=multipart.prompt,
            headers=request.headers,
            api_key=api_key,
        )
    except asyncio.CancelledError:
        cancellation_handled = True
        release_exc: BaseException | None = None
        if reservation is not None:
            try:
                await _release_reservation_deferring_cancellation(reservation)
            except BaseException as exc:
                release_exc = exc
        if release_exc is not None:
            logger.warning(
                "Failed to release subscription transcription reservation after request cancellation model=%s",
                _TRANSCRIPTION_MODEL,
                exc_info=release_exc,
            )
        raise
    except ProxyResponseError as exc:
        error = _parse_error_envelope(exc.payload)
        return _logged_error_json_response(
            request,
            exc.status_code,
            error.model_dump(mode="json", exclude_none=True),
            headers=rate_limit_headers,
        )
    finally:
        if not cancellation_handled and await release_reservation():
            raise asyncio.CancelledError
    return JSONResponse(content=result, headers=rate_limit_headers)


@usage_router.get("/api/codex/usage", response_model=RateLimitStatusPayload)
@usage_router.get("/api/codex/usage/", response_model=RateLimitStatusPayload, include_in_schema=False)
async def codex_usage(
    request: Request,
    context: ProxyContext = Depends(get_proxy_context),
    api_key: ApiKeyData | None = Depends(validate_codex_provider_usage_identity),
) -> RateLimitStatusPayload:
    payload = (
        await _build_codex_usage_payload_for_api_key(api_key)
        if api_key is not None
        else _attach_codex_usage_reset_credits(await context.service.get_rate_limit_payload(), request)
    )
    return RateLimitStatusPayload.from_data(payload)


@usage_router.post(
    "/api/codex/rate-limit-reset-credits/consume",
    response_model=ConsumeRateLimitResetCreditResponse,
)
@usage_router.post(
    "/api/codex/rate-limit-reset-credits/consume/",
    response_model=ConsumeRateLimitResetCreditResponse,
    include_in_schema=False,
)
async def codex_consume_rate_limit_reset_credit(
    request: Request,
    payload: ConsumeRateLimitResetCreditRequest = Body(...),
    api_key: ApiKeyData | None = Depends(validate_codex_provider_usage_identity),
    context: ProxyContext = Depends(get_proxy_context),
) -> ConsumeRateLimitResetCreditResponse | JSONResponse:
    capability_transport_denial = await _required_capability_http_transport_denial(request, api_key)
    if capability_transport_denial is not None:
        return capability_transport_denial
    if api_key is not None:
        raise ProxyAuthError("ChatGPT authentication required for usage limit reset credits")
    redeem_request_id = payload.redeem_request_id.strip()
    if not redeem_request_id:
        return _logged_error_json_response(
            request,
            400,
            openai_error(
                "invalid_request_error",
                "redeem_request_id must not be empty",
                error_type="invalid_request_error",
            ),
        )

    account_id = _request_state_str(request, "codex_usage_identity_account_id")
    baseline = await capture_reset_credit_baseline(BackgroundUsageRepository(), account_id) if account_id else ()
    started_at = clock_for(context.service).time()
    upstream_response = await _consume_rate_limit_reset_credit_for_request(
        request,
        redeem_request_id=redeem_request_id,
    )
    if account_id is not None:
        await get_rate_limit_reset_credits_store().invalidate(account_id)
    if upstream_response.code in {"reset", "already_redeemed"}:
        redemption = (
            ResetCreditRedemption(started_at=started_at, baseline_reset_at=baseline)
            if upstream_response.code == "reset" and upstream_response.windows_reset > 0
            else None
        )
        try:
            await _force_refresh_codex_usage_identity_account(request, redemption)
        except Exception:
            logger.warning("Codex credit redemption succeeded but usage refresh failed account_id=%s", account_id)
    return ConsumeRateLimitResetCreditResponse.model_validate(upstream_response.model_dump())


async def _consume_rate_limit_reset_credit_for_request(
    request: Request,
    *,
    redeem_request_id: str,
) -> UpstreamConsumeRateLimitResetCreditResponse:
    access_token = _request_state_str(request, "codex_usage_identity_access_token")
    chatgpt_account_id = _request_state_str(request, "codex_usage_identity_chatgpt_account_id")
    if access_token is None or chatgpt_account_id is None:
        raise ProxyAuthError("ChatGPT authentication required for usage limit reset credits")
    route = getattr(request.state, "codex_usage_identity_route", None)
    try:
        return await consume_rate_limit_reset_credit(
            access_token=access_token,
            account_id=chatgpt_account_id,
            redeem_request_id=redeem_request_id,
            route=route,
            allow_direct_egress=route is None,
        )
    except UsageFetchError as exc:
        if exc.status_code == 429:
            raise ProxyRateLimitError(exc.message) from exc
        if exc.status_code in (401, 403):
            raise ProxyAuthError("Invalid ChatGPT token or chatgpt-account-id") from exc
        raise ProxyUpstreamError("Unable to consume ChatGPT usage reset at this time") from exc


async def _force_refresh_codex_usage_identity_account(
    request: Request, redemption: ResetCreditRedemption | None
) -> None:
    account_id = _request_state_str(request, "codex_usage_identity_account_id")
    if account_id is None:
        return
    access_token = _request_state_str(request, "codex_usage_identity_access_token")
    async with get_background_session() as session:
        accounts_repo = AccountsRepository(session)
        account = await accounts_repo.get_by_id(account_id)
        if account is None:
            return
        updater = UsageUpdater(
            UsageRepository(session),
            accounts_repo,
            AdditionalUsageRepository(session),
        )
        usage_written = await updater.wake_and_refresh(
            account, access_token_override=access_token, reset_credit_redemption=redemption
        )
        if usage_written:
            get_account_selection_cache().invalidate()


def _request_state_str(request: Request, name: str) -> str | None:
    value = getattr(request.state, name, None)
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


async def _prepend_first(first: str | None, stream: AsyncIterator[str]) -> AsyncIterator[str]:
    try:
        if first is not None:
            yield first
        async for line in stream:
            yield line
    finally:
        await _close_responses_stream_best_effort(stream, action="prepended first item")


async def _read_first_stream_item(stream: AsyncIterator[str]) -> str:
    return await anext(stream)


def _retrieve_first_stream_task_exception(task: asyncio.Task[str]) -> None:
    # Retrieve a finished probe task's exception so an abandoned task does not
    # surface asyncio's "exception was never retrieved" warning. Consumers that
    # await the task still re-raise it.
    if not task.cancelled():
        task.exception()


def _create_first_stream_probe_task(
    stream: AsyncIterator[str],
    *,
    scheduler: Scheduler = REAL_SCHEDULER,
) -> asyncio.Task[str]:
    """Create the first-stream-item probe task.

    ``_probe_stream_startup_error`` / ``_probe_chat_stream_startup_error`` race
    this task against a timeout. On timeout the task keeps running and is handed
    to the streamed response for consumption. If the wrapping stream is dropped
    before the task is awaited -- for example the request is torn down while the
    upstream is still blocked on the response-create admission gate -- the task
    would otherwise finish with an unretrieved ``ProxyResponseError`` and asyncio
    would log it. The done-callback retrieves the result in that abandoned case
    without hiding the error from consumers that do await the task.
    """
    task = scheduler.create_task(_read_first_stream_item(stream))
    task.add_done_callback(_retrieve_first_stream_task_exception)
    return task


async def _wait_for_first_stream_probe(
    first_task: asyncio.Task[str],
    *,
    timeout_seconds: float,
    capacity_wait_event: asyncio.Event | None,
    capacity_ready_event: asyncio.Event | None = None,
    scheduler: Scheduler = REAL_SCHEDULER,
    clock: Clock = REAL_CLOCK,
) -> bool:
    try:
        done, _pending = await scheduler.wait({first_task}, timeout=timeout_seconds)
        if done:
            if capacity_wait_event is not None and capacity_wait_event.is_set():
                capacity_wait_event.clear()
            return True
        if capacity_wait_event is None:
            return False

        # Account selection can include a PostgreSQL round trip before it can
        # report either successful admission or local capacity pressure. Give
        # those paired signals the established bounded startup-probe window,
        # but keep one absolute deadline so unrelated/no-marker streams cannot
        # turn the route into a request-budget-length startup wait.
        signal_discovery_seconds = (
            _CAPACITY_STARTUP_SIGNAL_DISCOVERY_SECONDS
            if capacity_ready_event is not None
            else _CAPACITY_WAIT_MARKER_GRACE_SECONDS
        )
        signal_discovery_deadline = clock.monotonic() + signal_discovery_seconds
        while True:
            if first_task.done():
                if capacity_wait_event.is_set():
                    capacity_wait_event.clear()
                return True
            if capacity_wait_event.is_set():
                recovery_ready_task = (
                    scheduler.create_task(capacity_ready_event.wait()) if capacity_ready_event is not None else None
                )
                try:
                    recovery_waiters = {first_task}
                    if recovery_ready_task is not None:
                        recovery_waiters.add(recovery_ready_task)
                    recovery_done, _pending = await asyncio.wait(
                        recovery_waiters,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if first_task not in recovery_done:
                        # Re-read the paired level state. The ready signal has
                        # cleared the wait that recovered, but a newer wait may
                        # already have superseded that ready before this task
                        # resumes.
                        continue
                finally:
                    if recovery_ready_task is not None and not recovery_ready_task.done():
                        recovery_ready_task.cancel()
                    if recovery_ready_task is not None:
                        await asyncio.gather(recovery_ready_task, return_exceptions=True)
                continue
            if capacity_ready_event is not None and capacity_ready_event.is_set():
                # Admission recovery only proves that local capacity is ready;
                # the resumed upstream can still fail before its first item.
                # Preserve the route's normal bounded startup-error window so
                # an immediate 4xx / response.failed remains an HTTP startup
                # error, while a slow healthy upstream is still handed off.
                post_ready_timeout = timeout_seconds
                if isinstance(capacity_ready_event, _CapacityStartupReadyEvent):
                    ready_set_at = capacity_ready_event.set_at
                    if ready_set_at is not None:
                        post_ready_timeout = max(0.0, timeout_seconds - (clock.monotonic() - ready_set_at))
                if post_ready_timeout <= 0:
                    return False
                # The resumed upstream may reject again and park the stream on
                # a further bounded wait (e.g. the same-account burst backoff).
                # A newer wait marker supersedes this ready, so keep watching
                # it and re-read the level state instead of handing off.
                post_ready_wait_task = scheduler.create_task(capacity_wait_event.wait())
                try:
                    post_ready_done, _pending = await scheduler.wait(
                        {first_task, post_ready_wait_task},
                        timeout=post_ready_timeout,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                finally:
                    if not post_ready_wait_task.done():
                        post_ready_wait_task.cancel()
                    await asyncio.gather(post_ready_wait_task, return_exceptions=True)
                if first_task in post_ready_done:
                    if capacity_wait_event.is_set():
                        capacity_wait_event.clear()
                    return True
                if post_ready_wait_task in post_ready_done:
                    continue
                return False

            marker_task = scheduler.create_task(capacity_wait_event.wait())
            ready_task = (
                scheduler.create_task(capacity_ready_event.wait()) if capacity_ready_event is not None else None
            )
            try:
                signal_discovery_remaining = max(
                    0.0,
                    signal_discovery_deadline - clock.monotonic(),
                )
                if signal_discovery_remaining <= 0:
                    return False
                signal_waiters = {first_task, marker_task}
                if ready_task is not None:
                    signal_waiters.add(ready_task)
                signal_done, _pending = await scheduler.wait(
                    signal_waiters,
                    timeout=signal_discovery_remaining,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if not signal_done:
                    return False
            finally:
                pending_signal_tasks = [
                    task for task in (marker_task, ready_task) if task is not None and not task.done()
                ]
                for task in pending_signal_tasks:
                    task.cancel()
                await asyncio.gather(
                    marker_task,
                    *(task for task in (ready_task,) if task is not None),
                    return_exceptions=True,
                )
    except asyncio.CancelledError:
        with anyio.CancelScope(shield=True):
            first_task.cancel()
            await asyncio.gather(first_task, return_exceptions=True)
        raise


async def _probe_stream_startup_error(
    stream: AsyncIterator[str],
    *,
    convert_event_errors: bool = False,
    selector_refusal_headers: dict[str, str] | None = None,
    timeout_seconds: float | None = None,
    capacity_wait_event: asyncio.Event | None = None,
    capacity_ready_event: asyncio.Event | None = None,
    handoff_task_sink: list[asyncio.Task[str]] | None = None,
    service_cleanup_ready_event: asyncio.Event | None = None,
    scheduler: Scheduler = REAL_SCHEDULER,
    clock: Clock = REAL_CLOCK,
) -> tuple[AsyncIterator[str], ProxyResponseError | OpenAIErrorEnvelopeModel | None]:
    if timeout_seconds is None:
        timeout_seconds = _STREAM_STARTUP_ERROR_PROBE_SECONDS
    deadline = clock.monotonic() + timeout_seconds
    leading_comments: list[str] = []
    first_task = _create_first_stream_probe_task(stream, scheduler=scheduler)
    if service_cleanup_ready_event is not None:
        probe_done = await _wait_for_first_stream_probe(
            first_task,
            timeout_seconds=timeout_seconds,
            capacity_wait_event=capacity_wait_event,
            capacity_ready_event=capacity_ready_event,
            scheduler=scheduler,
            clock=clock,
        )
        buffered_before_cleanup_ready: list[str] = []
        handoff_deadline = deadline
        while not service_cleanup_ready_event.is_set():
            remaining = handoff_deadline - clock.monotonic()
            if remaining <= 0:
                with anyio.CancelScope(shield=True):
                    if not first_task.done():
                        first_task.cancel()
                        await asyncio.gather(first_task, return_exceptions=True)
                return (
                    _prepend_first(None, stream),
                    ProxyResponseError(
                        503,
                        openai_error(
                            "upstream_unavailable",
                            "Reservation cleanup handoff timed out",
                            error_type="server_error",
                        ),
                        failure_phase="reservation_cleanup_handoff",
                        failure_detail="cleanup_handoff_timeout",
                    ),
                )
            if not first_task.done():
                cleanup_ready_task = scheduler.create_task(service_cleanup_ready_event.wait())
                try:
                    await scheduler.wait(
                        {first_task, cleanup_ready_task},
                        timeout=remaining,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                except asyncio.CancelledError:
                    with anyio.CancelScope(shield=True):
                        first_task.cancel()
                        cleanup_ready_task.cancel()
                        await asyncio.gather(first_task, cleanup_ready_task, return_exceptions=True)
                    raise
                finally:
                    if not cleanup_ready_task.done():
                        cleanup_ready_task.cancel()
                    await asyncio.gather(cleanup_ready_task, return_exceptions=True)
            if service_cleanup_ready_event.is_set():
                break
            if not first_task.done():
                continue
            try:
                first = first_task.result()
            except StopAsyncIteration:
                return (
                    _prepend_first(None, stream),
                    ProxyResponseError(
                        502,
                        openai_error(
                            "stream_incomplete",
                            "Upstream stream ended before reservation cleanup handoff",
                            error_type="server_error",
                        ),
                    ),
                )
            except ProxyResponseError as exc:
                return _prepend_first(None, stream), exc
            if selector_refusal_headers is not None:
                selector_refusal_headers.update(unattempted_selector_headers(first))
            if convert_event_errors:
                first_error = _stream_event_error_envelope(first)
                if first_error is not None:
                    aclose = getattr(stream, "aclose", None)
                    if callable(aclose):
                        await aclose()
                    return _prepend_first(None, stream), first_error
            buffered_before_cleanup_ready.append(first)
            first_task = _create_first_stream_probe_task(stream, scheduler=scheduler)

        if handoff_task_sink is not None:
            handoff_task_sink.append(first_task)
        return (
            _prepend_items(
                buffered_before_cleanup_ready,
                _prepend_first_task(first_task, stream),
            ),
            None,
        )
    while True:
        remaining = max(0.0, deadline - clock.monotonic())
        probe_done = await _wait_for_first_stream_probe(
            first_task,
            timeout_seconds=remaining,
            capacity_wait_event=capacity_wait_event,
            capacity_ready_event=capacity_ready_event,
            scheduler=scheduler,
            clock=clock,
        )
        if not probe_done:
            # Probe window elapsed before the first item arrived. Hand the still-
            # running task off to be consumed by the streamed response. asyncio.wait
            # (rather than wait_for + shield) never cancels the task on timeout,
            # avoiding the Python 3.14 "exception in shielded future" log when the
            # upstream later returns an error such as a 429 from the admission gate.
            if handoff_task_sink is not None:
                handoff_task_sink.append(first_task)
            body_stream = _prepend_first_task(first_task, stream)
            return (_prepend_items(leading_comments, body_stream) if leading_comments else body_stream), None
        try:
            first = first_task.result()
        except StopAsyncIteration:
            empty_stream = _prepend_first(None, stream)
            return (_prepend_items(leading_comments, empty_stream) if leading_comments else empty_stream), None
        except ProxyResponseError as exc:
            return _prepend_first(None, stream), exc
        if _looks_like_sse_comment_block(first):
            leading_comments.append(first)
            first_task = _create_first_stream_probe_task(stream, scheduler=scheduler)
            continue
        if selector_refusal_headers is not None:
            selector_refusal_headers.update(unattempted_selector_headers(first))
        if convert_event_errors:
            first_error = _stream_event_error_envelope(first)
            if first_error is not None:
                aclose = getattr(stream, "aclose", None)
                if callable(aclose):
                    await aclose()
                return _prepend_first(None, stream), first_error
        body_stream = _prepend_first(first, stream)
        return (_prepend_items(leading_comments, body_stream) if leading_comments else body_stream), None


_CHAT_COMPLETIONS_STARTUP_EVENT_TYPES: Final[set[str]] = {
    "response.created",
    "response.in_progress",
}


def _is_cursor_compat_client(request: Request, api_key: ApiKeyData | None) -> bool:
    if api_key is not None and api_key.name.strip().lower() == "cursor":
        return True
    user_agent = request.headers.get("user-agent", "")
    return "cursor" in user_agent.lower()


def _is_context_length_startup_error(error: ProxyResponseError | OpenAIErrorEnvelopeModel) -> bool:
    code, message = _startup_error_details(error)
    if code == "context_length_exceeded":
        return True
    if message is None:
        return False
    normalized = message.lower()
    return (
        "context window" in normalized
        or "input token limit exceeded" in normalized
        or "token limit exceeded" in normalized
    )


def _startup_error_details(error: ProxyResponseError | OpenAIErrorEnvelopeModel) -> tuple[str | None, str | None]:
    if isinstance(error, ProxyResponseError):
        return _error_details_from_content(error.payload)
    return _error_details_from_content(error)


def _cursor_context_limit_usage_stream(
    payload: ChatCompletionsRequest,
    *,
    headers: Mapping[str, str] | None = None,
) -> StreamingResponse:
    """Return a successful empty stream with over-limit usage so Cursor can compact.

    Cursor's custom-provider path wraps provider errors before the agent loop can
    classify them as its internal InputTokenLimitError. For Cursor only, preserve
    the original request history and report token usage beyond the advertised
    model window instead of returning an OpenAI error.
    """
    response_id = f"chatcmpl_{time.time_ns()}"
    created = int(time.time())
    model = payload.model
    usage_tokens = _CURSOR_CONTEXT_LIMIT_SYNTHETIC_USAGE_TOKENS

    def sse_data(data: dict[str, JsonValue] | str) -> str:
        if data == "[DONE]":
            return "data: [DONE]\n\n"
        return f"data: {json.dumps(data, separators=(',', ':'))}\n\n"

    async def body() -> AsyncIterator[str]:
        yield sse_data(
            {
                "id": response_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "delta": {"role": "assistant"},
                        "finish_reason": None,
                    }
                ],
            }
        )
        yield sse_data(
            {
                "id": response_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "delta": {},
                        "finish_reason": "stop",
                    }
                ],
            }
        )
        yield sse_data(
            {
                "id": response_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [],
                "usage": {
                    "prompt_tokens": usage_tokens,
                    "completion_tokens": 0,
                    "total_tokens": usage_tokens,
                },
            }
        )
        yield sse_data("[DONE]")

    return StreamingResponse(body(), media_type="text/event-stream", headers=headers)


def _cursor_context_limit_usage_completion(
    payload: ChatCompletionsRequest,
    *,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    response_id = f"chatcmpl_{time.time_ns()}"
    created = int(time.time())
    model = payload.model
    usage_tokens = _CURSOR_CONTEXT_LIMIT_SYNTHETIC_USAGE_TOKENS
    return JSONResponse(
        content={
            "id": response_id,
            "object": "chat.completion",
            "created": created,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": ""},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": usage_tokens,
                "completion_tokens": 0,
                "total_tokens": usage_tokens,
            },
        },
        status_code=200,
        headers=headers,
    )


async def _stream_with_cursor_usage_fallback(
    stream: AsyncIterator[str],
    payload: ChatCompletionsRequest,
) -> AsyncIterator[str]:
    prompt_tokens = _estimate_cursor_prompt_tokens(payload)
    completion_chars = 0
    try:
        async for line in stream:
            parsed = _parse_chat_completion_sse(line)
            if parsed is None:
                yield line
                continue
            completion_chars += _chat_completion_delta_chars(parsed)
            if _is_chat_completion_usage_chunk(parsed) and _needs_cursor_usage_fallback(parsed.get("usage")):
                completion_tokens = max(1, _estimate_tokens_from_chars(completion_chars))
                parsed["usage"] = {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": prompt_tokens + completion_tokens,
                }
                logger.info(
                    "cursor_usage_fallback source=stream model=%s prompt_tokens=%s completion_tokens=%s",
                    payload.model,
                    prompt_tokens,
                    completion_tokens,
                )
                yield f"data: {json.dumps(parsed, separators=(',', ':'))}\n\n"
                continue
            yield line
    finally:
        await _close_responses_stream_best_effort(stream, action="cursor usage fallback")


def _is_chat_completion_usage_chunk(payload: dict[str, JsonValue]) -> bool:
    return payload.get("choices") == []


def _parse_chat_completion_sse(line: str) -> dict[str, JsonValue] | None:
    stripped = line.strip()
    if not stripped.startswith("data:"):
        return None
    data = stripped.removeprefix("data:").strip()
    if data == "[DONE]":
        return None
    try:
        parsed = json.loads(data)
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    return parsed


def _needs_cursor_usage_fallback(usage: JsonValue) -> bool:
    if not isinstance(usage, dict):
        return True
    prompt_tokens = usage.get("prompt_tokens")
    completion_tokens = usage.get("completion_tokens")
    return not isinstance(prompt_tokens, int) or prompt_tokens <= 0 or not isinstance(completion_tokens, int)


def _apply_cursor_usage_fallback(
    result: ChatCompletion,
    payload: ChatCompletionsRequest,
    *,
    source: str,
) -> None:
    usage = result.usage.model_dump(mode="json", exclude_none=True) if result.usage is not None else None
    if not _needs_cursor_usage_fallback(usage):
        return
    prompt_tokens = _estimate_cursor_prompt_tokens(payload)
    completion_tokens = max(1, _estimate_tokens_from_chars(_chat_completion_result_chars(result)))
    result.usage = ChatCompletionUsage(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
    )
    logger.info(
        "cursor_usage_fallback source=%s model=%s prompt_tokens=%s completion_tokens=%s",
        source,
        payload.model,
        prompt_tokens,
        completion_tokens,
    )


def _estimate_cursor_prompt_tokens(payload: ChatCompletionsRequest) -> int:
    data = payload.model_dump(mode="json", exclude_none=True)
    counted: dict[str, JsonValue] = {}
    for key in ("messages", "input", "instructions", "tools", "tool_choice", "response_format"):
        value = data.get(key)
        if value is not None:
            counted[key] = value
    message_count = len(data.get("messages", [])) if isinstance(data.get("messages"), list) else 0
    return max(1, _estimate_tokens_from_chars(_json_text_chars(counted)) + message_count * 4)


def _estimate_tokens_from_chars(chars: int) -> int:
    return (max(0, chars) + 3) // 4


def _json_text_chars(value: JsonValue) -> int:
    if isinstance(value, str):
        return len(value)
    if isinstance(value, list):
        return sum(_json_text_chars(item) for item in value)
    if isinstance(value, dict):
        return sum(_json_text_chars(item) for item in value.values())
    return 0


def _chat_completion_delta_chars(payload: dict[str, JsonValue]) -> int:
    choices = payload.get("choices")
    if not isinstance(choices, list):
        return 0
    total = 0
    for choice in choices:
        if not isinstance(choice, dict):
            continue
        delta = choice.get("delta")
        if not isinstance(delta, dict):
            continue
        for key in ("content", "refusal"):
            value = delta.get(key)
            if isinstance(value, str):
                total += len(value)
        tool_calls = delta.get("tool_calls")
        if isinstance(tool_calls, list):
            total += _json_text_chars(tool_calls)
    return total


def _chat_completion_result_chars(result: ChatCompletion) -> int:
    total = 0
    for choice in result.choices:
        message = choice.message
        if isinstance(message.content, str):
            total += len(message.content)
        if isinstance(message.refusal, str):
            total += len(message.refusal)
        if message.tool_calls:
            total += _json_text_chars(
                [tool_call.model_dump(mode="json", exclude_none=True) for tool_call in message.tool_calls]
            )
    return total


async def _probe_chat_stream_startup_error(
    stream: AsyncIterator[str],
    *,
    timeout_seconds: float = _CHAT_COMPLETIONS_STARTUP_ERROR_PROBE_SECONDS,
    max_startup_events: int = 8,
    capacity_wait_event: asyncio.Event | None = None,
    capacity_ready_event: asyncio.Event | None = None,
    scheduler: Scheduler = REAL_SCHEDULER,
    clock: Clock = REAL_CLOCK,
) -> tuple[AsyncIterator[str], ProxyResponseError | OpenAIErrorEnvelopeModel | None]:
    buffered: list[str] = []
    for _ in range(max_startup_events):
        first_task = _create_first_stream_probe_task(stream, scheduler=scheduler)
        probe_done = await _wait_for_first_stream_probe(
            first_task,
            timeout_seconds=timeout_seconds,
            capacity_wait_event=capacity_wait_event,
            capacity_ready_event=capacity_ready_event,
            scheduler=scheduler,
            clock=clock,
        )
        if not probe_done:
            return _prepend_items(buffered, _prepend_first_task(first_task, stream)), None
        try:
            first = first_task.result()
        except StopAsyncIteration:
            return _prepend_items(buffered, _prepend_first(None, stream)), None
        except ProxyResponseError as exc:
            return _prepend_items(buffered, _prepend_first(None, stream)), exc

        first_error = _stream_event_error_envelope(first)
        if first_error is not None:
            aclose = getattr(stream, "aclose", None)
            if callable(aclose):
                await aclose()
            return _prepend_first(None, stream), first_error

        payload = _parse_sse_payload(first)
        event_type = payload.get("type") if payload else None
        buffered.append(first)
        if event_type in _CHAT_COMPLETIONS_STARTUP_EVENT_TYPES:
            continue
        return _prepend_items(buffered, stream), None
    return _prepend_items(buffered, stream), None


async def _prepend_items(items: list[str], stream: AsyncIterator[str]) -> AsyncIterator[str]:
    try:
        for item in items:
            yield item
        async for line in stream:
            yield line
    finally:
        await _close_responses_stream_best_effort(stream, action="prepended items")


async def _prepend_first_task(first_task: asyncio.Task[str], stream: AsyncIterator[str]) -> AsyncIterator[str]:
    try:
        try:
            # Not ``await first_task``: a level-cancelled Starlette scope re-cancels
            # the consuming task on every loop iteration, and ``Task.cancel()``
            # cascades down the ``_fut_waiter`` chain into the awaited task. The
            # probe task defers cancellation while its bridge cleanup finishes, so
            # a direct await turned every client disconnect into a busy spin that
            # lasted as long as that cleanup (2026-09-07 production: ~1.4e9
            # re-cancels across 15 wedged requests). The per-waiter proxy future
            # absorbs the level cancellation here; the probe sees only the single
            # explicit teardown ``cancel()`` below.
            first = await wait_on_shared_future(first_task)
        except StopAsyncIteration:
            return
        finally:
            # If the wrapping stream is closed before the first item is consumed
            # (client disconnect, request teardown), cancel the still-running probe
            # task so it does not hold the upstream connection open, then wait for
            # its deferred bridge cleanup to settle so the stream it drives is not
            # closed underneath it. The canonical helper waits without cascading
            # repeated level cancels into the probe; its exception, if any, is
            # retrieved here (the probe's done-callback also settles it).
            if not first_task.done():
                first_task.cancel()
                try:
                    await _shared_await_task_deferring_cancellation(first_task)
                except BaseException:
                    pass
        yield first
        async for line in stream:
            yield line
    finally:
        await _close_responses_stream_best_effort(stream, action="startup probe")


async def _prepend_initial_sse_heartbeat(
    stream: AsyncIterator[str],
    keepalive_frame: str,
    *,
    request_id: str | None = None,
    route_family: str = "responses",
) -> AsyncIterator[str]:
    logger.info(
        "responses_stream_heartbeat request_id=%s route_family=%s stage=initial elapsed_seconds=0.000",
        request_id,
        route_family,
    )
    try:
        yield keepalive_frame
        async for line in stream:
            yield line
    finally:
        await _close_responses_stream_best_effort(stream, action="initial heartbeat")


def _record_stream_keepalive(surface: str) -> None:
    if PROMETHEUS_AVAILABLE and stream_keepalive_sent_total is not None:
        stream_keepalive_sent_total.labels(surface=surface).inc()


@asynccontextmanager
async def _guard_responses_startup_handoff(
    *,
    startup_task: asyncio.Task[str] | None,
    streams_to_close: tuple[AsyncIterator[str], ...],
    reservation_cleanup: _ResponsesReservationCleanup,
    responses_service_cleanup_ready_event: asyncio.Event,
    responses_owner_forward_dispatched_event: asyncio.Event,
    responses_owner_forward_rejected_event: asyncio.Event,
) -> AsyncGenerator[None, None]:
    try:
        yield
    finally:
        with anyio.CancelScope(shield=True):
            release_candidate = startup_task is None
            if startup_task is not None:
                if startup_task.done():
                    release_candidate = startup_task.cancelled() or startup_task.exception() is not None
                else:
                    release_candidate = True
                    startup_task.cancel()
                    await asyncio.gather(startup_task, return_exceptions=True)
            closed_stream_ids: set[int] = set()
            for stream_index, stream_to_close in enumerate(reversed(streams_to_close)):
                stream_id = id(stream_to_close)
                if stream_id in closed_stream_ids:
                    continue
                closed_stream_ids.add(stream_id)
                await _close_responses_stream_best_effort(
                    stream_to_close,
                    action=f"startup wrapper {stream_index}",
                )
            if release_candidate and _responses_origin_may_release_reservation(
                service_cleanup_ready_event=responses_service_cleanup_ready_event,
                owner_forward_dispatched_event=responses_owner_forward_dispatched_event,
                owner_forward_rejected_event=responses_owner_forward_rejected_event,
            ):
                await reservation_cleanup.release(action="responses startup handoff")


async def _close_responses_stream_best_effort(
    stream: AsyncIterator[str],
    *,
    action: str,
) -> None:
    aclose = getattr(stream, "aclose", None)
    if not callable(aclose):
        return
    try:
        await aclose()
    except asyncio.CancelledError:
        logger.debug("Responses %s stream close was cancelled", action)
    except Exception:
        logger.warning("Failed to close Responses %s stream", action, exc_info=True)


def _stream_proxy_errors_as_response_failed(
    stream: AsyncIterator[str],
) -> AsyncIterator[str]:
    return _stream_response_error_events(
        stream,
        owns_reservation=False,
        reservation=None,
    )


async def _stream_response_error_events(
    stream: AsyncIterator[str],
    *,
    owns_reservation: bool,
    reservation: ApiKeyUsageReservationData | None,
    reservation_cleanup: _ResponsesReservationCleanup | None = None,
    responses_service_cleanup_ready_event: asyncio.Event | None = None,
    responses_owner_forward_dispatched_event: asyncio.Event | None = None,
    responses_owner_forward_rejected_event: asyncio.Event | None = None,
    preserve_native_failure_lifecycle: bool = False,
) -> AsyncIterator[str]:
    # ``_ResponsesReservationCleanup.scheduler`` is the cancel-safe cleanup
    # owner (none here).
    cleanup = reservation_cleanup or _ResponsesReservationCleanup(
        owns_reservation=owns_reservation,
        reservation=reservation,
        scheduler=None,
        request_id=ensure_request_id(),
    )

    async def release_owned_reservation() -> None:
        if responses_service_cleanup_ready_event is not None and not _responses_origin_may_release_reservation(
            service_cleanup_ready_event=responses_service_cleanup_ready_event,
            owner_forward_dispatched_event=responses_owner_forward_dispatched_event,
            owner_forward_rejected_event=responses_owner_forward_rejected_event,
        ):
            return
        await cleanup.release(action="responses stream cleanup")

    try:
        async for line in stream:
            yield line
    except ProxyResponseError as exc:
        await release_owned_reservation()
        envelope = _parse_error_envelope(exc.payload)
        error_code = envelope.error.code if envelope.error is not None else None
        transport_failure = (
            not exc.local_pre_dispatch_refusal
            and isinstance(error_code, str)
            and error_code in SYNTHETIC_TRANSPORT_FAILURE_CODES
        )
        if preserve_native_failure_lifecycle and transport_failure:
            # Only the retry layer can publish a confirmed give-up terminal.
            raise
        response_id = None
        if isinstance(exc.payload, dict):
            response_id = _response_id_from_event_payload(cast(dict[str, JsonValue], exc.payload))
        if response_id is None:
            response_id = f"resp_{uuid4().hex}"
        _, envelope = _mask_previous_response_not_found_error(
            envelope,
            default_status=exc.status_code,
        )
        error = envelope.error
        retry_hint = ""
        if exc.retry_after_seconds is not None and exc.retry_after_seconds > 0:
            # Preserve the HTTP Retry-After signal when a streaming response
            # has already started and the exception must be represented as an
            # SSE event.  The SSE retry field is milliseconds, while the
            # exception stores seconds.  Clients that do not implement the
            # directive safely ignore the extra comment line.
            retry_hint = f"retry: {max(1, math.ceil(exc.retry_after_seconds * 1000))}\n"
        failed_event = response_failed_event(
            error.code if error and error.code else "upstream_error",
            error.message if error and error.message else "Upstream error",
            error.type if error and error.type else "server_error",
            response_id=response_id,
            error_param=error.param_state if error else None,
        )
        if transport_failure:
            failed_event = synthetic_transport_failure_event(failed_event)
        yield retry_hint + format_sse_event(failed_event)
    finally:
        # The native Responses path may stop consuming this wrapper after the
        # terminal event. Close the inner lease-holding generator explicitly;
        # async-generator ``aclose()`` does not cascade through a suspended
        # ``async for`` by itself.
        await _close_responses_stream_best_effort(stream, action="response error events")


def _stream_startup_error_response(
    request: Request,
    error: ProxyResponseError | OpenAIErrorEnvelopeModel,
    *,
    headers: Mapping[str, str],
) -> JSONResponse:
    if isinstance(error, ProxyResponseError):
        envelope = _parse_error_envelope(error.payload)
        status_code, envelope = _mask_previous_response_not_found_error(
            envelope,
            default_status=error.status_code,
        )
        startup_headers = dict(headers)
        retry_after_header = _safe_retry_after_header(
            {"Retry-After": error.retry_after_header} if error.retry_after_header is not None else None
        )
        if retry_after_header is not None:
            startup_headers.setdefault("Retry-After", retry_after_header)
        elif error.retry_after_seconds is not None and error.retry_after_seconds > 0:
            startup_headers.setdefault("Retry-After", str(error.retry_after_seconds))
        return _logged_error_json_response(
            request,
            status_code,
            envelope.model_dump(mode="json", exclude_none=True),
            headers=startup_headers,
        )
    status_code, envelope = _mask_previous_response_not_found_error(error)
    return _logged_error_json_response(
        request,
        status_code,
        envelope.model_dump(mode="json", exclude_none=True),
        headers=headers,
    )


def _stream_event_error_envelope(event_block: str) -> OpenAIErrorEnvelopeModel | None:
    payload = _parse_sse_payload(event_block)
    if payload is None:
        return None
    event_type = classify_event_type(payload)
    if event_type == "error":
        return _parse_event_error_envelope(payload)
    if event_type != "response.failed":
        return None
    response = payload.get("response")
    if not isinstance(response, dict):
        return _default_error_envelope()
    error_value = response.get("error")
    if isinstance(error_value, dict):
        return _parse_event_error_envelope({"error": error_value})
    parsed = parse_response_payload(response)
    if parsed is not None and parsed.error is not None:
        return _error_envelope_from_response(parsed.error)
    return _default_error_envelope()


def _parse_sse_payload(line: str) -> dict[str, JsonValue] | None:
    return parse_sse_data_json(line)


def _logged_error_json_response(
    request: Request,
    status_code: int,
    content: Mapping[str, JsonValue] | OpenAIErrorEnvelopeModel | OpenAIErrorEnvelope,
    *,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    if isinstance(content, OpenAIErrorEnvelopeModel):
        public_content: Mapping[str, JsonValue] | OpenAIErrorEnvelope = content.model_dump(
            mode="json", exclude_none=True
        )
    else:
        public_content = content
    code, message = _error_details_from_content(public_content)
    effective_headers = dict(headers or {})
    if status_code == 429 and is_local_overload_error_code(code):
        effective_headers = merge_retry_after_headers(effective_headers)
    log_error_response(
        logger,
        request,
        status_code,
        code,
        message,
        category="proxy_error_response",
    )
    # codeql[py/stack-trace-exposure] This is an OpenAI-compatible proxy boundary:
    # upstream/provider error envelopes intentionally preserve diagnostics for
    # clients, while internal exception handlers construct generic error
    # envelopes before reaching this response helper.
    return JSONResponse(status_code=status_code, content=public_content, headers=effective_headers or None)


def _error_details_from_content(
    content: Mapping[str, JsonValue] | OpenAIErrorEnvelopeModel | OpenAIErrorEnvelope,
) -> tuple[str | None, str | None]:
    if isinstance(content, OpenAIErrorEnvelopeModel):
        error = content.error
        if error is None:
            return None, None
        return error.code, error.message
    if not isinstance(content, Mapping):
        return None, None
    error = content.get("error")
    if isinstance(error, str):
        details = content.get("details")
        message = details.get("detail") if is_json_mapping(details) else None
        return error, message if isinstance(message, str) else None
    if not is_json_mapping(error):
        return None, None
    error_mapping = error
    code = error_mapping.get("code")
    message = error_mapping.get("message")
    return code if isinstance(code, str) else None, message if isinstance(message, str) else None


async def _validate_proxy_api_key_authorization_for_connection(
    authorization: str | None,
    connection: Request | WebSocket,
) -> ApiKeyData | None:
    try:
        return await validate_proxy_api_key_authorization(authorization, request=connection)
    except TypeError as exc:
        if not _is_legacy_proxy_auth_override_type_error(exc):
            raise
    return await validate_proxy_api_key_authorization(authorization)


def _is_legacy_proxy_auth_override_type_error(exc: TypeError) -> bool:
    message = str(exc)
    return "unexpected keyword argument 'request'" in message


def _required_capability_values(headers: Mapping[str, str]) -> tuple[str, ...]:
    if isinstance(headers, Headers):
        return tuple(headers.getlist(CODEX_LB_REQUIRED_CAPABILITY_HEADER))
    normalized_name = CODEX_LB_REQUIRED_CAPABILITY_HEADER.lower()
    return tuple(value for name, value in headers.items() if name.lower() == normalized_name)


async def _validate_proxy_websocket_request(
    websocket: WebSocket,
    *,
    allow_required_capability: bool = False,
    require_api_key: bool = False,
) -> tuple[ApiKeyData | None, JSONResponse | None]:
    denial = await _websocket_firewall_denial_response(websocket)
    if denial is not None:
        return None, denial
    capability_header_values = _required_capability_values(websocket.headers)
    try:
        if require_api_key or capability_header_values:
            api_key = await validate_required_proxy_api_key_authorization(websocket.headers.get("authorization"))
        else:
            api_key = await _validate_proxy_api_key_authorization_for_connection(
                websocket.headers.get("authorization"),
                websocket,
            )
    except ProxyAuthError as exc:
        return None, JSONResponse(
            status_code=exc.status_code,
            content=openai_error(exc.code, exc.message, error_type=exc.error_type),
        )
    if capability_header_values and not allow_required_capability:
        return api_key, JSONResponse(
            status_code=400,
            content=openai_error(
                "required_capability_transport_unsupported",
                "Required capability routing is only supported over the Responses WebSocket transport.",
                error_type="invalid_request_error",
            ),
        )
    return api_key, None


def _source_websocket_fallback_denial(
    websocket: WebSocket,
    context: ProxyContext,
    api_key: ApiKeyData | None,
) -> JSONResponse | None:
    api_key_id = api_key.id if api_key is not None else None
    if not any(
        context.service._source_websocket_fallback_registry.matches(identity, api_key_id)
        for identity in source_websocket_fallback_identities(websocket.headers)
    ):
        return None
    return JSONResponse(
        status_code=426,
        headers={"Upgrade": "websocket"},
        content=openai_error(
            "model_source_requires_http_transport",
            "This conversation requested a model served by an OpenAI-compatible model source; retry over HTTPS.",
            error_type="server_error",
        ),
    )


def _required_capability_metadata_values(
    payload: Mapping[str, JsonValue] | BaseModel | None,
) -> tuple[JsonValue, ...]:
    """Capability values carried in a request body's ``client_metadata``.

    The Responses-shaped payload models allow extra fields, so a typed
    payload carries ``client_metadata`` as a Pydantic extra attribute rather
    than a mapping key.
    """

    if payload is None:
        return ()
    if isinstance(payload, Mapping):
        client_metadata = payload.get("client_metadata")
    else:
        client_metadata = getattr(payload, "client_metadata", None)
    return required_capability_metadata_values(client_metadata)


async def _required_capability_http_transport_denial(
    request: Request,
    api_key: ApiKeyData | None,
    *,
    payload: Mapping[str, JsonValue] | BaseModel | None = None,
) -> JSONResponse | None:
    """Authenticate capability intent and reject unsupported HTTP routing.

    ``client_metadata`` is inspected as well as the header. The websocket path
    resolves a capability from either and fails closed to
    security-work-authorized accounts; nothing on the HTTP path applies that
    constraint, so a metadata-only signal arriving here — in particular on a
    turn that a transport downgrade moved off the websocket — would otherwise
    enter ordinary account selection with no authorization requirement.
    """

    if not _required_capability_values(request.headers) and not _required_capability_metadata_values(payload):
        return None
    if api_key is None:
        await validate_required_proxy_api_key_authorization(request.headers.get("authorization"))
    return _logged_error_json_response(
        request,
        400,
        openai_error(
            "required_capability_transport_unsupported",
            "Required capability routing is only supported over the Responses WebSocket transport.",
            error_type="invalid_request_error",
        ),
    )


def _redact_realtime_live_websocket_scope(websocket: WebSocket, *, path: str) -> None:
    """Remove opaque live identifiers before Uvicorn emits handshake logs."""

    websocket.scope["path"] = path
    websocket.scope["raw_path"] = path.replace("<", "%3C").replace(">", "%3E").encode("ascii")
    websocket.scope["query_string"] = b""


async def _validate_internal_bridge_api_key(
    request: Request,
) -> tuple[ApiKeyData | None, JSONResponse | None]:
    try:
        # The signed bridge envelope already authenticates the forwarding peer.
        api_key = await validate_proxy_api_key_authorization(request.headers.get("authorization"))
    except ProxyAuthError as exc:
        return None, JSONResponse(
            status_code=exc.status_code,
            content=openai_error(exc.code, exc.message, error_type=exc.error_type),
        )
    return api_key, None


async def _websocket_upstream_transport_denial(api_key: ApiKeyData | None = None) -> JSONResponse | None:
    # Codex clients only activate their HTTP transport fallback when the
    # websocket handshake itself is rejected with HTTP 426 (UPGRADE_REQUIRED),
    # so a recent upstream websocket connect transport failure — or an
    # operator pin of the upstream transport to "http" — must deny the
    # handshake instead of accepting and erroring in-band.
    from app.modules.proxy._service.support import (
        configured_upstream_stream_transport,
        upstream_websocket_transport_recently_failed,
    )

    if not upstream_websocket_transport_recently_failed():
        dashboard_settings = await get_settings_cache().get()
        if configured_upstream_stream_transport(dashboard_settings) != "http":
            return None
    from app.modules.model_sources.selection import has_responses_source_access

    if await has_responses_source_access(api_key):
        return None
    return JSONResponse(
        status_code=426,
        content=openai_error(
            "websocket_upstream_transport_unavailable",
            "Upstream websocket transport is unavailable; retry over HTTP.",
            error_type="server_error",
        ),
    )


async def _websocket_firewall_denial_response(websocket: WebSocket) -> JSONResponse | None:
    settings = get_settings()
    client_ip = resolve_connection_client_ip(
        websocket.headers,
        raw_socket_peer_host(websocket),
        trust_proxy_headers=settings.firewall_trust_proxy_headers,
        trusted_proxy_networks=parse_trusted_proxy_networks(settings.firewall_trusted_proxy_cidrs),
        allowed_proxy_header_names=FORWARDED_CHAIN_HEADER_NAMES,
    )
    async with get_background_session() as session:
        repository = cast(FirewallRepositoryPort, FirewallRepository(session))
        service = FirewallService(repository)
        if await service.is_ip_allowed(client_ip):
            return None
    return JSONResponse(
        status_code=403,
        content=openai_error("ip_forbidden", "Access denied for client IP", error_type="access_error"),
    )


async def _enforce_request_limits(
    api_key: ApiKeyData | None,
    *,
    request_model: str | None,
    request_service_tier: str | None,
    request_usage_budget: ApiKeyRequestUsageBudget | None = None,
    request_is_metadata: bool = False,
    request_model_priced: bool | None = None,
) -> ApiKeyUsageReservationData | None:
    if api_key is None:
        return None

    async with get_background_session() as session:
        service = ApiKeysService(ApiKeysRepository(session))
        try:
            return await service.enforce_limits_for_request(
                api_key.id,
                request_model=request_model,
                request_service_tier=request_service_tier,
                request_usage_budget=request_usage_budget,
                request_is_metadata=request_is_metadata,
                request_model_priced=request_model_priced,
            )
        except ApiKeyRateLimitExceededError as exc:
            message = f"{exc}. Usage resets at {exc.reset_at.isoformat()}Z."
            raise ProxyRateLimitError(message) from exc
        except ApiKeyInvalidError as exc:
            raise ProxyAuthError(str(exc)) from exc


async def _opportunistic_admission_denial(
    request: Request,
    context: ProxyContext,
    api_key: ApiKeyData | None,
    *,
    model: str | None,
    lease_kind: Literal["response_create", "stream"] | None = "stream",
) -> JSONResponse | None:
    if api_key is None or api_key.traffic_class != TRAFFIC_CLASS_OPPORTUNISTIC:
        return None
    selection = await context.service.check_opportunistic_admission(
        api_key=api_key,
        model=model,
        lease_kind=lease_kind,
    )
    if selection.account is not None:
        return None
    if selection.error_code in {USAGE_LIMIT_REACHED, ACCOUNT_USAGE_LIMIT_REACHED_ERROR_CODE, MODEL_NOT_OFFERED}:
        status_code, error_payload = selection_failure_response(selection)
        return _logged_error_json_response(
            request,
            status_code,
            error_payload,
        )
    message = selection.error_message or "opportunistic burn window closed"
    if not message.startswith("opportunistic burn window closed"):
        message = f"opportunistic burn window closed: {message}"
    return _logged_error_json_response(
        request,
        429,
        openai_error("rate_limit_exceeded", message, error_type="rate_limit_error"),
        headers={"Retry-After": str(_OPPORTUNISTIC_RETRY_AFTER_SECONDS)},
    )


async def _release_reservation(reservation: ApiKeyUsageReservationData | None) -> None:
    if reservation is None:
        return
    async with get_background_session() as session:
        service = ApiKeysService(ApiKeysRepository(session))
        await service.release_usage_reservation(reservation.reservation_id)


async def _release_reservation_best_effort(
    reservation: ApiKeyUsageReservationData | None,
    *,
    action: str,
    scheduler: _ResponsesCleanupScheduler | None,
    request_id: str,
) -> None:
    if reservation is None:
        return
    try:
        await _release_reservation_deferring_cancellation(reservation)
    except Exception:
        logger.warning("Failed to release API key reservation during %s", action, exc_info=True)
        if scheduler is None:
            return
        scheduler._schedule_cancel_safe_cleanup(
            _release_reservation_deferring_cancellation(reservation),
            action=f"{action.replace(' ', '_')}_retry",
            request_id=request_id,
        )


async def _finalize_image_reservation(
    service: proxy_service_module.ProxyService,
    api_key: ApiKeyData | None,
    reservation: ApiKeyUsageReservationData | None,
    *,
    model: str,
    input_tokens: int | None,
    output_tokens: int | None,
    cached_input_tokens: int | None = None,
) -> None:
    """Transfer image-token settlement to tracked persistence ownership."""
    if reservation is None:
        return
    await service.settle_image_api_key_usage(
        api_key,
        reservation,
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_input_tokens=cached_input_tokens,
        request_id=get_request_id() or reservation.reservation_id,
    )


async def _settle_source_reservation(
    reservation: ApiKeyUsageReservationData | None,
    *,
    source: ModelSource,
    model: str,
    usage: SourceUsage | None,
    cost_usd_override: float | None = None,
) -> bool:
    if reservation is None:
        return True
    try:
        if usage is None:
            await _release_reservation(reservation)
            return True
        cost_usd = cost_usd_override if cost_usd_override is not None else _source_usage_cost_usd(source, model, usage)
        async with get_background_session() as session:
            service = ApiKeysService(ApiKeysRepository(session))
            await service.finalize_usage_reservation(
                reservation.reservation_id,
                model=model,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cached_input_tokens=usage.cached_input_tokens,
                service_tier=None,
                cost_microdollars=int(cost_usd * 1_000_000) if cost_usd is not None else None,
                cost_unknown=cost_usd is None,
            )
        return True
    except Exception:
        logger.warning(
            "failed to settle source reservation reservation_id=%s model=%s",
            reservation.reservation_id,
            model,
            exc_info=True,
        )
        try:
            await _release_reservation(reservation)
        except Exception:
            logger.warning(
                "failed to release source reservation after settlement failure reservation_id=%s",
                reservation.reservation_id,
                exc_info=True,
            )
        return False


def _source_usage_cost_usd(source: ModelSource, model: str, usage: SourceUsage | None) -> float | None:
    if usage is None:
        return None
    if source.kind == "openrouter" and usage.reported_cost_usd is not None:
        return usage.reported_cost_usd
    if source.kind == "openrouter" and any(
        row.model == model and "image" in json.loads(row.raw_metadata_json or "{}") for row in source.models
    ):
        return None
    return source_usage_cost_usd(source, model, usage)


async def _log_source_chat_completion(
    request: Request,
    *,
    source: ModelSource,
    api_key: ApiKeyData | None,
    model: str,
    status: str,
    usage: SourceUsage | None = None,
    timings: SourceTimings | None = None,
    cost_usd_override: float | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    upstream_status_code: int | None = None,
    preserve_unknown_cost: bool = False,
) -> None:
    conversation_id = _request_log_client_fields(request.headers)[2]
    redirect = get_request_model_redirect()
    cost_usd = cost_usd_override if cost_usd_override is not None else _source_usage_cost_usd(source, model, usage)
    try:
        async with get_background_session() as session:
            await RequestLogsRepository(session).add_log(
                account_id=None,
                request_operation=get_request_operation(),
                model_source_id=source.id,
                preserve_unknown_cost=True,
                model_source_kind=source.kind,
                api_key_id=api_key.id if api_key is not None else None,
                request_id=ensure_request_id(),
                model=model,
                requested_model=redirect.requested_model if redirect else None,
                input_tokens=usage.input_tokens if usage is not None else None,
                output_tokens=usage.output_tokens if usage is not None else None,
                cached_input_tokens=usage.cached_input_tokens if usage is not None else None,
                cache_creation_tokens=usage.cache_creation_tokens if usage is not None else None,
                cache_creation_5m_tokens=usage.cache_creation_5m_tokens if usage is not None else None,
                cache_creation_1h_tokens=usage.cache_creation_1h_tokens if usage is not None else None,
                reasoning_tokens=usage.reasoning_tokens if usage is not None else None,
                cost_usd=cost_usd,
                cost_provenance=("api_equivalent_estimate" if cost_usd is not None else "unpriced")
                if source.kind == "claude" and usage is not None
                else None,
                latency_ms=timings.latency_ms if timings is not None else None,
                latency_first_token_ms=(timings.latency_first_token_ms if timings is not None else None),
                # A source's timing already ends at its own generation end.
                latency_upstream_terminal_ms=timings.latency_ms if timings is not None else None,
                status=status,
                error_code=error_code,
                error_message=error_message,
                upstream_status_code=upstream_status_code,
                transport="http",
                upstream_transport="openai_compatible_http",
                source="model_source",
                useragent=request.headers.get("user-agent"),
                conversation_id=conversation_id,
                client_ip=resolve_request_client_host(request),
            )
    except Exception:
        logger.warning(
            "failed to write source request log source_id=%s model=%s status=%s",
            source.id,
            model,
            status,
            exc_info=True,
        )


async def _aclose_stream(stream: object) -> None:
    aclose = getattr(stream, "aclose", None)
    if aclose is not None:
        await aclose()


def _reservation_requires_usage(reservation: ApiKeyUsageReservationData | None) -> bool:
    return bool(reservation and reservation.has_applicable_limits)


def _source_usage_settlement_failed_error(source: ModelSource) -> OpenAIErrorEnvelope:
    return openai_error(
        "usage_settlement_failed",
        f"{source_label(source)} usage could not be settled",
        error_type="server_error",
    )


def _source_error_code(payload: Mapping[str, JsonValue]) -> str | None:
    error = payload.get("error")
    if not isinstance(error, Mapping):
        return None
    code = error.get("code")
    return code if isinstance(code, str) else None


def _source_error_message(payload: Mapping[str, JsonValue]) -> str | None:
    error = payload.get("error")
    if not isinstance(error, Mapping):
        return None
    message = error.get("message")
    return message if isinstance(message, str) else None


def _compact_request_service_tier(payload: ResponsesCompactRequest) -> str | None:
    value = payload.service_tier
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _capture_response_metadata_turn_state(
    payload: Mapping[str, JsonValue],
    captured_turn_state_headers: dict[str, str],
) -> None:
    """Keep the first real upstream turn-state metadata header for the HTTP response."""
    if captured_turn_state_headers or payload.get("type") != "response.metadata":
        return
    headers = payload.get("headers")
    if not is_json_mapping(headers):
        return
    for name, value in headers.items():
        if str(name).lower() != "x-codex-turn-state" or not isinstance(value, str):
            continue
        turn_state = value.strip()
        if turn_state:
            captured_turn_state_headers["x-codex-turn-state"] = turn_state
        return


async def _collect_responses_payload(
    stream: AsyncIterator[str],
    *,
    captured_turn_state_headers: dict[str, str] | None = None,
    captured_selector_refusal_headers: dict[str, str] | None = None,
    upstream_stream_false: bool = False,
) -> OpenAIResponseResult:
    output_items: dict[int, dict[str, JsonValue]] = {}
    terminal_result: OpenAIResponseResult | None = None
    nonterminal_result: OpenAIResponsePayload | None = None
    contract_violation_kind: str | None = None
    async for line in stream:
        if captured_selector_refusal_headers is not None:
            captured_selector_refusal_headers.update(unattempted_selector_headers(line))
        payload = _parse_sse_payload(line)
        if not payload:
            if _looks_like_sse_data_block(line):
                contract_violation_kind = contract_violation_kind or "invalid_json"
            continue
        if captured_turn_state_headers is not None:
            _capture_response_metadata_turn_state(payload, captured_turn_state_headers)
        event_type = classify_event_type(payload)
        _collect_output_item_event(payload, output_items)
        if terminal_result is not None:
            continue
        if event_type == "error":
            terminal_result = _parse_event_error_envelope(payload)
            continue
        if event_type == "response.failed":
            response = payload.get("response")
            if isinstance(response, dict):
                error_value = response.get("error")
                if isinstance(error_value, dict):
                    terminal_result = _parse_event_error_envelope({"error": error_value})
                    continue
                parsed = parse_response_payload(response)
                if parsed is not None and parsed.error is not None:
                    terminal_result = _error_envelope_from_response(parsed.error)
                    continue
            terminal_result = _default_error_envelope()
            continue
        if event_type in ("response.completed", "response.incomplete", "response.queued", "response.in_progress"):
            response = payload.get("response")
            if is_json_mapping(response):
                normalized_response, violation_kind = _normalize_public_response_mapping(response, output_items)
                if violation_kind is not None:
                    contract_violation_kind = contract_violation_kind or violation_kind
                if normalized_response is not None:
                    parsed = parse_response_payload(normalized_response)
                else:
                    parsed = None
                if parsed is not None:
                    if event_type not in ("response.queued", "response.in_progress"):
                        terminal_result = parsed
                        continue
                    if not upstream_stream_false:
                        if isinstance(parsed, OpenAIResponsePayload):
                            nonterminal_result = parsed
                        continue
                    if isinstance(parsed, OpenAIResponsePayload) and proxy_service_module._is_background_json_ack(
                        False,
                        payload,
                        event_type,
                    ):
                        nonterminal_result = parsed
                        continue
            # Unparsable queued/in-progress payloads are always contract violations.
            # Parseable but noncanonical acknowledgements reach this branch only for
            # the single-object stream:false HTTP JSON exchange.
            error_kind = contract_violation_kind or "invalid_json"
            terminal_result = _public_contract_error_envelope(
                error_kind,
                _public_contract_error_message(error_kind),
            )

    if terminal_result is not None:
        return terminal_result
    if nonterminal_result is not None:
        return nonterminal_result
    error_kind = contract_violation_kind or "upstream_stream_truncated"
    return _public_contract_error_envelope(
        error_kind,
        _public_contract_error_message(error_kind),
    )


def _collect_output_item_event(
    payload: dict[str, JsonValue],
    output_items: dict[int, dict[str, JsonValue]],
) -> None:
    event_type = payload.get("type")
    if event_type not in ("response.output_item.added", "response.output_item.done"):
        return
    output_index = payload.get("output_index")
    item = payload.get("item")
    if not isinstance(output_index, int) or not isinstance(item, dict):
        return
    output_items[output_index] = dict(item)


def _merge_collected_output_items(
    response: Mapping[str, JsonValue],
    output_items: dict[int, dict[str, JsonValue]],
) -> dict[str, JsonValue]:
    merged = dict(response)
    if not output_items:
        return merged

    existing_output = response.get("output")
    if isinstance(existing_output, list) and existing_output:
        return merged

    merged["output"] = [item for _, item in sorted(output_items.items())]
    return merged


async def _normalize_public_responses_stream(
    stream: AsyncIterator[str],
    *,
    request_model: str | None = None,
    enforce_openai_sdk_contract: bool = True,
    forward_unparseable_data: bool = False,
    preserve_native_failure_lifecycle: bool = False,
    allow_confirmed_transport_give_up: bool = True,
) -> AsyncGenerator[str, None]:
    """Normalize upstream SSE for public-contract and native Codex clients.

    Args:
        stream: the upstream SSE event blocks (post-error-conversion).
        request_model: the effective model when a public failure omits it.
        enforce_openai_sdk_contract: when True (the default, used for /v1),
            apply OpenAI Responses SSE contract enforcement: drop events
            outside response.* and error, backfill terminal output from streamed
            item events, and synthesize a leading response.created event
            when the upstream stream's first standard event is not
            response.created. OpenAI-shaped /backend-api/codex/responses
            requests can also enable this contract. When False (native Codex
            requests), retain vendor events and skip public-only synthesis
            and terminal output backfill. Shared normalization can still
            rewrite reasoning, error, and terminal response payloads.
    """
    stream = _normalize_reasoning_summary_stream(stream)

    try:
        terminal_seen = False
        done_seen = False
        unparseable_forwarded = False
        contract_violation_kind: str | None = None
        next_sequence_number = 0
        seen_text_delta_keys: set[tuple[str | None, int | None]] = set()
        # Collect output items from streamed ``response.output_item.added`` /
        # ``response.output_item.done`` events so the terminal
        # ``response.completed`` / ``response.incomplete`` payload can be
        # backfilled when the upstream Codex backend leaves ``response.output``
        # empty. This mirrors the existing non-streaming behavior in
        # ``_collect_responses_payload`` so OpenAI SDK consumers calling
        # ``stream.get_final_response().output`` see the same items the
        # non-streaming endpoint returns.
        output_items: dict[int, dict[str, JsonValue]] = {}
        # Track whether the first standard ``response.*`` event the public stream
        # emits is ``response.created``. The OpenAI Responses SSE contract requires
        # ``response.created`` to be the first event. The upstream Codex backend
        # sometimes drops straight to a terminal event (e.g. ``response.failed``
        # when upstream rejects the request mid-stream) without emitting
        # ``response.created`` first, which makes the OpenAI SDK's
        # ``_create_initial_response`` raise ``RuntimeError``. When that happens
        # we synthesize a ``response.created`` snapshot from the terminal event's
        # ``response`` envelope so the SDK parser can complete the stream.
        created_emitted = False
        failure_model = request_model if enforce_openai_sdk_contract else None
        native_response_id: str | None = None
        # Anonymous pre-created events cannot be made SDK-safe until a response
        # envelope arrives: the public OpenAI SDK requires response.created first.
        # Buffer them temporarily. Once an envelope arrives, replay only lightweight
        # visible content events (text/content-part deltas) after the created event;
        # drop unowned output_item lifecycle events so cancelled-request orphans are
        # not attached to the later response.
        pre_created_buffer: list[dict[str, JsonValue]] = []

        def formatted_payloads_with_synthetic_deltas(
            payload: dict[str, JsonValue], raw_block: str | None = None
        ) -> list[str]:
            synthetic_blocks = [
                format_sse_event(synthetic_payload)
                for synthetic_payload in _synthetic_text_delta_events(payload, seen_text_delta_keys)
            ]
            if raw_block is not None and not synthetic_blocks:
                # Nothing rewrote the payload and nothing synthetic precedes it:
                # pass the upstream block through instead of re-serializing.
                return [raw_block]
            return [*synthetic_blocks, format_sse_event(payload)]

        def take_buffered_output(response_id: str | None) -> list[dict[str, JsonValue]]:
            try:
                if _pre_created_buffer_has_indexed_lifecycle(pre_created_buffer):
                    return []
                return _legacy_pre_created_replay_payloads(
                    pre_created_buffer,
                    response_id=response_id,
                    seen_text_delta_keys=seen_text_delta_keys,
                )
            finally:
                pre_created_buffer.clear()

        def format_replay(payloads: list[dict[str, JsonValue]], terminal_sequence: int | None = None) -> Iterator[str]:
            nonlocal next_sequence_number

            def _plan_preserving_upstream() -> tuple[list[tuple[dict[str, JsonValue], int]], int, bool]:
                # Fit synthetic events before the first upstream sequence, even when that sequence is zero.
                cursor = next_sequence_number if terminal_sequence is None else terminal_sequence - len(payloads)
                for index, payload in enumerate(payloads):
                    if (sequence := _public_event_sequence(payload)) is not None:
                        cursor = sequence - index
                        break
                planned: list[tuple[dict[str, JsonValue], int]] = []
                prev_sequence: int | None = None
                for payload in payloads:
                    sequence = _public_event_sequence(payload)
                    if sequence is None:
                        # If the failure immediately follows the last delta, there is no slot for a synthetic item.done.
                        if payload.get("type") == "response.output_item.done" and cursor == terminal_sequence:
                            continue
                        sequence = cursor
                        item = {**payload, "sequence_number": sequence}
                    else:
                        item = payload
                    if prev_sequence is not None and sequence <= prev_sequence:
                        return [], 0, False
                    if terminal_sequence is not None and sequence >= terminal_sequence:
                        return [], 0, False
                    planned.append((item, sequence))
                    prev_sequence = sequence
                    cursor = sequence + 1
                return planned, cursor, True

            planned, cursor, fits = _plan_preserving_upstream()
            if not fits:
                cursor = next_sequence_number
                planned = []
                for payload in payloads:
                    sequence = cursor
                    planned.append(({**payload, "sequence_number": sequence}, sequence))
                    cursor = sequence + 1
            next_sequence_number = max(next_sequence_number, cursor)
            for payload, _sequence in planned:
                yield format_sse_event(payload)

        async for event_block in stream:
            if event_block.strip() == "data: [DONE]":
                done_seen = True
                if terminal_seen:
                    yield event_block
                continue
            if _looks_like_sse_comment_block(event_block):
                yield event_block
                continue
            payload = _parse_sse_payload(event_block)
            if payload is None:
                is_unparseable_data = _looks_like_sse_data_block(event_block)
                if is_unparseable_data:
                    contract_violation_kind = contract_violation_kind or "invalid_json"
                if forward_unparseable_data:
                    # Source-routed streams forward blocks the proxy cannot parse
                    # byte-identically instead of eating upstream data: the pre-wrap
                    # contract was raw passthrough, and merged model-source routing
                    # tests assert source bytes reach the client.
                    if is_unparseable_data:
                        # Only unparseable *data* suppresses terminal synthesis;
                        # valid non-data control blocks (e.g. ``retry:``) keep the
                        # truncated-stream failure contract intact.
                        unparseable_forwarded = True
                    yield event_block
                continue
            parsed_payload = payload
            if enforce_openai_sdk_contract:
                # Normalization can replace an upstream response envelope.
                response = parsed_payload.get("response")
                model = response.get("model") if is_json_mapping(response) else None
                if isinstance(model, str) and model:
                    failure_model = model
            transport_failure = payload.get(SYNTHETIC_TRANSPORT_FAILURE_MARKER) is True
            if SYNTHETIC_TRANSPORT_FAILURE_MARKER in payload or TRANSPORT_RETRY_EXHAUSTED_MARKER in payload:
                payload = dict(payload)
                payload.pop(SYNTHETIC_TRANSPORT_FAILURE_MARKER, None)
                payload.pop(TRANSPORT_RETRY_EXHAUSTED_MARKER, None)
            confirmed_give_up = isinstance(event_block, TransportRetryExhaustedSse)
            if preserve_native_failure_lifecycle and confirmed_give_up and allow_confirmed_transport_give_up:
                await _close_responses_stream_best_effort(stream, action="native transport retry exhaustion")
                response = payload.get("response")
                nested_error = response.get("error") if is_json_mapping(response) else None
                error = _parse_error_envelope({"error": nested_error}).error
                event = response_failed_event(
                    error.code if error and error.code else "stream_incomplete",
                    error.message
                    if error and error.message
                    else "Native upstream transport ended before a terminal event",
                    error.type if error and error.type else "server_error",
                    response_id=native_response_id or _response_id_from_event_payload(payload),
                    error_param=error.param_state if error else None,
                )
                _apply_error_metadata(event["response"]["error"], error)
                yield TransportRetryExhaustedSse(format_sse_event(event))
                return
            if preserve_native_failure_lifecycle and (transport_failure or confirmed_give_up):
                await _close_responses_stream_best_effort(stream, action="native transport failure")
                raise ProxyResponseError(
                    502,
                    openai_error("stream_incomplete", "Native upstream transport ended before a terminal event"),
                    failure_phase="upstream",
                )
            raw_event_type = payload.get("type")
            if (
                enforce_openai_sdk_contract
                and isinstance(raw_event_type, str)
                and raw_event_type
                in (
                    "response.completed",
                    "response.incomplete",
                )
            ):
                response_obj = payload.get("response")
                if is_json_mapping(response_obj):
                    existing_output = response_obj.get("output")
                    needs_backfill = not (isinstance(existing_output, list) and existing_output)
                    if needs_backfill and output_items:
                        merged_response = _merge_collected_output_items(response_obj, output_items)
                        payload = dict(payload)
                        payload["response"] = merged_response
            normalized_payload, violation_kind = _normalize_public_stream_payload(
                payload,
                enforce_openai_sdk_contract=enforce_openai_sdk_contract,
            )
            if violation_kind is not None:
                contract_violation_kind = contract_violation_kind or violation_kind
            if normalized_payload is None:
                continue
            event_type = classify_event_type(normalized_payload)
            if enforce_openai_sdk_contract and event_type == "codex_lb.warning":
                yield format_sse_event(normalized_payload)
                continue
            converted_error = enforce_openai_sdk_contract and event_type == "error"
            if converted_error:
                if response_id_from_payload(normalized_payload) is None:
                    pre_created_buffer.clear()
                normalized_payload = _public_response_failed_payload_from_error(normalized_payload)
                event_type = "response.failed"
            if enforce_openai_sdk_contract and event_type == "response.failed":
                normalized_payload = _public_failure_with_model(normalized_payload, failure_model)
            synthetic_created = None
            if (
                enforce_openai_sdk_contract
                and not created_emitted
                and isinstance(event_type, str)
                and event_type not in {"response.created", "error"}
            ):
                synthetic_created = _synthetic_response_created_envelope(normalized_payload)
            sequence = _public_event_sequence(parsed_payload)
            if synthetic_created is not None:
                response_id = _response_id_from_event_payload(synthetic_created)
                buffered_output = take_buffered_output(response_id)
                if event_type == "response.failed" or buffered_output:
                    synthetic_created.pop("sequence_number", None)
                    for block in format_replay([synthetic_created, *buffered_output], sequence):
                        yield block
                else:
                    yield format_sse_event(synthetic_created)
                created_emitted = True
            if preserve_native_failure_lifecycle and native_response_id is None:
                if event_type == "response.created":
                    native_response_id = _response_id_from_event_payload(normalized_payload)
                elif synthetic_created is not None:
                    native_response_id = _response_id_from_event_payload(synthetic_created)
            if enforce_openai_sdk_contract and event_type == "response.failed":
                if sequence is not None and sequence < next_sequence_number:
                    sequence = next_sequence_number
                if sequence is not None and _public_event_sequence(normalized_payload) != sequence:
                    normalized_payload = {**normalized_payload, "sequence_number": sequence}
                if sequence is None:
                    sequence = next_sequence_number
                    normalized_payload = {**normalized_payload, "sequence_number": sequence}
            if sequence is not None:
                next_sequence_number = max(next_sequence_number, sequence + 1)
            if not enforce_openai_sdk_contract and event_type in {"error", "response.failed"}:
                terminal_seen = True
                if normalized_payload is parsed_payload:
                    yield event_block
                else:
                    yield format_sse_event(normalized_payload)
                continue

            if enforce_openai_sdk_contract and not created_emitted and isinstance(event_type, str):
                if event_type == "response.created":
                    created_emitted = True
                    yield format_sse_event(normalized_payload)
                    response_id = _response_id_from_event_payload(normalized_payload)
                    for block in format_replay(take_buffered_output(response_id)):
                        yield block
                    continue

                if _should_buffer_public_pre_created_event(event_type):
                    if len(pre_created_buffer) >= _PUBLIC_RESPONSES_PRE_CREATED_BUFFER_LIMIT:
                        error_kind = contract_violation_kind or "upstream_stream_truncated"
                        for formatted_payload in _public_response_failed_event_blocks(
                            error_kind,
                            include_created=True,
                            sequence_number=next_sequence_number,
                            model=failure_model,
                        ):
                            yield formatted_payload
                        return
                    pre_created_buffer.append(normalized_payload)
                    continue
                elif event_type in _PUBLIC_RESPONSE_STREAM_TERMINAL_TYPES:
                    error_kind = contract_violation_kind or "upstream_stream_truncated"
                    for formatted_payload in _public_response_failed_event_blocks(
                        error_kind,
                        include_created=True,
                        sequence_number=next_sequence_number,
                        model=failure_model,
                    ):
                        yield formatted_payload
                    return

            _collect_output_item_event(normalized_payload, output_items)
            if event_type == "response.output_text.delta":
                seen_text_delta_keys.add(_text_delta_stream_key(normalized_payload))
            # Both the backfill branch and _normalize_public_stream_payload copy
            # the dict when they change anything, so identity with the parsed
            # payload proves the event is unmutated. Pass-through additionally
            # requires the block to already carry the canonical `event: <type>`
            # framing that format_sse_event would add: bridge rewrite paths can
            # enqueue data-only blocks, and named-event (EventSource) clients
            # would otherwise lose the event name re-serialization used to add.
            unmutated_block = (
                event_block
                if normalized_payload is parsed_payload and _has_canonical_event_framing(event_block, event_type)
                else None
            )
            for formatted_payload in formatted_payloads_with_synthetic_deltas(normalized_payload, unmutated_block):
                yield formatted_payload
            if isinstance(event_type, str) and event_type in _PUBLIC_RESPONSE_STREAM_TERMINAL_TYPES:
                terminal_seen = True
                if converted_error:
                    return
        if terminal_seen:
            if not done_seen and not enforce_openai_sdk_contract:
                yield "data: [DONE]\n\n"
            return
        if unparseable_forwarded:
            # Raw source blocks already reached the client. Synthesizing a
            # terminal here would mislabel a stream the proxy could not
            # interpret (for example a successful source stream whose terminal
            # event was not valid JSON) as a failure.
            return
        if preserve_native_failure_lifecycle:
            # First-party Codex owns transport-failure interpretation. Preserve a
            # missing terminal by aborting the body instead of manufacturing one
            # on the LB boundary or completing a successful empty HTTP stream.
            raise ProxyResponseError(
                502,
                openai_error("stream_incomplete", "Native upstream stream ended before a terminal event"),
                failure_phase="upstream",
            )
        error_kind = contract_violation_kind or (
            "upstream_stream_truncated" if enforce_openai_sdk_contract else "stream_incomplete"
        )
        include_created = enforce_openai_sdk_contract and not created_emitted
        for formatted_payload in _public_response_failed_event_blocks(
            error_kind,
            include_created=include_created,
            sequence_number=next_sequence_number if enforce_openai_sdk_contract else None,
            model=failure_model,
        ):
            yield formatted_payload
    finally:
        # Close the reasoning-summary wrapper on every exit (normal end, early
        # return, exception, cancellation) so its own finally reaches the retry
        # generator and releases the account lease.
        await _close_responses_stream_best_effort(stream, action="public responses normalizer")


def _should_buffer_public_pre_created_event(event_type: str) -> bool:
    return (
        event_type.startswith("response.")
        and event_type != "response.created"
        and event_type not in _PUBLIC_RESPONSE_STREAM_TERMINAL_TYPES
    )


def _public_failure_with_model(payload: dict[str, JsonValue], model: str | None) -> dict[str, JsonValue]:
    """Fill a missing public failure model without replacing upstream metadata."""
    response = payload.get("response")
    if model is None or not is_json_mapping(response):
        return payload
    reported_model = response.get("model")
    if isinstance(reported_model, str) and reported_model:
        return payload
    return {**payload, "response": {**response, "model": model}}


def _public_response_failed_event_blocks(
    error_kind: str,
    *,
    include_created: bool,
    sequence_number: int | None,
    model: str | None,
) -> list[str]:
    failed_payload = cast(
        dict[str, JsonValue],
        response_failed_event(
            error_kind,
            _public_contract_error_message(error_kind),
            response_id=f"resp_{error_kind}",
        ),
    )
    failed_payload = _public_failure_with_model(failed_payload, model)
    if sequence_number is not None:
        failed_payload["sequence_number"] = sequence_number + int(include_created)
    blocks: list[str] = []
    if include_created:
        synthetic_created = _synthetic_response_created_envelope(failed_payload)
        if synthetic_created is not None:
            if sequence_number is not None:
                synthetic_created["sequence_number"] = sequence_number
            blocks.append(format_sse_event(synthetic_created))
    blocks.append(format_sse_event(failed_payload))
    return blocks


def _public_response_failed_payload_from_error(payload: dict[str, JsonValue]) -> dict[str, JsonValue]:
    envelope = _parse_event_error_envelope(payload)
    error = envelope.error
    if error is None:
        error = _default_error_envelope().error
    assert error is not None
    message = error.message
    raw_message = payload.get("message")
    if isinstance(raw_message, str) and raw_message.strip():
        if not message or message == "Upstream error":
            message = raw_message.strip()
    error_type = error.type
    if not error_type:
        raw_error_type = payload.get("error_type")
        if isinstance(raw_error_type, str) and raw_error_type.strip():
            error_type = raw_error_type.strip()
    return cast(
        dict[str, JsonValue],
        response_failed_event(
            error.code or "upstream_error",
            message or "Upstream error",
            error_type or "server_error",
            response_id=response_id_from_payload(payload) or f"resp_{error.code or 'upstream_error'}",
            error_param=error.param_state,
        ),
    )


_REPLAYABLE_PUBLIC_PRE_CREATED_EVENT_TYPES = frozenset(
    {
        "response.output_text.delta",
        "response.output_text.done",
        "response.content_part.done",
        "response.refusal.delta",
        "response.refusal.done",
    }
)


_INDEXED_PRE_CREATED_LIFECYCLE_EVENT_TYPES = frozenset(
    {
        "response.output_item.added",
        "response.output_item.done",
        "response.content_part.added",
    }
)


def _pre_created_buffer_has_indexed_lifecycle(payloads: list[dict[str, JsonValue]]) -> bool:
    for payload in payloads:
        event_type = payload.get("type")
        if isinstance(event_type, str) and event_type in _INDEXED_PRE_CREATED_LIFECYCLE_EVENT_TYPES:
            return True
        if isinstance(payload.get("output_index"), int) or isinstance(payload.get("item_id"), str):
            return True
    return False


def _legacy_pre_created_replay_payloads(
    payloads: list[dict[str, JsonValue]],
    *,
    response_id: str | None,
    seen_text_delta_keys: set[tuple[str | None, int | None]],
) -> list[dict[str, JsonValue]]:
    replay_payloads: list[dict[str, JsonValue]] = []
    if not payloads:
        return replay_payloads

    item_id = _synthetic_pre_created_item_id(response_id)
    output_index = 0
    content_index = 0
    text_item_opened = False
    text_parts: list[str] = []
    final_text: str | None = None

    def open_text_item() -> None:
        nonlocal text_item_opened
        if text_item_opened:
            return
        output_item_added = cast(
            dict[str, JsonValue],
            {
                "type": "response.output_item.added",
                "output_index": output_index,
                "item": {
                    "id": item_id,
                    "type": "message",
                    "role": "assistant",
                    "status": "in_progress",
                    "content": [],
                },
            },
        )
        replay_payloads.append(output_item_added)
        content_part_added = cast(
            dict[str, JsonValue],
            {
                "type": "response.content_part.added",
                "output_index": output_index,
                "content_index": content_index,
                "item_id": item_id,
                "part": {"type": "output_text", "text": ""},
            },
        )
        replay_payloads.append(content_part_added)
        text_item_opened = True

    for payload in payloads:
        event_type = payload.get("type")
        if not isinstance(event_type, str) or event_type not in _REPLAYABLE_PUBLIC_PRE_CREATED_EVENT_TYPES:
            continue
        if event_type in {"response.output_text.delta", "response.refusal.delta"}:
            delta = payload.get("delta")
            if not isinstance(delta, str):
                continue
            open_text_item()
            text_parts.append(delta)
            normalized = dict(payload)
            normalized["output_index"] = output_index
            normalized["content_index"] = content_index
            normalized["item_id"] = item_id
            normalized.setdefault("logprobs", [])
            replay_payloads.append(normalized)
            seen_text_delta_keys.add((item_id, output_index))
            continue
        if event_type in {"response.output_text.done", "response.refusal.done"}:
            text = payload.get("text")
            if not isinstance(text, str):
                text = "".join(text_parts)
            open_text_item()
            final_text = text
            normalized = dict(payload)
            normalized["output_index"] = output_index
            normalized["content_index"] = content_index
            normalized["item_id"] = item_id
            normalized.setdefault("logprobs", [])
            replay_payloads.append(normalized)
            continue
        part = payload.get("part")
        if is_json_mapping(part) and part.get("type") in _PUBLIC_RESPONSE_TEXT_PART_TYPES:
            text = part.get("text")
            if isinstance(text, str):
                final_text = text
            open_text_item()
            normalized = dict(payload)
            normalized["output_index"] = output_index
            normalized["content_index"] = content_index
            normalized["item_id"] = item_id
            replay_payloads.append(normalized)
        else:
            # Preserve legacy unindexed non-text content_part.done events for
            # raw SSE clients. They are not used to assemble SDK output.
            replay_payloads.append(payload)

    if text_item_opened:
        seen_text_delta_keys.add((None, output_index))
        text = final_text if final_text is not None else "".join(text_parts)
        output_item_done = cast(
            dict[str, JsonValue],
            {
                "type": "response.output_item.done",
                "output_index": output_index,
                "item": {
                    "id": item_id,
                    "type": "message",
                    "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "text": text}],
                },
            },
        )
        replay_payloads.append(output_item_done)
    return replay_payloads


def _public_event_sequence(payload: Mapping[str, JsonValue]) -> int | None:
    sequence = payload.get("sequence_number")
    return sequence if isinstance(sequence, int) and not isinstance(sequence, bool) else None


def _response_id_from_event_payload(payload: Mapping[str, JsonValue]) -> str | None:
    response = payload.get("response")
    if not is_json_mapping(response):
        return None
    response_id = response.get("id")
    return response_id if isinstance(response_id, str) and response_id else None


def _synthetic_pre_created_item_id(response_id: str | None) -> str:
    if response_id:
        return f"msg_{response_id}_precreated"
    return "msg_precreated"


def _has_canonical_event_framing(event_block: str, event_type: JsonValue) -> bool:
    """True when the block already carries the ``event: <type>`` line that
    format_sse_event would emit (or the payload has no type, where canonical
    framing is data-only). Any SSE line ending (LF, CRLF, or CR) after the
    event line counts: unchanged-event pass-through must not depend on the
    source's terminator style."""
    if not isinstance(event_type, str) or not event_type:
        return event_block.startswith("data: ")
    prefix = f"event: {event_type}"
    if not event_block.startswith(prefix):
        return False
    rest = event_block[len(prefix) :]
    return rest.startswith(("\n", "\r"))


def _normalize_public_stream_payload(
    payload: dict[str, JsonValue],
    *,
    enforce_openai_sdk_contract: bool = True,
) -> tuple[dict[str, JsonValue] | None, str | None]:
    event_type = classify_event_type(payload)
    if event_type == "response.reasoning_summary_text.done" and isinstance(payload.get("text"), str):
        normalized_payload = dict(payload)
        normalized_payload["text"] = _strip_blank_html_comment_lines(cast(str, payload["text"]))
        return normalized_payload, None
    if event_type in {"response.reasoning_summary_part.added", "response.reasoning_summary_part.done"}:
        part = payload.get("part")
        if is_json_mapping(part) and part.get("type") == "summary_text" and isinstance(part.get("text"), str):
            normalized_part = dict(part)
            normalized_part["text"] = _strip_blank_html_comment_lines(cast(str, part["text"]))
            normalized_payload = dict(payload)
            normalized_payload["part"] = normalized_part
            return normalized_payload, None
    # Public Responses streams accept the response.* and error families.
    # Upstream diagnostics such as codex.rate_limits and
    # responsesapi.websocket_timing break strict event deserializers.
    # Native Codex requests disable this contract and retain vendor events.
    if (
        enforce_openai_sdk_contract
        and isinstance(event_type, str)
        and event_type != "error"
        and event_type != "codex_lb.warning"
        and not event_type.startswith("response.")
    ):
        return None, None
    if event_type == "error" or (enforce_openai_sdk_contract and event_type == "response.failed"):
        if event_type == "error":
            parsed_error = _parse_event_error_envelope(payload)
        else:
            response = payload.get("response")
            nested_error = response.get("error") if isinstance(response, dict) else None
            parsed_error = _parse_event_error_envelope({"error": nested_error})
        if enforce_openai_sdk_contract and _is_previous_response_not_found_public_error(parsed_error.error):
            response_id = _response_id_from_event_payload(payload) if event_type == "response.failed" else None
            return (
                cast(
                    dict[str, JsonValue],
                    response_failed_event(
                        "stream_incomplete",
                        PREVIOUS_RESPONSE_STREAM_INCOMPLETE_MESSAGE,
                        response_id=response_id,
                    ),
                ),
                None,
            )
        if event_type == "error":
            return _sanitize_public_stream_error_payload(payload), None
    if event_type == "response.failed":
        return _sanitize_public_stream_error_payload(payload), None
    if event_type in ("response.completed", "response.incomplete"):
        response = payload.get("response")
        if not is_json_mapping(response):
            return (
                cast(
                    dict[str, JsonValue],
                    response_failed_event(
                        "invalid_json",
                        _public_contract_error_message("invalid_json"),
                    ),
                ),
                "invalid_json",
            )
        normalized_response, violation_kind = _normalize_public_response_mapping(response)
        if normalized_response is None:
            error_kind = violation_kind or "invalid_output_item"
            return (
                cast(
                    dict[str, JsonValue],
                    response_failed_event(
                        error_kind,
                        _public_contract_error_message(error_kind),
                    ),
                ),
                error_kind,
            )
        normalized_payload = dict(payload)
        normalized_payload["response"] = normalized_response
        return normalized_payload, violation_kind
    if event_type in ("response.output_item.added", "response.output_item.done"):
        item = payload.get("item")
        if not is_json_mapping(item):
            return None, "invalid_output_item"
        normalized_item = _normalize_public_output_item(item)
        if normalized_item is None:
            return None, "invalid_output_item"
        normalized_payload = dict(payload)
        normalized_payload["item"] = normalized_item
        violation_kind = None
        item_type = item.get("type")
        if isinstance(item_type, str) and not _is_public_passthrough_output_item_type(item_type):
            violation_kind = "invalid_output_item"
        return normalized_payload, violation_kind
    return payload, None


def _sanitize_public_stream_error_payload(payload: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """Normalize or omit malformed ``error.param`` at the public boundary."""

    event_type = classify_event_type(payload)
    if event_type == "error":
        normalized = payload
        error_value = payload.get("error")
        if is_json_mapping(error_value):
            sanitized_error = sanitize_public_error_detail(error_value)
            if sanitized_error != error_value:
                normalized = dict(normalized)
                normalized["error"] = sanitized_error
        if "param" in payload:
            sanitized = dict(normalized)
            public_param = normalize_public_error_param(OpenAIErrorParam(True, payload["param"]))
            if public_param is None:
                sanitized.pop("param", None)
            else:
                sanitized["param"] = public_param
            if sanitized != normalized:
                normalized = sanitized
        return normalized

    if event_type != "response.failed":
        return payload
    normalized = payload
    response_value = payload.get("response")
    if is_json_mapping(response_value):
        error_value = response_value.get("error")
        if is_json_mapping(error_value):
            sanitized_error = sanitize_public_error_detail(error_value)
            if sanitized_error != error_value:
                normalized_response = dict(response_value)
                normalized_response["error"] = sanitized_error
                normalized = dict(normalized)
                normalized["response"] = normalized_response
    if "param" in payload:
        sanitized = dict(normalized)
        public_param = normalize_public_error_param(OpenAIErrorParam(True, payload["param"]))
        if public_param is None:
            sanitized.pop("param", None)
        else:
            sanitized["param"] = public_param
        if sanitized != normalized:
            normalized = sanitized
    return normalized


def _synthetic_response_created_envelope(
    payload: Mapping[str, JsonValue],
) -> dict[str, JsonValue] | None:
    """Synthesize a ``response.created`` SSE payload from a non-created event.

    Used by ``_normalize_public_responses_stream`` when the upstream's first
    standard event is not ``response.created`` (for example, the Codex backend
    sometimes jumps straight to ``response.failed`` when upstream rejects the
    request mid-stream). The OpenAI Responses SSE contract requires
    ``response.created`` to be the first event the stream emits — the OpenAI
    Python SDK's ``ResponseStreamState._create_initial_response`` raises
    ``RuntimeError`` otherwise.

    Returns ``None`` when no ``response`` envelope is available on the source
    event (in that case the caller forwards the event verbatim; the SDK
    consumer will still see a parser error, but the stream contract is at
    least not silently violated by our synthesis logic).
    """
    response = payload.get("response")
    if not is_json_mapping(response):
        return None
    created_envelope: dict[str, JsonValue] = dict(response)
    created_envelope["status"] = "in_progress"
    created_envelope["output"] = []
    synthetic: dict[str, JsonValue] = {
        "type": "response.created",
        "response": created_envelope,
    }
    sequence_number = payload.get("sequence_number")
    if isinstance(sequence_number, int):
        synthetic["sequence_number"] = sequence_number
    return synthetic


def _synthetic_text_delta_events(
    payload: Mapping[str, JsonValue],
    seen_text_delta_keys: set[tuple[str | None, int | None]],
) -> list[dict[str, JsonValue]]:
    event_type = payload.get("type")
    if event_type == "response.output_item.done":
        output_index = payload.get("output_index")
        item = payload.get("item")
        if isinstance(output_index, int) and is_json_mapping(item):
            synthetic = _synthetic_text_delta_for_output_item(output_index, item, seen_text_delta_keys)
            return [synthetic] if synthetic is not None else []
    if event_type not in {"response.completed", "response.incomplete"}:
        return []
    response = payload.get("response")
    if not is_json_mapping(response):
        return []
    output = response.get("output")
    if not isinstance(output, list):
        return []

    synthetic_events: list[dict[str, JsonValue]] = []
    for output_index, item in enumerate(output):
        if not is_json_mapping(item):
            continue
        synthetic = _synthetic_text_delta_for_output_item(output_index, item, seen_text_delta_keys)
        if synthetic is not None:
            synthetic_events.append(synthetic)
    return synthetic_events


def _synthetic_text_delta_for_output_item(
    output_index: int,
    item: Mapping[str, JsonValue],
    seen_text_delta_keys: set[tuple[str | None, int | None]],
) -> dict[str, JsonValue] | None:
    normalized_item = _normalize_public_output_item(item)
    if normalized_item is None:
        return None
    if normalized_item.get("type") != "message":
        return None
    text = _extract_public_output_item_text(normalized_item)
    if text is None:
        return None
    key = _output_item_stream_key(output_index, normalized_item)
    if _seen_text_delta_for_output_item(key, seen_text_delta_keys):
        return None
    seen_text_delta_keys.add(key)

    event: dict[str, JsonValue] = {
        "type": "response.output_text.delta",
        "output_index": output_index,
        "content_index": 0,
        "delta": text,
    }
    item_id = normalized_item.get("id")
    if isinstance(item_id, str) and item_id:
        event["item_id"] = item_id
    return event


def _text_delta_stream_key(payload: Mapping[str, JsonValue]) -> tuple[str | None, int | None]:
    item_id = payload.get("item_id")
    output_index = payload.get("output_index")
    return (
        item_id if isinstance(item_id, str) and item_id else None,
        output_index if isinstance(output_index, int) else None,
    )


def _output_item_stream_key(
    output_index: int,
    item: Mapping[str, JsonValue],
) -> tuple[str | None, int | None]:
    item_id = item.get("id")
    return (item_id if isinstance(item_id, str) and item_id else None, output_index)


def _seen_text_delta_for_output_item(
    key: tuple[str | None, int | None],
    seen_text_delta_keys: set[tuple[str | None, int | None]],
) -> bool:
    item_id, output_index = key
    return any(
        candidate in seen_text_delta_keys
        for candidate in (
            key,
            (item_id, None) if item_id is not None else None,
            (None, output_index) if output_index is not None else None,
            (None, None),
        )
        if candidate is not None
    )


def _normalize_public_response_mapping(
    response: Mapping[str, JsonValue],
    output_items: dict[int, dict[str, JsonValue]] | None = None,
) -> tuple[dict[str, JsonValue] | None, str | None]:
    merged = _merge_collected_output_items(response, output_items or {})
    output = merged.get("output")
    if not isinstance(output, list):
        return merged, None
    normalized_output: list[JsonValue] = []
    dropped_items = 0
    for item in output:
        if not is_json_mapping(item):
            dropped_items += 1
            continue
        normalized_item = _normalize_public_output_item(item)
        if normalized_item is None:
            dropped_items += 1
            continue
        normalized_output.append(normalized_item)
    if output and not normalized_output:
        _record_public_contract_violation("invalid_output_item")
        return None, "invalid_output_item"
    normalized = dict(merged)
    normalized["output"] = normalized_output
    if dropped_items:
        _record_public_contract_violation("invalid_output_item")
        return normalized, "invalid_output_item"
    return normalized, None


def _normalize_public_output_item(item: Mapping[str, JsonValue]) -> dict[str, JsonValue] | None:
    item_type = item.get("type")
    if item_type == "reasoning":
        return _normalize_reasoning_output_item(item)
    if isinstance(item_type, str) and _is_public_passthrough_output_item_type(item_type):
        return dict(item)
    text_value = _extract_public_output_item_text(item)
    if text_value is None:
        return None
    normalized: dict[str, JsonValue] = {
        "type": "message",
        "role": "assistant",
        "status": item.get("status") if isinstance(item.get("status"), str) else "completed",
        "content": [{"type": "output_text", "text": text_value}],
    }
    item_id = item.get("id")
    if isinstance(item_id, str) and item_id:
        normalized["id"] = item_id
    return normalized


def _normalize_reasoning_output_item(item: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    """Remove renderer-only blank HTML comments from reasoning summaries.

    Recent Codex reasoning summaries can include a standalone ``<!-- -->``
    markdown placeholder after the visible summary heading. The Codex TUI renders
    reasoning summary text directly, so proxying that inert marker verbatim makes
    it visible between tool calls. Limit the cleanup to reasoning summary text so
    assistant/user-visible content and non-empty HTML comments remain untouched.
    """

    normalized = dict(item)
    summary = item.get("summary")
    if not isinstance(summary, list):
        return normalized

    normalized_summary: list[JsonValue] = []
    changed = False
    for part in summary:
        if not is_json_mapping(part):
            normalized_summary.append(part)
            continue
        text = part.get("text")
        if part.get("type") != "summary_text" or not isinstance(text, str):
            normalized_summary.append(dict(part))
            continue
        cleaned = _strip_blank_html_comment_lines(text)
        normalized_part = dict(part)
        normalized_part["text"] = cleaned
        normalized_summary.append(normalized_part)
        changed = changed or cleaned != text

    if changed:
        normalized["summary"] = normalized_summary
    return normalized


async def _normalize_reasoning_summary_stream(stream: AsyncIterator[str]) -> AsyncIterator[str]:
    pending: dict[tuple[str | None, int | None, int | None], list[tuple[dict[str, JsonValue], str]]] = {}

    def flush(key: tuple[str | None, int | None, int | None]) -> list[str]:
        entries = pending.pop(key, [])
        text = "".join(cast(str, payload.get("delta")) for payload, _ in entries)
        cleaned = _strip_blank_html_comment_lines(text)
        if cleaned == text:
            # Nothing changed: replay the original upstream blocks instead of
            # re-serializing every buffered payload.
            return [raw_block for _, raw_block in entries]
        if not cleaned or not entries:
            return []
        normalized = dict(entries[0][0])
        normalized["delta"] = cleaned
        return [format_sse_event(normalized)]

    try:
        async for event_block in stream:
            payload = _parse_sse_payload(event_block)
            if payload is None:
                yield event_block
                continue
            # Error frames can omit the discriminator and carry only ``error``;
            # classify those as terminal so a pending reasoning candidate flushes
            # before the frame is forwarded.
            event_type = classify_event_type(payload)
            event_key = _reasoning_summary_delta_key(payload)
            if (
                pending
                and not _is_reasoning_summary_interleavable_event(event_type)
                and not (
                    event_type in _REASONING_SUMMARY_DELTA_TYPES | _REASONING_SUMMARY_DONE_TYPES
                    and event_key in pending
                )
            ):
                for pending_key in tuple(pending):
                    for buffered in flush(pending_key):
                        yield buffered
            if event_type in _REASONING_SUMMARY_DELTA_TYPES:
                delta = payload.get("delta")
                if not isinstance(delta, str):
                    yield event_block
                    continue
                key = event_key
                if key in pending:
                    pending[key].append((payload, event_block))
                    buffered_text = "".join(cast(str, item.get("delta")) for item, _ in pending[key])
                    if _strip_blank_html_comment_lines(buffered_text) != buffered_text:
                        for buffered in flush(key):
                            yield buffered
                        continue
                    if _could_be_blank_html_comment_line(buffered_text):
                        continue
                    for buffered in flush(key):
                        yield buffered
                    continue
                cleaned_delta = _strip_blank_html_comment_lines(delta)
                if cleaned_delta != delta:
                    normalized_payload = dict(payload)
                    normalized_payload["delta"] = cleaned_delta
                    yield format_sse_event(normalized_payload)
                    continue
                if _could_be_blank_html_comment_line(delta):
                    pending[key] = [(payload, event_block)]
                    continue
                yield event_block
                continue
            if event_type in _REASONING_SUMMARY_DONE_TYPES:
                key = event_key
                for buffered in flush(key):
                    yield buffered
            elif event_type in _PUBLIC_RESPONSE_STREAM_TERMINAL_TYPES:
                for key in tuple(pending):
                    for buffered in flush(key):
                        yield buffered
            yield event_block

        for key in tuple(pending):
            for buffered in flush(key):
                yield buffered
    finally:
        # Close the normalizer below this wrapper so a downstream early return
        # reaches the retry generator and releases its account leases.
        await _close_responses_stream_best_effort(stream, action="reasoning summary")


def _is_public_passthrough_output_item_type(item_type: str) -> bool:
    if item_type in _PUBLIC_RESPONSE_OUTPUT_ITEM_TYPES:
        return True
    return item_type.endswith("_call") or item_type.endswith("_call_output")


def _extract_public_output_item_text(item: Mapping[str, JsonValue]) -> str | None:
    direct_text = item.get("text")
    if isinstance(direct_text, str) and direct_text:
        return direct_text
    content = item.get("content")
    if is_json_mapping(content):
        content_parts: list[Mapping[str, JsonValue]] = [content]
    elif isinstance(content, list):
        content_parts = [part for part in content if is_json_mapping(part)]
    else:
        content_parts = []
    parts: list[str] = []
    for part in content_parts:
        part_type = part.get("type")
        if isinstance(part_type, str) and part_type in _PUBLIC_RESPONSE_TEXT_PART_TYPES:
            text = part.get("text")
            if isinstance(text, str) and text:
                parts.append(text)
                continue
        text = part.get("text")
        if isinstance(text, str) and text:
            parts.append(text)
    if parts:
        return "".join(parts)
    summary = item.get("summary")
    if isinstance(summary, str) and summary:
        return summary
    return None


def _looks_like_sse_data_block(event_block: str) -> bool:
    """True when the block contains an SSE ``data`` field line.

    Inspects complete field lines instead of substring matching, so field
    values containing the literal ``data:`` (for example ``id: data:1``) do
    not count as data, while the valid empty-field form (a bare ``data``
    line) does. Lines are split only on the CR / LF / CRLF endings SSE
    recognizes: ``str.splitlines`` would also split on Unicode separators
    such as U+2028, which are legal inside field values.
    """
    for line in event_block.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line == "data" or line.startswith("data:"):
            return True
    return False


def _looks_like_sse_comment_block(event_block: str) -> bool:
    if event_block.startswith(("event: ", "data: ")):
        # Canonical event blocks open with a field line, which is neither
        # blank nor a comment; skip the per-line scan on the hot path.
        return False
    return bool(event_block.strip()) and all(
        not line.strip() or line.lstrip().startswith(":") for line in event_block.splitlines()
    )


def _public_contract_error_message(kind: str) -> str:
    if kind == "invalid_json":
        return "Responses stream produced an invalid JSON payload"
    if kind == "invalid_output_item":
        return "Responses stream produced unsupported output items"
    if kind == "upstream_stream_truncated":
        return "Responses stream ended before a terminal event"
    if kind == "stream_incomplete":
        return "Upstream stream ended before response.completed"
    return "Responses stream violated the public contract"


def _public_contract_error_envelope(kind: str, message: str) -> OpenAIErrorEnvelopeModel:
    _record_public_contract_violation(kind)
    return OpenAIErrorEnvelopeModel(
        error=OpenAIError(
            message=message,
            type="server_error",
            code=kind,
        )
    )


def _record_public_contract_violation(kind: str) -> None:
    logger.warning("bridge_public_contract_violation kind=%s", kind)
    if PROMETHEUS_AVAILABLE and bridge_public_contract_error_total is not None:
        bridge_public_contract_error_total.labels(kind=kind).inc()


def _parse_event_error_envelope(payload: dict[str, JsonValue]) -> OpenAIErrorEnvelopeModel:
    error_value = payload.get("error")
    if not isinstance(error_value, dict):
        return _default_error_envelope()
    parsed = _parse_openai_error({"error": error_value})
    return _error_envelope_from_response(parsed)


def _default_error_envelope() -> OpenAIErrorEnvelopeModel:
    return OpenAIErrorEnvelopeModel(
        error=OpenAIError(
            message="Upstream error",
            type="server_error",
            code="upstream_error",
        )
    )


def _parse_error_envelope(payload: JsonValue | OpenAIErrorEnvelope) -> OpenAIErrorEnvelopeModel:
    if not isinstance(payload, dict):
        return _default_error_envelope()
    if payload.get("type") == "error":
        return _parse_event_error_envelope(cast(dict[str, JsonValue], payload))
    error_value = payload.get("error")
    if not isinstance(error_value, dict):
        return _default_error_envelope()
    parsed = _parse_openai_error({"error": error_value})
    return _error_envelope_from_response(parsed)


def _openai_invalid_transcription_model_error(model: str) -> OpenAIErrorEnvelope:
    error = openai_error(
        "invalid_request_error",
        (
            f"Unsupported transcription model '{model}'. Use '{_TRANSCRIPTION_MODEL}' for the subscription-backed "
            "transcription route, or configure an enabled OpenAI-compatible model source with Audio Transcriptions "
            "support for this model."
        ),
        error_type="invalid_request_error",
    )
    error["error"]["param"] = "model"
    return error


def _error_envelope_from_response(error_value: OpenAIError | None) -> OpenAIErrorEnvelopeModel:
    if error_value is None:
        return _default_error_envelope()
    return OpenAIErrorEnvelopeModel(error=error_value)


def _sanitize_public_error_model(error_value: OpenAIError | None) -> OpenAIError | None:
    """Copy an error model with only a client-safe ``param`` value."""

    if error_value is None or not error_value.param_state.present:
        return error_value
    normalized_param = normalize_public_error_param(error_value.param_state)
    sanitized = error_value.model_copy(update={"param": normalized_param})
    # Internal classifiers may run after a public copy has been made; retain
    # the wire-level presence/raw value on the private state.
    sanitized.set_param_state(error_value.param_state)
    return sanitized


def _sanitize_public_error_envelope(envelope: OpenAIErrorEnvelopeModel) -> OpenAIErrorEnvelopeModel:
    error = envelope.error
    sanitized = _sanitize_public_error_model(error)
    if sanitized is error:
        return envelope
    return OpenAIErrorEnvelopeModel(error=sanitized)


def _is_previous_response_not_found_public_error(error_value: OpenAIError | None) -> bool:
    if error_value is None:
        return False
    return is_previous_response_not_found_public_shape(
        code=error_value.code,
        param=_openai_error_param(error_value),
        message=error_value.message,
    )


def _mask_previous_response_not_found_error(
    envelope: OpenAIErrorEnvelopeModel,
    *,
    default_status: int | None = None,
) -> tuple[int, OpenAIErrorEnvelopeModel]:
    if not _is_previous_response_not_found_public_error(envelope.error):
        return (
            default_status if default_status is not None else _status_for_error(envelope.error),
            _sanitize_public_error_envelope(envelope),
        )
    return (
        502,
        OpenAIErrorEnvelopeModel(
            error=OpenAIError(
                message=PREVIOUS_RESPONSE_STREAM_INCOMPLETE_MESSAGE,
                type="server_error",
                code="stream_incomplete",
            )
        ),
    )


def _status_for_error(error_value: OpenAIError | None) -> int:
    if error_value and error_value.code == "previous_response_not_found":
        return 502
    if error_value and error_value.code == HTTP_BRIDGE_EVENTLESS_TIMEOUT_CODE:
        # The bridge never matched a response.created event upstream, so this
        # is our availability problem: 503, not a 502 that claims the upstream
        # returned a bad response. Retry safety depends on whether the bridge
        # observed unmatched upstream liveness before timing out.
        return 503
    if error_value and error_value.code in _UNAVAILABLE_SELECTION_ERROR_CODES:
        return 503
    if error_value and error_value.code in {"rate_limit_exceeded", "insufficient_quota", *UPSTREAM_USAGE_LIMIT_CODES}:
        return 429
    if error_value and error_value.code in {"invalid_api_key", "invalid_authentication", "token_invalidated"}:
        return 401
    if error_value and error_value.code in DETERMINISTIC_CLIENT_ERROR_CODES:
        return 400
    if error_value and error_value.type == "authentication_error":
        return 401
    if error_value and error_value.type == "invalid_request_error":
        return 400
    if error_value and error_value.type in {"rate_limit_error", "usage_limit_reached", "insufficient_quota"}:
        return 429
    return 502
