import type { QuotaResetEvent, QuotaResetEventKind } from "@/features/accounts/quota-reset-announcements";

/** Chart colour of each kind of reset. */
export const RESET_KIND_COLORS: Record<QuotaResetEventKind, string> = {
  announced: "var(--primary)",
  redeemed: "#8b5cf6",
  unexpected: "#d97706",
  scheduled: "var(--muted-foreground)",
};

export function isWeeklyReset(event: QuotaResetEvent): boolean {
  return event.windowMinutes === 10_080;
}
