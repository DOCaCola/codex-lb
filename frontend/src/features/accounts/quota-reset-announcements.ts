import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";
import { z } from "zod";

import { useDashboardPreferencesStore } from "@/hooks/use-dashboard-preferences";
import { del, get, put } from "@/lib/api-client";

export const QUOTA_RESET_ANNOUNCEMENTS_QUERY_KEY = ["quota-reset-announcements"] as const;
export const QUOTA_RESET_FEEDS_QUERY_KEY = ["settings", "quota-reset-feeds"] as const;
export const ANNOUNCEMENT_COMMENT_MAX_LENGTH = 120;

/** The public trackers of reset announcements, in the order they are listed. */
export const FEED_PROVIDERS = ["tokenusage", "codexreset", "nextreset"] as const;
export type FeedProvider = (typeof FEED_PROVIDERS)[number];
/** The trackers' own names, never translated. */
export const FEED_LABELS: Record<FeedProvider, string> = {
  tokenusage: "TokenUsage",
  codexreset: "Codex Reset",
  nextreset: "NextReset",
};
export const FEED_SITES: Record<FeedProvider, string> = {
  tokenusage: "https://tokenusage.dev/resets",
  codexreset: "https://codex-reset.com",
  nextreset: "https://nextreset.org",
};

const ObservationSchema = z.object({
  accountId: z.string(),
  window: z.string(),
  windowMinutes: z.number().nullable(),
  observedAt: z.iso.datetime({ offset: true }),
});

const SourceSchema = z.object({
  provider: z.enum(FEED_PROVIDERS),
  /** sighting: a new reset post. announcement and confirmation: what the post says. detail: its deadline and text. */
  role: z.enum(["sighting", "announcement", "confirmation", "detail"]),
  postId: z.string(),
  postUrl: z.string(),
  postedAt: z.iso.datetime({ offset: true }),
  firstSeenAt: z.iso.datetime({ offset: true }),
  expectedAt: z.iso.datetime({ offset: true }).nullable(),
  expired: z.boolean(),
});

const AnnouncementSchema = z.object({
  id: z.string(),
  /** The announced time, an estimate: each account resets on its own around it. Null while no time is known. */
  resetsAt: z.iso.datetime({ offset: true }).nullable(),
  announcedAt: z.iso.datetime({ offset: true }),
  /** When the provider confirmed that the reset is rolling out. */
  confirmedAt: z.iso.datetime({ offset: true }).nullable(),
  /** The latest moment a surprise reset still counts towards the announcement. */
  openUntil: z.iso.datetime({ offset: true }),
  comment: z.string().nullable(),
  url: z.string().nullable(),
  state: z.enum(["upcoming", "confirmed", "rolling", "overdue", "closed"]),
  /** True once the operator saved the entry: trackers then leave its time, comment and link alone. */
  operatorEdited: z.boolean(),
  accountsTotal: z.number(),
  accountsReset: z.number(),
  observations: z.array(ObservationSchema),
  sources: z.array(SourceSchema),
});

const AnnouncementsResponseSchema = z.object({
  announcements: z.array(AnnouncementSchema),
});

const ResetEventSchema = z.object({
  id: z.string(),
  accountId: z.string(),
  window: z.string(),
  windowMinutes: z.number().nullable(),
  /** announced is a surprise reset that belongs to an announcement. */
  kind: z.enum(["scheduled", "unexpected", "redeemed", "announced"]),
  usedPercentBefore: z.number(),
  usedPercentAfter: z.number(),
  observedAt: z.iso.datetime({ offset: true }),
  announcementId: z.string().nullable(),
  comment: z.string().nullable(),
  url: z.string().nullable(),
});

const ResetEventsResponseSchema = z.object({ events: z.array(ResetEventSchema) });

const FeedSchema = z.object({
  provider: z.enum(FEED_PROVIDERS),
  enabled: z.boolean(),
  checkedAt: z.iso.datetime({ offset: true }).nullable(),
  succeededAt: z.iso.datetime({ offset: true }).nullable(),
  dataAt: z.iso.datetime({ offset: true }).nullable(),
  error: z.string().nullable(),
});

const FeedsResponseSchema = z.object({ feeds: z.array(FeedSchema) });

export type QuotaResetAnnouncement = z.infer<typeof AnnouncementSchema>;
export type QuotaResetAnnouncementSource = z.infer<typeof SourceSchema>;
export type QuotaResetAnnouncementInput = { resetsAt: string | null; comment: string | null; url: string | null };
export type QuotaResetEvent = z.infer<typeof ResetEventSchema>;
export type QuotaResetEventKind = QuotaResetEvent["kind"];
export type QuotaResetFeed = z.infer<typeof FeedSchema>;

/** The announcement the accounts are waiting for: the oldest one still open. The list is newest first. */
export function openAnnouncement(announcements: QuotaResetAnnouncement[] | undefined): QuotaResetAnnouncement | null {
  return announcements?.findLast((announcement) => announcement.state !== "closed") ?? null;
}

/** Whether a Codex account's reset has been observed for the announcement. */
export function hasAnnouncedReset(announcement: QuotaResetAnnouncement, accountId: string): boolean {
  return announcement.observations.some((observation) => observation.accountId === accountId);
}

/** The trackers that reported the announcement, in listing order. */
export function announcementFeeds(announcement: QuotaResetAnnouncement): FeedProvider[] {
  return FEED_PROVIDERS.filter((provider) => announcement.sources.some((source) => source.provider === provider));
}

/**
 * What an open announcement shows. upcoming: its time is ahead. open: it names no time. overdue: its time passed
 * without a reset. rolling: accounts have reset. confirmed: the provider confirmed the rollout.
 */
export type AnnouncementPhase = "upcoming" | "open" | "overdue" | "rolling" | "confirmed";

export function announcementPhase(announcement: QuotaResetAnnouncement, now: number): AnnouncementPhase {
  if (announcement.confirmedAt !== null) return "confirmed";
  if (announcement.observations.length > 0) return "rolling";
  if (announcement.resetsAt === null) return "open";
  return Date.parse(announcement.resetsAt) <= now ? "overdue" : "upcoming";
}

export function useQuotaResetAnnouncements() {
  const refreshSeconds = useDashboardPreferencesStore((state) => state.refreshSeconds);
  return useQuery({
    queryKey: QUOTA_RESET_ANNOUNCEMENTS_QUERY_KEY,
    queryFn: () => get("/api/quota-reset-announcements", AnnouncementsResponseSchema),
    select: (data) => data.announcements,
    refetchOnWindowFocus: "always",
    refetchInterval: (query) => openAnnouncement(query.state.data?.announcements) ? Math.min(refreshSeconds, 60) * 1_000 : 60_000,
  });
}

/** The resets detected on a Codex account, newest first. */
export function useQuotaResetEvents(accountId: string) {
  return useQuery({
    queryKey: ["quota-reset-events", accountId],
    queryFn: () => get(`/api/quota-reset-events?accountId=${encodeURIComponent(accountId)}`, ResetEventsResponseSchema),
    select: (data) => data.events,
    refetchOnWindowFocus: true,
    refetchInterval: 60_000,
  });
}

export function useQuotaResetFeeds() {
  return useQuery({
    queryKey: QUOTA_RESET_FEEDS_QUERY_KEY,
    queryFn: () => get("/api/settings/quota-reset-feeds", FeedsResponseSchema),
    select: (data) => data.feeds,
    refetchInterval: 30_000,
  });
}

export function useSetQuotaResetFeeds() {
  const { t } = useTranslation();
  const client = useQueryClient();
  return useMutation({
    mutationFn: async ({ providers, enabled }: { providers: readonly FeedProvider[]; enabled: boolean }) => {
      let result: z.infer<typeof FeedsResponseSchema> | null = null;
      for (const provider of providers) {
        result = await put(`/api/settings/quota-reset-feeds/${provider}`, FeedsResponseSchema, { body: { enabled } });
      }
      return result;
    },
    onSuccess: (data) => {
      if (data) client.setQueryData(QUOTA_RESET_FEEDS_QUERY_KEY, data);
    },
    onError: (error: Error) => {
      toast.error(error.message || t("settings.resetFeeds.saveFailed"));
    },
  });
}

function useAnnouncementMutation<T>(mutationFn: (input: T) => Promise<z.infer<typeof AnnouncementsResponseSchema>>, errorKey: string) {
  const { t } = useTranslation();
  const client = useQueryClient();
  return useMutation({
    mutationFn,
    onSuccess: (data) => {
      client.setQueryData(QUOTA_RESET_ANNOUNCEMENTS_QUERY_KEY, data);
      // The weekly pace (overview and projections) reads the announced time, and saving attributes observed resets.
      void client.invalidateQueries({ queryKey: ["dashboard", "overview"] });
      void client.invalidateQueries({ queryKey: ["dashboard", "projections"] });
      void client.invalidateQueries({ queryKey: ["quota-reset-events"] });
    },
    onError: (error: Error) => {
      toast.error(error.message || t(errorKey));
    },
  });
}

/** Create the current announcement, or edit it. */
export function useSaveQuotaResetAnnouncement() {
  return useAnnouncementMutation(
    (input: QuotaResetAnnouncementInput) =>
      put("/api/quota-reset-announcements/current", AnnouncementsResponseSchema, { body: input }),
    "dashboard.announcedReset.saveFailed",
  );
}

export function useRemoveQuotaResetAnnouncement() {
  return useAnnouncementMutation(
    () => del("/api/quota-reset-announcements/current", AnnouncementsResponseSchema),
    "dashboard.announcedReset.removeFailed",
  );
}

