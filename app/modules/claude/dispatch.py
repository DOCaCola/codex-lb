"""Authorize and prepare one Claude attempt before acquiring transport ownership."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Literal

from app.core.crypto import TokenEncryptor
from app.core.types import JsonValue
from app.db.models import ModelSource
from app.modules.api_keys.service import ApiKeyData
from app.modules.claude.auth import ClaudeAuth
from app.modules.claude.billing import has_signature, require_intact
from app.modules.claude.cache_lineage import CACHE_DIAGNOSIS_BETA, CACHE_LINEAGE, DiagnosticsTicket
from app.modules.claude.caching import (
    CONTEXT_MANAGEMENT_BETA,
    EXTENDED_CACHE_TTL_BETA,
    cache_translated,
    retain_thinking,
)
from app.modules.claude.client import ClaudeClient
from app.modules.claude.credentials import ClaudeError
from app.modules.claude.failover import SendBudget
from app.modules.claude.identity import ClaudeIdentityChanged
from app.modules.claude.profile import MID_SYSTEM_BETA, RequestProfile, recognize_native
from app.modules.claude.protocol import (
    ADVANCED_TOOL_USE_BETA,
    INLINE_TOOLS_BETA,
    MID_CONVERSATION_TOOL_CHANGES_BETA,
    THINKING_DISPLAY_UPDATES_BETA,
    defers_tools,
    inlines_tools,
)
from app.modules.claude.recovery import THINKING_BINDING_BETA, bind_replayed_thinking
from app.modules.claude.repository import ClaudeRepository
from app.modules.claude.request import cache_feature_betas, has_native_identity, project_request, unforce_tool_choice
from app.modules.claude.resources import ResourceScope, resolve_origins, resource_ids
from app.modules.claude.routing import ClaudePoolUnavailable, select_account
from app.modules.claude.schemas import CLAUDE_BASE_URL, AccountState, ClaudePlanType
from app.modules.claude.session import NativeSessionBinding, NativeSessionOwnership
from app.modules.claude.subscription import subscription_plan
from app.modules.claude.threads import MessageThread, ThreadNotFound
from app.modules.claude.version import ClaudeVersionService
from app.modules.claude.wire_identity import has_helper_identity, project_session, session_metadata

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PreparedClaudeRequest:
    source: ModelSource = field(repr=False)
    url: str
    profile: RequestProfile
    headers: dict[str, str] = field(repr=False)
    body: dict[str, JsonValue] = field(repr=False)
    transformations: tuple[str, ...]
    logical_body: dict[str, JsonValue] = field(repr=False)
    conversation_id: str
    credential_generation: int
    plan_type: ClaudePlanType
    native_binding: NativeSessionBinding | None
    identity_generation: int = 1
    budget: SendBudget = field(default_factory=SendBudget, compare=False)
    require_complete_history: bool = False
    reasoning_effort: str | None = None
    session_id: str | None = None
    diagnostics: DiagnosticsTicket | None = None
    ingress_body: bytes | None = field(default=None, repr=False)


class ClaudeDispatchPreparer:
    def __init__(self, repository: ClaudeRepository, client: ClaudeClient | None = None) -> None:
        self.repository = repository
        self.auth = ClaudeAuth(repository, client or ClaudeClient(), TokenEncryptor())

    async def prepare(
        self,
        logical: dict[str, JsonValue],
        api_key: ApiKeyData | None,
        *,
        conversation_id: str,
        incoming_headers: Mapping[str, str],
        endpoint: Literal["messages", "count_tokens"],
        translated: bool,
        ingress_body: bytes | None = None,
        owner_source_id: str | None = None,
        excluded_source_ids: frozenset[str] = frozenset(),
        reasoning_effort: str | None = None,
    ) -> PreparedClaudeRequest:
        model = logical.get("model")
        if not isinstance(model, str) or not model.startswith("anthropic/"):
            raise ClaudeError("Native Claude dispatch requires a selected anthropic/ model")
        if "stream" in logical and not isinstance(logical["stream"], bool):
            raise ClaudeError("Claude stream must be a boolean")
        if endpoint == "count_tokens" and "stream" in logical:
            raise ClaudeError("Claude count_tokens does not support streaming")
        metadata_identity = session_metadata(logical)
        thread = MessageThread.parse(logical) if not translated and endpoint == "messages" else None
        client_headers = {key.lower(): value for key, value in incoming_headers.items()}
        client_session = client_headers.get("x-claude-code-session-id")
        if metadata_identity is not None and client_session and client_session != metadata_identity["session_id"]:
            raise ClaudeError("Claude session header and metadata disagree")
        session = self.repository.session
        if not translated:
            output_config = logical.get("output_config")
            configured_effort = output_config.get("effort") if isinstance(output_config, dict) else None
            thinking = logical.get("thinking")
            if isinstance(thinking, dict) and thinking.get("type") == "disabled":
                reasoning_effort = "none"
            elif isinstance(configured_effort, str):
                reasoning_effort = configured_effort
            elif isinstance(thinking, dict) and thinking.get("type") == "enabled":
                reasoning_effort = {4096: "low", 8192: "medium", 16384: "high", 32000: "max"}.get(
                    thinking.get("budget_tokens"), "custom"
                )
        native_ownership = None
        retained_owner = None
        preferred_owner = None
        requires_owner = False
        resource_keys: tuple[str, ...] = ()
        scope = ResourceScope(api_key.id if api_key else "anonymous", model)
        server_keys: tuple[str, ...] = ()
        thread_keys: tuple[str, ...] = ()

        async def resource_owners() -> set[str | None]:
            # Thread state answers with the replayable thread_not_found contract.
            owners: set[str | None] = set()
            if thread is not None and thread_keys:
                owners.add(await thread.owner(session, scope))
            if server_keys:
                owners.add(await resolve_origins(session, server_keys))
            return owners

        thread_only = False
        if not translated or endpoint == "messages":
            native_ownership = NativeSessionOwnership(
                session,
                client_scope=api_key.id if api_key else "anonymous",
                conversation_id=conversation_id,
                model=model,
            )
            server_keys = () if translated else scope.keys(resource_ids(logical))
            thread_keys = thread.keys(scope) if thread is not None else ()
            owners = await resource_owners()
            if len(owners) > 1:
                raise ClaudeError("Native Claude history contains conflicting resource owners")
            requires_owner = bool(owners)
            if requires_owner:
                owner_source_id = owners.pop()
            resource_keys = server_keys + thread_keys
            thread_only = bool(thread_keys) and not server_keys
            retained_owner = await native_ownership.owner()
            preferred_owner = retained_owner
            if not requires_owner and retained_owner is None and metadata_identity is not None:
                parent = metadata_identity.get("parent_session_id")
                if isinstance(parent, str):
                    preferred_owner = await NativeSessionOwnership(
                        session,
                        client_scope=api_key.id if api_key else "anonymous",
                        conversation_id=parent,
                        model=model,
                    ).owner()
        try:
            account = await select_account(
                session,
                model,
                api_key,
                conversation_id=conversation_id,
                owner_source_id=owner_source_id,
                preferred_source_id=preferred_owner,
                excluded_source_ids=excluded_source_ids,
                require_streaming=logical.get("stream") is True,
                reasoning_effort=reasoning_effort,
            )
        except ClaudePoolUnavailable as exc:
            # The client still holds the thread's full history, so a replay
            # moves it losslessly; other account-bound state cannot move.
            if exc.code != "previous_response_owner_unavailable" or not thread_only:
                raise
            logger.info("claude_thread_replay_requested reason=owner_unavailable source_id=%s", owner_source_id)
            raise ThreadNotFound(
                "thread_not_found: the account holding this thread is unavailable; resend full history"
            ) from exc
        if endpoint == "messages":
            limit = logical.get("max_tokens")
            selected_model = next(row for row in account.source.models if row.model == model)
            assert selected_model.max_output_tokens is not None  # Catalog projection gates eligibility.
            if (
                not isinstance(limit, int)
                or isinstance(limit, bool)
                or limit <= 0
                or limit > selected_model.max_output_tokens
            ):
                raise ClaudeError("Claude max_tokens must be positive and within the model output capability")
        if native_ownership is not None and endpoint == "messages":
            reason = (
                "resource_owner"
                if requires_owner
                else "session_affinity"
                if account.source_id == retained_owner
                else "parent_affinity"
                if account.source_id == preferred_owner
                else "eligible_rebind"
                if retained_owner is not None
                else "new_session"
            )
            logger.info("claude_account_selected source_id=%s reason=%s", account.source_id, reason)
        identity = await ClaudeVersionService(session).snapshot()
        # Authorization and payload validation precede any token refresh.
        native = not translated and recognize_native(
            incoming_headers,
            version=identity.version,
            has_identity=has_native_identity(logical)
            or has_helper_identity(logical, incoming_headers, count_tokens=endpoint == "count_tokens"),
        )
        profile = RequestProfile.create(
            build=identity,
            source_id=account.source_id,
            client_scope=api_key.id if api_key else "anonymous",
            conversation_id=conversation_id,
            native=native,
        )
        if not translated and has_signature(logical) and (not native or ingress_body is None):
            raise ClaudeError("Signed Claude requests require byte-preserving native Messages passthrough")
        body = deepcopy(logical)
        body["model"] = model.removeprefix("anthropic/")
        projected = project_request(body, profile, endpoint=endpoint, translated=translated)
        transformations = projected.transformations
        if "cache_ttl_order" in transformations:
            logger.info("claude_cache_ttl_order_normalized source_id=%s", account.source_id)
        if unforce_tool_choice(projected.body):
            transformations += ("tool_choice_auto",)
            logger.info(
                "claude_tool_choice_projection source_id=%s model=%s reason=forced_unsupported",
                account.source_id,
                projected.body["model"],
            )
        retains_thinking = translated and retain_thinking(projected.body)
        if translated:
            cache_translated(projected.body, instruction_turn=projected.instruction_turn)
            transformations += ("translated_cache_boundaries",)
        identity_generation = AccountState.model_validate_json(account.state_json).identity_generation
        diagnostics = None
        if endpoint == "messages":
            # Helpers share their parent's session header, but have their own message chain.
            helper = native and has_helper_identity(logical, incoming_headers, count_tokens=False)
            if native:
                branch = (
                    client_headers.get("x-claude-code-agent-id"),
                    client_headers.get("x-claude-code-request-class"),
                    client_headers.get("x-claude-1p-request-class"),
                    (model, logical.get("max_tokens")) if helper else None,
                )
            else:
                branch = (
                    client_headers.get("x-codex-window-id"),
                    client_headers.get("x-codex-parent-thread-id"),
                    client_headers.get("x-openai-subagent"),
                )
            scope_key = json.dumps(
                [scope.client_scope, identity_generation, conversation_id, translated, native, branch]
            )
            if conversation_id == "source-responses":
                scope_key = profile.request_id
            diagnostics = CACHE_LINEAGE.begin_diagnostics(source_id=account.source_id, conversation_id=scope_key)
            if translated:
                projected.body["diagnostics"] = {"previous_message_id": diagnostics.previous_message_id}
                transformations += ("cache_diagnostics",)
            elif "diagnostics" in projected.body:
                supplied = projected.body["diagnostics"]
                if not isinstance(supplied, dict):
                    raise ClaudeError("Claude diagnostics must be an object")
                predecessor = supplied.get("previous_message_id")
                if predecessor is not None and (
                    not isinstance(predecessor, str) or not CACHE_LINEAGE.accepts_predecessor(diagnostics, predecessor)
                ):
                    raise ClaudeError("Claude diagnostic predecessor is unknown for this account, client or branch")
        elif "diagnostics" in projected.body:
            raise ClaudeError("Claude diagnostic continuity requires the Messages endpoint")
        if retains_thinking:
            transformations += ("thinking_retention",)
        if bind_replayed_thinking(projected.body):
            transformations += ("thinking_block_binding",)
        # Validate caller beta metadata before a potentially rotating grant is
        # touched; the actual token is inserted only after refresh succeeds.
        feature_betas = list(projected.feature_betas)
        if translated:
            feature_betas.append(EXTENDED_CACHE_TTL_BETA)
        if retains_thinking:
            feature_betas.append(CONTEXT_MANAGEMENT_BETA)
        if "diagnostics" in projected.body:
            feature_betas.append(CACHE_DIAGNOSIS_BETA)
        # Upstream rejects a binding without its beta, whoever supplied the binding.
        thinking = projected.body.get("thinking")
        if isinstance(thinking, dict) and "block_binding" in thinking:
            feature_betas.append(THINKING_BINDING_BETA)
        # The display, like a binding, is rejected without its beta.
        if isinstance(thinking, dict) and thinking.get("display") == "updates":
            feature_betas.append(THINKING_DISPLAY_UPDATES_BETA)
        if isinstance(thinking, dict) and thinking.get("type") in {"enabled", "adaptive"}:
            feature_betas.append("interleaved-thinking-2025-05-14")
        if defers_tools(projected.body):
            feature_betas.append(ADVANCED_TOOL_USE_BETA)
        if inlines_tools(projected.body):
            feature_betas.extend((MID_CONVERSATION_TOOL_CHANGES_BETA, INLINE_TOOLS_BETA))
        output = projected.body.get("output_config")
        if isinstance(output, dict):
            if "effort" in output:
                feature_betas.append("effort-2025-11-24")
            if "format" in output:
                feature_betas.append("structured-outputs-2025-12-15")
        messages = projected.body.get("messages")
        if isinstance(messages, list):
            for message in messages:
                if isinstance(message, dict) and message.get("role") == "system":
                    feature_betas.append(MID_SYSTEM_BETA)
                    if "clear_at" in message:
                        feature_betas.append("mid-conversation-system-clear-at-2026-08-21")
        if "context_management" in projected.body:
            feature_betas.append(CONTEXT_MANAGEMENT_BETA)
        if "safeguards" in projected.body:
            feature_betas.append("dangerous-tool-use-2026-09-03")
        feature_betas.extend(cache_feature_betas(projected.body))
        headers = profile.headers(
            "",
            endpoint=endpoint,
            incoming=incoming_headers,
            feature_betas=tuple(feature_betas),
            stream=projected.body.get("stream") is True,
        )
        source_id = account.source_id
        signed_account_uuid = account.provider_account_uuid
        if ingress_body is not None:
            if metadata_identity is not None:
                if signed_account_uuid is None:
                    raise ClaudeError("Signed Claude session metadata requires a verified serving account")
                project_session(
                    projected.body,
                    profile,
                    source_id=source_id,
                    account_uuid=signed_account_uuid,
                    client_scope=scope.client_scope,
                )
            require_intact(ingress_body, projected.body)
        snapshot = await self.auth.snapshot(source_id)
        # A pause or quota refresh may have committed while token
        # rotation was in flight. Re-read instead of using the earlier ORM view.
        session.expire_all()
        account = await select_account(
            session,
            model,
            api_key,
            conversation_id=conversation_id,
            owner_source_id=source_id,
            require_streaming=logical.get("stream") is True,
            reasoning_effort=reasoning_effort,
        )
        if resource_keys:
            # Resolution preceded account selection and credential preparation.
            # Resources of a replaced identity cannot bind to its successor.
            await resource_owners()
        # The serving account's provider UUID is bound by the snapshot above.
        if AccountState.model_validate_json(account.state_json).identity_generation != identity_generation:
            raise ClaudeIdentityChanged()
        assert account.provider_account_uuid is not None
        if (
            ingress_body is not None
            and metadata_identity is not None
            and account.provider_account_uuid != signed_account_uuid
        ):
            raise ClaudeIdentityChanged()
        if ingress_body is None and project_session(
            projected.body,
            profile,
            source_id=source_id,
            account_uuid=account.provider_account_uuid,
            client_scope=api_key.id if api_key else "anonymous",
            synthesize=translated,
        ):
            transformations += ("session_identity",)
        headers["authorization"] = f"Bearer {snapshot.credentials.access_token.get_secret_value()}"
        return PreparedClaudeRequest(
            source=account.source,
            url=CLAUDE_BASE_URL
            + ("/v1/messages?beta=true" if endpoint == "messages" else "/v1/messages/count_tokens?beta=true"),
            profile=profile,
            headers=headers,
            body=projected.body,
            transformations=transformations,
            logical_body=deepcopy(logical),
            conversation_id=conversation_id,
            credential_generation=snapshot.generation,
            identity_generation=identity_generation,
            plan_type=subscription_plan(AccountState.model_validate_json(account.state_json).subscription),
            reasoning_effort=reasoning_effort,
            diagnostics=diagnostics,
            ingress_body=ingress_body,
            native_binding=NativeSessionBinding(
                client_scope=api_key.id if api_key else "anonymous",
                conversation_id=conversation_id,
                model=model,
                retained_owner=retained_owner,
                resource_keys=resource_keys,
                identity_generation=identity_generation,
            )
            if endpoint == "messages"
            else None,
        )
