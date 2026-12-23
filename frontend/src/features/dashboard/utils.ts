import { formatCoveredCostShort, isCostCoverageComplete } from "@/features/dashboard/cost-coverage";
import type { AntigravityAccount, QuotaFamily } from "@/features/antigravity/api";
import type { ClaudeAccount } from "@/features/claude/api";
import i18n from "@/i18n";
import type {
  AccountSummary,
  AntigravityFamilyPace,
  DashboardOverview,
  DashboardProjections,
  DashboardTopConsumers,
  Depletion,
  ServerWeeklyCreditPace,
  TrendPoint,
  UsageWindow,
  WeeklyCreditPaceStatus,
  WeeklyCreditPaceUnit,
  WeeklyCreditRunwayStatus,
} from "@/features/dashboard/schemas";
import { formatCompactAccountId } from "@/utils/account-identifiers";
import { quotaBreakdown } from "@/utils/quota";
import {
  formatCachedTokensMeta,
  formatCompactNumber,
  formatCurrency,
  formatNumber,
  formatRate,
  formatWindowMinutes,
} from "@/utils/formatters";

function t(key: string, options?: Record<string, unknown>): string {
  return options ? i18n.t(key, options) : i18n.t(key);
}

export type RemainingItem = {
  accountId: string;
  label: string;
  /** Suffix appended after the label (e.g. compact account ID for duplicates). Not blurred. */
  labelSuffix: string;
  /** True when the displayed label is the account email (should be blurred in privacy mode). */
  isEmail: boolean;
  value: number;
  remainingPercent: number | null;
  /** Credits kept back by the account's usage limit; not part of `value`. */
  reservedValue?: number;
  /** The account's chart colour; absent until account colours have loaded. */
  color?: string;
};

export type DashboardStat = {
  label: string;
  value: string;
  /** Unit after the value, for example "Plus / 7d". */
  unit?: string;
  meta?: string;
  /** Explanation shown on hover. */
  description?: string;
  comparison?: DashboardStatComparison;
  trend: { value: number }[];
  trendColor: string;
};

export type DashboardStatComparison = {
  text: string;
  tone: "positive" | "negative" | "neutral";
};

export interface SafeLineView {
  safePercent: number;
  riskLevel: "safe" | "warning" | "danger" | "critical";
}

/**
 * View-model weekly pace, derived from the Zod wire contract in schemas.ts so
 * the shapes cannot drift apart. Runway fields are absent when the backend
 * predates the runway model.
 */
export type WeeklyCreditPace = ServerWeeklyCreditPace;
export type {
  WeeklyCreditApiKeyAttribution,
  WeeklyCreditPaceUnit,
  WeeklyCreditPaceStatus,
  WeeklyCreditResetEvent,
  WeeklyCreditRunwayStatus,
} from "@/features/dashboard/schemas";

export type QuotaProvider = "codex" | "claude" | "antigravity";

const proUnitsFormatter = new Intl.NumberFormat("en-US", { maximumFractionDigits: 1 });
const smallProUnitsFormatter = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });

/** Pro units are fractional: one decimal, two below one unit so hourly burn stays legible. */
export function formatProUnits(value: number): string {
  return (Math.abs(value) < 1 ? smallProUnitsFormatter : proUnitsFormatter).format(value);
}

/** A pace amount as a bare number: compact credits, or fractional Pro units. */
export function formatUnitValue(value: number, unit: WeeklyCreditPaceUnit): string {
  return unit === "credits" ? formatCompactNumber(value) : formatProUnits(value);
}

/** A pace amount with its unit, for example "36.8k credits" or "0.9 Pro units". */
export function formatUnitAmount(value: number, unit: WeeklyCreditPaceUnit): string {
  return t(`dashboard.weeklyPace.amount.${unit}`, { value: formatUnitValue(value, unit) });
}

export type ClaudeQuotaWindow = "five_hour" | "seven_day";

export type ClaudeQuotaRing = {
  items: RemainingItem[];
  /** Pooled capacity in Pro units. */
  total: number;
  remaining: number;
  /** Names of accounts whose plan has no Pro-unit weight. */
  planUnknown: string[];
  /** Names of weighted accounts without a fresh observation of this window. */
  quotaUnknown: string[];
};

export function buildClaudeQuotaRing(
  accounts: ClaudeAccount[],
  windowName: ClaudeQuotaWindow,
  accountColors: ReadonlyMap<string, string> = new Map(),
): ClaudeQuotaRing {
  const items: RemainingItem[] = [];
  const planUnknown: string[] = [];
  const quotaUnknown: string[] = [];
  let total = 0;
  for (const account of accounts) {
    if (account.quotaWeights == null) {
      planUnknown.push(account.name);
      continue;
    }
    const weight = windowName === "five_hour" ? account.quotaWeights.fiveHour : account.quotaWeights.weekly;
    const window = account.quota.windows.find((entry) => entry.name === windowName);
    if (!window || window.utilization == null || window.freshness !== "fresh") {
      quotaUnknown.push(account.name);
      continue;
    }
    const remainingPercent = clampPercent(100 - window.utilization);
    total += weight;
    items.push({
      accountId: account.id,
      label: account.name,
      labelSuffix: "",
      isEmail: false,
      value: (weight * remainingPercent) / 100,
      remainingPercent,
      color: accountColors.get(account.id),
    });
  }
  return { items, total, remaining: sumRemaining(items), planUnknown, quotaUnknown };
}

export type AntigravityQuotaWindow = "five_hour" | "weekly";

export type AntigravityFamilyBar = {
  family: QuotaFamily;
  /** Remaining Pro units per pooled account. */
  items: RemainingItem[];
  /** Pooled capacity in Pro units; zero when no account reports this window. */
  total: number;
  remaining: number;
  /** Earliest reported reset among the pooled readings. */
  nextResetAt: string | null;
  /** Pooled accounts that report no reading of this family's window. */
  notReported: string[];
};

export type AntigravityQuotaBars = {
  families: AntigravityFamilyBar[];
  /** Names of accounts whose plan has no Pro-unit weight. */
  planUnweighted: string[];
  /** Names of weighted accounts whose readings come from a failed or missed poll. */
  quotaUnknown: string[];
};

const ANTIGRAVITY_FAMILIES: readonly QuotaFamily[] = ["gemini", "argon", "claude"];

/**
 * One plan-weighted pool per model family. Google limits the families
 * separately and spending one does not block the others, so they are never
 * summed into a single figure.
 */
export function buildAntigravityQuotaBars(
  accounts: AntigravityAccount[],
  windowName: AntigravityQuotaWindow,
  accountColors: ReadonlyMap<string, string> = new Map(),
): AntigravityQuotaBars {
  const planUnweighted = accounts.filter((account) => account.quotaWeight == null).map((account) => account.name);
  const weighted = accounts.filter((account) => account.quotaWeight != null);
  const quotaUnknown = weighted.filter((account) => !account.quotaFresh).map((account) => account.name);
  const pooled = weighted.flatMap((account) =>
    account.quotaWeight != null && account.quotaFresh ? [{ account, weight: account.quotaWeight }] : [],
  );
  const families = ANTIGRAVITY_FAMILIES.map((family): AntigravityFamilyBar => {
    const items: RemainingItem[] = [];
    const notReported: string[] = [];
    let total = 0;
    let nextResetAt: string | null = null;
    for (const { account, weight } of pooled) {
      const reading = account.windows.find((entry) => entry.family === family && entry.window === windowName);
      if (!reading) {
        notReported.push(account.name);
        continue;
      }
      const remainingPercent = clampPercent(100 - reading.usedPercent);
      total += weight;
      items.push({
        accountId: account.id,
        label: account.name,
        labelSuffix: "",
        isEmail: false,
        value: (weight * remainingPercent) / 100,
        remainingPercent,
        color: accountColors.get(account.id),
      });
      if (reading.resetsAt && (nextResetAt === null || Date.parse(reading.resetsAt) < Date.parse(nextResetAt))) {
        nextResetAt = reading.resetsAt;
      }
    }
    // Families nobody reports stay empty rather than listing every account as missing.
    return { family, items, total, remaining: sumRemaining(items), nextResetAt, notReported: total > 0 ? notReported : [] };
  });
  return { families, planUnweighted, quotaUnknown };
}

const RUNWAY_RANK: Record<WeeklyCreditRunwayStatus, number> = { runs_dry: 0, tight: 1, lapses: 2, safe: 3 };

/** The family that runs out first: worst runway verdict, then earliest depletion, then least headroom. */
export function tightestAntigravityPace(paces: AntigravityFamilyPace[]): AntigravityFamilyPace | null {
  const runwayRank = (entry: AntigravityFamilyPace) =>
    entry.pace.runwayStatus ? RUNWAY_RANK[entry.pace.runwayStatus] : RUNWAY_RANK.safe;
  const eta = (entry: AntigravityFamilyPace) => entry.pace.depletionEtaHours ?? Number.POSITIVE_INFINITY;
  const headroom = (entry: AntigravityFamilyPace) => entry.pace.headroomPercent ?? 100 - entry.pace.actualUsedPercent;
  return paces.reduce<AntigravityFamilyPace | null>((tightest, entry) => {
    if (tightest === null) return entry;
    const order =
      runwayRank(entry) - runwayRank(tightest) || eta(entry) - eta(tightest) || headroom(entry) - headroom(tightest);
    return order < 0 ? entry : tightest;
  }, null);
}

export type DashboardView = {
  stats: DashboardStat[];
  primaryUsageItems: RemainingItem[];
  secondaryUsageItems: RemainingItem[];
  /** Sum of visible primary remaining items shown in the donut center label. */
  primaryTotal: number;
  /** Sum of visible secondary remaining items shown in the donut center label. */
  secondaryTotal: number;
  safeLinePrimary: SafeLineView | null;
  safeLineSecondary: SafeLineView | null;
  weeklyCreditPace: WeeklyCreditPace | null;
  claudeWeeklyPace: WeeklyCreditPace | null;
  antigravityWeeklyPace: AntigravityFamilyPace[];
  topConsumers: DashboardTopConsumers;
};

type DashboardViewOptions = {
  /** Chart colour by account ID, for the theme in use. */
  accountColors?: ReadonlyMap<string, string>;
  showAccountBurnrate?: boolean;
};

export function buildDepletionView(depletion: Depletion | null | undefined): SafeLineView | null {
  if (!depletion || depletion.riskLevel === "safe") return null;
  return { safePercent: depletion.safeUsagePercent, riskLevel: depletion.riskLevel };
}

function buildWindowIndex(window: UsageWindow | null): Map<string, number> {
  const index = new Map<string, number>();
  if (!window) {
    return index;
  }
  for (const entry of window.accounts) {
    index.set(entry.accountId, entry.remainingCredits);
  }
  return index;
}

function isWeeklyOnlyAccount(account: AccountSummary): boolean {
  return account.windowMinutesPrimary == null && account.windowMinutesSecondary != null;
}

function isMonthlyOnlyAccount(account: AccountSummary): boolean {
  return (
    account.windowMinutesMonthly != null &&
    account.windowMinutesPrimary == null &&
    account.windowMinutesSecondary == null
  );
}

function accountRemainingPercent(account: AccountSummary, windowKey: "primary" | "secondary"): number | null {
  if (windowKey === "secondary") {
    return account.usage?.secondaryRemainingPercent ?? null;
  }
  return account.usage?.primaryRemainingPercent ?? null;
}

/**
 * Cap primary (5h) remaining by secondary (7d) absolute credits.
 *
 * The 7d window is a hard quota gate — when its remaining credits are lower
 * than the 5h remaining credits, the account can only use up to the 7d amount
 * regardless of 5h headroom.  Comparing absolute credits (not percentages) is
 * essential because the two windows have vastly different capacities
 * (e.g. 225 vs 7 560 for Plus plans).
 */
export function applySecondaryConstraint(
  primaryItems: RemainingItem[],
  secondaryItems: RemainingItem[],
): RemainingItem[] {
  const secondaryByAccount = new Map<string, RemainingItem>();
  for (const item of secondaryItems) {
    secondaryByAccount.set(item.accountId, item);
  }

  return primaryItems.map((item) => {
    const secondaryItem = secondaryByAccount.get(item.accountId);
    if (!secondaryItem) return item;
    if (secondaryItem.remainingPercent == null) return item;
    // Apply the provider constraint separately so a weekly reserve cannot
    // become consumed quota (or preserve reserves after provider exhaustion).
    const providerRemaining = Math.min(
      item.value + (item.reservedValue ?? 0),
      secondaryItem.value + (secondaryItem.reservedValue ?? 0),
    );
    const usable = Math.max(0, Math.min(item.value, secondaryItem.value));
    const reserved = Math.max(0, providerRemaining - usable);
    if (usable === item.value && reserved === (item.reservedValue ?? 0)) return item;

    const effectivePercent =
      item.remainingPercent != null && item.value > 0
        ? item.remainingPercent * (usable / item.value)
        : item.remainingPercent;

    return {
      ...item,
      value: usable,
      reservedValue: reserved,
      remainingPercent: effectivePercent != null ? Math.max(0, effectivePercent) : null,
    };
  });
}

export function buildRemainingItems(
  accounts: AccountSummary[],
  window: UsageWindow | null,
  windowKey: "primary" | "secondary",
  accountColors: ReadonlyMap<string, string> = new Map(),
): RemainingItem[] {
  const usageIndex = buildWindowIndex(window);
  return accounts
    .map((account): RemainingItem | null => {
      if (isMonthlyOnlyAccount(account)) {
        return null;
      }
      if (windowKey === "primary" && isWeeklyOnlyAccount(account)) {
        return null;
      }
      const providerRemaining = usageIndex.get(account.accountId) ?? 0;
      const providerPercent = accountRemainingPercent(account, windowKey);
      const cap = windowKey === "primary" ? account.effectiveLimitPrimary : account.effectiveLimitSecondary;
      const capacity = windowKey === "primary" ? account.capacityCreditsPrimary : account.capacityCreditsSecondary;
      const reserved = (capacity ?? 0) * (100 - (cap ?? 100)) / 100;
      const remaining = Math.max(0, providerRemaining - reserved);
      const usablePercent = providerPercent == null ? null : quotaBreakdown(providerPercent, cap).usable;
      const rawLabel = account.displayName || account.email || account.accountId;
      const labelIsEmail = !!account.email && rawLabel === account.email;
      const labelSuffix = account.isEmailDuplicate === true
        ? ` (${formatCompactAccountId(account.accountId, 5, 4)})`
        : "";
      return {
        accountId: account.accountId,
        label: rawLabel,
        labelSuffix,
        isEmail: labelIsEmail,
        value: remaining,
        ...(reserved > 0 ? { reservedValue: Math.min(providerRemaining, reserved) } : {}),
        remainingPercent: usablePercent,
        color: accountColors.get(account.accountId),
      };
    })
    .filter((item): item is RemainingItem => item !== null);
}

function avgPerUnit(total: number, units: number): number {
  if (!Number.isFinite(total) || total <= 0 || units <= 0) {
    return 0;
  }
  return total / units;
}

function isFiniteNumber(value: number | null | undefined): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function clampPercent(value: number): number {
  return Math.min(100, Math.max(0, value));
}

function buildStatComparison(
  current: number | null | undefined,
  previous: number,
  canCompare: boolean,
): DashboardStatComparison | undefined {
  if (!canCompare || !isFiniteNumber(current) || previous <= 0) {
    return undefined;
  }

  const deltaPercent = ((current - previous) / previous) * 100;
  const roundedPercent = Math.round(Math.abs(deltaPercent));
  if (roundedPercent === 0) {
    return undefined;
  }
  if (deltaPercent > 0) {
    return { text: `▲ ${roundedPercent}%`, tone: "positive" };
  }
  if (deltaPercent < 0) {
    return { text: `▼ ${roundedPercent}%`, tone: "negative" };
  }
  return undefined;
}

function windowUsedAccountEquivalents(
  overview: DashboardOverview,
  windowKey: "primary" | "secondary",
): number | null {
  let usedEquivalent = 0;
  let includedAccounts = 0;

  for (const account of overview.accounts) {
    const windowMinutes = windowKey === "primary" ? account.windowMinutesPrimary : account.windowMinutesSecondary;
    const remainingPercent =
      windowKey === "primary" ? account.usage?.primaryRemainingPercent : account.usage?.secondaryRemainingPercent;

    if (windowMinutes == null || !isFiniteNumber(remainingPercent)) {
      continue;
    }

    let accountEquivalent = (100 - clampPercent(remainingPercent)) / 100;
    if (windowKey === "secondary" && account.status === "quota_exceeded") {
      accountEquivalent = Math.max(accountEquivalent, 1);
    }

    usedEquivalent += accountEquivalent;
    includedAccounts += 1;
  }

  return includedAccounts > 0 ? usedEquivalent : null;
}

function windowProjectedAccountEquivalents(
  overview: DashboardOverview,
  windowKey: "primary" | "secondary",
): number | null {
  let projectedEquivalent = 0;
  let includedAccounts = 0;
  const nowMs = Date.now();

  for (const account of overview.accounts) {
    const windowMinutes = windowKey === "primary" ? account.windowMinutesPrimary : account.windowMinutesSecondary;
    const remainingPercent =
      windowKey === "primary" ? account.usage?.primaryRemainingPercent : account.usage?.secondaryRemainingPercent;
    const resetAt = windowKey === "primary" ? account.resetAtPrimary : account.resetAtSecondary;

    if (windowMinutes == null || !isFiniteNumber(remainingPercent) || windowMinutes <= 0) {
      continue;
    }

    const usedEquivalent = (100 - clampPercent(remainingPercent)) / 100;
    let projected = usedEquivalent;

    if (resetAt) {
      const resetAtMs = Date.parse(resetAt);
      if (Number.isFinite(resetAtMs)) {
        const windowMs = windowMinutes * 60_000;
        const secondsUntilReset = Math.max(0, (resetAtMs - nowMs) / 1000);
        const elapsedSeconds = Math.max(0, windowMs / 1000 - secondsUntilReset);
        if (elapsedSeconds > 0) {
          projected = usedEquivalent * ((windowMs / 1000) / elapsedSeconds);
        }
      }
    }

    if (windowKey === "secondary" && account.status === "quota_exceeded") {
      projected = Math.max(projected, 1);
    }

    projectedEquivalent += projected;
    includedAccounts += 1;
  }

  return includedAccounts > 0 ? projectedEquivalent : null;
}

function windowIncludedAccountCount(
  overview: DashboardOverview,
  windowKey: "primary" | "secondary",
): number {
  let includedAccounts = 0;

  for (const account of overview.accounts) {
    const windowMinutes = windowKey === "primary" ? account.windowMinutesPrimary : account.windowMinutesSecondary;
    const remainingPercent =
      windowKey === "primary" ? account.usage?.primaryRemainingPercent : account.usage?.secondaryRemainingPercent;

    if (windowMinutes == null || !isFiniteNumber(remainingPercent)) {
      continue;
    }

    includedAccounts += 1;
  }

  return includedAccounts;
}

function clampBurnEquivalent(value: number | null, maxEquivalent: number): number | null {
  if (!isFiniteNumber(value)) {
    return null;
  }

  const clamped = Math.max(0, value);
  if (maxEquivalent <= 0) {
    return clamped;
  }
  return Math.min(clamped, maxEquivalent);
}

function plusAccountsBurnEquivalent(
  overview: DashboardOverview,
  windowKey: "primary" | "secondary",
): number | null {
  const maxEquivalent = windowIncludedAccountCount(overview, windowKey);
  const projectedEquivalent = clampBurnEquivalent(windowProjectedAccountEquivalents(overview, windowKey), maxEquivalent);
  const usedEquivalent = clampBurnEquivalent(windowUsedAccountEquivalents(overview, windowKey), maxEquivalent);

  return projectedEquivalent ?? usedEquivalent;
}

function formatBurnEquivalent(value: number | null): string {
  if (value === null || !Number.isFinite(value)) {
    return "--";
  }
  return value.toFixed(1);
}

function buildBurnTrend(points: TrendPoint[], currentValue: number | null): { value: number }[] {
  if (currentValue === null || !Number.isFinite(currentValue) || currentValue <= 0 || points.length === 0) {
    return [];
  }

  const lastPoint = points[points.length - 1]?.v ?? 0;
  if (!Number.isFinite(lastPoint) || lastPoint <= 0) {
    return points.map(() => ({ value: currentValue }));
  }

  const scale = currentValue / lastPoint;
  return points.map((point) => ({ value: Math.max(0, point.v * scale) }));
}

function formatBurnWindowLabel(windowKey: "primary" | "secondary", windowMinutes: number | null | undefined): string {
  const formatted = formatWindowMinutes(windowMinutes ?? null);
  if (formatted !== "--") {
    return formatted;
  }
  return windowKey === "primary" ? "5h" : "7d";
}

const TREND_COLORS = ["#3b82f6", "#8b5cf6", "#10b981", "#ef4444", "#f59e0b"];
const PRO_WEEKLY_CAPACITY_CREDITS = 50_400;

function trendPointsToValues(points: TrendPoint[]): { value: number }[] {
  return points.map((p) => ({ value: p.v }));
}

/** Sum the `value` fields of remaining items (clamped to >= 0). */
export function sumRemaining(items: RemainingItem[]): number {
  return items.reduce((sum, item) => sum + Math.max(0, item.value), 0);
}

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}

function isPositiveFinite(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value > 0;
}

function isNonNegativeFinite(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0;
}

export function weeklyCreditPaceStatus(deltaPercent: number, projectedShortfallCredits: number): WeeklyCreditPaceStatus {
  if (projectedShortfallCredits > 0) return "danger";
  if (deltaPercent < -5) return "behind";
  if (deltaPercent > 5) return "ahead";
  return "on_track";
}

type WeeklyPoolAccount = {
  fullCredits: number;
  remainingCredits: number;
  resetAtMs: number;
  windowMs: number;
};

type WeeklyPoolSimulationAccount = WeeklyPoolAccount & {
  balanceCredits: number;
};

type WeeklyPoolProjection = {
  burnRateCreditsPerMs: number;
  projectedShortfallCredits: number;
  projectedDepletionHours: number | null;
  projectedMinimumRemainingCredits: number;
  firstReplenishmentWaitMs: number | null;
};

type WeeklyResetEvent = {
  fullCredits: number;
  balanceCredits: number;
  resetAtMs: number;
  windowMs: number;
};

function totalWeeklyBalanceCredits(accounts: WeeklyPoolSimulationAccount[]): number {
  return accounts.reduce((sum, account) => sum + account.balanceCredits, 0);
}

function consumeWeeklyBalanceCredits(accounts: WeeklyPoolSimulationAccount[], amountCredits: number): void {
  let remainingToConsume = amountCredits;
  const spendOrder = accounts.toSorted((a, b) => a.resetAtMs - b.resetAtMs);

  for (const account of spendOrder) {
    if (remainingToConsume <= 0) {
      return;
    }

    const consumed = Math.min(account.balanceCredits, remainingToConsume);
    account.balanceCredits -= consumed;
    remainingToConsume -= consumed;
  }
}

function buildEmptyWeeklyPoolProjection(
  accounts: WeeklyPoolAccount[],
  burnRateCreditsPerMs: number,
  nowMs: number,
): WeeklyPoolProjection {
  const resetEvents = accounts
    .reduce<Array<Pick<WeeklyResetEvent, "fullCredits" | "resetAtMs">>>((events, account) => {
      if (account.resetAtMs > nowMs) {
        events.push({
          fullCredits: account.fullCredits,
          resetAtMs: account.resetAtMs,
        });
      }
      return events;
    }, [])
    .sort((a, b) => a.resetAtMs - b.resetAtMs);

  if (resetEvents.length === 0) {
    return {
      burnRateCreditsPerMs,
      projectedShortfallCredits: 0,
      projectedDepletionHours: 0,
      projectedMinimumRemainingCredits: 0,
      firstReplenishmentWaitMs: 0,
    };
  }

  let cursorMs = nowMs;
  let balanceCredits = 0;
  let minimumRemainingCredits = 0;
  let minimumRemainingAtMs = resetEvents[0].resetAtMs;

  for (const event of resetEvents) {
    const intervalMs = event.resetAtMs - cursorMs;
    balanceCredits -= burnRateCreditsPerMs * intervalMs;
    if (balanceCredits < minimumRemainingCredits) {
      minimumRemainingCredits = balanceCredits;
      minimumRemainingAtMs = event.resetAtMs;
    }
    balanceCredits += event.fullCredits;
    cursorMs = event.resetAtMs;
  }

  return {
    burnRateCreditsPerMs,
    projectedShortfallCredits: Math.max(0, -minimumRemainingCredits),
    projectedDepletionHours: 0,
    projectedMinimumRemainingCredits: 0,
    firstReplenishmentWaitMs: Math.max(0, minimumRemainingAtMs - nowMs),
  };
}

function buildWeeklyPoolProjection(accounts: WeeklyPoolAccount[], nowMs: number): WeeklyPoolProjection | null {
  const totalRemainingCredits = accounts.reduce((sum, account) => sum + account.remainingCredits, 0);
  const burnRateCreditsPerMs = accounts.reduce((sum, account) => {
    const usedCredits = Math.max(0, account.fullCredits - account.remainingCredits);
    const windowStartMs = account.resetAtMs - account.windowMs;
    const elapsedMs = nowMs - windowStartMs;
    if (usedCredits <= 0 || !Number.isFinite(elapsedMs) || elapsedMs <= 0) {
      return sum;
    }
    return sum + usedCredits / elapsedMs;
  }, 0);
  if (burnRateCreditsPerMs <= 0) {
    return null;
  }

  if (totalRemainingCredits <= 0) {
    return buildEmptyWeeklyPoolProjection(accounts, burnRateCreditsPerMs, nowMs);
  }

  const hasFutureReset = accounts.some((account) => account.resetAtMs > nowMs);
  if (!hasFutureReset) {
    return {
      burnRateCreditsPerMs,
      projectedShortfallCredits: 0,
      projectedDepletionHours: null,
      projectedMinimumRemainingCredits: totalRemainingCredits,
      firstReplenishmentWaitMs: null,
    };
  }

  const simulationAccounts: WeeklyPoolSimulationAccount[] = accounts.map((account) => ({
    ...account,
    balanceCredits: account.remainingCredits,
  }));
  const resetEvents: WeeklyResetEvent[] = simulationAccounts.filter((account) => account.resetAtMs > nowMs);

  let cursorMs = nowMs;
  let balanceCredits = totalRemainingCredits;
  let minimumRemainingCredits = totalRemainingCredits;
  const longestWindowMs = Math.max(...accounts.map((account) => account.windowMs));
  const horizonMs = nowMs + longestWindowMs * 2;

  while (cursorMs < horizonMs) {
    resetEvents.sort((a, b) => a.resetAtMs - b.resetAtMs);
    const event = resetEvents[0];
    const nextEventAtMs = Math.min(event.resetAtMs, horizonMs);
    const intervalMs = nextEventAtMs - cursorMs;
    const intervalBurnCredits = burnRateCreditsPerMs * intervalMs;
    if (intervalBurnCredits > balanceCredits) {
      const projectedShortfallCredits = intervalBurnCredits - balanceCredits;
      return {
        burnRateCreditsPerMs,
        projectedShortfallCredits,
        projectedDepletionHours: (cursorMs - nowMs + balanceCredits / burnRateCreditsPerMs) / 3_600_000,
        projectedMinimumRemainingCredits: 0,
        firstReplenishmentWaitMs: nextEventAtMs - nowMs,
      };
    }

    consumeWeeklyBalanceCredits(simulationAccounts, intervalBurnCredits);
    balanceCredits = totalWeeklyBalanceCredits(simulationAccounts);
    minimumRemainingCredits = Math.min(minimumRemainingCredits, balanceCredits);
    cursorMs = nextEventAtMs;
    if (cursorMs >= horizonMs) {
      break;
    }

    event.balanceCredits = event.fullCredits;
    event.resetAtMs += event.windowMs;
    balanceCredits = totalWeeklyBalanceCredits(simulationAccounts);
  }

  return {
    burnRateCreditsPerMs,
    projectedShortfallCredits: 0,
    projectedDepletionHours: null,
    projectedMinimumRemainingCredits: minimumRemainingCredits,
    firstReplenishmentWaitMs: null,
  };
}

function advanceWeeklyResetAt(resetAtMs: number, windowMs: number, nowMs: number): number {
  if (!Number.isFinite(resetAtMs) || !isPositiveFinite(windowMs) || !Number.isFinite(nowMs)) {
    return resetAtMs;
  }
  if (resetAtMs > nowMs) {
    return resetAtMs;
  }
  const missedWindows = Math.floor((nowMs - resetAtMs) / windowMs) + 1;
  return resetAtMs + missedWindows * windowMs;
}

export function buildWeeklyCreditPace(
  accounts: AccountSummary[],
  now: Date = new Date(),
): WeeklyCreditPace | null {
  const nowMs = now.getTime();
  if (!Number.isFinite(nowMs)) {
    return null;
  }

  let totalFullCredits = 0;
  let totalActualRemainingCredits = 0;
  let totalExpectedRemainingCredits = 0;
  let accountCount = 0;
  const weeklyAccounts: WeeklyPoolAccount[] = [];

  for (const account of accounts) {
    const fullCredits = account.capacityCreditsSecondary;
    const remainingCredits = account.remainingCreditsSecondary;
    const resetAtMs = account.resetAtSecondary ? Date.parse(account.resetAtSecondary) : Number.NaN;
    const windowMinutes = account.windowMinutesSecondary;

    if (
      !isPositiveFinite(fullCredits) ||
      !isNonNegativeFinite(remainingCredits) ||
      !Number.isFinite(resetAtMs) ||
      !isPositiveFinite(windowMinutes)
    ) {
      continue;
    }

    const windowMs = windowMinutes * 60_000;
    const effectiveResetAtMs = advanceWeeklyResetAt(resetAtMs, windowMs, nowMs);
    const timeLeftMs = clamp(effectiveResetAtMs - nowMs, 0, windowMs);
    const expectedRemainingCredits = fullCredits * (timeLeftMs / windowMs);
    const actualRemainingCredits = clamp(remainingCredits, 0, fullCredits);

    totalFullCredits += fullCredits;
    totalActualRemainingCredits += actualRemainingCredits;
    totalExpectedRemainingCredits += expectedRemainingCredits;
    accountCount += 1;
    weeklyAccounts.push({
      fullCredits,
      remainingCredits: actualRemainingCredits,
      resetAtMs: effectiveResetAtMs,
      windowMs,
    });
  }

  if (accountCount === 0 || totalFullCredits <= 0) {
    return null;
  }

  const actualUsedPercent = (100 * (totalFullCredits - totalActualRemainingCredits)) / totalFullCredits;
  const scheduledUsedPercent = (100 * (totalFullCredits - totalExpectedRemainingCredits)) / totalFullCredits;
  const deltaPercent = actualUsedPercent - scheduledUsedPercent;
  const scheduleGapCredits = Math.max(0, totalExpectedRemainingCredits - totalActualRemainingCredits);
  const scheduledBurnRateCreditsPerHour = weeklyAccounts.reduce(
    (sum, account) => sum + (account.fullCredits / account.windowMs) * 3_600_000,
    0,
  );
  const projection = buildWeeklyPoolProjection(weeklyAccounts, nowMs);
  const projectedShortfallCredits = projection?.projectedShortfallCredits ?? 0;
  const pauseForBreakEvenHours =
    projection && projectedShortfallCredits > 0 && projection.burnRateCreditsPerMs > 0
      ? projectedShortfallCredits / projection.burnRateCreditsPerMs / 3_600_000
      : null;
  const paceMultiplier =
    projection && projectedShortfallCredits > 0 && projection.burnRateCreditsPerMs > 0 && scheduledBurnRateCreditsPerHour > 0
      ? (projection.burnRateCreditsPerMs * 3_600_000) / scheduledBurnRateCreditsPerHour
      : null;
  const throttleToPercent =
    projection && projectedShortfallCredits > 0 && projection.firstReplenishmentWaitMs && projection.burnRateCreditsPerMs > 0
      ? clamp(
          ((projection.firstReplenishmentWaitMs * projection.burnRateCreditsPerMs - projectedShortfallCredits) /
            (projection.firstReplenishmentWaitMs * projection.burnRateCreditsPerMs)) *
            100,
          0,
          100,
        )
      : null;
  const reduceByPercent = throttleToPercent != null ? 100 - throttleToPercent : null;
  const proAccountEquivalentToCoverOverPlan =
    projectedShortfallCredits > 0 ? projectedShortfallCredits / PRO_WEEKLY_CAPACITY_CREDITS : null;
  const proAccountsToCoverOverPlan =
    projectedShortfallCredits > 0 ? Math.ceil(projectedShortfallCredits / PRO_WEEKLY_CAPACITY_CREDITS) : null;

  return {
    unit: "credits",
    totalFullCredits,
    totalActualRemainingCredits,
    totalExpectedRemainingCredits,
    actualUsedPercent,
    scheduledUsedPercent,
    deltaPercent,
    scheduleGapCredits,
    smoothedDeltaPercent: deltaPercent,
    smoothedScheduleGapCredits: scheduleGapCredits,
    paceGapSmoothingMinutes: 0,
    overPlanCredits: scheduleGapCredits,
    projectedShortfallCredits,
    pauseForBreakEvenHours,
    paceMultiplier,
    throttleToPercent,
    reduceByPercent,
    proAccountEquivalentToCoverOverPlan,
    proAccountsToCoverOverPlan,
    projectedDepletionHours: projection?.projectedDepletionHours ?? null,
    projectedMinimumRemainingCredits: projection?.projectedMinimumRemainingCredits ?? null,
    forecastBurnRateCreditsPerHour: projection ? projection.burnRateCreditsPerMs * 3_600_000 : null,
    scheduledBurnRateCreditsPerHour,
    status: weeklyCreditPaceStatus(deltaPercent, projectedShortfallCredits),
    accountCount,
    staleAccountCount: 0,
    inactiveAccountCount: 0,
    confidence: "low",
  };
}

export function buildDashboardView(
  overview: DashboardOverview,
  { accountColors = new Map(), showAccountBurnrate = true }: DashboardViewOptions = {},
  projections?: DashboardProjections,
): DashboardView {
  const primaryWindow = overview.windows.primary;
  const secondaryWindow = overview.windows.secondary;
  const metrics = overview.summary.metrics;
  const cost = overview.summary.cost.totalUsd;
  const costCoverage = overview.summary.cost.costCoverage;
  const costComplete = isCostCoverageComplete(costCoverage);
  const costLabel = formatCoveredCostShort(cost, costCoverage);
  const timeframeLabel = (() => {
    const formatted = formatWindowMinutes(overview.timeframe.windowMinutes);
    return formatted === "--" ? overview.timeframe.key : formatted;
  })();
  const timeframeHours = overview.timeframe.windowMinutes / 60;
  const timeframeDays = overview.timeframe.windowMinutes / 1440;
  const requestMeta =
    timeframeHours <= 24
      ? t("dashboard.stats.avgPerHour", { value: formatCompactNumber(Math.round(avgPerUnit(metrics?.requests ?? 0, timeframeHours))) })
      : t("dashboard.stats.avgPerDay", { value: formatCompactNumber(Math.round(avgPerUnit(metrics?.requests ?? 0, timeframeDays))) });
  const costAverage =
    timeframeHours <= 24
      ? t("dashboard.stats.avgPerHour", { value: formatCurrency(avgPerUnit(cost, timeframeHours)) })
      : t("dashboard.stats.avgPerDay", { value: formatCurrency(avgPerUnit(cost, timeframeDays)) });
  const costMeta = costLabel === "Unknown" || costLabel === "No usage"
    ? t("dashboard.stats.apiCostDescription", { defaultValue: "API-equivalent estimate" })
    : costAverage;
  const trends = overview.trends;
  const primaryBurnLabel = formatBurnWindowLabel("primary", overview.summary.primaryWindow.windowMinutes);
  const secondaryBurnLabel = formatBurnWindowLabel("secondary", overview.summary.secondaryWindow?.windowMinutes);
  const primaryBurnEquivalent = plusAccountsBurnEquivalent(overview, "primary");
  const secondaryBurnEquivalent = plusAccountsBurnEquivalent(overview, "secondary");
  const combinedBurnEquivalent =
    (primaryBurnEquivalent ?? 0) + (secondaryBurnEquivalent ?? 0) > 0
      ? (primaryBurnEquivalent ?? 0) + (secondaryBurnEquivalent ?? 0)
      : null;
  const comparison = overview.summary.comparison;
  const canCompare = comparison?.canCompare ?? false;

  const stats: DashboardStat[] = [
    {
      label: t("dashboard.stats.requests", { timeframe: timeframeLabel }),
      value: formatCompactNumber(metrics?.requests ?? 0),
      meta: requestMeta,
      comparison: buildStatComparison(metrics?.requests, comparison?.previous.requests ?? 0, canCompare),
      trend: trendPointsToValues(trends.requests),
      trendColor: TREND_COLORS[0],
    },
    {
      label: t("dashboard.stats.tokens", { timeframe: timeframeLabel }),
      value: formatCompactNumber(metrics?.tokens ?? 0),
      meta: formatCachedTokensMeta(metrics?.tokens, metrics?.cachedInputTokens),
      comparison: buildStatComparison(metrics?.tokens, comparison?.previous.tokens ?? 0, canCompare),
      trend: trendPointsToValues(trends.tokens),
      trendColor: TREND_COLORS[1],
    },
    {
      label: t("dashboard.stats.estimatedCost", { timeframe: timeframeLabel }),
      value: costLabel,
      meta: costMeta,
      comparison: buildStatComparison(
        cost,
        comparison?.previous.costUsd ?? 0,
        canCompare && costComplete && !!comparison && isCostCoverageComplete(comparison.previous.costCoverage),
      ),
      trend: trendPointsToValues(trends.cost),
      trendColor: TREND_COLORS[2],
    },
  ];

  const conversationCount = metrics?.conversations !== null && metrics?.conversations !== undefined ? metrics.conversations : null;
  if (conversationCount !== null) {
    const averageRequestsPerConversation =
      conversationCount > 0
        ? ((metrics?.conversationRequests ?? 0) / conversationCount).toFixed(1)
        : "—";

    stats.push({
      label: t("dashboard.stats.conversations", { timeframe: timeframeLabel }),
      value: formatNumber(conversationCount),
      meta: t("dashboard.stats.avgRequestsPerConversation", {
        value: averageRequestsPerConversation,
      }),
      trend: trendPointsToValues(trends.conversations),
      trendColor: TREND_COLORS[3],
    });
  }

  if (showAccountBurnrate) {
    stats.push({
      label: t("dashboard.stats.accountBurn"),
      value: formatBurnEquivalent(secondaryBurnEquivalent),
      unit: t("dashboard.stats.accountBurnUnit", { window: secondaryBurnLabel }),
      meta: t("dashboard.stats.accountBurnPrimary", {
        value: formatBurnEquivalent(primaryBurnEquivalent),
        window: primaryBurnLabel,
      }),
      description: t("dashboard.stats.projectedAccountEquivalents", {
        primaryValue: formatBurnEquivalent(primaryBurnEquivalent),
        primary: primaryBurnLabel,
        secondaryValue: formatBurnEquivalent(secondaryBurnEquivalent),
        secondary: secondaryBurnLabel,
      }),
      trend: buildBurnTrend(trends.tokens, combinedBurnEquivalent),
      trendColor: TREND_COLORS[3],
    });
  }

  stats.push({
    label: t("dashboard.stats.errorRate", { timeframe: timeframeLabel }),
    value: formatRate(metrics?.errorRate ?? null),
    meta: metrics?.topError
      ? t("dashboard.stats.topError", { error: metrics.topError })
      : t("dashboard.stats.errorsInTimeframe", {
          count: formatCompactNumber(metrics?.errorCount ?? Math.round((metrics?.errorRate ?? 0) * (metrics?.requests ?? 0))),
          timeframe: timeframeLabel,
        }),
    trend: trendPointsToValues(trends.errorRate),
    trendColor: TREND_COLORS[4],
  });

  const rawPrimaryItems = buildRemainingItems(overview.accounts, primaryWindow, "primary", accountColors);
  const secondaryUsageItems = buildRemainingItems(overview.accounts, secondaryWindow, "secondary", accountColors);
  const primaryUsageItems = secondaryWindow
    ? applySecondaryConstraint(rawPrimaryItems, secondaryUsageItems)
    : rawPrimaryItems;

  return {
    stats,
    primaryUsageItems,
    secondaryUsageItems,
    primaryTotal: sumRemaining(primaryUsageItems),
    secondaryTotal: sumRemaining(secondaryUsageItems),
    safeLinePrimary: buildDepletionView(projections?.depletionPrimary ?? overview.depletionPrimary),
    safeLineSecondary: buildDepletionView(projections?.depletionSecondary ?? overview.depletionSecondary),
    // A present overview pace is the freshest verdict and always wins.
    // TanStack Query retains the last successful projections payload across
    // later failures, so a stale projections copy must never override it.
    // Older backends serve `weeklyCreditPace: null` (they cannot compute the
    // runway model), which is indistinguishable from a fresh backend with no
    // eligible accounts — so null falls back to the projections copy and then
    // to the local projection instead of hiding the card entirely.
    weeklyCreditPace:
      overview.weeklyCreditPace ?? projections?.weeklyCreditPace ?? buildWeeklyCreditPace(overview.accounts),
    claudeWeeklyPace: overview.claudeWeeklyPace ?? projections?.claudeWeeklyPace ?? null,
    antigravityWeeklyPace: overview.antigravityWeeklyPace,
    topConsumers: overview.topConsumers,
  };
}
