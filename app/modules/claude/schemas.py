from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    ValidatorFunctionWrapHandler,
    computed_field,
    field_validator,
    model_validator,
)

from app.core.model_routing import ReasoningRestrictions
from app.db.models import AccountRoutingPolicy
from app.modules.claude.capabilities import CatalogCapabilities
from app.modules.claude.model_limits import ModelTokenLimits, resolve_token_limits
from app.modules.claude.reset_schemas import GrantStatus
from app.modules.shared.schemas import DashboardModel

CLAUDE_KIND = "claude"
CLAUDE_BASE_URL = "https://api.anthropic.com"


class ProfileAccount(BaseModel):
    uuid: str = Field(min_length=1)
    email: str | None = None


class ProfileOrganization(BaseModel):
    uuid: str = Field(min_length=1)
    name: str | None = None


class AuthenticatedProfile(BaseModel):
    account: ProfileAccount
    organization: ProfileOrganization


ClaudePlanType = Literal["free", "pro", "max", "ultra", "team", "enterprise", "unknown"]


class QuotaWeights(DashboardModel):
    """A plan's quota in Pro units, per window kind; weekly includes model-scoped weekly windows."""

    model_config = ConfigDict(frozen=True)

    five_hour: int
    weekly: int


class SubscriptionMetadata(BaseModel):
    subscription_type: str | None = None
    rate_limit_tier: str | None = None
    source: Literal["credential_file", "bootstrap"]
    observed_at: datetime


class BootstrapAccount(BaseModel):
    account_uuid: str = Field(min_length=1)
    organization_uuid: str = Field(min_length=1)
    organization_type: str | None = None
    organization_rate_limit_tier: str | None = None


class BootstrapResponse(BaseModel):
    oauth_account: BootstrapAccount


class Credentials(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    access_token: SecretStr = Field(min_length=1)
    refresh_token: SecretStr = Field(min_length=1)
    expires_at: datetime
    scopes: list[str]

    @field_validator("expires_at")
    @classmethod
    def aware_expiry(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("Credential expiry must include a timezone")
        return value.astimezone(UTC)


class ImportedOAuth(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    accessToken: SecretStr = Field(min_length=1)
    refreshToken: SecretStr = Field(min_length=1)
    expiresAt: int = Field(strict=True, ge=1_000_000_000_000, le=9_999_999_999_999)
    scopes: list[str]
    subscriptionType: str | None = None
    rateLimitTier: str | None = None

    def subscription_metadata(self) -> SubscriptionMetadata | None:
        if self.subscriptionType is None and self.rateLimitTier is None:
            return None
        return SubscriptionMetadata(
            subscription_type=self.subscriptionType,
            rate_limit_tier=self.rateLimitTier,
            source="credential_file",
            observed_at=datetime.now(UTC),
        )

    @field_validator("scopes")
    @classmethod
    def inference_scope(cls, value: list[str]) -> list[str]:
        if "user:inference" not in value:
            raise ValueError("A user:inference grant is required")
        return value

    def credentials(self) -> Credentials:
        return Credentials(
            access_token=self.accessToken,
            refresh_token=self.refreshToken,
            expires_at=datetime.fromtimestamp(self.expiresAt / 1000, UTC),
            scopes=self.scopes,
        )


class CredentialFile(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    claudeAiOauth: ImportedOAuth


class TokenResponse(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    access_token: SecretStr = Field(min_length=1)
    refresh_token: SecretStr | None = Field(default=None, min_length=1)
    expires_in: int = Field(strict=True, gt=0, le=31_536_000)
    token_type: Literal["Bearer", "bearer"]
    scope: str

    def credentials(self, now: datetime, current_refresh_token: SecretStr | None) -> Credentials:
        """A refresh response may omit the refresh token, which keeps the current one (RFC 6749 section 6)."""
        scopes = self.scope.split()
        if "user:inference" not in scopes:
            raise ValueError("A user:inference grant is required")
        refresh_token = self.refresh_token or current_refresh_token
        if refresh_token is None:
            raise ValueError("The token response carries no refresh token")
        return Credentials(
            access_token=self.access_token,
            refresh_token=refresh_token,
            expires_at=now + timedelta(seconds=self.expires_in),
            scopes=scopes,
        )


class ModelSelection(DashboardModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(min_length=1, max_length=255)


class CatalogModel(BaseModel):
    id: str = Field(min_length=1)
    display_name: str
    created_at: datetime | None = None
    max_input_tokens: int | None = Field(default=None, strict=True, gt=0)
    max_tokens: int | None = Field(default=None, strict=True, gt=0)
    # None until a catalog refresh records them (older stored state).
    capabilities: CatalogCapabilities | None = None

    @computed_field
    @property
    def reasoning_levels(self) -> list[str]:
        from app.modules.claude.capabilities import reasoning_spec

        spec = reasoning_spec(self.id, self.capabilities)
        return list(spec.levels) if spec else []

    @computed_field
    @property
    def default_reasoning_level(self) -> str | None:
        from app.modules.claude.capabilities import reasoning_spec

        spec = reasoning_spec(self.id, self.capabilities)
        return spec.default if spec else None

    @model_validator(mode="after")
    def resolve_limits(self) -> CatalogModel:
        limits = self.token_limits
        if limits is not None:
            self.max_input_tokens = limits.context_window
            self.max_tokens = limits.max_output_tokens
        return self

    @property
    def token_limits(self) -> ModelTokenLimits | None:
        return resolve_token_limits(self.id, self.max_input_tokens, self.max_tokens)


class CatalogPage(BaseModel):
    data: list[CatalogModel]
    has_more: bool
    last_id: str | None = None


class QuotaWindow(BaseModel):
    utilization: float = Field(ge=0, allow_inf_nan=False)
    resets_at: datetime | None = None

    @field_validator("resets_at")
    @classmethod
    def aware_reset(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("Quota reset must include a timezone")
        return value.astimezone(UTC) if value is not None else None


class ExtraUsage(BaseModel):
    """Pay-as-you-go overage beyond the subscription; billed when enabled."""

    model_config = ConfigDict(extra="allow")
    is_enabled: bool


class LimitModel(BaseModel):
    display_name: str | None = None


class LimitScope(BaseModel):
    model: LimitModel | None = None


class UsageLimit(BaseModel):
    """One entry of the usage response's `limits` list; only scoped weekly entries are interpreted."""

    model_config = ConfigDict(extra="allow")
    kind: str
    percent: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    resets_at: datetime | None = None
    scope: LimitScope | None = None


class UsageSnapshot(BaseModel):
    # Preserve newer provider windows for display without guessing model ownership.
    model_config = ConfigDict(extra="allow")
    five_hour: QuotaWindow | None = None
    seven_day: QuotaWindow | None = None
    seven_day_opus: QuotaWindow | None = None
    seven_day_sonnet: QuotaWindow | None = None
    # Anthropic's name for the model-scoped weekly window (header `7d_oi`), reported for Fable.
    seven_day_overage_included: QuotaWindow | None = None
    limits: list[UsageLimit] = Field(default_factory=list)
    extra_usage: ExtraUsage | None = None
    # Reset grants, requested with the usage read (agent-lb anthropic_usage.py). A missing or
    # malformed block is unknown, never zero grants, and never fails the usage read itself.
    cedar_ember: GrantStatus | None = None

    @field_validator("cedar_ember", mode="wrap")
    @classmethod
    def unknown_grants(cls, value: object, handler: ValidatorFunctionWrapHandler) -> GrantStatus | None:
        try:
            return handler(value)
        except ValidationError:
            return None

    @model_validator(mode="after")
    def fable_weekly(self) -> UsageSnapshot:
        if self.seven_day_overage_included is not None:
            return self
        for limit in self.limits:
            model = limit.scope.model if limit.scope is not None else None
            if limit.kind == "weekly_scoped" and limit.percent is not None and model and model.display_name == "Fable":
                self.seven_day_overage_included = QuotaWindow(utilization=limit.percent, resets_at=limit.resets_at)
                break
        return self


class HeaderQuotaObservation(BaseModel):
    window: QuotaWindow
    requested_at: datetime
    observed_at: datetime


class HeaderOverageObservation(BaseModel):
    """Whether a reply reported extra usage as being billed (`overage-in-use`)."""

    in_use: bool
    requested_at: datetime


HeaderWindow = Literal["five_hour", "seven_day", "seven_day_overage_included"]
MetadataEndpoint = Literal["catalog", "usage", "subscription"]


class MetadataRefreshState(BaseModel):
    operation_id: str | None = None
    lease_until: datetime | None = None
    retry_at: datetime | None = None
    # The credential generation whose request the provider rate limited. Its retry time binds
    # manual checks too; a refreshed token is not bound (the limit is per access token).
    rate_limited_generation: int | None = None


class AccountState(BaseModel):
    # First credential generation belonging to the current provider identity.
    identity_generation: int = Field(default=1, ge=1)
    subscription: SubscriptionMetadata | None = None
    subscription_updated_at: datetime | None = None
    subscription_error: str | None = None
    all_models: bool = False
    reasoning_restrictions: ReasoningRestrictions = Field(default_factory=dict)
    metadata_refresh: dict[MetadataEndpoint, MetadataRefreshState] = Field(default_factory=dict)
    selections: list[ModelSelection] = Field(default_factory=list)
    catalog: list[CatalogModel] = Field(default_factory=list)
    catalog_updated_at: datetime | None = None
    catalog_error: str | None = None
    catalog_requested_at: datetime | None = None
    usage: UsageSnapshot | None = None
    usage_updated_at: datetime | None = None
    usage_error: str | None = None
    usage_requested_at: datetime | None = None
    usage_check_started_at: datetime | None = None
    header_usage: dict[HeaderWindow, HeaderQuotaObservation] = Field(default_factory=dict)
    header_overage: HeaderOverageObservation | None = None
    reset_barriers: dict[str, datetime] = Field(default_factory=dict)
    # Anthropic refused OAuth for the organization (lapsed subscription). Routing excludes the
    # account until a usage or subscription refresh started afterwards succeeds, or a reconnect.
    oauth_refused_at: datetime | None = None


WindowName = Literal["five_hour", "seven_day", "seven_day_opus", "seven_day_sonnet", "seven_day_overage_included"]
QuotaProvenance = Literal["usage_api", "inference_header"]


class WindowStatus(DashboardModel):
    observed_at: datetime | None = None
    provenance: QuotaProvenance = "usage_api"
    name: WindowName
    utilization: float | None
    resets_at: datetime | None
    freshness: Literal["fresh", "stale", "unknown"]
    exhausted: bool
    # Used in the last hour (5h) or 24 hours (weekly); account responses fill it from quota history.
    recent_used_percent: float | None = None


class ModelQuota(DashboardModel):
    model: str
    blocked: bool
    blocking_windows: list[WindowName] = Field(default_factory=list)
    retry_at: datetime | None = None


class QuotaStatus(DashboardModel):
    observed_at: datetime | None
    windows: list[WindowStatus]
    models: list[ModelQuota]


class ClaudeImport(DashboardModel):
    name: str = Field(min_length=1, max_length=128)
    credentials: CredentialFile = Field(repr=False)
    acknowledge_exclusive_refresh: Literal[True]


class ClaudeUpdate(DashboardModel):
    all_models: bool | None = None
    reasoning_restrictions: ReasoningRestrictions | None = None
    routing_policy: AccountRoutingPolicy | None = None
    max_concurrency: int | None = Field(default=None, gt=0, strict=True)
    name: str | None = Field(default=None, min_length=1, max_length=128)
    is_enabled: bool | None = None
    selections: list[ModelSelection] | None = None


class ClaudeAccountResponse(DashboardModel):
    plan_type: ClaudePlanType
    # Null when the plan has no published multiplier.
    quota_weights: QuotaWeights | None
    routing_policy: AccountRoutingPolicy
    max_concurrency: int | None
    id: str
    name: str
    account_email: str | None
    organization_name: str | None
    is_enabled: bool
    credential_status: str
    expires_at: datetime
    extra_usage_enabled: bool
    # Banked reset grants from the last usage read, like Codex reset credits; null when unknown.
    available_reset_grants: int | None
    reset_grant_nearest_expires_at: datetime | None
    # When automatic redemption next resets the weekly window; null while it is off or has no grant to spend.
    automatic_reset_at: datetime | None
    state: AccountState
    quota: QuotaStatus
    # The 5h countdown has not started, so a warm-up request would start it.
    five_hour_window_idle: bool


class ClaudeAccountsResponse(DashboardModel):
    accounts: list[ClaudeAccountResponse]


class OAuthStart(DashboardModel):
    name: str = Field(min_length=1, max_length=128)
    acknowledge_exclusive_refresh: Literal[True]
    source_id: str | None = None


class ClaudeReconnect(DashboardModel):
    credentials: CredentialFile = Field(repr=False)
    acknowledge_exclusive_refresh: Literal[True]


class IdentitySummary(DashboardModel):
    email: str | None
    organization: str | None
    plan: ClaudePlanType


class PendingReconnectView(DashboardModel):
    """A held reconnect: what the operator confirms before the saved identity is replaced."""

    pending_id: str
    expires_at: datetime
    saved: IdentitySummary
    incoming: IdentitySummary


class OAuthStarted(DashboardModel):
    state: str
    authorization_url: str
    expires_at: datetime


class OAuthComplete(DashboardModel):
    state: str = Field(min_length=32, max_length=128)
    code: SecretStr = Field(min_length=1, max_length=4096)
