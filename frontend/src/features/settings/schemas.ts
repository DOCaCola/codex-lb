import { z } from "zod";

import { LocalLoginPolicySchema, StrictLocalLoginPolicySchema } from "@/features/auth/schemas";

const RoutingStrategySchema = z.enum([
  "usage_weighted",
  "round_robin",
  "capacity_weighted",
  "weekly_first",
  "sequential_drain",
  "reset_drain",
  "single_account",
  "relative_availability",
  "fill_first",
]);
const UpstreamStreamTransportSchema = z.enum([
  "auto",
  "http",
  "websocket",
]);
const HttpDownstreamTransportPolicySchema = z.enum([
  "smart",
  "always_http",
  "always_websocket",
  "pinned",
]);
const LimitWarmupWindowsSchema = z.enum([
  "primary",
  "secondary",
  "both",
]);
const AdditionalQuotaRoutingPolicySchema = z.enum([
  "inherit",
  "normal",
  "burn_first",
  "preserve",
]);
const SettingScalarSchema = z.union([z.number(), z.string(), z.boolean()]);

// Where an inheritable setting's effective value comes from: the dashboard
// column, the environment (column NULL, env differs from the code default) or
// the code default. Keyed by the backend setting name (snake_case).
export const SettingProvenanceSchema = z.object({
  source: z.enum(["dashboard", "env", "default"]),
  envValue: SettingScalarSchema.nullable().optional().default(null),
  default: SettingScalarSchema.nullable().optional().default(null),
});

const AdditionalQuotaPolicySchema = z.object({
  quotaKey: z.string(),
  displayLabel: z.string(),
  routingPolicy: AdditionalQuotaRoutingPolicySchema,
  modelIds: z.array(z.string()).optional().default([]),
});
const LimitWarmupModelSchema = z.string().min(1).max(128);
const LimitWarmupPromptSchema = z.string().min(1).max(512);
const WeeklyPaceWorkingDaysValueSchema = z.string().regex(/^[0-6](,[0-6])*$/);
const WeeklyPaceWorkingDaysSchema = WeeklyPaceWorkingDaysValueSchema.default("0,1,2,3,4,5,6");
const WeeklyPaceSmoothingMinutesSchema = z.union([
  z.literal(15),
  z.literal(30),
  z.literal(60),
  z.literal(120),
  z.literal(240),
]);

export const DashboardSettingsSchema = z
  .object({
    stickyThreadsEnabled: z.boolean(),
    upstreamStreamTransport:
      UpstreamStreamTransportSchema.optional().default("auto"),
    prohibitFastMode: z.boolean().optional().default(false),
    httpDownstreamTransportPolicy:
      HttpDownstreamTransportPolicySchema.optional().default("smart"),
    upstreamProxyRoutingEnabled: z.boolean().optional().default(false),
    upstreamProxyDefaultPoolId: z.string().nullable().optional().default(null),
    preferEarlierResetAccounts: z.boolean(),
    preferEarlierResetWindow: z.enum(["primary", "secondary"]).optional().default("secondary"),
    showResetCreditBadges: z.boolean().optional().default(true),
    autoRedeemResetCreditsBeforeExpiry: z.boolean().optional().default(false),
    showResetCreditExpiryBadge: z.boolean().optional().default(true),
    routingStrategy: RoutingStrategySchema.optional().default("usage_weighted"),
    subagentAccountPreference: z.enum(["off", "parent_bound_only", "always"]).optional().default("off"),
    relativeAvailabilityPower: z.number().positive().optional().default(2),
    relativeAvailabilityTopK: z
      .number()
      .int()
      .min(1)
      .max(20)
      .optional()
      .default(5),
    singleAccountId: z.string().nullable().optional().default(null),
    claudeSingleAccountId: z.string().nullable().optional().default(null),
    antigravitySingleAccountId: z.string().nullable().optional().default(null),
    proxyAccountResponseCreateLimit: z.number().int().min(0).optional().default(4),
    proxyAccountResponseCreateLimitEnvironmentValue: z.number().int().min(0).optional().default(4),
    proxyAccountResponseCreateLimitOverride: z.number().int().min(0).nullable().optional().default(null),
    proxyAccountStreamLimit: z.number().int().min(0).optional().default(8),
    proxyAccountStreamLimitEnvironmentValue: z.number().int().min(0).optional().default(8),
    proxyAccountStreamLimitOverride: z.number().int().min(0).nullable().optional().default(null),
    proxyAccountStreamRecoveryReserve: z.number().int().min(0).optional().default(1),
    proxyAccountStreamRecoveryReserveEnvironmentValue: z.number().int().min(0).optional().default(1),
    proxyAccountStreamRecoveryReserveOverride: z.number().int().min(0).nullable().optional().default(null),
    proxyApiKeyFairShareCongestionThresholdPct: z.number().int().min(0).max(100).optional().default(0),
    proxyApiKeyFairShareCongestionThresholdPctEnvironmentValue: z
      .number()
      .int()
      .min(0)
      .max(100)
      .optional()
      .default(0),
    proxyApiKeyFairShareCongestionThresholdPctOverride: z
      .number()
      .int()
      .min(0)
      .max(100)
      .nullable()
      .optional()
      .default(null),
    // C2-2 routing/overload: effective values; `provenance[<snake_name>]`
    // says whether the dashboard, the environment or the default owns each.
    proxyOverloadIsolationSeconds: z.number().int().min(0).optional().default(1800),
    proxyAccountErrorRateWeightingEnabled: z.boolean().optional().default(true),
    // Response side keeps the environment bound only (an inherited env value
    // above the dashboard write cap of 100 must still parse).
    proxyAccountInflightPenaltyPct: z.number().min(0).optional().default(2.5),
    proxyAccountLeaseTokenWeight: z.number().min(0).optional().default(1),
    proxyAccountLeaseTtlSeconds: z.number().positive().optional().default(900),
    openaiCacheAffinityMaxAgeSeconds: z
      .number()
      .int()
      .positive()
      .optional()
      .default(300),
    dashboardSessionTtlSeconds: z
      .number()
      .int()
      .min(3600)
      .optional()
      .default(31536000),
    stickyReallocationBudgetThresholdPct: z.number().min(0).max(100).optional(),
    stickyReallocationPrimaryBudgetThresholdPct: z.number().min(0).max(100).optional(),
    stickyReallocationSecondaryBudgetThresholdPct: z.number().min(0).max(100).optional(),
    additionalQuotaRoutingPolicies: z
      .record(z.string(), AdditionalQuotaRoutingPolicySchema)
      .optional(),
    additionalQuotaPolicies: z.array(AdditionalQuotaPolicySchema).optional().default([]),
    warmupModel: z.string().trim().min(1).optional().default("gpt-5.4-mini"),
    importWithoutOverwrite: z.boolean(),
    totpRequiredOnLogin: z.boolean(),
    // Defaults cover a mixed-version rollout against an older backend.
    totpRequiredForAdminRole: z.boolean().optional().default(false),
    // Who may still sign in with a local password; database only, never an env var.
    localLoginPolicy: LocalLoginPolicySchema.optional().default("enabled"),
    usersWithoutTotpCount: z.number().int().min(0).optional().default(0),
    adminsWithoutTotpCount: z.number().int().min(0).optional().default(0),
    apiKeyAuthEnabled: z.boolean(),
    hideUpstreamQuotaFromApiKeys: z.boolean().optional().default(false),
    limitWarmupEnabled: z.boolean().optional().default(false),
    limitWarmupWindows: LimitWarmupWindowsSchema.optional().default("both"),
    limitWarmupModel: LimitWarmupModelSchema.optional().default("auto"),
    limitWarmupPrompt: LimitWarmupPromptSchema.optional().default("Say OK."),
    limitWarmupCooldownSeconds: z.number().int().min(60).optional().default(3600),
    limitWarmupExhaustedThresholdPercent: z
      .number()
      .nonnegative()
      .max(100)
      .optional()
      .default(0),
    limitWarmupIdleThresholdPercent: z
      .number()
      .positive()
      .max(100)
      .optional()
      .default(1),
    limitWarmupMinAvailablePercent: z
      .number()
      .positive()
      .max(100)
      .optional()
      .default(100),
    weeklyPaceWorkingDays: WeeklyPaceWorkingDaysSchema,
    weeklyPaceSmoothingMinutes: WeeklyPaceSmoothingMinutesSchema.optional().default(30),
    guestAccessEnabled: z.boolean().optional().default(false),
    guestPasswordConfigured: z.boolean().optional().default(false),
    limitWarmupStaggeredIdleEnabled: z.boolean().optional().default(false),
    requestLogRetentionDays: z.number().int().min(0).max(3650).optional().default(0),
    usageHistoryRetentionDays: z.number().int().min(0).max(3650).optional().default(0),
    requestLogRetentionOverrideDays: z.number().int().min(0).max(3650).nullable().optional().default(null),
    usageHistoryRetentionOverrideDays: z.number().int().min(0).max(3650).nullable().optional().default(null),
    // C2-1 timeouts: effective values (dashboard column, else environment,
    // else code default); `provenance[<snake_name>]` says which. Optional with
    // the code defaults so older backends still parse.
    // Unbounded like the backend response: an environment value the server
    // accepts must still render (the update schema below keeps the bounds).
    upstreamConnectTimeoutSeconds: z.number().optional().default(8),
    proxyRequestBudgetSeconds: z.number().optional().default(600),
    compactRequestBudgetSeconds: z.number().optional().default(180),
    compactRequestBudgetInheritedSeconds: z.number().optional(),
    transcriptionRequestBudgetSeconds: z.number().optional().default(120),
    streamIdleTimeoutSeconds: z.number().optional().default(7200),
    sseKeepaliveIntervalSeconds: z.number().optional().default(10),
    // M1 stream/bridge budgets: effective values, same contract as the C2-1
    // timeouts above (optional with the code defaults, unbounded).
    httpResponsesStreamRequestBudgetSeconds: z.number().optional().default(7200),
    httpResponsesSessionBridgeRequestBudgetSeconds: z.number().optional().default(7200),
    // Optional so responses from backends that predate provenance still parse.
    provenance: z.record(z.string(), SettingProvenanceSchema).optional(),
    // C2-3 resilience toggles: effective values; `provenance[<snake_name>]`
    // says whether each comes from the dashboard, the environment or the default.
    softDrainEnabled: z.boolean().optional().default(true),
    deterministicFailoverEnabled: z.boolean().optional().default(true),
    circuitBreakerEnabled: z.boolean().optional().default(false),
    // M3 codex prewarm: effective value; `provenance[<snake_name>]` says
    // whether the dashboard, the environment or the default owns it.
    httpResponsesSessionBridgeCodexPrewarmEnabled: z.boolean().optional().default(false),
    // M2 background jobs: effective values; `provenance[<snake_name>]` says
    // which layer supplied each. `authGuardianBlockedByTopology` is true when a
    // multi-replica ring without leader election keeps the guardian idle.
    authGuardianEnabled: z.boolean().optional().default(true),
    authGuardianBlockedByTopology: z.boolean().optional().default(false),
    automationsSchedulerEnabled: z.boolean().optional().default(true),
    rateLimitResetCreditsRefreshEnabled: z.boolean().optional().default(true),
    // M5 conversation archive: effective toggle (`provenance.conversation_archive_enabled`
    // says which layer it comes from) and this replica's read-only archive
    // directory (environment-only; null for read-only guests / older backends).
    conversationArchiveEnabled: z.boolean().optional().default(false),
    conversationArchiveDir: z.string().nullable().optional().default(null),
    // end M5 conversation archive
    // R2 spool retention: effective retention of the durable HTTP bridge
    // operation spool (raw request payloads + response events) and the floor
    // the API enforces, so the card can mirror the check before saving.
    // `provenance.http_responses_session_bridge_operation_spool_retention_seconds`
    // says which layer owns the value.
    httpResponsesSessionBridgeOperationSpoolRetentionSeconds: z.number().optional().default(604800),
    httpResponsesSessionBridgeOperationSpoolRetentionFloorSeconds: z.number().optional().default(0),
    // end R2 spool retention
    version: z.number().int().min(1).optional(),
  })
  .transform((settings) => {
    const legacyProvided = settings.stickyReallocationBudgetThresholdPct !== undefined;
    const primaryProvided = settings.stickyReallocationPrimaryBudgetThresholdPct !== undefined;
    const secondaryProvided = settings.stickyReallocationSecondaryBudgetThresholdPct !== undefined;
    const primaryThreshold =
      settings.stickyReallocationPrimaryBudgetThresholdPct ??
      settings.stickyReallocationBudgetThresholdPct ??
      95;
    return {
      ...settings,
      stickyReallocationBudgetThresholdPct:
        settings.stickyReallocationBudgetThresholdPct ?? primaryThreshold,
      stickyReallocationPrimaryBudgetThresholdPct: primaryThreshold,
      stickyReallocationSecondaryBudgetThresholdPct:
        settings.stickyReallocationSecondaryBudgetThresholdPct ??
        settings.stickyReallocationBudgetThresholdPct ??
        100,
      __stickyReallocationBudgetThresholdPctProvided: legacyProvided,
      __stickyReallocationPrimaryBudgetThresholdPctProvided: primaryProvided,
      __stickyReallocationSecondaryBudgetThresholdPctProvided: secondaryProvided,
    };
  });

export const SettingsUpdateRequestSchema = z
  .object({
    expectedVersion: z.number().int().min(1).optional(),
    stickyThreadsEnabled: z.boolean().optional(),
    upstreamStreamTransport: UpstreamStreamTransportSchema.optional(),
    prohibitFastMode: z.boolean().optional(),
    httpDownstreamTransportPolicy: HttpDownstreamTransportPolicySchema.optional(),
    upstreamProxyRoutingEnabled: z.boolean().optional(),
    upstreamProxyDefaultPoolId: z.string().nullable().optional(),
    preferEarlierResetAccounts: z.boolean().optional(),
    preferEarlierResetWindow: z.enum(["primary", "secondary"]).optional(),
    showResetCreditBadges: z.boolean().optional(),
    autoRedeemResetCreditsBeforeExpiry: z.boolean().optional(),
    showResetCreditExpiryBadge: z.boolean().optional(),
    routingStrategy: RoutingStrategySchema.optional(),
    subagentAccountPreference: z.enum(["off", "parent_bound_only", "always"]).optional(),
    relativeAvailabilityPower: z.number().positive().optional(),
    relativeAvailabilityTopK: z.number().int().min(1).max(20).optional(),
    singleAccountId: z.string().nullable().optional(),
    claudeSingleAccountId: z.string().nullable().optional(),
    antigravitySingleAccountId: z.string().nullable().optional(),
    proxyAccountResponseCreateLimit: z.number().int().min(0).nullable().optional(),
    proxyAccountStreamLimit: z.number().int().min(0).nullable().optional(),
    proxyAccountStreamRecoveryReserve: z.number().int().min(0).nullable().optional(),
    proxyApiKeyFairShareCongestionThresholdPct: z.number().int().min(0).max(100).nullable().optional(),
    // C2-2 routing/overload: tri-state like the caps (absent = unchanged,
    // null = inherit, value = store); bounds mirror the backend schema.
    proxyOverloadIsolationSeconds: z.number().int().min(0).nullable().optional(),
    proxyAccountErrorRateWeightingEnabled: z.boolean().nullable().optional(),
    proxyAccountInflightPenaltyPct: z.number().min(0).max(100).nullable().optional(),
    proxyAccountLeaseTokenWeight: z.number().min(0).nullable().optional(),
    proxyAccountLeaseTtlSeconds: z.number().positive().nullable().optional(),
    openaiCacheAffinityMaxAgeSeconds: z.number().int().positive().optional(),
    dashboardSessionTtlSeconds: z.number().int().min(3600).optional(),
    stickyReallocationBudgetThresholdPct: z.number().min(0).max(100).optional(),
    stickyReallocationPrimaryBudgetThresholdPct: z.number().min(0).max(100).optional(),
    stickyReallocationSecondaryBudgetThresholdPct: z.number().min(0).max(100).optional(),
    additionalQuotaRoutingPolicies: z
      .record(z.string(), AdditionalQuotaRoutingPolicySchema)
      .optional(),
    warmupModel: z.string().trim().min(1).optional(),
    importWithoutOverwrite: z.boolean().optional(),
    totpRequiredOnLogin: z.boolean().optional(),
    totpRequiredForAdminRole: z.boolean().optional(),
    // Strict, unlike the response field: `updateSettings` parses an `unknown`
    // payload, so a fallback here would turn a typo into a policy relaxation
    // the backend would happily accept.
    localLoginPolicy: StrictLocalLoginPolicySchema.optional(),
    apiKeyAuthEnabled: z.boolean().optional(),
    hideUpstreamQuotaFromApiKeys: z.boolean().optional(),
    limitWarmupEnabled: z.boolean().optional(),
    limitWarmupWindows: LimitWarmupWindowsSchema.optional(),
    limitWarmupModel: LimitWarmupModelSchema.optional(),
    limitWarmupPrompt: LimitWarmupPromptSchema.optional(),
    limitWarmupCooldownSeconds: z.number().int().min(60).optional(),
    limitWarmupExhaustedThresholdPercent: z.number().nonnegative().max(100).optional(),
    limitWarmupIdleThresholdPercent: z.number().positive().max(100).optional(),
    limitWarmupMinAvailablePercent: z.number().positive().max(100).optional(),
    weeklyPaceWorkingDays: WeeklyPaceWorkingDaysValueSchema.optional(),
    weeklyPaceSmoothingMinutes: WeeklyPaceSmoothingMinutesSchema.optional(),
    guestAccessEnabled: z.boolean().optional(),
    limitWarmupStaggeredIdleEnabled: z.boolean().optional(),
    // Tri-state overrides: absent = unchanged, null = clear (inherit env
    // alias), value = store the override.
    requestLogRetentionOverrideDays: z.number().int().min(0).max(3650).nullable().optional(),
    usageHistoryRetentionOverrideDays: z.number().int().min(0).max(3650).nullable().optional(),
    // C2-3 resilience toggles: tri-state (omitted = unchanged, null = reset to
    // inherited, boolean = dashboard value).
    softDrainEnabled: z.boolean().nullable().optional(),
    deterministicFailoverEnabled: z.boolean().nullable().optional(),
    circuitBreakerEnabled: z.boolean().nullable().optional(),
    // M3 codex prewarm: tri-state (omitted = unchanged, null = reset to
    // inherited, boolean = dashboard value).
    httpResponsesSessionBridgeCodexPrewarmEnabled: z.boolean().nullable().optional(),
    // M2 background jobs: tri-state like the resilience toggles.
    authGuardianEnabled: z.boolean().nullable().optional(),
    automationsSchedulerEnabled: z.boolean().nullable().optional(),
    rateLimitResetCreditsRefreshEnabled: z.boolean().nullable().optional(),
    // M5 conversation archive: tri-state (omitted = unchanged, null = reset to
    // inherited, boolean = dashboard value). The card only sends `true` after
    // the confirmation dialog.
    conversationArchiveEnabled: z.boolean().nullable().optional(),
    // end M5 conversation archive
    // R2 spool retention: tri-state (omitted = unchanged, null = reset to
    // inherited, value = dashboard value in seconds). The replay floor is
    // enforced by the backend against the effective values.
    httpResponsesSessionBridgeOperationSpoolRetentionSeconds: z
      .number()
      .positive()
      .max(315360000)
      .nullable()
      .optional(),
    // end R2 spool retention
    // C2-1 timeouts, tri-state like the caps: absent = unchanged, null = clear
    // (inherit environment / default), value = store. Cross-field invariants
    // are enforced by the backend against the effective values.
    upstreamConnectTimeoutSeconds: z.number().positive().max(86400).nullable().optional(),
    proxyRequestBudgetSeconds: z.number().positive().max(86400).nullable().optional(),
    compactRequestBudgetSeconds: z.number().positive().max(86400).nullable().optional(),
    transcriptionRequestBudgetSeconds: z.number().positive().max(86400).nullable().optional(),
    streamIdleTimeoutSeconds: z.number().positive().max(86400).nullable().optional(),
    sseKeepaliveIntervalSeconds: z.number().min(0).max(86400).nullable().optional(),
    // M1 stream/bridge budgets: tri-state like the C2-1 timeouts.
    httpResponsesStreamRequestBudgetSeconds: z.number().positive().max(86400).nullable().optional(),
    httpResponsesSessionBridgeRequestBudgetSeconds: z.number().positive().max(86400).nullable().optional(),
  })
  .superRefine((settings, ctx) => {
    if (
      settings.proxyAccountStreamLimit !== undefined &&
      settings.proxyAccountStreamLimit !== null &&
      settings.proxyAccountStreamLimit > 0 &&
      settings.proxyAccountStreamRecoveryReserve !== undefined &&
      settings.proxyAccountStreamRecoveryReserve !== null &&
      settings.proxyAccountStreamRecoveryReserve > settings.proxyAccountStreamLimit
    ) {
      ctx.addIssue({
        code: "custom",
        path: ["proxyAccountStreamRecoveryReserve"],
        message: "proxyAccountStreamRecoveryReserve must not exceed proxyAccountStreamLimit",
      });
    }
    if (
      settings.requestLogRetentionOverrideDays !== undefined &&
      settings.requestLogRetentionOverrideDays !== null &&
      settings.requestLogRetentionOverrideDays !== 0 &&
      settings.requestLogRetentionOverrideDays < 30
    ) {
      ctx.addIssue({
        code: "custom",
        path: ["requestLogRetentionOverrideDays"],
        message: "request_log_retention_override_days must be 0 (disabled) or >= 30",
      });
    }
    if (
      settings.usageHistoryRetentionOverrideDays !== undefined &&
      settings.usageHistoryRetentionOverrideDays !== null &&
      settings.usageHistoryRetentionOverrideDays !== 0 &&
      settings.usageHistoryRetentionOverrideDays < 45
    ) {
      ctx.addIssue({
        code: "custom",
        path: ["usageHistoryRetentionOverrideDays"],
        message: "usage_history_retention_override_days must be 0 (disabled) or >= 45",
      });
    }
  });

type ParsedDashboardSettings = z.infer<typeof DashboardSettingsSchema>;
type StickyThresholdPresenceFlags = Pick<
  ParsedDashboardSettings,
  | "__stickyReallocationBudgetThresholdPctProvided"
  | "__stickyReallocationPrimaryBudgetThresholdPctProvided"
  | "__stickyReallocationSecondaryBudgetThresholdPctProvided"
>;
type StickyThresholdValues = Pick<
  ParsedDashboardSettings,
  | "stickyReallocationBudgetThresholdPct"
  | "stickyReallocationPrimaryBudgetThresholdPct"
  | "stickyReallocationSecondaryBudgetThresholdPct"
>;

export type DashboardSettings = Omit<
  ParsedDashboardSettings,
  keyof StickyThresholdPresenceFlags | keyof StickyThresholdValues
> &
  Partial<StickyThresholdPresenceFlags> &
  Partial<StickyThresholdValues>;
export type SettingsUpdateRequest = z.infer<typeof SettingsUpdateRequestSchema>;
export type SettingProvenance = z.infer<typeof SettingProvenanceSchema>;
export type AdditionalQuotaRoutingPolicy = z.infer<typeof AdditionalQuotaRoutingPolicySchema>;

export const UpstreamProxyEndpointSchema = z.object({
  id: z.string(),
  name: z.string(),
  scheme: z.enum(["http", "https", "socks5", "socks5h"]),
  host: z.string(),
  port: z.number().int(),
  username: z.string().nullable().optional(),
  isActive: z.boolean(),
  // Credentials cross the LB-to-proxy hop unencrypted (http/socks5 with a
  // username or password); the endpoint list renders a warning.
  plaintextCredentials: z.boolean().optional().default(false),
});

export const UpstreamProxyEndpointCreateRequestSchema = z.object({
  name: z.string().trim().min(1).max(128),
  scheme: z.enum(["http", "https", "socks5", "socks5h"]),
  host: z.string().trim().min(1).max(255),
  port: z.number().int().min(1).max(65535),
  username: z.string().trim().max(255).nullable().optional(),
  password: z.string().max(1024).nullable().optional(),
  isActive: z.boolean().optional().default(true),
});

export const UpstreamProxyEndpointTestResponseSchema = z.object({
  endpointId: z.string(),
  ok: z.boolean(),
  statusCode: z.number().int().nullable().optional(),
  elapsedMs: z.number().int().nullable().optional(),
  error: z.string().nullable().optional(),
});

export const UpstreamProxyPoolSchema = z.object({
  id: z.string(),
  name: z.string(),
  isActive: z.boolean(),
  endpointIds: z.array(z.string()),
});

export const UpstreamProxyPoolCreateRequestSchema = z.object({
  name: z.string().trim().min(1).max(128),
  endpointIds: z.array(z.string()).default([]),
  isActive: z.boolean().optional().default(true),
});

export const UpstreamProxyPoolMemberRequestSchema = z.object({
  endpointId: z.string().min(1),
  sortOrder: z.number().int().optional().default(0),
  weight: z.number().int().min(1).optional().default(1),
  isActive: z.boolean().optional().default(true),
});

export const AccountProxyBindingSchema = z.object({
  accountId: z.string(),
  poolId: z.string(),
  isActive: z.boolean(),
});

export const AccountProxyBindingRequestSchema = z.object({
  poolId: z.string().min(1),
  isActive: z.boolean().optional().default(true),
});

export const UpstreamProxyAdminSchema = z.object({
  routingEnabled: z.boolean(),
  defaultPoolId: z.string().nullable(),
  endpoints: z.array(UpstreamProxyEndpointSchema),
  pools: z.array(UpstreamProxyPoolSchema),
  bindings: z.array(AccountProxyBindingSchema),
});

export const NordVpnDetectionSchema = z.object({
  credentialsSource: z.enum(["saved", "none"]),
  proxyScheme: z.literal("https"),
  proxyPort: z.literal(89),
});

export const NordVpnServerSchema = z.object({
  id: z.string(),
  name: z.string(),
  server: z.string(),
  hostname: z.string(),
  proxyHost: z.string(),
  countryCode: z.string(),
  country: z.string(),
  city: z.string().nullable(),
  load: z.number().int().min(0).max(100),
});

export const NordVpnCountrySchema = z.object({
  code: z.string(),
  name: z.string(),
  serverCount: z.number().int().positive(),
  servers: z.array(NordVpnServerSchema),
});

export const NordVpnCatalogSchema = z.object({
  countries: z.array(NordVpnCountrySchema),
  totalServers: z.number().int().nonnegative(),
});

export const NordVpnTestRequestSchema = z.object({
  username: z.string().trim().max(255).nullable().optional(),
  password: z.string().trim().max(1024).nullable().optional(),
  proxyHost: z.string().trim().min(1).max(253).nullable().optional(),
});

export const NordVpnTestResponseSchema = z.object({
  server: z.string(),
  ip: z.string(),
  elapsedMs: z.number().int().nonnegative(),
});

export const NordVpnImportServerSchema = z.object({
  proxyHost: z.string().trim().min(1).max(253),
  countryCode: z.string().trim().max(8).nullable().optional(),
  city: z.string().trim().max(96).nullable().optional(),
});

export const NordVpnImportRequestSchema = z.object({
  username: z.string().trim().max(255).nullable().optional(),
  password: z.string().trim().max(1024).nullable().optional(),
  servers: z.array(NordVpnImportServerSchema).min(1).max(10000),
  poolName: z.string().trim().min(1).max(128).nullable().optional(),
});

export const NordVpnImportResponseSchema = z.object({
  imported: z.array(UpstreamProxyEndpointSchema),
  skippedCount: z.number().int().nonnegative(),
  poolId: z.string().nullable().optional(),
});

// M4 model catalogue: per-model context window overrides. `source` is
// "dashboard" when a dashboard row exists for the slug and "env" when only the
// CODEX_LB_MODEL_CONTEXT_WINDOW_OVERRIDES entry applies; `envValue` is that
// entry (null when the environment has none).
export const ModelContextWindowOverrideSchema = z.object({
  slug: z.string().min(1),
  contextWindow: z.number().int().positive(),
  source: z.enum(["dashboard", "env"]),
  envValue: z.number().int().positive().nullable().optional().default(null),
});

// How Codex may predict the next message in a model's chats.
export const PredictionModeSchema = z.enum(["automatic", "on_demand", "off"]);

// A model currently offered to clients. `displayName` is the name clients see:
// the operator's name when `renamed`, otherwise `providerDisplayName`.
// `maxContextWindow` is the largest override the backend accepts (null when
// the provider declares none); image models have no context window at all.
// `listed` is false when it is hidden from client model lists. `predictionMode`
// is the operator's choice; null keeps `defaultPredictionMode`, which is null
// where predictions don't apply.
export const ModelCatalogueEntrySchema = z.object({
  slug: z.string().min(1),
  displayName: z.string(),
  providerDisplayName: z.string(),
  renamed: z.boolean(),
  image: z.boolean(),
  provider: z.string(),
  defaultContextWindow: z.number().int().positive().nullable(),
  maxContextWindow: z.number().int().positive().nullable(),
  listed: z.boolean(),
  predictionMode: PredictionModeSchema.nullable(),
  defaultPredictionMode: PredictionModeSchema.nullable(),
  redirectTargetModel: z.string().nullable(),
  redirectTargetOverrideTokens: z.number().int().positive().nullable(),
  retired: z.boolean(),
});

export const ModelContextWindowOverridesSchema = z.object({
  models: z.array(ModelCatalogueEntrySchema),
  overrides: z.array(ModelContextWindowOverrideSchema),
});

export const ModelContextWindowOverrideUpsertRequestSchema = z.object({
  contextWindow: z.number().int().positive(),
});

export const ModelDisplayNameUpsertRequestSchema = z.object({
  displayName: z.string().trim().min(1).max(255),
});

// Native compaction model routes: a coding model's compaction runs on another
// native model. `models` are the native models a route may name, with the
// efforts each supports; a route is "inactive" while the live catalog makes it
// incompatible, and `reason` names why.
export const CompactionRouteModelSchema = z.object({
  slug: z.string().min(1),
  displayName: z.string(),
  reasoningEfforts: z.array(z.string()),
  listed: z.boolean(),
});

export const CompactionRouteSchema = z.object({
  slug: z.string().min(1),
  compactionModel: z.string().min(1),
  reasoningEffort: z.string().nullable(),
  status: z.enum(["active", "inactive"]),
  reason: z.string().nullable(),
});

export const CompactionRoutesSchema = z.object({
  models: z.array(CompactionRouteModelSchema),
  routes: z.array(CompactionRouteSchema),
});

export const CompactionRouteUpsertRequestSchema = z.object({
  compactionModel: z.string().min(1),
  reasoningEffort: z.string().min(1).nullable(),
});

export const ModelRedirectSchema = z.object({
  sourceModel: z.string().min(1),
  targetModel: z.string().min(1),
  status: z.enum(["active", "inactive"]),
  reason: z.string().nullable(),
});

const ModelRedirectProviderSchema = z.object({
  provider: z.string(),
  models: z.array(z.object({
    slug: z.string().min(1),
    displayName: z.string(),
    hidden: z.boolean(),
    image: z.boolean(),
  })),
});

export const ModelRedirectsSchema = z.object({
  redirects: z.array(ModelRedirectSchema),
  targets: z.array(ModelRedirectProviderSchema),
  // Image models clients request natively, such as the Codex image backend's.
  imageSources: z.array(z.string().min(1)),
  // Provider catalogue text models no account has enabled: requested models only.
  disabledModels: z.array(ModelRedirectProviderSchema),
});

export const ModelRedirectUpsertRequestSchema = z.object({ targetModel: z.string().min(1) });
// end M4 model catalogue

export type UpstreamProxyEndpoint = z.infer<typeof UpstreamProxyEndpointSchema>;
export type UpstreamProxyEndpointCreateRequest = z.infer<typeof UpstreamProxyEndpointCreateRequestSchema>;
export type UpstreamProxyEndpointTestResponse = z.infer<typeof UpstreamProxyEndpointTestResponseSchema>;
export type UpstreamProxyPool = z.infer<typeof UpstreamProxyPoolSchema>;
export type UpstreamProxyPoolCreateRequest = z.infer<typeof UpstreamProxyPoolCreateRequestSchema>;
export type UpstreamProxyPoolMemberRequest = z.infer<typeof UpstreamProxyPoolMemberRequestSchema>;
export type AccountProxyBinding = z.infer<typeof AccountProxyBindingSchema>;
export type AccountProxyBindingRequest = z.infer<typeof AccountProxyBindingRequestSchema>;
export type UpstreamProxyAdmin = z.infer<typeof UpstreamProxyAdminSchema>;
export type NordVpnDetection = z.infer<typeof NordVpnDetectionSchema>;
export type NordVpnServer = z.infer<typeof NordVpnServerSchema>;
export type NordVpnCountry = z.infer<typeof NordVpnCountrySchema>;
export type NordVpnCatalog = z.infer<typeof NordVpnCatalogSchema>;
export type NordVpnTestRequest = z.infer<typeof NordVpnTestRequestSchema>;
export type NordVpnTestResponse = z.infer<typeof NordVpnTestResponseSchema>;
export type NordVpnImportServer = z.infer<typeof NordVpnImportServerSchema>;
export type NordVpnImportRequest = z.infer<typeof NordVpnImportRequestSchema>;
export type NordVpnImportResponse = z.infer<typeof NordVpnImportResponseSchema>;
export type ModelContextWindowOverride = z.infer<typeof ModelContextWindowOverrideSchema>;
export type ModelCatalogueEntry = z.infer<typeof ModelCatalogueEntrySchema>;
export type PredictionMode = z.infer<typeof PredictionModeSchema>;
export type ModelContextWindowOverrides = z.infer<typeof ModelContextWindowOverridesSchema>;
export type ModelContextWindowOverrideUpsertRequest = z.infer<typeof ModelContextWindowOverrideUpsertRequestSchema>;
export type CompactionRouteModel = z.infer<typeof CompactionRouteModelSchema>;
export type CompactionRoute = z.infer<typeof CompactionRouteSchema>;
export type CompactionRoutes = z.infer<typeof CompactionRoutesSchema>;
export type CompactionRouteUpsertRequest = z.infer<typeof CompactionRouteUpsertRequestSchema>;
export type ModelRedirect = z.infer<typeof ModelRedirectSchema>;
export type ModelRedirects = z.infer<typeof ModelRedirectsSchema>;
