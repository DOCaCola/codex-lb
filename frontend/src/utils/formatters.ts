import { RESET_ERROR_LABEL } from "@/utils/constants";
import { getTimeFormatPreference, type TimeFormatPreference } from "@/hooks/use-time-format";
import { getDateDisplayFormat, type DateDisplayFormat } from "@/hooks/use-date-format";
import i18n from "@/i18n";

function t(key: string, options?: Record<string, unknown>): string {
  return options ? i18n.t(key, options) : i18n.t(key);
}

export function getIntlLocale(): string {
  const language = (i18n.resolvedLanguage ?? i18n.language ?? "en").toLowerCase();
  if (language.startsWith("ko")) {
    return "ko-KR";
  }
  if (language.startsWith("zh")) {
    return "zh-CN";
  }
  return "en-US";
}

const numberFormatters = new Map<string, Intl.NumberFormat>();
const compactFormatter = new Intl.NumberFormat("en-US", {
  notation: "compact",
  maximumFractionDigits: 2,
});
const currencyFormatter = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});
const dateFormatters = new Map<string, Intl.DateTimeFormat>();
const timeFormatters = new Map<string, Intl.DateTimeFormat>();
const chartDateTimeFormatters = new Map<string, Intl.DateTimeFormat>();
const shortTimeFormatters = new Map<string, Intl.DateTimeFormat>();
const weekdayDateFormatters = new Map<string, Intl.DateTimeFormat>();

function getCachedFormatter<TFormatter>(
  cache: Map<string, TFormatter>,
  key: string,
  create: () => TFormatter,
): TFormatter {
  const cached = cache.get(key);
  if (cached) {
    return cached;
  }
  const formatter = create();
  cache.set(key, formatter);
  return formatter;
}

function getNumberFormatter(): Intl.NumberFormat {
  const locale = getIntlLocale();
  return getCachedFormatter(numberFormatters, locale, () => new Intl.NumberFormat(locale));
}

function getDateFormatter(): Intl.DateTimeFormat {
  const locale = getIntlLocale();
  return getCachedFormatter(dateFormatters, locale, () => new Intl.DateTimeFormat(locale, {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }));
}

function createTimeFormatter(locale: string, preference: TimeFormatPreference): Intl.DateTimeFormat {
  return new Intl.DateTimeFormat(locale, {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: preference === "12h" ? "h12" : "h23",
  });
}

function createChartDateTimeFormatter(locale: string, preference: TimeFormatPreference): Intl.DateTimeFormat {
  return new Intl.DateTimeFormat(locale, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: preference === "12h" ? "h12" : "h23",
  });
}

export type FormattedDateTime = {
  time: string;
  date: string;
};

export type FormattedDateTimeLines = {
  primary: string;
  secondary: string;
};

function getTimeFormatter(): Intl.DateTimeFormat {
  const locale = getIntlLocale();
  const preference = getTimeFormatPreference();
  return getCachedFormatter(timeFormatters, `${locale}:${preference}`, () => createTimeFormatter(locale, preference));
}

function getChartDateTimeFormatter(): Intl.DateTimeFormat {
  const locale = getIntlLocale();
  const preference = getTimeFormatPreference();
  return getCachedFormatter(
    chartDateTimeFormatters,
    `${locale}:${preference}`,
    () => createChartDateTimeFormatter(locale, preference),
  );
}

type TokenState = {
  state?: string | null;
};

type AccessTokenState = {
  expiresAt?: string | null;
};

export type AccountAuthStatus = {
  access?: AccessTokenState | null;
  refresh?: TokenState | null;
  idToken?: TokenState | null;
};

export function formatSlug(value: string): string {
  if (!value) return "";
  const words = value.split("_");
  words[0] = words[0].charAt(0).toUpperCase() + words[0].slice(1);
  return words.join(" ");
}

export function toNumber(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) {
    return value;
  }
  if (typeof value === "string" && value.trim().length > 0) {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : null;
  }
  return null;
}

export function parseDate(iso: string | null | undefined): Date | null {
  if (!iso) {
    return null;
  }
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? null : date;
}

export function formatNumber(value: unknown): string {
  const numeric = toNumber(value);
  return numeric === null ? "--" : getNumberFormatter().format(numeric);
}

export function formatCompactNumber(value: unknown): string {
  const numeric = toNumber(value);
  return numeric === null ? "--" : compactFormatter.format(numeric);
}

export function formatCurrency(value: unknown): string {
  const numeric = toNumber(value);
  return numeric === null ? "--" : currencyFormatter.format(numeric);
}

export function formatPercent(value: unknown): string {
  const numeric = toNumber(value);
  if (numeric === null) {
    return "0%";
  }
  return `${Math.round(numeric)}%`;
}

export function formatPercentNullable(value: unknown, maximumFractionDigits = 0): string {
  const numeric = toNumber(value);
  if (numeric === null) {
    return "--";
  }
  if (maximumFractionDigits <= 0) {
    return `${Math.round(numeric)}%`;
  }
  return `${numeric.toLocaleString("en-US", { maximumFractionDigits })}%`;
}

export function formatRate(value: unknown): string {
  const numeric = toNumber(value);
  return numeric === null ? "--" : `${(numeric * 100).toFixed(1)}%`;
}

export function formatWindowMinutes(value: unknown): string {
  const minutes = toNumber(value);
  if (minutes === null || minutes <= 0) {
    return "--";
  }
  if (minutes % 1440 === 0) {
    return `${minutes / 1440}d`;
  }
  if (minutes % 60 === 0) {
    return `${minutes / 60}h`;
  }
  return `${minutes}m`;
}

export function formatWindowLabel(
  key: "primary" | "secondary" | string,
  minutes: unknown,
): string {
  const formatted = formatWindowMinutes(minutes);
  if (formatted !== "--") {
    return formatted;
  }
  if (key === "secondary") {
    return "7d";
  }
  if (key === "primary") {
    return "5h";
  }
  return "--";
}

export function formatCachedTokensMeta(totalTokens: unknown, cachedInputTokens: unknown): string {
  const total = toNumber(totalTokens);
  const cached = toNumber(cachedInputTokens);
  if (total === null || total <= 0 || cached === null || cached <= 0) {
    return t("formatters.cachedTokensMetaEmpty");
  }
  const percent = Math.min(100, Math.max(0, (cached / total) * 100));
  return t("formatters.cachedTokensMeta", {
    cached: formatCompactNumber(cached),
    percent: Math.round(percent),
  });
}

export function formatModelLabel(
  model: string | null | undefined,
  reasoningEffort: string | null | undefined,
  serviceTier?: string | null | undefined,
): string {
  const base = (model || "").trim();
  if (!base) {
    return "--";
  }
  const effort = (reasoningEffort || "").trim();
  const tier = (serviceTier || "").trim();
  const suffix = [effort, tier].filter(Boolean).join(", ");
  return suffix ? `${base} (${suffix})` : base;
}

export function formatTimeLong(
  iso: string | null | undefined,
  displayFormat: DateDisplayFormat = getDateDisplayFormat(),
): FormattedDateTime {
  const date = parseDate(iso);
  if (!date) {
    return { time: "--", date: "--" };
  }
  if (displayFormat === "iso8601") {
    return {
      time: formatISOTime(date),
      date: formatISODate(date),
    };
  }
  return {
    time: getTimeFormatter().format(date),
    date: getDateFormatter().format(date),
  };
}

export function formatConversationDuration(
  firstIso: string | null | undefined,
  lastIso: string | null | undefined,
): string {
  const first = parseDate(firstIso);
  const last = parseDate(lastIso);
  if (!first || !last) {
    return "—";
  }

  const totalSeconds = Math.max(0, Math.floor((last.getTime() - first.getTime()) / 1000));
  if (totalSeconds === 0) {
    return t("formatters.duration.seconds", { count: 0 });
  }
  if (totalSeconds < 60) {
    return t("formatters.duration.seconds", { count: totalSeconds });
  }
  if (totalSeconds < 3600) {
    return t("formatters.duration.minutesSeconds", {
      minutes: Math.floor(totalSeconds / 60),
      seconds: totalSeconds % 60,
    });
  }
  if (totalSeconds < 86400) {
    return t("formatters.duration.hoursMinutes", {
      hours: Math.floor(totalSeconds / 3600),
      minutes: Math.floor((totalSeconds % 3600) / 60),
    });
  }

  return t("formatters.duration.daysHours", {
    days: Math.floor(totalSeconds / 86400),
    hours: Math.floor((totalSeconds % 86400) / 3600),
  });
}

export function formatDateTimeInline(
  iso: string | null | undefined,
  displayFormat: DateDisplayFormat = getDateDisplayFormat(),
): string {
  const formatted = formatDateTimeLines(iso, displayFormat);
  return formatted.primary === "--" ? "--" : `${formatted.primary} ${formatted.secondary}`;
}

export function formatDateTimeLines(
  iso: string | null | undefined,
  displayFormat: DateDisplayFormat = getDateDisplayFormat(),
): FormattedDateTimeLines {
  const formatted = formatTimeLong(iso, displayFormat);
  return displayFormat === "iso8601"
    ? { primary: formatted.date, secondary: formatted.time }
    : { primary: formatted.time, secondary: formatted.date };
}

function formatISODate(date: Date): string {
  return `${date.getFullYear()}-${padTwo(date.getMonth() + 1)}-${padTwo(date.getDate())}`;
}

function formatISOTime(date: Date): string {
  return `${padTwo(date.getHours())}:${padTwo(date.getMinutes())}:${padTwo(date.getSeconds())}`;
}

function padTwo(value: number): string {
  return String(value).padStart(2, "0");
}

/** Hours and minutes, for example "20:52" or "08:52 PM", in the chosen date display format and clock. */
export function formatShortTime(
  epochMs: number,
  displayFormat: DateDisplayFormat = getDateDisplayFormat(),
): string {
  const date = new Date(epochMs);
  if (displayFormat === "iso8601") {
    return `${padTwo(date.getHours())}:${padTwo(date.getMinutes())}`;
  }
  const locale = getIntlLocale();
  const preference = getTimeFormatPreference();
  return getCachedFormatter(shortTimeFormatters, `${locale}:${preference}`, () => new Intl.DateTimeFormat(locale, {
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: preference === "12h" ? "h12" : "h23",
  })).format(date);
}

/** A day with its weekday, for example "Mon, Nov 9" or "Mon 2026-11-09". */
export function formatWeekdayDate(
  epochMs: number,
  displayFormat: DateDisplayFormat = getDateDisplayFormat(),
): string {
  const date = new Date(epochMs);
  const locale = getIntlLocale();
  if (displayFormat === "iso8601") {
    const weekday = getCachedFormatter(weekdayDateFormatters, `${locale}:weekday`, () =>
      new Intl.DateTimeFormat(locale, { weekday: "short" }),
    ).format(date);
    return `${weekday} ${formatISODate(date)}`;
  }
  return getCachedFormatter(weekdayDateFormatters, locale, () =>
    new Intl.DateTimeFormat(locale, { weekday: "short", month: "short", day: "numeric" }),
  ).format(date);
}

/** A weekday with its time, for example "Sun 01:00". */
export function formatWeekdayTime(
  epochMs: number,
  displayFormat: DateDisplayFormat = getDateDisplayFormat(),
): string {
  const locale = getIntlLocale();
  const weekday = getCachedFormatter(weekdayDateFormatters, `${locale}:weekday`, () =>
    new Intl.DateTimeFormat(locale, { weekday: "short" }),
  ).format(new Date(epochMs));
  return `${weekday} ${formatShortTime(epochMs, displayFormat)}`;
}

export function formatChartDateTime(iso: string | null | undefined): string {
  const date = parseDate(iso);
  return date ? getChartDateTimeFormatter().format(date) : "--";
}

export function formatElapsed(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) {
    return "—";
  }
  if (ms < 1000) {
    return `${ms} ms`;
  }
  return `${(ms / 1000).toFixed(1)} s`;
}

/** Relative time until `iso`, or `null` once it has passed. */
export function formatExpiresIn(iso: string): string | null {
  const remaining = new Date(iso).getTime() - Date.now();
  return remaining > 0 ? formatExpiryRelative(remaining) : null;
}

/**
 * What a countdown counts down to. A cooldown is a quota or limit window coming back (5-hour, weekly, API key
 * limits); an expiry is something running out (a subscription, an API key), where hours stop mattering early; a
 * reset credit runs out too, but is worth timing within its last week.
 */
export type CountdownKind = "cooldown" | "expiry" | "resetCredit";

/** The first minute count shown in days alone: three days for an expiry, more than seven days for a reset credit. */
const DAYS_ONLY_FROM_MINUTES: Record<CountdownKind, number> = {
  cooldown: Infinity,
  expiry: 3 * 1440,
  resetCredit: 7 * 1440 + 1,
};

/**
 * Countdown units, rounded down and at least one minute: minutes alone below one hour, hours and minutes below one
 * day (also "7h 0m"), days and hours from one day on (also "6d 0h"), days alone from the kind's limit on.
 */
function formatTwoUnits(ms: number, prefix: "formatters.relative" | "formatters.duration", kind: CountdownKind): string {
  const totalMinutes = Math.max(1, Math.floor(ms / 60_000));
  if (totalMinutes < 60) {
    return t(prefix + ".minutes", { count: totalMinutes });
  }
  if (totalMinutes < 1440) {
    return t(prefix + ".hoursMinutes", { hours: Math.floor(totalMinutes / 60), minutes: totalMinutes % 60 });
  }
  const totalHours = Math.floor(totalMinutes / 60);
  const days = Math.floor(totalHours / 24);
  return totalMinutes >= DAYS_ONLY_FROM_MINUTES[kind]
    ? t(prefix + ".days", { count: days })
    : t(prefix + ".daysHours", { days, hours: totalHours % 24 });
}

/** Time until a quota window comes back, for example "in 2h 40m" or "in 6d 13h". */
export function formatResetRelative(ms: number): string {
  return formatTwoUnits(ms, "formatters.relative", "cooldown");
}

/** Time until something runs out, for example "in 2h 40m", "in 1d 15h" or "in 3d". */
export function formatExpiryRelative(ms: number): string {
  return formatTwoUnits(ms, "formatters.relative", "expiry");
}

/** A bare countdown, for example "2h 40m", "1d 15h", or "6d" for an expiry. */
export function formatDuration(ms: number, kind: CountdownKind): string {
  return formatTwoUnits(ms, "formatters.duration", kind);
}

/** Countdown to a quota reset without the "in" prefix; "now" once it has passed. */
export function formatResetCountdown(resetAt: string | null | undefined): string | null {
  const date = parseDate(resetAt);
  if (!date) {
    return null;
  }
  const diffMs = date.getTime() - Date.now();
  return diffMs > 0 ? formatDuration(diffMs, "cooldown") : t("formatters.now");
}

export function formatCountdown(seconds: number): string {
  const clamped = Math.max(0, Math.floor(seconds || 0));
  const minutes = Math.floor(clamped / 60);
  const remainder = clamped % 60;
  return `${minutes}:${String(remainder).padStart(2, "0")}`;
}

/** "in …" until a quota reset or another countdown target; "now" once it has passed. */
export function formatQuotaResetLabel(
  resetAt: string | null | undefined,
  now = Date.now(),
  kind: CountdownKind = "cooldown",
): string {
  const date = parseDate(resetAt);
  if (!date || date.getTime() <= 0) {
    return RESET_ERROR_LABEL;
  }
  const diffMs = date.getTime() - now;
  if (diffMs <= 0) {
    return t("formatters.now");
  }
  return formatTwoUnits(diffMs, "formatters.relative", kind);
}

const EXPIRING_SOON_THRESHOLD_MS = 7 * 86_400_000;

export type TimeRemaining = {
  label: string;
  expiringSoon: boolean;
};

/** Time left until a reset credit expires, flagged when it is less than a week away. */
export function formatTimeRemaining(expiresAtIso: string): TimeRemaining {
  const ms = new Date(expiresAtIso).getTime() - Date.now();
  if (ms < 60_000) {
    return { label: t("formatters.now"), expiringSoon: true };
  }
  return { label: formatDuration(ms, "resetCredit"), expiringSoon: ms < EXPIRING_SOON_THRESHOLD_MS };
}

export function formatAccessTokenLabel(auth: AccountAuthStatus | null | undefined): string {
  const expiresAt = auth?.access?.expiresAt;
  if (!expiresAt) {
    return t("formatters.token.missing");
  }
  const expiresDate = parseDate(expiresAt);
  if (!expiresDate) {
    return t("formatters.token.unknown");
  }
  const diffMs = expiresDate.getTime() - Date.now();
  if (diffMs <= 0) {
    return t("formatters.token.expired");
  }
  return t("formatters.token.valid", { relative: formatExpiryRelative(diffMs) });
}

export function formatRefreshTokenLabel(auth: AccountAuthStatus | null | undefined): string {
  const state = auth?.refresh?.state;
  const labelMap: Record<string, string> = {
    stored: t("formatters.token.stored"),
    missing: t("formatters.token.missing"),
    expired: t("formatters.token.expired"),
  };
  return state && labelMap[state] ? labelMap[state] : t("formatters.token.unknown");
}

export function formatIdTokenLabel(auth: AccountAuthStatus | null | undefined): string {
  const state = auth?.idToken?.state;
  const labelMap: Record<string, string> = {
    parsed: t("formatters.token.parsed"),
    unknown: t("formatters.token.unknown"),
  };
  return state && labelMap[state] ? labelMap[state] : t("formatters.token.unknown");
}
