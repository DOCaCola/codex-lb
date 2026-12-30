import { z } from "zod";

import { AccountAdditionalQuotaSchema, AccountSummarySchema } from "@/features/accounts/schemas";
import type { AccountSummary } from "@/features/accounts/schemas";
import { QUOTA_FAMILIES } from "@/features/antigravity/api";

export { AccountAdditionalQuotaSchema, AccountSummarySchema };
export type { AccountSummary };
export type { AccountAdditionalQuota as AdditionalQuota } from "@/features/accounts/schemas";

const OverviewTimeframeKeySchema = z.enum(["1d", "7d", "30d"]);
export type OverviewTimeframe = z.infer<typeof OverviewTimeframeKeySchema>;
export const OVERVIEW_TIMEFRAMES = OverviewTimeframeKeySchema.options;
export const DEFAULT_OVERVIEW_TIMEFRAME: OverviewTimeframe = "7d";

export function parseOverviewTimeframe(value: string | null | undefined): OverviewTimeframe {
  const parsed = OverviewTimeframeKeySchema.safeParse(value);
  return parsed.success ? parsed.data : DEFAULT_OVERVIEW_TIMEFRAME;
}

const ConversationTimeframeKeySchema = z.enum(["1d", "7d", "30d"]);
export type ConversationTimeframe = z.infer<typeof ConversationTimeframeKeySchema>;
export const DEFAULT_CONVERSATION_TIMEFRAME: ConversationTimeframe = "7d";

export function parseConversationTimeframe(value: string | null | undefined): ConversationTimeframe {
  const parsed = ConversationTimeframeKeySchema.safeParse(value);
  return parsed.success ? parsed.data : DEFAULT_CONVERSATION_TIMEFRAME;
}

const UsageHistoryItemSchema = z.object({
  accountId: z.string(),
  remainingPercentAvg: z.number().nullable(),
  capacityCredits: z.number(),
  remainingCredits: z.number(),
});

export const UsageWindowSchema = z.object({
  windowKey: z.string(),
  windowMinutes: z.number().nullable(),
  accounts: z.array(UsageHistoryItemSchema),
});

const UsageSummaryWindowSchema = z.object({
  remainingPercent: z.number(),
  capacityCredits: z.number(),
  remainingCredits: z.number(),
  resetAt: z.iso.datetime({ offset: true }).nullable(),
  windowMinutes: z.number().nullable(),
});

const DashboardOverviewTimeframeSchema = z.object({
  key: OverviewTimeframeKeySchema,
  windowMinutes: z.number().int().positive(),
  bucketSeconds: z.number().int().positive(),
  bucketCount: z.number().int().positive(),
});

const CostCoverageSchema = z.object({
  knownCostUsd: z.number(),
  pricedRequests: z.number().int().nonnegative(),
  unpricedRequests: z.number().int().nonnegative(),
  unmeteredRequests: z.number().int().nonnegative(),
  coverageUnknown: z.boolean(),
});

const UsageCostSchema = z.object({
  currency: z.string(),
  totalUsd: z.number(),
  costCoverage: CostCoverageSchema,
});

const DashboardMetricsSchema = z.object({
  requests: z.number().nullable(),
  tokens: z.number().nullable(),
  cachedInputTokens: z.number().nullable(),
  errorRate: z.number().nullable(),
  errorCount: z.number().nullable(),
  cancelledCount: z.number().int().nonnegative().nullable().optional(),
  topError: z.string().nullable(),
  conversations: z.number().int().nullable().optional().default(null),
  conversationRequests: z.number().int().nonnegative().optional().default(0),
});

const DashboardMetricsComparisonPreviousSchema = z.object({
  requests: z.number(),
  tokens: z.number(),
  costUsd: z.number(),
  costCoverage: CostCoverageSchema,
});

const DashboardMetricsComparisonSchema = z.object({
  canCompare: z.boolean(),
  previous: DashboardMetricsComparisonPreviousSchema,
});

const TrendPointSchema = z.object({
  t: z.iso.datetime({ offset: true }),
  v: z.number(),
  // Present on cost points only; `v` is then the bucket's known-cost subtotal.
  coverage: CostCoverageSchema.nullable().optional(),
});

const MetricsTrendsSchema = z.object({
  requests: z.array(TrendPointSchema),
  tokens: z.array(TrendPointSchema),
  cost: z.array(TrendPointSchema),
  errorRate: z.array(TrendPointSchema),
  conversations: z.array(TrendPointSchema).optional().default([]),
});

export const DepletionSchema = z.object({
  risk: z.number(),
  riskLevel: z.enum(["safe", "warning", "danger", "critical"]),
  burnRate: z.number(),
  safeUsagePercent: z.number(),
  projectedExhaustionAt: z.iso.datetime({ offset: true }).nullable().optional(),
  secondsUntilExhaustion: z.number().nullable().optional(),
});

const WeeklyCreditResetEventSchema = z.object({
  at: z.iso.datetime({ offset: true }),
  creditsReturned: z.number(),
  // The account whose expiring reset is redeemed automatically then, ahead of its own weekly reset.
  automaticAccountId: z.string().nullable().optional(),
  // Quota the recent burn leaves unused at an automatic reset; null without a measured burn.
  unusedCredits: z.number().nullable().optional(),
});

const WeeklyCreditSubscriptionEndSchema = z.object({
  at: z.iso.datetime({ offset: true }),
  weeklyCredits: z.number(),
});

const WeeklyCreditAnnouncedResetSchema = z.object({
  at: z.iso.datetime({ offset: true }),
  creditsReturned: z.number(),
  // Quota the recent burn leaves unused at the reset; null without a measured burn.
  unusedCredits: z.number().nullable(),
});

const WeeklyCreditApiKeyAttributionSchema = z.object({
  // Stable key id; absent on backends that predate per-key attribution ids.
  apiKeyId: z.string().nullable().optional(),
  name: z.string(),
  requests: z.number().int().nonnegative(),
  billableTokens: z.number().int().nonnegative(),
  cachedTokens: z.number().int().nonnegative(),
  dominantModel: z.string(),
  costCoverage: CostCoverageSchema,
  // Known cost in 10-minute buckets over the attribution window, oldest first.
  costBuckets: z.array(z.number()),
});

const WeeklyCreditPaceStatusSchema = z.enum(["behind", "on_track", "ahead", "danger"]);
const WeeklyCreditRunwayStatusSchema = z.enum(["safe", "tight", "lapses", "runs_dry"]);
const WeeklyCreditPaceUnitSchema = z.enum(["credits", "pro_units"]);

const WeeklyCreditPaceSchema = z.object({
  unit: WeeklyCreditPaceUnitSchema,
  totalFullCredits: z.number(),
  totalActualRemainingCredits: z.number(),
  totalExpectedRemainingCredits: z.number(),
  actualUsedPercent: z.number(),
  scheduledUsedPercent: z.number(),
  deltaPercent: z.number(),
  scheduleGapCredits: z.number(),
  smoothedDeltaPercent: z.number().optional(),
  smoothedScheduleGapCredits: z.number().optional(),
  paceGapSmoothingMinutes: z.number().int().positive().optional(),
  overPlanCredits: z.number(),
  projectedShortfallCredits: z.number(),
  pauseForBreakEvenHours: z.number().nullable(),
  paceMultiplier: z.number().nullable(),
  throttleToPercent: z.number().nullable(),
  reduceByPercent: z.number().nullable(),
  proAccountEquivalentToCoverOverPlan: z.number().nullable(),
  proAccountsToCoverOverPlan: z.number().int().nullable(),
  projectedDepletionHours: z.number().nullable(),
  projectedMinimumRemainingCredits: z.number().nullable(),
  forecastBurnRateCreditsPerHour: z.number().nullable(),
  scheduledBurnRateCreditsPerHour: z.number(),
  // Runway fields (additive; optional so older backends still parse).
  headroomPercent: z.number().optional(),
  headroomCredits: z.number().optional(),
  // What accounts running on purchased credits can still spend; null while none does, or when unlimited.
  purchasedCredits: z.number().nullable().optional(),
  purchasedCreditsUnlimited: z.boolean().optional(),
  burnRateRecentCreditsPerHour: z.number().nullable().optional(),
  depletionEtaHours: z.number().nullable().optional(),
  nextReliefInHours: z.number().nullable().optional(),
  nextReliefCredits: z.number().nullable().optional(),
  lapsingCredits: z.number().nullable().optional(),
  lapseInHours: z.number().nullable().optional(),
  useUpRateCreditsPerHour: z.number().nullable().optional(),
  resetEvents: z.array(WeeklyCreditResetEventSchema).optional(),
  // The announced reset of every account, for the accounts still waiting for it.
  announcedReset: WeeklyCreditAnnouncedResetSchema.nullable().optional(),
  subscriptionEnds: z.array(WeeklyCreditSubscriptionEndSchema).optional(),
  runwayStatus: WeeklyCreditRunwayStatusSchema.optional(),
  saturatedAccountCount: z.number().int().nonnegative().optional(),
  addProAccounts: z.number().int().nullable().optional(),
  status: WeeklyCreditPaceStatusSchema,
  accountCount: z.number().int().nonnegative(),
  staleAccountCount: z.number().int().nonnegative(),
  inactiveAccountCount: z.number().int().nonnegative(),
  confidence: z.enum(["high", "medium", "low"]),
});

const DashboardTopConsumersSchema = z.object({
  codex: z.array(WeeklyCreditApiKeyAttributionSchema),
  claude: z.array(WeeklyCreditApiKeyAttributionSchema),
  antigravity: z.array(WeeklyCreditApiKeyAttributionSchema),
});

/** Weekly pace of one Antigravity model family; Google limits the families separately. */
const AntigravityFamilyPaceSchema = z.object({
  family: z.enum(QUOTA_FAMILIES),
  pace: WeeklyCreditPaceSchema,
});

export const DashboardOverviewSchema = z.object({
  lastSyncAt: z.iso.datetime({ offset: true }).nullable(),
  timeframe: DashboardOverviewTimeframeSchema,
  accounts: z.array(AccountSummarySchema),
  summary: z.object({
    primaryWindow: UsageSummaryWindowSchema,
    secondaryWindow: UsageSummaryWindowSchema.nullable(),
    cost: UsageCostSchema,
    metrics: DashboardMetricsSchema.nullable(),
    comparison: DashboardMetricsComparisonSchema.optional(),
  }),
  windows: z.object({
    primary: UsageWindowSchema,
    secondary: UsageWindowSchema.nullable(),
  }),
  trends: MetricsTrendsSchema,
  additionalQuotas: z.array(AccountAdditionalQuotaSchema).default([]),
  depletionPrimary: DepletionSchema.nullable().optional(),
  depletionSecondary: DepletionSchema.nullable().optional(),
  weeklyCreditPace: WeeklyCreditPaceSchema.nullable().optional(),
  claudeWeeklyPace: WeeklyCreditPaceSchema.nullable(),
  antigravityWeeklyPace: z.array(AntigravityFamilyPaceSchema),
  topConsumers: DashboardTopConsumersSchema,
});

export const DashboardProjectionsSchema = z.object({
  depletionPrimary: DepletionSchema.nullable().optional(),
  depletionSecondary: DepletionSchema.nullable().optional(),
  weeklyCreditPace: WeeklyCreditPaceSchema.nullable().optional(),
  claudeWeeklyPace: WeeklyCreditPaceSchema.nullable(),
  antigravityWeeklyPace: z.array(AntigravityFamilyPaceSchema),
  topConsumers: DashboardTopConsumersSchema,
});

const RequestLogCostBreakdownSchema = z.object({
  inputUsd: z.number().nullable().optional().default(null),
  cachedInputUsd: z.number().nullable().optional().default(null),
  outputUsd: z.number().nullable().optional().default(null),
  totalUsd: z.number().nullable().optional().default(null),
  cacheWriteUsd: z.number().nullable().optional(),
});

const RequestKindSchema = z.enum([
  "normal", "warmup", "limit_warmup", "prewarm", "compaction", "realtime_live", "count_tokens", "codex_context",
]);

const RequestOperationSchema = z.enum([
  "unknown", "responses", "chat_completions", "messages", "count_tokens", "compaction", "composer_prediction",
  "composer_prediction_manual", "checkpoint_handoff",
  "image_generation", "image_edit", "transcription", "embeddings", "file_create", "file_finalize",
  "web_search", "goal_read", "goal_set", "goal_clear", "memory_summary", "analytics", "safety",
  "identity_keys", "realtime_call", "realtime_session",
]);

export const RequestLogSchema = z.object({
  // Row identity; requestId repeats when a request is retried.
  id: z.number().int(),
  requestedAt: z.iso.datetime({ offset: true }),
  accountId: z.string().nullable(),
  planType: z.string().nullable().optional().default(null),
  apiKeyName: z.string().nullable().optional().default(null),
  apiKeyId: z.string().nullable().optional().default(null),
  requestId: z.string(),
  archiveRequestId: z.string().nullable().optional(),
  requestKind: RequestKindSchema.optional().default("normal"),
  requestOperation: RequestOperationSchema.nullable().optional(),
  connectionRequestKind: z.enum(["normal", "prewarm"]).nullable().optional(),
  model: z.string(),
  requestedModel: z.string().nullable(),
  source: z.string().nullable().optional().default(null),
  modelSourceId: z.string().nullable().optional(),
  modelSourceName: z.string().nullable().optional(),
  modelSourceKind: z.string().nullable().optional(),
  transport: z.string().nullable().optional().default(null),
  upstreamTransport: z.string().nullable().optional(),
  upstreamProxyRouteMode: z.string().nullable().optional(),
  upstreamProxyPoolId: z.string().nullable().optional(),
  upstreamProxyEndpointId: z.string().nullable().optional(),
  upstreamProxyFallbackUsed: z.boolean().nullable().optional(),
  upstreamProxyFailClosedReason: z.string().nullable().optional(),
  useragent: z.string().nullable().optional().default(null),
  useragentGroup: z.string().nullable().optional().default(null),
  clientIp: z.string().nullable().optional().default(null),
  conversationId: z.string().nullable().optional().default(null),
  serviceTier: z.string().nullable().optional().default(null),
  requestedServiceTier: z.string().nullable().optional().default(null),
  actualServiceTier: z.string().nullable().optional().default(null),
  status: z.string(),
  errorCode: z.string().nullable(),
  errorMessage: z.string().nullable(),
  failurePhase: z.string().nullable().optional().default(null),
  failureDetail: z.string().nullable().optional().default(null),
  failureExceptionType: z.string().nullable().optional().default(null),
  upstreamStatusCode: z.number().int().nullable().optional().default(null),
  upstreamErrorCode: z.string().nullable().optional().default(null),
  bridgeStage: z.string().nullable().optional().default(null),
  tokens: z.number().nullable(),
  inputTokens: z.number().nullable().optional().default(null),
  outputTokens: z.number().nullable().optional().default(null),
  outputTokensRaw: z.number().nullable().optional().default(null),
  reasoningTokens: z.number().nullable().optional(),
  cachedInputTokens: z.number().nullable(),
  cacheCreationTokens: z.number().int().nonnegative().nullable().optional(),
  cacheCreation5mTokens: z.number().int().nonnegative().nullable().optional(),
  cacheCreation1hTokens: z.number().int().nonnegative().nullable().optional(),
  reasoningEffort: z.string().nullable(),
  upstreamReasoningEffort: z.string().nullable().optional(),
  upstreamThinkingMode: z.string().nullable().optional(),
  upstreamThinkingBudgetTokens: z.number().int().nonnegative().nullable().optional(),
  costUsd: z.number().nullable(),
  costProvenance: z.string().nullable().optional(),
  costBreakdown: RequestLogCostBreakdownSchema.nullable().optional().default(null),
  latencyMs: z.number().nullable(),
  latencyFirstTokenMs: z.number().nullable().optional().default(null),
  latencyUpstreamTerminalMs: z.number().nullable().optional(),
  latencyQueueMs: z.number().nullable().optional().default(null),
});

export const RequestLogsResponseSchema = z.object({
  requests: z.array(RequestLogSchema),
  total: z.number().int().nonnegative(),
  hasMore: z.boolean(),
  costCoverage: CostCoverageSchema.optional(),
});

const RequestLogModelOptionSchema = z.object({
  model: z.string(),
  reasoningEffort: z.string().nullable(),
});

const RequestLogApiKeyOptionSchema = z.object({
  id: z.string(),
  name: z.string(),
  keyPrefix: z.string().nullable().optional().default(null),
});

export const RequestLogFilterOptionsSchema = z.object({
  accountIds: z.array(z.string()),
  accountLabels: z.record(z.string(), z.string()).optional(),
  modelOptions: z.array(RequestLogModelOptionSchema),
  apiKeys: z.array(RequestLogApiKeyOptionSchema),
  statuses: z.array(z.string()),
  requestOperations: z.array(RequestOperationSchema),
});

const RequestLogTimeframeSchema = z.enum(["all", "1h", "24h", "7d"]);
export type RequestLogTimeframe = z.infer<typeof RequestLogTimeframeSchema>;

export const FilterStateSchema = z.object({
  search: z.string(),
  timeframe: RequestLogTimeframeSchema,
  accountIds: z.array(z.string()),
  apiKeyIds: z.array(z.string()),
  modelOptions: z.array(z.string()),
  statuses: z.array(z.string()),
  requestOperations: z.array(z.string()),
  conversationId: z.string().nullable().optional().default(null),
  limit: z.number().int().positive(),
  offset: z.number().int().nonnegative(),
});

export type DashboardMetrics = z.infer<typeof DashboardMetricsSchema>;
export type DashboardMetricsComparison = z.infer<typeof DashboardMetricsComparisonSchema>;
export type DashboardOverview = z.infer<typeof DashboardOverviewSchema>;
export type DashboardProjections = z.infer<typeof DashboardProjectionsSchema>;
export type DashboardOverviewTimeframe = z.infer<typeof DashboardOverviewTimeframeSchema>;
export type TrendPoint = z.infer<typeof TrendPointSchema>;
export type MetricsTrends = z.infer<typeof MetricsTrendsSchema>;
export type UsageWindow = z.infer<typeof UsageWindowSchema>;
export type RequestLog = z.infer<typeof RequestLogSchema>;
export type RequestLogsResponse = z.infer<typeof RequestLogsResponseSchema>;
export type RequestLogFilterOptions = z.infer<typeof RequestLogFilterOptionsSchema>;
export type FilterState = z.infer<typeof FilterStateSchema>;
export type Depletion = z.infer<typeof DepletionSchema>;
export type ServerWeeklyCreditPace = z.infer<typeof WeeklyCreditPaceSchema>;
export type WeeklyCreditResetEvent = z.infer<typeof WeeklyCreditResetEventSchema>;
export type WeeklyCreditApiKeyAttribution = z.infer<typeof WeeklyCreditApiKeyAttributionSchema>;
export type WeeklyCreditPaceStatus = z.infer<typeof WeeklyCreditPaceStatusSchema>;
export type WeeklyCreditRunwayStatus = z.infer<typeof WeeklyCreditRunwayStatusSchema>;
export type WeeklyCreditPaceUnit = z.infer<typeof WeeklyCreditPaceUnitSchema>;
export type DashboardTopConsumers = z.infer<typeof DashboardTopConsumersSchema>;
export type AntigravityFamilyPace = z.infer<typeof AntigravityFamilyPaceSchema>;

export const DashboardViewSchema = z.enum(["request-logs", "conversations"]);
export type DashboardView = z.infer<typeof DashboardViewSchema>;
export const DEFAULT_DASHBOARD_VIEW: DashboardView = "request-logs";

export function parseDashboardView(value: string | null | undefined): DashboardView {
  const parsed = DashboardViewSchema.safeParse(value);
  return parsed.success ? parsed.data : DEFAULT_DASHBOARD_VIEW;
}

const ConversationModelEffortSchema = z.object({
  model: z.string(),
  reasoningEffort: z.string().nullable().optional().default(null),
});

export const ConversationModelStatSchema = z.object({
  modelEffort: ConversationModelEffortSchema,
  reqs: z.number().int().nonnegative(),
  totalElapsedTime: z.number().int().nonnegative(),
  totalInputTokens: z.number().int().nonnegative(),
  cachedInputTokens: z.number().int().nonnegative().nullable(),
  totalOutputTokens: z.number().int().nonnegative(),
  totalCostUsd: z.number(),
  costCoverage: CostCoverageSchema,
});

export const ConversationEntrySchema = z.object({
  conversationId: z.string(),
  firstRequest: z.iso.datetime({ offset: true }),
  lastRequest: z.iso.datetime({ offset: true }),
  requestCount: z.number().int().nonnegative(),
  representativeAccount: z.string().nullable().optional().default(null),
  remainingAccountCount: z.number().int().nonnegative(),
  apiKeyId: z.string().nullable().optional().default(null),
  apiKeyName: z.string().nullable().optional().default(null),
  representativeModel: z.string().nullable().optional().default(null),
  remainingModelCount: z.number().int().nonnegative(),
  totalTokens: z.number().int().nonnegative(),
  cachedInputTokens: z.number().int().nonnegative().nullable(),
  totalCostUsd: z.number(),
  costCoverage: CostCoverageSchema,
});

export const ConversationsResponseSchema = z.object({
  conversations: z.array(ConversationEntrySchema),
  total: z.number().int().nonnegative(),
  hasMore: z.boolean(),
});

export const ConversationAnalyticsSchema = z.object({
  start: z.iso.datetime({ offset: true }),
  end: z.iso.datetime({ offset: true }),
  models: z.array(z.object({
    model: z.string(),
    reasoningEffort: z.string().nullable(),
    requests: z.number().int().nonnegative(),
    errors: z.number().int().nonnegative(),
    cancelled: z.number().int().nonnegative(),
    meanTtftMs: z.number().nonnegative().nullable(),
    ttftSamples: z.number().int().nonnegative(),
    meanTps: z.number().nonnegative().nullable(),
    tpsSamples: z.number().int().nonnegative(),
    cacheWriteTokens: z.number().int().nonnegative(),
    cacheWriteSamples: z.number().int().nonnegative(),
  })),
  activity: z.array(z.object({
    at: z.iso.datetime({ offset: true }),
    requests: z.number().int().nonnegative(),
    errors: z.number().int().nonnegative(),
    cancelled: z.number().int().nonnegative(),
  })),
});

export const ConversationDetailsSchema = z.object({
  conversationId: z.string(),
  start: z.iso.datetime({ offset: true }),
  latest: z.iso.datetime({ offset: true }),
  accountCount: z.number().int().nonnegative(),
  totalElapsedTime: z.number().int().nonnegative(),
  dominantUseragentGroup: z.string().nullable().optional().default(null),
  modelStats: z.array(ConversationModelStatSchema).default([]),
  analytics: ConversationAnalyticsSchema,
});

export const ConversationFilterStateSchema = z.object({
  search: z.string(),
  limit: z.number().int().positive(),
  offset: z.number().int().nonnegative(),
  timeframe: ConversationTimeframeKeySchema,
});

export const CacheEventSchema = z.enum([
  "first", "compaction", "model_switch", "account_switch", "idle_expiry", "bust", "growth", "miss",
]);

export const ConversationTraceRequestSchema = z.object({
  id: z.number().int(),
  requestedAt: z.iso.datetime({ offset: true }),
  model: z.string(),
  reasoningEffort: z.string().nullable(),
  requestKind: RequestKindSchema,
  requestOperation: RequestOperationSchema.nullable(),
  status: z.string(),
  errorCode: z.string().nullable(),
  latencyMs: z.number().int().nullable(),
  latencyFirstTokenMs: z.number().int().nullable(),
  promptTokens: z.number().int().nonnegative(),
  cacheReadTokens: z.number().int().nonnegative(),
  cacheWriteTokens: z.number().int().nullable(),
  outputTokens: z.number().int().nullable(),
  cacheReadRatio: z.number().nullable(),
  cacheEvent: CacheEventSchema.nullable(),
  idleGapMs: z.number().int().nullable(),
});

export const ConversationTraceSchema = z.object({
  requests: z.array(ConversationTraceRequestSchema),
  total: z.number().int().nonnegative(),
  hasMore: z.boolean(),
});

export type CacheEvent = z.infer<typeof CacheEventSchema>;
export type ConversationTraceRequest = z.infer<typeof ConversationTraceRequestSchema>;
export type ConversationTrace = z.infer<typeof ConversationTraceSchema>;

export type ConversationModelEffort = z.infer<typeof ConversationModelEffortSchema>;
export type ConversationModelStat = z.infer<typeof ConversationModelStatSchema>;
export type ConversationEntry = z.infer<typeof ConversationEntrySchema>;
export type ConversationsResponse = z.infer<typeof ConversationsResponseSchema>;
export type ConversationDetails = z.infer<typeof ConversationDetailsSchema>;
export type ConversationFilterState = z.infer<typeof ConversationFilterStateSchema>;
