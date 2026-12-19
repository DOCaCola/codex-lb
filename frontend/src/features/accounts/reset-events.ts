import type { QuotaResetEvent, QuotaResetEventKind } from "@/features/accounts/quota-reset-announcements";

/** Resets of several limits at most this far apart come from one usage snapshot. */
const SAME_SNAPSHOT_MS = 60_000;

/** Chart colour of each kind of reset. */
export const RESET_KIND_COLORS: Record<QuotaResetEventKind, string> = {
  announced: "var(--primary)",
  redeemed: "#8b5cf6",
  unexpected: "#d97706",
  scheduled: "var(--muted-foreground)",
};

/** One reset as the account saw it: the limits that reset together, the weekly one first. */
export type ResetHistoryRow = {
  key: string;
  kind: QuotaResetEventKind;
  observedAt: string;
  events: QuotaResetEvent[];
  announcementId: string | null;
  comment: string | null;
  url: string | null;
};

export function isWeeklyReset(event: QuotaResetEvent): boolean {
  return event.window === "secondary";
}

/** A 5h limit refilling on schedule, which happens several times a day. */
export function isRoutineRefill(event: QuotaResetEvent): boolean {
  return event.kind === "scheduled" && event.window === "primary";
}

/** The resets, newest first, with the limits of one snapshot that reset for the same reason in one row. */
export function groupResetEvents(events: QuotaResetEvent[]): ResetHistoryRow[] {
  const rows: ResetHistoryRow[] = [];
  for (const event of [...events].sort((a, b) => Date.parse(b.observedAt) - Date.parse(a.observedAt))) {
    const row = rows.find(
      (candidate) =>
        candidate.kind === event.kind &&
        candidate.announcementId === event.announcementId &&
        Math.abs(Date.parse(candidate.observedAt) - Date.parse(event.observedAt)) <= SAME_SNAPSHOT_MS &&
        candidate.events.every((other) => other.window !== event.window),
    );
    if (row === undefined) {
      rows.push({
        key: event.id,
        kind: event.kind,
        observedAt: event.observedAt,
        events: [event],
        announcementId: event.announcementId,
        comment: event.comment,
        url: event.url,
      });
    } else if (isWeeklyReset(event)) {
      row.events.unshift(event);
    } else {
      row.events.push(event);
    }
  }
  return rows;
}
