from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError

from app.core.config.background_jobs import automatic_reset_redemption_enabled
from app.core.crypto import TokenEncryptor
from app.core.usage.recent import Reading, RecentLookbacks
from app.core.utils.time import utcnow
from app.db.models import (
    AccountRoutingPolicy,
    ClaudeAccount,
    ClaudeCooldown,
    ClaudeOAuthFlow,
    ClaudePendingReconnect,
    ClaudeSessionOwner,
    ModelSource,
    ModelSourceModel,
)
from app.modules.claude.auth import ClaudeAuth, grant_fingerprint
from app.modules.claude.automatic import expected_automatic_weekly_resets
from app.modules.claude.capabilities import ReasoningSpec, reasoning_spec
from app.modules.claude.client import ClaudeClient
from app.modules.claude.credentials import PKCE, ClaudeError, decrypt_credentials, encrypt_credentials
from app.modules.claude.identity import ReconnectIdentityMismatch, authenticated_profile, profile_identity
from app.modules.claude.metadata import (
    CLAIM_LEASE,
    FETCH_TIMEOUT_SECONDS,
    RETRY_DEFAULT,
    MetadataHTTPError,
    metadata_updated_at,
    refresh_due,
)
from app.modules.claude.model_selection import effective_selections
from app.modules.claude.quota import extra_usage_enabled, five_hour_window_idle, quota_status, with_recent_usage
from app.modules.claude.quota_evidence import capture_quota_recovery, reconcile_usage
from app.modules.claude.repository import ClaudeRepository
from app.modules.claude.schemas import (
    CLAUDE_BASE_URL,
    CLAUDE_KIND,
    AccountState,
    AuthenticatedProfile,
    BootstrapResponse,
    CatalogModel,
    ClaudeAccountResponse,
    ClaudeImport,
    ClaudeReconnect,
    ClaudeUpdate,
    Credentials,
    IdentitySummary,
    MetadataEndpoint,
    MetadataRefreshState,
    OAuthComplete,
    OAuthStart,
    OAuthStarted,
    PendingReconnectView,
    ProfileAccount,
    ProfileOrganization,
    SubscriptionMetadata,
    UsageSnapshot,
    WindowName,
)
from app.modules.claude.subscription import quota_weights, subscription_plan
from app.modules.claude.version import ClaudeVersionService
from app.modules.model_sources.service import ModelSourceNotFoundError

logger = logging.getLogger(__name__)

#: How long a reconnect with a different identity waits for the operator's decision.
PENDING_RECONNECT_TTL = timedelta(minutes=10)


class ClaudeService:
    def __init__(self, repository: ClaudeRepository, client: ClaudeClient | None = None) -> None:
        self.repository = repository
        self.client = client or ClaudeClient()
        self.encryptor = TokenEncryptor()
        self.auth = ClaudeAuth(repository, self.client, self.encryptor)

    async def _get(self, source_id: str) -> ClaudeAccount:
        row = await self.repository.get(source_id)
        if row is None:
            raise ModelSourceNotFoundError("Claude account not found")
        return row

    async def list_accounts(self, lookbacks: RecentLookbacks) -> list[ClaudeAccountResponse]:
        return await self._responses(await self.repository.list_accounts(), lookbacks)

    async def get_account(self, source_id: str) -> ClaudeAccountResponse:
        return await self._single_response(await self._get(source_id))

    async def import_account(self, payload: ClaudeImport) -> ClaudeAccountResponse:
        imported = payload.credentials.claudeAiOauth
        return await self._create(payload.name, imported.credentials(), imported.subscription_metadata())

    async def start_oauth(self, payload: OAuthStart) -> OAuthStarted:
        target = await self._get(payload.source_id) if payload.source_id is not None else None
        flow = PKCE.create()
        expires_at = utcnow() + timedelta(minutes=15)
        await self.repository.session.execute(delete(ClaudeOAuthFlow).where(ClaudeOAuthFlow.expires_at <= utcnow()))
        self.repository.session.add(
            ClaudeOAuthFlow(
                state_hash=hashlib.sha256(flow.state.encode()).hexdigest(),
                verifier_encrypted=self.encryptor.encrypt(flow.verifier),
                name=payload.name,
                source_id=target.source_id if target else None,
                generation=target.generation if target else None,
                expires_at=expires_at,
            )
        )
        await self.repository.session.commit()
        return OAuthStarted(
            state=flow.state, authorization_url=flow.authorization_url, expires_at=expires_at.replace(tzinfo=UTC)
        )

    async def complete_oauth(self, payload: OAuthComplete) -> ClaudeAccountResponse:
        # Validate the returned state before consuming; consume before network
        # dispatch so even a worker restart cannot exchange the same code twice.
        code = payload.code.get_secret_value()
        PKCE(payload.state, "").exchange_body(code)
        flow = await self.repository.consume_flow(hashlib.sha256(payload.state.encode()).hexdigest(), utcnow())
        if flow is None:
            raise ClaudeError("OAuth flow expired or has already been used")
        credentials = await self.client.exchange(
            PKCE(payload.state, self.encryptor.decrypt(flow.verifier_encrypted)), code
        )
        if flow.source_id is not None:
            assert flow.generation is not None
            return await self._replace(flow.source_id, flow.generation, credentials)
        return await self._create(flow.name, credentials)

    async def _create(
        self, name: str, credentials: Credentials, subscription: SubscriptionMetadata | None = None
    ) -> ClaudeAccountResponse:
        if not name.strip():
            raise ClaudeError("Account name is required")
        profile = (
            await authenticated_profile(self.client, self.repository, credentials)
            if credentials.expires_at > datetime.now(UTC)
            else None
        )
        source = ModelSource(
            id=f"src_{uuid.uuid4().hex}",
            name=name.strip(),
            kind=CLAUDE_KIND,
            base_url=CLAUDE_BASE_URL,
            api_key_encrypted=None,
            is_enabled=True,
            health_status="unknown",
            supports_responses=True,
            supports_chat_completions=False,
            supports_audio_transcriptions=False,
            supports_embeddings=False,
            models=[],
        )
        row = ClaudeAccount(
            source_id=source.id,
            source=source,
            credentials_encrypted=encrypt_credentials(credentials, self.encryptor),
            grant_fingerprint=grant_fingerprint(credentials),
            identity_fingerprint=profile_identity(profile) if profile else None,
            provider_account_uuid=profile.account.uuid if profile else None,
            account_email=profile.account.email if profile else None,
            organization_name=profile.organization.name if profile else None,
            expires_at=credentials.expires_at.replace(tzinfo=None),
            credential_status="ready",
            state_json=AccountState(subscription=subscription).model_dump_json(),
        )
        self.repository.session.add(row)
        try:
            await self.repository.session.commit()
        except IntegrityError as exc:
            await self.repository.session.rollback()
            raise ClaudeError("This Claude grant or authenticated account is already imported") from exc
        return await self._single_response(row)

    async def reconnect(self, source_id: str, payload: ClaudeReconnect) -> ClaudeAccountResponse:
        row = await self._get(source_id)
        imported = payload.credentials.claudeAiOauth
        return await self._replace(
            source_id,
            row.generation,
            imported.credentials(),
            imported.subscription_metadata(),
        )

    async def confirm_reconnect(self, source_id: str, pending_id: str) -> ClaudeAccountResponse:
        await self._get(source_id)
        pending = await self.repository.take_pending_reconnect(source_id, pending_id, utcnow())
        if pending is None:
            raise ClaudeError("This sign-in is no longer awaiting confirmation; sign in again")
        subscription = (
            SubscriptionMetadata.model_validate_json(pending.subscription_json) if pending.subscription_json else None
        )
        return await self._replace(
            source_id,
            pending.generation,
            decrypt_credentials(pending.credentials_encrypted, self.encryptor),
            subscription,
            confirmed_identity=pending.identity_fingerprint,
        )

    async def discard_reconnect(self, source_id: str, pending_id: str) -> None:
        await self._get(source_id)
        await self.repository.take_pending_reconnect(source_id, pending_id, utcnow())

    async def _replace(
        self,
        source_id: str,
        generation: int,
        credentials: Credentials,
        subscription: SubscriptionMetadata | None = None,
        *,
        confirmed_identity: str | None = None,
    ) -> ClaudeAccountResponse:
        """Install new credentials; an identity change is held unless it is the one the operator confirmed."""
        row = await self._get(source_id)
        if row.generation != generation:
            raise ClaudeError("Claude credentials changed during reconnect; start a new enrollment")
        if credentials.expires_at <= datetime.now(UTC):
            raise ClaudeError("Reconnect requires a current credential file or a new OAuth sign-in")
        profile = await authenticated_profile(self.client, self.repository, credentials)
        identity = profile_identity(profile)
        previous_identity = row.identity_fingerprint
        identity_changed = identity != previous_identity
        if identity_changed and identity != confirmed_identity:
            if confirmed_identity is not None:
                raise ClaudeError("This sign-in no longer authenticates the confirmed identity; sign in again")
            raise await self._hold_reconnect(row, credentials, subscription, profile, identity)
        try:
            changed = await self.repository.session.scalar(
                update(ClaudeAccount)
                .where(
                    ClaudeAccount.source_id == source_id,
                    ClaudeAccount.generation == generation,
                    ClaudeAccount.identity_fingerprint == previous_identity,
                )
                .values(
                    credentials_encrypted=encrypt_credentials(credentials, self.encryptor),
                    grant_fingerprint=grant_fingerprint(credentials),
                    provider_account_uuid=profile.account.uuid,
                    account_email=profile.account.email,
                    organization_name=profile.organization.name,
                    identity_fingerprint=identity,
                    expires_at=credentials.expires_at.replace(tzinfo=None),
                    credential_status="ready",
                    generation=generation + 1,
                    version=ClaudeAccount.version + 1,
                    refresh_intent=None,
                    refresh_started_at=None,
                    retry_at=None,
                )
                .returning(ClaudeAccount.source_id)
                .execution_options(synchronize_session=False)
            )
            if changed is not None:

                def replace_subscription(state: AccountState) -> AccountState:
                    if identity_changed:
                        # Keep operator choices, not the previous identity's live observations.
                        # The catalog keeps the account routable but is due for rediscovery.
                        state = AccountState(
                            identity_generation=generation + 1,
                            all_models=state.all_models,
                            selections=state.selections,
                            reasoning_restrictions=state.reasoning_restrictions,
                            catalog=state.catalog,
                        )
                    if subscription is not None:
                        state.subscription = subscription
                    state.subscription_updated_at = None
                    state.subscription_error = None
                    state.oauth_refused_at = None
                    state.metadata_refresh.pop("subscription", None)
                    return state

                await self.repository.mutate_state(source_id, generation + 1, replace_subscription)
                if identity_changed:
                    for table in (ClaudeCooldown, ClaudeSessionOwner):
                        await self.repository.session.execute(delete(table).where(table.source_id == source_id))
            await self.repository.session.commit()
        except IntegrityError as exc:
            await self.repository.session.rollback()
            raise ClaudeError("The replacement grant is already enrolled") from exc
        if changed is None:
            raise ClaudeError("Claude credentials changed during reconnect; start a new enrollment")
        if identity_changed:
            logger.info("claude_identity_replaced source_id=%s generation=%d", source_id, generation + 1)
        return await self._single_response(await self._get(source_id))

    async def _hold_reconnect(
        self,
        row: ClaudeAccount,
        credentials: Credentials,
        subscription: SubscriptionMetadata | None,
        profile: AuthenticatedProfile,
        identity: str,
    ) -> ReconnectIdentityMismatch:
        """Keep credentials of a different identity until the operator confirms or discards them."""
        incoming_subscription = subscription or await self._incoming_subscription(row.source_id, credentials, profile)
        source_id = row.source_id
        saved = IdentitySummary(
            email=row.account_email,
            organization=row.organization_name,
            plan=subscription_plan(AccountState.model_validate_json(row.state_json).subscription),
        )
        saved_account_uuid = row.provider_account_uuid if row.identity_fingerprint is not None else None
        now = utcnow()
        pending_id = f"crp_{uuid.uuid4().hex}"
        expires_at = now + PENDING_RECONNECT_TTL
        pending = ClaudePendingReconnect(
            id=pending_id,
            source_id=source_id,
            generation=row.generation,
            identity_fingerprint=identity,
            credentials_encrypted=encrypt_credentials(credentials, self.encryptor),
            subscription_json=incoming_subscription.model_dump_json() if incoming_subscription else None,
            expires_at=expires_at,
        )
        session = self.repository.session
        await session.execute(delete(ClaudePendingReconnect).where(ClaudePendingReconnect.expires_at <= now))
        session.add(pending)
        await session.commit()
        view = PendingReconnectView(
            pending_id=pending_id,
            expires_at=expires_at.replace(tzinfo=UTC),
            saved=saved,
            incoming=IdentitySummary(
                email=profile.account.email,
                organization=profile.organization.name,
                plan=subscription_plan(incoming_subscription),
            ),
        )
        error = ReconnectIdentityMismatch(saved_account_uuid, profile.account.uuid, view)
        logger.warning("claude_reconnect_held source_id=%s reason=%s", source_id, error.code)
        return error

    async def _incoming_subscription(
        self, source_id: str, credentials: Credentials, profile: AuthenticatedProfile
    ) -> SubscriptionMetadata | None:
        """The plan of a sign-in that carries none, so the operator can compare it; unknown when unreadable."""
        version = await ClaudeVersionService(self.repository.session).snapshot()
        try:
            bootstrap = await self.client.bootstrap(credentials.access_token.get_secret_value(), version.version)
        except ClaudeError:
            logger.info("claude_reconnect_plan_unavailable source_id=%s", source_id)
            return None
        account = bootstrap.oauth_account
        if (account.account_uuid, account.organization_uuid) != (profile.account.uuid, profile.organization.uuid):
            logger.info("claude_reconnect_plan_unavailable source_id=%s reason=identity", source_id)
            return None
        return SubscriptionMetadata(
            subscription_type=account.organization_type,
            rate_limit_tier=account.organization_rate_limit_tier,
            source="bootstrap",
            observed_at=datetime.now(UTC),
        )

    async def update(self, source_id: str, payload: ClaudeUpdate) -> ClaudeAccountResponse:
        row = await self._get(source_id)
        state = AccountState.model_validate_json(row.state_json)
        saved_model_ids = {item.model for item in state.selections} | set(state.reasoning_restrictions)
        if payload.name is not None:
            if not payload.name.strip():
                raise ClaudeError("Account name is required")
            row.source.name = payload.name.strip()
        if payload.is_enabled is not None:
            row.source.is_enabled = payload.is_enabled
        if payload.all_models is not None:
            state.all_models = payload.all_models
        if payload.reasoning_restrictions is not None:
            known = {item.id for item in state.catalog} | saved_model_ids
            if set(payload.reasoning_restrictions) - known:
                raise ClaudeError("Configure reasoning for known account models")
            state.reasoning_restrictions = payload.reasoning_restrictions
        if payload.routing_policy is not None:
            row.routing_policy = payload.routing_policy.value
        if "max_concurrency" in payload.model_fields_set:
            row.source.max_concurrency = payload.max_concurrency
        if payload.selections is not None:
            selected = [item.model for item in payload.selections]
            known = {item.id for item in state.catalog} | saved_model_ids
            if len(selected) != len(set(selected)) or set(selected) - known:
                raise ClaudeError("Select each model once from the synchronized catalog")
            newly_selected = set(selected) - {item.model for item in state.selections}
            if any(item.id in newly_selected and item.token_limits is None for item in state.catalog):
                raise ClaudeError("Model token limits are unavailable; refresh the catalog before selecting this model")
            state.selections = payload.selections
        await self._save(
            row,
            state,
            project=payload.selections is not None
            or payload.all_models is not None
            or payload.reasoning_restrictions is not None,
        )
        return await self._single_response(row)

    async def refresh(self, source_id: str, *, catalog: bool = True, force: bool = True) -> ClaudeAccountResponse:
        row = await self._get(source_id)
        state = AccountState.model_validate_json(row.state_json)
        endpoints: list[MetadataEndpoint] = ["catalog", "usage"] if catalog else ["usage"]
        endpoints.append("subscription")
        refresh_started_at = datetime.now(UTC)
        if not any(
            refresh_due(state, endpoint, refresh_started_at, force=force, generation=row.generation)
            for endpoint in endpoints
        ):
            return await self._single_response(row)
        snapshot = await self.auth.snapshot(source_id)
        identity = await ClaudeVersionService(self.repository.session).snapshot()
        for endpoint in endpoints:
            await self._refresh_endpoint(
                source_id,
                snapshot.generation,
                endpoint,
                snapshot.credentials.access_token.get_secret_value(),
                identity.version,
                force=force,
                refresh_started_at=refresh_started_at,
            )
        return await self._single_response(await self._get(source_id))

    async def _refresh_endpoint(
        self,
        source_id: str,
        generation: int,
        endpoint: MetadataEndpoint,
        token: str,
        version: str,
        *,
        force: bool,
        refresh_started_at: datetime,
    ) -> None:
        operation_id = uuid.uuid4().hex
        requested_at = datetime.now(UTC)

        def claim(state: AccountState) -> AccountState | None:
            updated = metadata_updated_at(state, endpoint)
            if updated is not None and updated >= refresh_started_at:
                return None
            if not refresh_due(state, endpoint, requested_at, force=force, generation=generation):
                return None
            state.metadata_refresh[endpoint] = MetadataRefreshState(
                operation_id=operation_id,
                lease_until=requested_at + CLAIM_LEASE,
            )
            return state

        claimed = await self.repository.mutate_state(source_id, generation, claim)
        recovery = (
            await capture_quota_recovery(self.repository.session, source_id)
            if claimed is not None and endpoint == "usage"
            else {}
        )
        # Release the transaction before any network I/O, including on a no-op.
        await self.repository.session.commit()
        if claimed is None:
            return
        result: list[CatalogModel] | UsageSnapshot | SubscriptionMetadata | None = None
        bootstrap: BootstrapResponse | None = None
        error: str | None = None
        retry_at: datetime | None = None
        rate_limited = False
        try:
            async with asyncio.timeout(FETCH_TIMEOUT_SECONDS):
                match endpoint:
                    case "catalog":
                        result = await self.client.catalog(token, version)
                    case "usage":
                        result = await self.client.usage(token, version)
                    case "subscription":
                        bootstrap = await self.client.bootstrap(token, version)
            # The identity check reads the database, so it stays outside the network timeout: a query
            # cancelled mid-flight invalidates the session that the completion write below still needs.
            if bootstrap is not None:
                result = await self._verified_subscription(source_id, bootstrap)
        except (ClaudeError, TimeoutError) as exc:
            error = str(exc) if isinstance(exc, ClaudeError) else f"Claude {endpoint} metadata timed out"
            retry_at = exc.retry_at if isinstance(exc, MetadataHTTPError) else datetime.now(UTC) + RETRY_DEFAULT
            rate_limited = isinstance(exc, MetadataHTTPError) and exc.status == 429
        completed_at = datetime.now(UTC)

        def finish(state: AccountState) -> AccountState | None:
            refresh = state.metadata_refresh.get(endpoint)
            if (
                refresh is None
                or refresh.operation_id != operation_id
                or refresh.lease_until is None
                or refresh.lease_until <= completed_at
            ):
                return None
            state.metadata_refresh[endpoint] = MetadataRefreshState(
                retry_at=retry_at, rate_limited_generation=generation if rate_limited else None
            )
            if endpoint == "catalog":
                state.catalog_requested_at = requested_at
                state.catalog_error = error
                if error is None:
                    assert isinstance(result, list)
                    state.catalog = result
                    state.catalog_updated_at = completed_at
            elif endpoint == "usage":
                state.usage_check_started_at = requested_at
                state.usage_error = error
                if error is None:
                    assert isinstance(result, UsageSnapshot)
                    state.usage = result
                    state.usage_requested_at = requested_at
                    state.usage_updated_at = completed_at
            else:
                state.subscription_error = error
                if error is None:
                    assert isinstance(result, SubscriptionMetadata)
                    state.subscription = result
                    state.subscription_updated_at = completed_at
            # A usage or subscription read that Anthropic answered after the organization refusal
            # shows OAuth works again; a still-lapsed subscription refuses the next request anew.
            if (
                error is None
                and endpoint != "catalog"
                and state.oauth_refused_at is not None
                and requested_at > state.oauth_refused_at
            ):
                state.oauth_refused_at = None
            return state

        merged = await self.repository.mutate_state(source_id, generation, finish)
        if merged is not None and error is None:
            if endpoint == "catalog":
                row = await self._get(source_id)
                await self.repository.sources.replace_models(row.source, project_models(merged), commit=False)
            elif endpoint == "usage":
                effective = quota_status(merged, now=completed_at)
                sample = UsageSnapshot.model_validate(
                    {
                        window.name: {"utilization": window.utilization, "resets_at": window.resets_at}
                        for window in effective.windows
                        if window.provenance == "usage_api"
                        and window.observed_at == completed_at
                        and window.freshness == "fresh"
                    }
                )
                await self.repository.record_quota(
                    source_id, sample, completed_at, provenance="usage_api", sample_seconds=60
                )
                await reconcile_usage(self.repository.session, source_id, recovery, sample, completed_at)
        await self.repository.session.commit()

    async def _verified_subscription(self, source_id: str, bootstrap: BootstrapResponse) -> SubscriptionMetadata:
        account = bootstrap.oauth_account
        profile = AuthenticatedProfile(
            account=ProfileAccount(uuid=account.account_uuid),
            organization=ProfileOrganization(uuid=account.organization_uuid),
        )
        row = await self._get(source_id)
        if row.identity_fingerprint != profile_identity(profile):
            raise ClaudeError("Claude bootstrap identity does not match the enrolled account")
        return SubscriptionMetadata(
            subscription_type=account.organization_type,
            rate_limit_tier=account.organization_rate_limit_tier,
            source="bootstrap",
            observed_at=datetime.now(UTC),
        )

    async def _save(self, row: ClaudeAccount, state: AccountState, *, project: bool) -> None:
        baseline = AccountState.model_validate_json(row.state_json).model_dump()
        changes = {key: value for key, value in state.model_dump().items() if value != baseline[key]}

        def merge(current: AccountState) -> AccountState:
            return AccountState.model_validate({**current.model_dump(), **changes})

        try:
            await self.repository.session.flush()
            merged = await self.repository.mutate_state(row.source_id, row.generation, merge)
            if merged is None:
                raise ClaudeError("Claude credentials changed during update; reload and retry")
            if project:
                await self.repository.sources.replace_models(row.source, project_models(merged), commit=False)
            await self.repository.session.commit()
            await self.repository.session.refresh(row)
        except StaleDataError as exc:
            await self.repository.session.rollback()
            raise ClaudeError("Claude account changed during refresh; reload and retry") from exc

    async def delete(self, source_id: str) -> None:
        await self._get(source_id)
        await self.repository.sources.delete(source_id)

    async def _single_response(self, row: ClaudeAccount) -> ClaudeAccountResponse:
        return (await self._responses([row], RecentLookbacks()))[0]

    async def _responses(self, rows: list[ClaudeAccount], lookbacks: RecentLookbacks) -> list[ClaudeAccountResponse]:
        now = utcnow()
        baselines = await self.repository.recent_quota_baselines([row.source_id for row in rows], now, lookbacks)
        automatic_redemption = await automatic_reset_redemption_enabled()
        return [
            self._response(
                row, baselines.get(row.source_id, {}), lookbacks, now, automatic_redemption=automatic_redemption
            )
            for row in rows
        ]

    @staticmethod
    def _response(
        row: ClaudeAccount,
        baselines: Mapping[WindowName, Reading],
        lookbacks: RecentLookbacks,
        now: datetime,
        *,
        automatic_redemption: bool,
    ) -> ClaudeAccountResponse:
        status = row.credential_status
        if status == "ready" and row.identity_fingerprint is None:
            status = "unverified"
        state = AccountState.model_validate_json(row.state_json)
        if row.refresh_intent and row.refresh_started_at and row.refresh_started_at < utcnow() - timedelta(minutes=1):
            status = "uncertain"
        plan = subscription_plan(state.subscription)
        grants = state.usage.cedar_ember if state.usage is not None else None
        banked = grants.banked(now.replace(tzinfo=UTC)) if grants is not None else []
        expiries = [grant.ends_at for grant in banked if grant.ends_at is not None]
        automatic_resets = (
            expected_automatic_weekly_resets(row, state, now.replace(tzinfo=UTC)) if automatic_redemption else []
        )
        quota = quota_status(state, now=now.replace(tzinfo=UTC))
        return ClaudeAccountResponse(
            plan_type=plan,
            quota_weights=quota_weights(plan),
            routing_policy=AccountRoutingPolicy(row.routing_policy),
            max_concurrency=row.source.max_concurrency,
            id=row.source_id,
            name=row.source.name,
            account_email=row.account_email,
            organization_name=row.organization_name,
            is_enabled=row.source.is_enabled,
            credential_status=status,
            expires_at=row.expires_at.replace(tzinfo=UTC),
            extra_usage_enabled=extra_usage_enabled(state),
            available_reset_grants=sum(grant.resets_left for grant in banked) if grants is not None else None,
            reset_grant_nearest_expires_at=min(expiries, default=None),
            automatic_reset_at=min(automatic_resets, default=None),
            state=state,
            quota=with_recent_usage(quota, baselines, lookbacks, now),
            five_hour_window_idle=five_hour_window_idle(quota),
        )


def catalog_reasoning(state: AccountState, model: str) -> ReasoningSpec | None:
    """Reasoning for a selected model, from this account's catalog capabilities."""
    upstream = model.removeprefix("anthropic/")
    entry = next((item for item in state.catalog if item.id == upstream), None)
    return reasoning_spec(upstream, entry.capabilities if entry else None)


def project_models(state: AccountState) -> list[ModelSourceModel]:
    from app.core.usage.pricing import get_pricing_for_model

    catalog = {model.id: model for model in state.catalog}
    result: list[ModelSourceModel] = []
    for selection in effective_selections(state):
        model = catalog.get(selection.model)
        limits = model.token_limits if model else None
        reasoning = catalog_reasoning(state, selection.model)
        resolved_price = get_pricing_for_model(selection.model)
        price = resolved_price[1] if resolved_price is not None else None
        result.append(
            ModelSourceModel(
                model=f"anthropic/{selection.model}",
                display_name=model.display_name if model else selection.model,
                context_window=limits.context_window if limits else None,
                max_output_tokens=limits.max_output_tokens if limits else None,
                is_enabled=limits is not None,
                supports_streaming=True,
                supports_tools=True,
                supports_vision=True,
                input_per_1m=price.input_per_1m if price is not None else None,
                cached_input_per_1m=price.cached_input_per_1m if price is not None else None,
                output_per_1m=price.output_per_1m if price is not None else None,
                raw_metadata_json=json.dumps(
                    {
                        "upstream_model": selection.model,
                        "supports_reasoning": reasoning is not None,
                        "supported_reasoning_levels": list(reasoning.levels) if reasoning else [],
                        "default_reasoning_level": reasoning.default if reasoning else None,
                        "allowed_reasoning_efforts": state.reasoning_restrictions.get(selection.model),
                    }
                ),
            )
        )
    return result
