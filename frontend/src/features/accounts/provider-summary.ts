import type { TFunction } from "i18next";

import { isEmailLabel } from "@/components/blur-email";
import type { AccountProvider } from "@/components/brand/account-provider";
import type { AccountColorHexes, AccountColorTarget } from "@/features/accounts/account-colors";
import { type AccountSubscriptionEnd, findSubscriptionEnd, upcomingSubscriptionEnd } from "@/features/accounts/account-subscriptions";
import type { DetailTab } from "@/features/accounts/hooks/use-detail-tab";
import { hasAnnouncedReset, type QuotaResetAnnouncement } from "@/features/accounts/quota-reset-announcements";
import type { AccountRoutingPolicy, AccountSummary } from "@/features/accounts/schemas";
import { sortAccountsForDisplay, type AccountSortMode } from "@/features/accounts/sorting";
import type { AntigravityAccount, AntigravityWindow } from "@/features/antigravity/api";
import {
  FAMILY_LABELS,
  SHORT_FAMILY_LABELS,
  WINDOW_LABELS,
  antigravityStatus,
  bindingWindow,
  modelSummary as antigravityModelSummary,
  quotaFamilies,
} from "@/features/antigravity/display-values";
import type { ClaudeAccount } from "@/features/claude/api";
import { claudeStatus } from "@/features/claude/display-values";
import type { ModelSource } from "@/features/model-sources/schemas";
import { OPENAI_COMPATIBLE_LABEL, modelCountLabel, modelSourceStatus } from "@/features/model-sources/display-values";
import type { OpenAIApiAccount } from "@/features/openai-api/api";
import {
  OPENAI_API_LABEL,
  creditExhausted,
  creditPercentLeft,
  money as creditMoney,
  openAIApiStatus,
  selectionCounts,
} from "@/features/openai-api/display-values";
import type { OpenRouterAccount } from "@/features/openrouter/api";
import { keyAllowance, money, openRouterBalance, openRouterStatus } from "@/features/openrouter/display-values";
import type { AccountQuotaDisplayPreference } from "@/hooks/use-account-quota-display";
import {
  getAccountDisplayStatus,
  normalizeStatus,
  type AccountDisplayStatus,
  type DashboardAccountStatus,
} from "@/utils/account-status";
import { codexPlanLabel } from "@/utils/codex-plans";
import { formatPercentNullable, formatQuotaResetLabel, parseDate, type CountdownKind } from "@/utils/formatters";
import { quotaBreakdown } from "@/utils/quota";

export type ProviderKind = AccountProvider;

/** Display order of the provider groups on the Providers page and in its account rail. */
export const PROVIDER_ORDER: readonly ProviderKind[] = [
  "codex",
  "claude",
  "antigravity",
  "openai_apikey",
  "openrouter",
  "openai_compatible",
];

export const PROVIDER_LABELS: Record<ProviderKind, string> = {
  codex: "Codex",
  claude: "Claude",
  antigravity: "Antigravity",
  openai_apikey: OPENAI_API_LABEL,
  openrouter: "OpenRouter",
  openai_compatible: OPENAI_COMPATIBLE_LABEL,
};

/** Column captions of the two limit columns, per provider; a single caption spans both. */
export const PROVIDER_LIMIT_CAPTIONS: Record<ProviderKind, readonly [string, string] | readonly [string] | null> = {
  codex: ["Weekly", "5 hours"],
  claude: ["Weekly", "5 hours"],
  antigravity: ["Lowest model", "Second lowest"],
  openai_apikey: ["Monthly credit (estimate)"],
  openrouter: ["Balance", "Key allowance"],
  openai_compatible: null,
};

export type ProviderSources = {
  accounts: AccountSummary[];
  claudeAccounts: ClaudeAccount[];
  antigravityAccounts: AntigravityAccount[];
  openAIApiAccounts: OpenAIApiAccount[];
  openRouterAccounts: OpenRouterAccount[];
  modelSources: ModelSource[];
};

export type ProviderEntry =
  | { kind: "codex"; account: AccountSummary }
  | { kind: "claude"; account: ClaudeAccount }
  | { kind: "antigravity"; account: AntigravityAccount }
  | { kind: "openai_apikey"; account: OpenAIApiAccount }
  | { kind: "openrouter"; account: OpenRouterAccount }
  | { kind: "openai_compatible"; account: ModelSource };

export type LimitSummary = {
  key: string;
  /** Full label, for example "Weekly" or "Gemini 4 Argon · 5h". */
  label: string;
  /** Narrow label for the account rail. */
  short: string;
  /** Share left, 0–100; null when unknown. Drives the bar. */
  percentLeft: number | null;
  /** Part of `percentLeft` the account's usage limit keeps back from routing. */
  reservedPercent: number;
  /** Headline value, for example "41%" or "$42.18". */
  value: string;
  /** Next reset of a quota window. */
  resetAt: string | null;
  /** Static caption shown instead of a reset time, for example "of $100.00". */
  caption: string | null;
  /** Share that should be left now at an even pace through the window; null when not applicable. */
  pacePercent: number | null;
  /** Share used in the last hour (5h) or 24 hours (weekly); null when unknown, none, or not a quota window. */
  recent: RecentUsage | null;
  /** An announced provider-wide reset this limit is still waiting for. */
  announced: AnnouncedLimitReset | null;
  stale: boolean;
};

export type AnnouncedLimitReset =
  /** The announced time, an estimate, is ahead and comes before the limit's own reset. */
  | { state: "ahead"; at: string }
  /** The announced time has passed without a reset on the account. */
  | { state: "passed"; at: string }
  /** The reset is announced without a time. */
  | { state: "open" }
  /** Other accounts have received the reset, so this one can follow at any moment. */
  | { state: "rolling" }
  /** The provider confirmed the reset at this time and the account has not received it yet. */
  | { state: "confirmed"; at: string };

/** Share used within the recent-usage period: `short` for 5h limits, `long` for weekly ones. */
export type RecentUsage = { usedPercent: number; period: "short" | "long" };

export type SummaryTone = "ok" | "warn" | "bad" | "off";

/** When a notice's condition ends, and whether that is a quota coming back or something running out. */
export type NoticeEnd = { at: string; kind: CountdownKind };

/** Why an account needs attention: a full sentence, a short headline for tight spaces, and when the condition ends. */
export type ProviderNotice = { tone: Exclude<SummaryTone, "ok">; text: string; label: string; until: NoticeEnd | null };

function notice(tone: ProviderNotice["tone"], text: string, label = text, until: NoticeEnd | null = null): ProviderNotice {
  return { tone, text, label, until };
}

/** The short headline followed by the time left until the condition ends, counted when rendered. */
export function noticeHeadline(value: ProviderNotice, now = Date.now()): string {
  return value.until ? value.label + " " + formatQuotaResetLabel(value.until.at, now, value.until.kind) : value.label;
}

export type ProviderSummary = {
  entry: ProviderEntry;
  kind: ProviderKind;
  id: string;
  name: string;
  /** Blur the name in privacy mode. */
  blurName: boolean;
  subtitle: string | null;
  blurSubtitle: boolean;
  plan: string | null;
  /** Plan key for the plan badge colours. */
  planKey: string;
  status: DashboardAccountStatus;
  /** Status shown to the user: an active account whose usage limit blocks routing says so. */
  displayStatus: AccountDisplayStatus;
  tone: SummaryTone;
  /** One-line explanation when the account needs attention. */
  notice: ProviderNotice | null;
  limits: LimitSummary[];
  routingPolicy: AccountRoutingPolicy | null;
  models: string | null;
  resetCredits: number;
  trustedAccess: boolean;
  warmupEnabled: boolean | null;
  colorTarget: AccountColorTarget;
  /** Filter value of the account on the Logs page. */
  logsAccountId: string;
  /** Account key of the reports API. */
  activityKey: string;
  searchText: string;
};

export type ProviderGroup = { kind: ProviderKind; summaries: ProviderSummary[] };

export type ProviderFilter = "all" | "attention" | "paused";

export type SummaryContext = {
  quotaDisplay: AccountQuotaDisplayPreference;
  subscriptionEnds: AccountSubscriptionEnd[] | undefined;
  /** The announced Codex reset still waiting for accounts. */
  announcement?: QuotaResetAnnouncement | null;
  t: TFunction;
  now?: number;
};

const FIVE_HOURS_MINUTES = 300;
const WEEK_MINUTES = 10_080;
const SUBSCRIPTION_END_LEAD_MS = 3 * 24 * 3_600_000;

const STATUS_TONE: Record<DashboardAccountStatus, SummaryTone> = {
  active: "ok",
  paused: "off",
  limited: "warn",
  exceeded: "bad",
  reauth: "bad",
  deactivated: "bad",
};

/**
 * Share of quota an even pace leaves now. The plan runs from the window's start to its reset, or to the first of
 * `earlyResets`, announced or automatic resets still ahead, when one comes sooner.
 */
export function linearPacePercent(
  resetAt: string | null | undefined,
  windowMinutes: number | null | undefined,
  now: number,
  earlyResets: (string | null | undefined)[] = [],
): number | null {
  const reset = parseDate(resetAt)?.getTime();
  if (reset === undefined || !windowMinutes) return null;
  const start = reset - windowMinutes * 60_000;
  const early = earlyResets.flatMap((at) => parseDate(at)?.getTime() ?? []).filter((at) => at > now);
  const end = Math.min(reset, ...early);
  return Math.max(0, Math.min(100, ((end - now) / (end - start)) * 100));
}

/** Only a weekly limit can be waiting for an announced reset. Observations take precedence over estimates. */
function announcedWeeklyReset(
  announcement: QuotaResetAnnouncement | null | undefined,
  accountId: string,
  resetAt: string | null | undefined,
  now: number,
): AnnouncedLimitReset | null {
  if (!announcement || hasAnnouncedReset(announcement, accountId)) return null;
  if (announcement.confirmedAt !== null) return { state: "confirmed", at: announcement.confirmedAt };
  if (announcement.observations.length > 0) return { state: "rolling" };
  if (announcement.resetsAt !== null && Date.parse(announcement.resetsAt) > now) {
    const own = parseDate(resetAt)?.getTime();
    return own === undefined || Date.parse(announcement.resetsAt) < own ? { state: "ahead", at: announcement.resetsAt } : null;
  }
  return announcement.resetsAt === null ? { state: "open" } : { state: "passed", at: announcement.resetsAt };
}

function clampPercent(value: number | null | undefined): number | null {
  return value == null || !Number.isFinite(value) ? null : Math.max(0, Math.min(100, value));
}

function recentUsage(usedPercent: number | null | undefined, period: RecentUsage["period"]): RecentUsage | null {
  return usedPercent != null && usedPercent > 0 ? { usedPercent, period } : null;
}

function percentLimit(
  key: string,
  label: string,
  short: string,
  percentLeft: number | null | undefined,
  resetAt: string | null | undefined,
  pacePercent: number | null,
  recent: RecentUsage | null,
  stale = false,
  cap?: number | null,
): LimitSummary {
  const left = clampPercent(percentLeft);
  return {
    key,
    label,
    short,
    percentLeft: left,
    reservedPercent: left === null ? 0 : quotaBreakdown(left, cap).reserved,
    value: formatPercentNullable(left),
    resetAt: resetAt ?? null,
    caption: null,
    pacePercent,
    recent,
    announced: null,
    stale,
  };
}

/** The windows a list row shows: both, or the one the compact-row preference selects when both exist. */
function preferredWindows<T>(weekly: T | null, fiveHour: T | null, preference: AccountQuotaDisplayPreference): T[] {
  if (weekly && fiveHour) {
    if (preference === "weekly") return [weekly];
    if (preference === "5h") return [fiveHour];
    return [weekly, fiveHour];
  }
  return [weekly, fiveHour].filter((value): value is T => value !== null);
}

function exhaustedNotice(limits: LimitSummary[], tone: "warn" | "bad", now: number): ProviderNotice | null {
  const drained = limits.find((limit) => limit.percentLeft === 0);
  if (!drained) return null;
  const label = `${drained.label} limit`;
  if (!drained.resetAt) return notice(tone, `${label} reached`, label);
  return notice(tone, `${label} · back ${formatQuotaResetLabel(drained.resetAt, now)}`, `${label} · back`, {
    at: drained.resetAt,
    kind: "cooldown",
  });
}

/**
 * A subscription end is shown once it matters: when it falls inside the running quota cycle, which ends at
 * `cycleEnd`, or when it is at most three days away.
 */
function subscriptionNotice(
  ends: AccountSubscriptionEnd[] | undefined,
  target: AccountColorTarget,
  cycleEnd: number | undefined,
  now: number,
): ProviderNotice | null {
  const endsAt = findSubscriptionEnd(ends, target);
  if (endsAt === null) return null;
  const end = Date.parse(endsAt);
  if (end <= now) return null;
  if (end - now > SUBSCRIPTION_END_LEAD_MS && (cycleEnd === undefined || end > cycleEnd)) return null;
  const date = new Date(end).toLocaleDateString("en-US", { month: "short", day: "numeric" });
  return notice("warn", `Subscription ends ${date}`, "Subscription ends", { at: endsAt, kind: "expiry" });
}

function statusNotice(status: DashboardAccountStatus, t: TFunction): ProviderNotice | null {
  if (status === "paused") return notice("off", t("providers.notice.paused"));
  if (status === "reauth") return notice("bad", t("providers.notice.reauth"));
  if (status === "deactivated") return notice("bad", t("common.status.deactivated"));
  return null;
}

/** An account that has used everything up to its usage limit serves again after the last affected window resets. */
function reserveNotice(account: AccountSummary, limits: LimitSummary[], t: TFunction, now: number): ProviderNotice | null {
  if (account.usageLimitState === "data_unavailable") return notice("warn", t("providers.notice.usageUnavailable"));
  if (account.usageLimitState !== "reached") return null;
  const label = t("providers.notice.reserveReached");
  const resets = limits
    .filter((limit) => limit.percentLeft !== null && limit.percentLeft <= limit.reservedPercent)
    .flatMap((limit) => (limit.resetAt ? [limit.resetAt] : []))
    .sort((left, right) => Date.parse(left) - Date.parse(right));
  const last = resets.at(-1);
  if (!last) return notice("warn", label);
  return notice("warn", `${label} · back ${formatQuotaResetLabel(last, now)}`, `${label} · back`, { at: last, kind: "cooldown" });
}

function codexSummary(account: AccountSummary, context: SummaryContext, now: number): ProviderSummary {
  const usage = account.usage;
  const hasPrimary = account.windowMinutesPrimary != null || usage?.primaryRemainingPercent != null || account.resetAtPrimary != null;
  const hasSecondary = account.windowMinutesSecondary != null || usage?.secondaryRemainingPercent != null || account.resetAtSecondary != null;
  const hasMonthly = account.windowMinutesMonthly != null || usage?.monthlyRemainingPercent != null || account.resetAtMonthly != null;
  const status = normalizeStatus(account.status);
  const displayStatus = getAccountDisplayStatus(account.status, account.usageLimitState);
  // Usage of these accounts is not refreshed, so a reset on them cannot be observed.
  const announcement = status === "reauth" || status === "deactivated" ? null : context.announcement;
  const weeklyAnnounced = announcedWeeklyReset(announcement, account.accountId, account.resetAtSecondary, now);
  const weeklyMinutes = account.windowMinutesSecondary ?? WEEK_MINUTES;
  const weekly = hasSecondary
    ? {
        ...percentLimit(
          "weekly",
          "Weekly",
          "Week",
          usage?.secondaryRemainingPercent,
          account.resetAtSecondary,
          linearPacePercent(account.resetAtSecondary, weeklyMinutes, now, [
            weeklyAnnounced?.state === "ahead" ? weeklyAnnounced.at : null,
            account.automaticResetAt,
          ]),
          recentUsage(usage?.secondaryRecentUsedPercent, "long"),
          false,
          account.effectiveLimitSecondary,
        ),
        announced: weeklyAnnounced,
      }
    : null;
  const fiveHour = hasPrimary
    ? percentLimit(
        "5h",
        "5h",
        "5h",
        usage?.primaryRemainingPercent,
        account.resetAtPrimary,
        null,
        recentUsage(usage?.primaryRecentUsedPercent, "short"),
        false,
        account.effectiveLimitPrimary,
      )
    : null;
  const monthly = hasMonthly
    ? percentLimit(
        "monthly",
        "Monthly",
        "Month",
        usage?.monthlyRemainingPercent,
        account.resetAtMonthly,
        null,
        null,
        false,
        account.effectiveLimitMonthly,
      )
    : null;
  const limits =
    monthly && !hasPrimary && !hasSecondary
      ? [monthly]
      : preferredWindows(weekly, fiveHour, context.quotaDisplay);
  const alias = account.alias?.trim() || "";
  const name = alias || account.displayName || account.email;
  const target = { accountId: account.accountId };
  return {
    entry: { kind: "codex", account },
    kind: "codex",
    id: account.accountId,
    name,
    blurName: !alias && isEmailLabel(name, account.email),
    subtitle: name === account.email ? null : account.email,
    blurSubtitle: true,
    plan: codexPlanLabel(account.planType, context.t),
    planKey: account.planType,
    status,
    displayStatus,
    tone: displayStatus === "limitReached" || displayStatus === "usageUnavailable" ? "warn" : STATUS_TONE[status],
    notice:
      statusNotice(status, context.t) ??
      (status === "limited" || status === "exceeded" ? exhaustedNotice([weekly, fiveHour].filter((v) => v !== null), STATUS_TONE[status] === "bad" ? "bad" : "warn", now) : null) ??
      (status === "active" ? reserveNotice(account, [weekly, fiveHour, monthly].filter((v) => v !== null), context.t, now) : null) ??
      subscriptionNotice(
        context.subscriptionEnds,
        target,
        parseDate(hasSecondary ? account.resetAtSecondary : account.resetAtMonthly)?.getTime(),
        now,
      ),
    limits,
    routingPolicy: status === "reauth" || status === "deactivated" ? null : (account.routingPolicy ?? "normal"),
    models: null,
    resetCredits: account.availableResetCredits ?? 0,
    trustedAccess: account.securityWorkAuthorized === true,
    warmupEnabled: account.limitWarmupEnabled,
    colorTarget: target,
    logsAccountId: account.accountId,
    activityKey: `account:${account.accountId}`,
    searchText: `${account.email} ${account.alias ?? ""} ${account.displayName} ${account.accountId} ${account.planType} ${codexPlanLabel(account.planType, context.t)} codex openai chatgpt`,
  };
}

function claudeSummary(account: ClaudeAccount, context: SummaryContext, now: number): ProviderSummary {
  const window = (name: ClaudeAccount["quota"]["windows"][number]["name"]) =>
    account.quota.windows.find((candidate) => candidate.name === name) ?? null;
  const toLimit = (source: NonNullable<ReturnType<typeof window>>, key: string, label: string, short: string, minutes: number, pace: boolean) =>
    percentLimit(
      key,
      label,
      short,
      source.utilization === null ? null : 100 - source.utilization,
      source.resetsAt,
      pace ? linearPacePercent(source.resetsAt, minutes, now, [account.automaticResetAt]) : null,
      recentUsage(source.recentUsedPercent, minutes > FIVE_HOURS_MINUTES ? "long" : "short"),
      source.freshness === "stale",
    );
  const sevenDay = window("seven_day");
  const fiveHour = window("five_hour");
  const weekly = sevenDay ? toLimit(sevenDay, "weekly", "Weekly", "Week", WEEK_MINUTES, true) : null;
  const short = fiveHour ? toLimit(fiveHour, "5h", "5h", "5h", FIVE_HOURS_MINUTES, false) : null;
  const status = normalizeStatus(claudeStatus(account));
  const target = { modelSourceId: account.id };
  const plan = context.t(`claude.subscription.${account.planType}`);
  return {
    entry: { kind: "claude", account },
    kind: "claude",
    id: account.id,
    name: account.name,
    blurName: true,
    subtitle: account.accountEmail,
    blurSubtitle: true,
    plan,
    planKey: account.planType,
    status,
    displayStatus: status,
    tone: STATUS_TONE[status],
    notice:
      (account.state.oauth_refused_at !== null ? notice("bad", context.t("providers.notice.subscriptionInactive")) : null) ??
      statusNotice(status, context.t) ??
      (status === "limited" || status === "exceeded" ? exhaustedNotice([weekly, short].filter((v) => v !== null), STATUS_TONE[status] === "bad" ? "bad" : "warn", now) : null) ??
      (account.state.usage_error ? notice("warn", context.t("providers.notice.usageUnavailable")) : null) ??
      subscriptionNotice(context.subscriptionEnds, target, parseDate(sevenDay?.resetsAt)?.getTime(), now),
    limits: preferredWindows(weekly, short, context.quotaDisplay),
    routingPolicy: account.routingPolicy,
    models: account.state.all_models ? "All models" : `${account.state.selections.length} ${account.state.selections.length === 1 ? "model" : "models"}`,
    resetCredits: account.availableResetGrants ?? 0,
    trustedAccess: false,
    warmupEnabled: null,
    colorTarget: target,
    logsAccountId: `source:${account.id}`,
    activityKey: `source:${account.id}`,
    searchText: `${account.name} ${account.id} ${account.accountEmail ?? ""} claude anthropic ${account.planType.replaceAll("_", " ")} ${plan}`,
  };
}

const remainingOf = (window: AntigravityWindow) => Math.max(0, 100 - window.usedPercent);

function antigravitySummary(account: AntigravityAccount, context: SummaryContext, now: number): ProviderSummary {
  const binding = quotaFamilies(account)
    .flatMap((family) => {
      const window = bindingWindow(account, family);
      return window ? [{ family, window }] : [];
    })
    .sort((a, b) => remainingOf(a.window) - remainingOf(b.window));
  const limits = binding.slice(0, 2).map(({ family, window }) =>
    percentLimit(
      family,
      `${FAMILY_LABELS[family]} · ${WINDOW_LABELS[window.window]}`,
      SHORT_FAMILY_LABELS[family],
      remainingOf(window),
      window.resetsAt,
      window.window === "weekly" ? linearPacePercent(window.resetsAt, WEEK_MINUTES, now) : null,
      recentUsage(window.recentUsedPercent, window.window === "weekly" ? "long" : "short"),
    ),
  );
  const status = normalizeStatus(antigravityStatus(account, now));
  const target = { modelSourceId: account.id };
  const weeklyResets = account.windows
    .filter((window) => window.window === "weekly")
    .flatMap((window) => parseDate(window.resetsAt)?.getTime() ?? []);
  const lastWeeklyReset = weeklyResets.length > 0 ? Math.max(...weeklyResets) : undefined;
  const plan = context.t(`antigravity.plan.${account.planType}`);
  const holdNotice: ProviderNotice | null = account.hold ? notice("bad", context.t(`providers.notice.hold.${account.hold}`)) : null;
  return {
    entry: { kind: "antigravity", account },
    kind: "antigravity",
    id: account.id,
    name: account.name,
    blurName: true,
    subtitle: account.email,
    blurSubtitle: true,
    plan,
    planKey: account.planType.startsWith("ultra") ? "ultra" : account.planType,
    status,
    displayStatus: status,
    tone: STATUS_TONE[status],
    notice:
      holdNotice ??
      statusNotice(status, context.t) ??
      (account.state.verification ? notice("warn", context.t("providers.notice.verification")) : null) ??
      (status === "limited" || status === "exceeded" ? exhaustedNotice(limits, STATUS_TONE[status] === "bad" ? "bad" : "warn", now) : null) ??
      subscriptionNotice(context.subscriptionEnds, target, lastWeeklyReset, now),
    limits,
    routingPolicy: account.routingPolicy,
    models: antigravityModelSummary(account),
    resetCredits: 0,
    trustedAccess: false,
    warmupEnabled: null,
    colorTarget: target,
    logsAccountId: `source:${account.id}`,
    activityKey: `source:${account.id}`,
    searchText: `${account.name} ${account.id} ${account.email} antigravity google gemini ${account.planType.replaceAll("_", " ")} ${plan}`,
  };
}

function openAIApiSummary(account: OpenAIApiAccount, context: SummaryContext, now: number): ProviderSummary {
  const { credit } = account;
  const exhausted = creditExhausted(account, now);
  const creditLimit: LimitSummary = {
    key: "credit",
    label: "Credit",
    short: "Credit",
    percentLeft: exhausted ? 0 : creditPercentLeft(account),
    reservedPercent: 0,
    value: credit.monthlyCreditUsd === null ? "Not set" : creditMoney(credit.remainingUsd),
    resetAt: credit.monthlyCreditUsd === null ? null : credit.cycleEnd,
    caption: `${creditMoney(credit.spentUsd)} spent this cycle`,
    pacePercent: null,
    recent: null,
    announced: null,
    stale: false,
  };
  const status = normalizeStatus(openAIApiStatus(account, now));
  const counts = selectionCounts(account);
  const target = { modelSourceId: account.id };
  return {
    entry: { kind: "openai_apikey", account },
    kind: "openai_apikey",
    id: account.id,
    name: account.name,
    blurName: true,
    subtitle: null,
    blurSubtitle: false,
    plan: null,
    planKey: "unknown",
    status,
    displayStatus: status,
    tone: STATUS_TONE[status],
    notice:
      statusNotice(status, context.t) ??
      (exhausted && credit.exhaustedUntil
        ? notice("bad", `Credit used up · back ${formatQuotaResetLabel(credit.exhaustedUntil, now)}`, "Credit used up · back", {
            at: credit.exhaustedUntil,
            kind: "cooldown",
          })
        : null) ??
      (account.state.catalog_error ? notice("warn", context.t("providers.notice.monitoringStale")) : null),
    limits: [creditLimit],
    routingPolicy: account.routingPolicy,
    models: `${counts.text} ${counts.text === 1 ? "model" : "models"} · ${counts.image} image`,
    resetCredits: 0,
    trustedAccess: false,
    warmupEnabled: null,
    colorTarget: target,
    logsAccountId: `source:${account.id}`,
    activityKey: `source:${account.id}`,
    searchText: `${account.name} ${account.id} openai api platform key`,
  };
}

function openRouterSummary(account: OpenRouterAccount, context: SummaryContext): ProviderSummary {
  const { key, key_error, credits, credits_error } = account.state;
  const balance = openRouterBalance(account);
  const balanceLimit: LimitSummary = {
    key: "balance",
    label: "Balance",
    short: "Bal.",
    percentLeft: credits && credits.total_credits > 0 && balance !== null ? clampPercent((balance / credits.total_credits) * 100) : null,
    reservedPercent: 0,
    value: account.hasManagementKey ? money(balance) : "No management key",
    resetAt: null,
    caption: credits ? `of ${money(credits.total_credits)}` : null,
    pacePercent: null,
    recent: null,
    announced: null,
    stale: !!credits && !!credits_error,
  };
  const allowanceLimit: LimitSummary = {
    key: "allowance",
    label: "Key allowance",
    short: "Key",
    percentLeft: key && key.limit !== null && key.limit > 0 && key.limit_remaining !== null ? clampPercent((key.limit_remaining / key.limit) * 100) : null,
    reservedPercent: 0,
    value: keyAllowance(account),
    resetAt: null,
    caption: key && key.limit !== null ? `of ${money(key.limit)}${key.limit_reset ? ` · ${key.limit_reset}` : ""}` : null,
    pacePercent: null,
    recent: null,
    announced: null,
    stale: !!key && !!key_error,
  };
  const status = normalizeStatus(openRouterStatus(account));
  const plan = key === null ? "Unknown" : key.is_free_tier ? "Free" : "Paid";
  const monitoringStale = !!(account.state.key_error || account.state.credits_error || account.state.catalog_error);
  return {
    entry: { kind: "openrouter", account },
    kind: "openrouter",
    id: account.id,
    name: account.name,
    blurName: true,
    subtitle: null,
    blurSubtitle: false,
    plan,
    planKey: plan.toLowerCase(),
    status,
    displayStatus: status,
    tone: STATUS_TONE[status],
    notice: statusNotice(status, context.t) ?? (monitoringStale ? notice("warn", context.t("providers.notice.monitoringStale")) : null),
    limits: [balanceLimit, allowanceLimit],
    routingPolicy: account.routingPolicy,
    models: account.state.all_models ? "All models" : `${account.state.selections.length} ${account.state.selections.length === 1 ? "model" : "models"}`,
    resetCredits: 0,
    trustedAccess: false,
    warmupEnabled: null,
    colorTarget: { modelSourceId: account.id },
    logsAccountId: `source:${account.id}`,
    activityKey: `source:${account.id}`,
    searchText: `${account.name} ${account.id} openrouter ${plan}`,
  };
}

function modelSourceSummary(source: ModelSource, context: SummaryContext): ProviderSummary {
  const status = normalizeStatus(modelSourceStatus(source));
  return {
    entry: { kind: "openai_compatible", account: source },
    kind: "openai_compatible",
    id: source.id,
    name: source.name,
    blurName: true,
    subtitle: source.baseUrl,
    blurSubtitle: false,
    plan: null,
    planKey: "unknown",
    status,
    displayStatus: status,
    tone: STATUS_TONE[status],
    notice: statusNotice(status, context.t),
    limits: [],
    routingPolicy: null,
    models: modelCountLabel(source),
    resetCredits: 0,
    trustedAccess: false,
    warmupEnabled: null,
    colorTarget: { modelSourceId: source.id },
    logsAccountId: `source:${source.id}`,
    activityKey: `source:${source.id}`,
    searchText: `${source.name} ${source.id} ${source.baseUrl} openai-compatible openai compatible`,
  };
}

const STATUS_ORDER: Record<DashboardAccountStatus, number> = {
  active: 0,
  paused: 1,
  limited: 2,
  exceeded: 3,
  reauth: 4,
  deactivated: 5,
};

function nextReset(summary: ProviderSummary, now: number): number {
  const resets = summary.limits
    .map((limit) => parseDate(limit.resetAt)?.getTime() ?? Number.POSITIVE_INFINITY)
    .filter((reset) => reset > now);
  return resets.length > 0 ? Math.min(...resets) : Number.POSITIVE_INFINITY;
}

function limitLeft(summary: ProviderSummary, key: string): number {
  return summary.limits.find((limit) => limit.key === key)?.percentLeft ?? Number.POSITIVE_INFINITY;
}

/** Known values first, then by direction; unknown values sort last either way. */
function compareKnown(left: number, right: number, direction: "asc" | "desc"): number {
  const leftKnown = Number.isFinite(left);
  const rightKnown = Number.isFinite(right);
  if (leftKnown !== rightKnown) return leftKnown ? -1 : 1;
  if (left === right) return 0;
  return direction === "desc" ? right - left : left - right;
}

/**
 * Order of provider accounts within their group. Codex accounts keep their own
 * sort, which also weighs reset credits; the other providers apply the same
 * sort modes to their summaries.
 */
function compareSummaries(mode: AccountSortMode, subscriptionEnds: AccountSubscriptionEnd[] | undefined, now: number) {
  const byName = (left: ProviderSummary, right: ProviderSummary) =>
    left.name.localeCompare(right.name, undefined, { sensitivity: "base" });
  return (left: ProviderSummary, right: ProviderSummary): number => {
    let comparison = 0;
    if (mode === "name_asc") comparison = byName(left, right);
    else if (mode === "name_desc") comparison = byName(right, left);
    else if (mode === "status_asc" || mode === "status_desc")
      comparison = compareKnown(STATUS_ORDER[left.status], STATUS_ORDER[right.status], mode === "status_desc" ? "desc" : "asc");
    else if (mode === "reset_latest") comparison = compareKnown(nextReset(left, now), nextReset(right, now), "desc");
    else if (mode === "quota_5h_asc" || mode === "quota_5h_desc")
      comparison = compareKnown(limitLeft(left, "5h"), limitLeft(right, "5h"), mode.endsWith("desc") ? "desc" : "asc");
    else if (mode === "quota_7d_asc" || mode === "quota_7d_desc")
      comparison = compareKnown(limitLeft(left, "weekly"), limitLeft(right, "weekly"), mode.endsWith("desc") ? "desc" : "asc");
    else if (mode === "subscription_end_soonest" || mode === "subscription_end_latest")
      comparison = compareKnown(
        upcomingSubscriptionEnd(subscriptionEnds, left.colorTarget, now),
        upcomingSubscriptionEnd(subscriptionEnds, right.colorTarget, now),
        mode === "subscription_end_latest" ? "desc" : "asc",
      );
    if (comparison !== 0) return comparison;
    return compareKnown(nextReset(left, now), nextReset(right, now), "asc") || byName(left, right);
  };
}

/** Summary of one account. */
export function summarizeEntry(entry: ProviderEntry, context: SummaryContext): ProviderSummary {
  const now = context.now ?? Date.now();
  switch (entry.kind) {
    case "codex":
      return codexSummary(entry.account, context, now);
    case "claude":
      return claudeSummary(entry.account, context, now);
    case "antigravity":
      return antigravitySummary(entry.account, context, now);
    case "openai_apikey":
      return openAIApiSummary(entry.account, context, now);
    case "openrouter":
      return openRouterSummary(entry.account, context);
    case "openai_compatible":
      return modelSourceSummary(entry.account, context);
  }
}

/** Every account as a summary in provider display order, keeping each provider's source order. */
export function summarizeSources(sources: ProviderSources, context: SummaryContext): ProviderSummary[] {
  const now = context.now ?? Date.now();
  const groups: Record<ProviderKind, ProviderSummary[]> = {
    codex: sources.accounts.map((account) => codexSummary(account, context, now)),
    claude: sources.claudeAccounts.map((account) => claudeSummary(account, context, now)),
    antigravity: sources.antigravityAccounts.map((account) => antigravitySummary(account, context, now)),
    openai_apikey: sources.openAIApiAccounts.map((account) => openAIApiSummary(account, context, now)),
    openrouter: sources.openRouterAccounts.map((account) => openRouterSummary(account, context)),
    openai_compatible: sources.modelSources.map((source) => modelSourceSummary(source, context)),
  };
  return PROVIDER_ORDER.flatMap((kind) => groups[kind]);
}

/** Every account as a summary, grouped by provider in display order and sorted within each group. */
export function buildProviderGroups(sources: ProviderSources, sortMode: AccountSortMode, context: SummaryContext): ProviderGroup[] {
  const now = context.now ?? Date.now();
  const compare = compareSummaries(sortMode, context.subscriptionEnds, now);
  const groups: Record<ProviderKind, ProviderSummary[]> = {
    codex: sortAccountsForDisplay(sources.accounts, context.quotaDisplay, sortMode, context.subscriptionEnds).map((account) =>
      codexSummary(account, context, now),
    ),
    claude: sources.claudeAccounts.map((account) => claudeSummary(account, context, now)).sort(compare),
    antigravity: sources.antigravityAccounts.map((account) => antigravitySummary(account, context, now)).sort(compare),
    openai_apikey: sources.openAIApiAccounts.map((account) => openAIApiSummary(account, context, now)).sort(compare),
    openrouter: sources.openRouterAccounts.map((account) => openRouterSummary(account, context)).sort(compare),
    openai_compatible: sources.modelSources.map((source) => modelSourceSummary(source, context)).sort(compare),
  };
  return PROVIDER_ORDER.map((kind) => ({ kind, summaries: groups[kind] })).filter((group) => group.summaries.length > 0);
}

export function needsAttention(summary: ProviderSummary): boolean {
  return summary.tone === "bad" || summary.tone === "warn" || summary.notice?.tone === "bad" || summary.notice?.tone === "warn";
}

export function matchesFilter(summary: ProviderSummary, filter: ProviderFilter): boolean {
  if (filter === "attention") return needsAttention(summary);
  if (filter === "paused") return summary.status === "paused";
  return true;
}

export function matchesSearch(summary: ProviderSummary, search: string): boolean {
  const needle = search.trim().toLowerCase();
  return !needle || `${summary.name} ${summary.searchText}`.toLowerCase().includes(needle);
}

export function filterGroups(groups: ProviderGroup[], filter: ProviderFilter, search: string): ProviderGroup[] {
  return groups
    .map((group) => ({ ...group, summaries: group.summaries.filter((summary) => matchesFilter(summary, filter) && matchesSearch(summary, search)) }))
    .filter((group) => group.summaries.length > 0);
}

/** Chart colour of an account, which also colours its logo. */
export function summaryColor(summary: ProviderSummary, colors: AccountColorHexes): string | undefined {
  return summary.kind === "codex" ? colors.accounts.get(summary.id) : colors.modelSources.get(summary.id);
}

export function accountHref(id: string, tab: DetailTab = "overview"): string {
  const href = "/providers/" + encodeURIComponent(id);
  return tab === "settings" ? href + "/settings" : href;
}

const NOTICE_TEXT: Record<SummaryTone, string> = {
  ok: "text-muted-foreground",
  off: "text-muted-foreground",
  warn: "text-amber-600 dark:text-amber-400",
  bad: "text-destructive",
};

export function noticeClass(tone: SummaryTone): string {
  return NOTICE_TEXT[tone];
}

const TONE_DOT: Record<SummaryTone, string> = {
  ok: "bg-emerald-500",
  warn: "bg-amber-500",
  bad: "bg-red-500",
  off: "bg-muted-foreground",
};

/** Background colour of a status dot in a summary tone. */
export function toneDotClass(tone: SummaryTone): string {
  return TONE_DOT[tone];
}
