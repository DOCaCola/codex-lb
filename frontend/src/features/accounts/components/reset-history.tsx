import { Clock, Megaphone, Ticket, Zap, type LucideIcon } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { ChartToggle } from "@/components/chart-toggle";
import { AnnouncedResetNote } from "@/features/accounts/components/announced-reset-note";
import { DetailCard } from "@/features/accounts/components/provider-detail";
import {
  useQuotaResetAnnouncements,
  type QuotaResetAnnouncement,
  type QuotaResetEvent,
  type QuotaResetEventKind,
} from "@/features/accounts/quota-reset-announcements";
import { groupResetEvents, isRoutineRefill, isWeeklyReset, type ResetHistoryRow } from "@/features/accounts/reset-events";
import { useDateDisplayFormatStore } from "@/hooks/use-date-format";
import { cn } from "@/lib/utils";
import { formatDateTimeInline, formatDuration, formatShortTime, formatWindowLabel } from "@/utils/formatters";

type Translate = ReturnType<typeof useTranslation>["t"];
type HistoryFilter = "main" | "all";

const KIND_ICONS: Record<QuotaResetEventKind, LucideIcon> = {
  announced: Megaphone,
  redeemed: Ticket,
  unexpected: Zap,
  scheduled: Clock,
};

const KIND_CHIP_CLASSES: Record<QuotaResetEventKind, string> = {
  announced: "bg-primary/10 text-primary",
  redeemed: "bg-violet-500/15 text-violet-700 dark:text-violet-300",
  unexpected: "bg-amber-500/15 text-amber-700 dark:text-amber-400",
  scheduled: "bg-muted text-muted-foreground",
};

export function ResetKindChip({ kind }: { kind: QuotaResetEventKind }) {
  const { t } = useTranslation();
  const Icon = KIND_ICONS[kind];
  return (
    <span className={cn("inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium", KIND_CHIP_CLASSES[kind])}>
      <Icon aria-hidden="true" className="size-3" />
      {t(`accounts.resets.kind.${kind}`)}
    </span>
  );
}

function limitLabel(event: QuotaResetEvent, t: Translate): string {
  return isWeeklyReset(event) ? t("common.quota.weekly") : formatWindowLabel(event.window, event.windowMinutes);
}

/** When the account's reset arrived relative to its announcement. */
function announcedTiming(row: ResetHistoryRow, announcement: QuotaResetAnnouncement, t: Translate): string {
  if (announcement.resetsAt === null) return t("accounts.resets.detail.untimed");
  const delay = Date.parse(row.observedAt) - Date.parse(announcement.resetsAt);
  return t(delay >= 0 ? "accounts.resets.detail.after" : "accounts.resets.detail.before", {
    duration: formatDuration(Math.abs(delay), "cooldown"),
  });
}

function RowDetails({ row, announcement }: { row: ResetHistoryRow; announcement: QuotaResetAnnouncement | undefined }) {
  const { t } = useTranslation();
  const dateDisplayFormat = useDateDisplayFormatStore((state) => state.dateDisplayFormat);
  if (row.kind === "announced") {
    const notes = announcement
      ? [
          announcedTiming(row, announcement, t),
          announcement.confirmedAt !== null
            ? t("accounts.resets.detail.confirmed", { time: formatShortTime(Date.parse(announcement.confirmedAt), dateDisplayFormat) })
            : null,
        ].filter((note) => note !== null)
      : [];
    return (
      <>
        {row.comment !== null || row.url !== null ? <AnnouncedResetNote announcement={row} /> : t("accounts.resets.detail.announced")}
        {notes.length > 0 ? <span className="block text-[11.5px] text-muted-foreground">{notes.join(" · ")}</span> : null}
      </>
    );
  }
  if (row.kind === "redeemed") return t("accounts.resets.detail.redeemed");
  if (row.kind === "unexpected") return t("accounts.resets.detail.unexpected");
  return isWeeklyReset(row.events[0])
    ? t("accounts.resets.detail.scheduledWeekly")
    : t("accounts.resets.detail.scheduledRefill", { limit: limitLabel(row.events[0], t) });
}

/** Every reset detected on a Codex account, with the reason it happened. */
export function ResetHistoryCard({ events }: { events: QuotaResetEvent[] }) {
  const { t } = useTranslation();
  const dateDisplayFormat = useDateDisplayFormatStore((state) => state.dateDisplayFormat);
  const { data: announcements } = useQuotaResetAnnouncements();
  const [filter, setFilter] = useState<HistoryFilter>("main");
  const rows = groupResetEvents(filter === "all" ? events : events.filter((event) => !isRoutineRefill(event)));
  return (
    <DetailCard
      title={t("accounts.resets.title")}
      data-testid="reset-history"
      action={
        <ChartToggle
          label={t("accounts.resets.filter.label")}
          value={filter}
          onChange={setFilter}
          options={[
            { value: "main", label: t("accounts.resets.filter.main") },
            { value: "all", label: t("accounts.resets.filter.all") },
          ]}
        />
      }
    >
      {rows.length === 0 ? (
        <p className="text-xs text-muted-foreground">{t("accounts.resets.empty")}</p>
      ) : (
        <div className="-mx-4 overflow-x-auto">
          <table className="w-full min-w-[34rem] border-collapse text-xs">
            <thead>
              <tr className="text-left text-[11px] font-semibold tracking-wide text-muted-foreground uppercase">
                <th className="px-4 py-1.5 font-semibold">{t("accounts.resets.column.time")}</th>
                <th className="px-2 py-1.5 font-semibold">{t("accounts.resets.column.limit")}</th>
                <th className="px-2 py-1.5 font-semibold">{t("accounts.resets.column.kind")}</th>
                <th className="px-2 py-1.5 font-semibold">{t("accounts.resets.column.used")}</th>
                <th className="px-4 py-1.5 font-semibold">{t("accounts.resets.column.details")}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.key} className="border-t border-border/60 align-top" data-testid="reset-history-row" data-kind={row.kind}>
                  <td className="px-4 py-2 whitespace-nowrap tabular-nums">{formatDateTimeInline(row.observedAt, dateDisplayFormat)}</td>
                  <td className="px-2 py-2 whitespace-nowrap">{row.events.map((event) => limitLabel(event, t)).join(" + ")}</td>
                  <td className="px-2 py-2">
                    <ResetKindChip kind={row.kind} />
                  </td>
                  <td className="px-2 py-2 whitespace-nowrap tabular-nums">
                    {Math.round(row.events[0].usedPercentBefore)}% → {Math.round(row.events[0].usedPercentAfter)}%
                  </td>
                  <td className="px-4 py-2">
                    <RowDetails row={row} announcement={announcements?.find((entry) => entry.id === row.announcementId)} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </DetailCard>
  );
}
