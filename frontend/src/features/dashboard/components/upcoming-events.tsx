import { Check, Megaphone, Pencil } from "lucide-react";
import { Fragment, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";

import { ProviderLogo } from "@/components/brand/provider-account-name";
import { ChartToggle } from "@/components/chart-toggle";
import { Button } from "@/components/ui/button";
import type { AccountSubscriptionEnd } from "@/features/accounts/account-subscriptions";
import { AnnouncedResetNote } from "@/features/accounts/components/announced-reset-note";
import {
  accountHref,
  PROVIDER_LABELS,
  toneDotClass,
  type ProviderSummary,
  type SummaryTone,
} from "@/features/accounts/provider-summary";
import {
  announcementFeeds,
  announcementPhase,
  FEED_LABELS,
  type AnnouncementPhase,
  type QuotaResetAnnouncement,
} from "@/features/accounts/quota-reset-announcements";
import { FAMILY_LABELS } from "@/features/antigravity/display-values";
import { usePermission } from "@/features/auth/hooks/use-auth";
import { AnnouncedResetDialog } from "@/features/dashboard/components/announced-reset-dialog";
import { SectionHeader } from "@/features/dashboard/components/section-header";
import {
  buildUpcomingEvents,
  isEstimate,
  UPCOMING_HORIZON_MS,
  type UpcomingEvent,
  type UpcomingKind,
  type UpcomingPool,
} from "@/features/dashboard/upcoming-events";
import { formatUnitAmount } from "@/features/dashboard/utils";
import { UPCOMING_HORIZONS, useDashboardPreferencesStore } from "@/hooks/use-dashboard-preferences";
import { useDateDisplayFormatStore } from "@/hooks/use-date-format";
import { usePrivacyStore } from "@/hooks/use-privacy";
import { cn } from "@/lib/utils";
import {
  formatDateTimeInline,
  formatDuration,
  formatQuotaResetLabel,
  formatShortTime,
  formatWeekdayDate,
  formatWeekdayTime,
} from "@/utils/formatters";

/** Rows shown before "Show all". */
const COLLAPSED_ROWS = 8;
/** Account names a row lists before "+N more". */
const NAMED_ACCOUNTS = 3;
const DAY_MS = 86_400_000;

/**
 * Rows under one heading: a day, or "Announced" for a reset announced without a time. The 24h horizon has a single
 * group without a heading.
 */
type RowGroup = { day: number | "announced" | null; events: UpcomingEvent[] };

/** The dot of a row. An announced reset has a chip in its place. */
const KIND_TONE: Record<Exclude<UpcomingKind, "announcedReset">, SummaryTone> = {
  back: "ok",
  reset: "ok",
  automaticReset: "ok",
  refill: "ok",
  runsDry: "bad",
  lapse: "warn",
  subscriptionEnd: "warn",
};

function formatShare(percent: number): string {
  const rounded = Math.round(percent);
  return rounded < 1 ? "<1%" : `${rounded}%`;
}

function startOfDay(epochMs: number): number {
  const date = new Date(epochMs);
  date.setHours(0, 0, 0, 0);
  return date.getTime();
}

function AccountNames({ accounts }: { accounts: ProviderSummary[] }) {
  const { t } = useTranslation();
  const blurred = usePrivacyStore((s) => s.blurred);
  const named = accounts.slice(0, NAMED_ACCOUNTS);
  return (
    <>
      {named.map((summary, index) => (
        <Fragment key={summary.kind + ":" + summary.id}>
          {index > 0 ? ", " : null}
          <Link
            to={accountHref(summary.id)}
            title={t("dashboard.accounts.open", { name: summary.name })}
            className={cn("font-medium hover:underline", summary.blurName && blurred && "privacy-blur")}
          >
            {summary.name}
          </Link>
        </Fragment>
      ))}
      {accounts.length > named.length ? " " + t("dashboard.upcoming.moreAccounts", { count: accounts.length - named.length }) : null}
    </>
  );
}

function predicate(event: UpcomingEvent, t: ReturnType<typeof useTranslation>["t"]): string {
  switch (event.kind) {
    case "back":
      return event.window ? t("dashboard.upcoming.event.backWindow", { window: event.window }) : t("dashboard.upcoming.event.back");
    case "reset":
      return event.window ? t("dashboard.upcoming.event.resetWindow", { window: event.window }) : t("dashboard.upcoming.event.reset");
    case "refill":
      return t("dashboard.upcoming.event.refill", { window: event.window, percent: formatShare(event.percentLeft ?? 0) });
    case "automaticReset":
      return t("dashboard.upcoming.event.automaticReset");
    case "runsDry":
      return t("dashboard.upcoming.event.runsDry");
    case "lapse":
      return t("dashboard.upcoming.event.lapse");
    case "subscriptionEnd":
      return t("dashboard.upcoming.event.subscriptionEnd");
    case "announcedReset":
      return t("dashboard.upcoming.event.announcedReset");
  }
}

/** What an announced reset row says in each phase. */
function announcedPredicate(
  announcement: QuotaResetAnnouncement,
  phase: AnnouncementPhase,
  firstObserved: string | null,
  t: ReturnType<typeof useTranslation>["t"],
): string {
  const progress = { reset: announcement.accountsReset, total: announcement.accountsTotal };
  switch (phase) {
    case "confirmed":
      return t("dashboard.upcoming.event.announcedConfirmed", progress);
    case "rolling":
      return t("dashboard.upcoming.event.announcedRolling", { ...progress, time: firstObserved });
    case "open":
      // A tracker that only sighted the post knows its link and nothing else.
      return announcement.comment === null &&
        announcement.sources.length > 0 &&
        announcement.sources.every((source) => source.role === "sighting")
        ? t("dashboard.upcoming.event.announcedSighted")
        : t("dashboard.upcoming.event.announcedOpen");
    case "overdue":
      return t("dashboard.upcoming.event.announcedOverdue");
    case "upcoming":
      return t("dashboard.upcoming.event.announcedReset");
  }
}

/** Quota the recent burn leaves unused before a reset replaces it. */
function UnusedBefore({ unused }: { unused: UpcomingEvent["unused"] }) {
  const { t } = useTranslation();
  if (unused === null || unused.value <= 0) return null;
  return (
    <span className="block text-amber-700 dark:text-amber-400">
      {t("dashboard.upcoming.impact.unusedBefore", { amount: formatUnitAmount(unused.value, unused.unit) })}
    </span>
  );
}

/** The right column of an announced reset row: what returns, and what the phase leaves open. */
function AnnouncedImpact({ event, announcement, phase }: { event: UpcomingEvent; announcement: QuotaResetAnnouncement; phase: AnnouncementPhase }) {
  const { t } = useTranslation();
  const dateDisplayFormat = useDateDisplayFormatStore((s) => s.dateDisplayFormat);
  const amount = event.amount ? formatUnitAmount(event.amount.value, event.amount.unit) : null;
  const underway = phase === "rolling" || phase === "confirmed";
  const status =
    phase === "open"
      ? t("dashboard.upcoming.impact.timeOpen")
      : phase === "overdue"
        ? t("dashboard.upcoming.impact.notConfirmed")
        : amount === null
          ? null
          : underway
            ? t("dashboard.upcoming.impact.stillToCome")
            : event.poolPercent === null
              ? null
              : t("dashboard.upcoming.impact.poolShare", { percent: formatShare(event.poolPercent) });
  return (
    <span className="text-right text-xs tabular-nums">
      {amount !== null ? <span className="block font-medium">{t("dashboard.upcoming.impact.gain", { amount })}</span> : null}
      {status ? <span className="block text-muted-foreground">{status}</span> : null}
      <UnusedBefore unused={event.unused} />
      {phase === "confirmed" ? (
        <span className="block text-muted-foreground" title={formatDateTimeInline(announcement.openUntil, dateDisplayFormat)}>
          {t("dashboard.upcoming.impact.openUntil", { time: formatWeekdayTime(Date.parse(announcement.openUntil), dateDisplayFormat) })}
        </span>
      ) : null}
    </span>
  );
}

function Impact({ event }: { event: UpcomingEvent }) {
  const { t } = useTranslation();
  const amount = event.amount ? formatUnitAmount(event.amount.value, event.amount.unit) : null;
  const [primary, secondary] =
    event.kind === "refill"
      ? [t("dashboard.upcoming.impact.refill", { percent: formatShare(event.percentLeft ?? 0) }), null]
      : amount === null
        ? [null, null]
        : event.kind === "subscriptionEnd"
          ? [t("dashboard.upcoming.impact.loss", { amount }), t("dashboard.upcoming.impact.perWeek")]
          : event.kind === "lapse"
            ? [`~${amount}`, t("dashboard.upcoming.impact.unspent")]
            : [
                t("dashboard.upcoming.impact.gain", { amount }),
                event.poolPercent === null ? null : t("dashboard.upcoming.impact.poolShare", { percent: formatShare(event.poolPercent) }),
              ];
  if (primary === null) return <span />;
  return (
    <span className="text-right text-xs tabular-nums">
      <span className="block font-medium">{primary}</span>
      {secondary ? <span className="block text-muted-foreground">{secondary}</span> : null}
      <UnusedBefore unused={event.unused} />
    </span>
  );
}

function AnnouncedRow({
  event,
  announcement,
  now,
  onEdit,
}: {
  event: UpcomingEvent;
  announcement: QuotaResetAnnouncement;
  now: number;
  onEdit: (() => void) | null;
}) {
  const { t } = useTranslation();
  const dateDisplayFormat = useDateDisplayFormatStore((s) => s.dateDisplayFormat);
  const iso = new Date(event.at).toISOString();
  const phase = announcementPhase(announcement, now);
  const untimed = announcement.resetsAt === null && phase !== "confirmed";
  const observed = announcement.observations.map((observation) => Date.parse(observation.observedAt));
  const firstObserved = observed.length > 0 ? formatShortTime(Math.min(...observed), dateDisplayFormat) : null;
  const ago = formatDuration(now - event.at, "cooldown");
  const relative: Record<AnnouncementPhase, string> = {
    upcoming: formatQuotaResetLabel(iso, now),
    open: t("dashboard.announcedReset.postAgo", { duration: ago }),
    overdue: t("dashboard.announcedReset.ago", { duration: ago }),
    rolling: t("dashboard.announcedReset.rollingOut"),
    confirmed: t("dashboard.announcedReset.confirmed"),
  };
  const feeds = announcementFeeds(announcement);
  const hasNote = announcement.comment !== null || announcement.url !== null;
  const Chip = phase === "confirmed" ? Check : Megaphone;
  return (
    <li
      className="grid grid-cols-[4.75rem_minmax(0,1fr)_auto] items-center gap-3 bg-primary/5 px-4 py-2"
      data-testid="upcoming-event"
      data-announced={phase}
    >
      <span
        className="tabular-nums"
        title={
          untimed
            ? t("dashboard.announcedReset.postedAt", { time: formatDateTimeInline(announcement.announcedAt, dateDisplayFormat) })
            : formatDateTimeInline(iso, dateDisplayFormat)
        }
      >
        {untimed ? (
          <span className="block text-sm font-medium text-primary">{t("dashboard.announcedReset.timeOpen")}</span>
        ) : (
          <span className="block text-sm font-medium">
            {isEstimate(event, now) ? <span title={t("dashboard.upcoming.announcedEstimate")}>~</span> : null}
            {formatShortTime(event.at, dateDisplayFormat)}
          </span>
        )}
        <span className={cn("block text-[11px]", phase === "overdue" ? "text-amber-700 dark:text-amber-400" : "text-muted-foreground")}>
          {relative[phase]}
        </span>
      </span>
      <span className="flex min-w-0 items-center gap-2 text-sm">
        <span
          className={cn(
            "inline-flex shrink-0 items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium",
            phase === "overdue"
              ? "bg-amber-500/15 text-amber-700 dark:text-amber-400"
              : phase === "confirmed"
                ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-400"
                : "bg-primary/10 text-primary",
          )}
        >
          <Chip aria-hidden="true" className="size-3" />
          {t(phase === "confirmed" ? "dashboard.announcedReset.confirmedChip" : "dashboard.announcedReset.chip")}
        </span>
        <ProviderLogo provider="codex" />
        <span className="min-w-0">
          <span className="font-medium">{t("dashboard.announcedReset.allAccounts")}</span>{" "}
          <span className="text-muted-foreground">{announcedPredicate(announcement, phase, firstObserved, t)}</span>
          <span className="block truncate text-xs text-muted-foreground">
            <AnnouncedResetNote announcement={announcement} />
            {feeds.length > 0 ? (
              <span data-testid="announced-reset-feeds">
                {hasNote ? " · " : null}
                {t("dashboard.announcedReset.via", { providers: feeds.map((provider) => FEED_LABELS[provider]).join(", ") })}
              </span>
            ) : null}
          </span>
        </span>
      </span>
      <span className="flex items-center gap-2">
        <AnnouncedImpact event={event} announcement={announcement} phase={phase} />
        {onEdit ? (
          <Button
            type="button"
            size="icon-xs"
            variant="ghost"
            className="text-muted-foreground"
            aria-label={t("dashboard.announcedReset.edit")}
            title={t("dashboard.announcedReset.edit")}
            onClick={onEdit}
          >
            <Pencil className="h-3 w-3" />
          </Button>
        ) : null}
      </span>
    </li>
  );
}

function EventRow({ event, now, onEditAnnouncement }: { event: UpcomingEvent; now: number; onEditAnnouncement: (() => void) | null }) {
  const { t } = useTranslation();
  const dateDisplayFormat = useDateDisplayFormatStore((s) => s.dateDisplayFormat);
  if (event.kind === "announcedReset") {
    return event.announcement ? (
      <AnnouncedRow event={event} announcement={event.announcement} now={now} onEdit={onEditAnnouncement} />
    ) : null;
  }
  const estimate = isEstimate(event, now);
  const iso = new Date(event.at).toISOString();
  const pool = PROVIDER_LABELS[event.provider] + (event.family ? ` · ${FAMILY_LABELS[event.family]}` : "");
  return (
    <li className="grid grid-cols-[4.75rem_minmax(0,1fr)_auto] items-center gap-3 px-4 py-2" data-testid="upcoming-event">
      <span className="tabular-nums" title={formatDateTimeInline(iso, dateDisplayFormat)}>
        <span className="block text-sm font-medium">
          {estimate ? <span title={t("dashboard.upcoming.estimate")}>~</span> : null}
          {formatShortTime(event.at, dateDisplayFormat)}
        </span>
        <span className="block text-[11px] text-muted-foreground">
          {formatQuotaResetLabel(iso, now, event.kind === "subscriptionEnd" ? "expiry" : "cooldown")}
        </span>
      </span>
      <span className="flex min-w-0 items-center gap-2 text-sm">
        <span aria-hidden="true" className={cn("size-2 shrink-0 rounded-full", toneDotClass(KIND_TONE[event.kind]))} />
        <ProviderLogo provider={event.provider} />
        <span className="min-w-0">
          {event.accounts.length > 0 ? (
            <AccountNames accounts={event.accounts} />
          ) : (
            <span className="font-medium">{t("dashboard.upcoming.pool", { pool })}</span>
          )}{" "}
          <span className="text-muted-foreground">{predicate(event, t)}</span>
        </span>
      </span>
      <Impact event={event} />
    </li>
  );
}

export type UpcomingEventsSectionProps = {
  summaries: ProviderSummary[];
  subscriptionEnds: AccountSubscriptionEnd[] | undefined;
  /** The announced Codex reset still waiting for accounts. */
  announcement: QuotaResetAnnouncement | null;
  pools: UpcomingPool[];
};

/** "Coming up": the next moments that change Codex, Claude or Antigravity capacity. */
export function UpcomingEventsSection({ summaries, subscriptionEnds, announcement, pools }: UpcomingEventsSectionProps) {
  const { t } = useTranslation();
  const dateDisplayFormat = useDateDisplayFormatStore((s) => s.dateDisplayFormat);
  const horizon = useDashboardPreferencesStore((s) => s.upcomingHorizon);
  const setHorizon = useDashboardPreferencesStore((s) => s.setUpcomingHorizon);
  const canAnnounce = usePermission("ops:write");
  const [announcing, setAnnouncing] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 60_000);
    return () => clearInterval(timer);
  }, []);
  const events = useMemo(
    () => buildUpcomingEvents({ summaries, subscriptionEnds, announcement, pools, now, horizonMs: UPCOMING_HORIZON_MS[horizon] }),
    [summaries, subscriptionEnds, announcement, pools, now, horizon],
  );
  const visible = expanded ? events : events.slice(0, COLLAPSED_ROWS);
  const groups: RowGroup[] =
    horizon === "7d"
      ? visible.reduce<RowGroup[]>((groups, event) => {
          // A reset announced without a time belongs to no day until it is confirmed.
          const untimed = event.announcement !== null && event.announcement.resetsAt === null && event.announcement.confirmedAt === null;
          const day = untimed ? "announced" : startOfDay(event.at);
          const last = groups.at(-1);
          if (last?.day === day) last.events.push(event);
          else groups.push({ day, events: [event] });
          return groups;
        }, [])
      : [{ day: null, events: visible }];
  const today = startOfDay(now);
  const groupLabel = (day: number | "announced") => {
    if (day === "announced") return t("dashboard.upcoming.announcedGroup");
    const offset = Math.round((day - today) / DAY_MS);
    if (offset === 0) return t("dashboard.upcoming.today");
    if (offset === 1) return t("dashboard.upcoming.tomorrow");
    return formatWeekdayDate(day, dateDisplayFormat);
  };

  return (
    <section className="flex flex-col gap-2.5" data-testid="upcoming-section">
      <SectionHeader
        title={t("dashboard.upcoming.title")}
        hint={events.length > 0 ? t(`dashboard.upcoming.hint.${horizon}`, { count: events.length }) : undefined}
      >
        {canAnnounce ? (
          <Button type="button" size="sm" variant="outline" className="h-7 gap-1.5 text-xs" onClick={() => setAnnouncing(true)}>
            <Megaphone aria-hidden="true" className="size-3.5" />
            {t(announcement ? "dashboard.announcedReset.edit" : "dashboard.announcedReset.announce")}
          </Button>
        ) : null}
        <ChartToggle
          label={t("dashboard.upcoming.horizon")}
          value={horizon}
          onChange={setHorizon}
          options={UPCOMING_HORIZONS.map((value) => ({ value, label: value }))}
        />
      </SectionHeader>
      <div className="rounded-xl border bg-card py-1">
        {events.length === 0 ? (
          <p className="px-4 py-2.5 text-sm text-muted-foreground">{t(`dashboard.upcoming.empty.${horizon}`)}</p>
        ) : (
          groups.map((group) => (
            <Fragment key={group.day ?? "all"}>
              {group.day !== null ? (
                <h3 className="px-4 pt-2.5 pb-1 text-[11px] font-semibold tracking-wide text-muted-foreground uppercase">
                  {groupLabel(group.day)}
                </h3>
              ) : null}
              <ol className="divide-y divide-border/60">
                {group.events.map((event) => (
                  <EventRow
                    key={`${event.kind}:${event.provider}:${event.family}:${event.window}:${event.at}`}
                    event={event}
                    now={now}
                    onEditAnnouncement={canAnnounce ? () => setAnnouncing(true) : null}
                  />
                ))}
              </ol>
            </Fragment>
          ))
        )}
        {events.length > COLLAPSED_ROWS ? (
          <button
            type="button"
            onClick={() => setExpanded((value) => !value)}
            className="mx-4 my-1.5 text-xs font-medium text-muted-foreground hover:text-foreground"
          >
            {expanded ? t("dashboard.upcoming.showLess") : t("dashboard.upcoming.showAll", { count: events.length })}
          </button>
        ) : null}
      </div>
      {announcing ? <AnnouncedResetDialog announcement={announcement} onClose={() => setAnnouncing(false)} /> : null}
    </section>
  );
}
