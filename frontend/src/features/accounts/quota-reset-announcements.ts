import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";
import { z } from "zod";

import { del, get, put } from "@/lib/api-client";

export const QUOTA_RESET_ANNOUNCEMENTS_QUERY_KEY = ["quota-reset-announcements"] as const;
export const ANNOUNCEMENT_COMMENT_MAX_LENGTH = 120;
const WEEK_MINUTES = 10_080;

const ObservationSchema = z.object({
  accountId: z.string(),
  window: z.string(),
  windowMinutes: z.number().nullable(),
  observedAt: z.iso.datetime({ offset: true }),
});

const AnnouncementSchema = z.object({
  id: z.string(),
  /** The announced time. It is an estimate: each account resets on its own around it. */
  resetsAt: z.iso.datetime({ offset: true }),
  comment: z.string().nullable(),
  url: z.string().nullable(),
  state: z.enum(["upcoming", "rolling", "overdue", "closed"]),
  accountsTotal: z.number(),
  accountsReset: z.number(),
  observations: z.array(ObservationSchema),
});

const AnnouncementsResponseSchema = z.object({
  announcements: z.array(AnnouncementSchema),
});

export type QuotaResetAnnouncement = z.infer<typeof AnnouncementSchema>;
export type QuotaResetAnnouncementInput = { resetsAt: string; comment: string | null; url: string | null };

/** A reset observed on one account and attributed to an announcement. */
export type AnnouncedResetMarker = { announcement: QuotaResetAnnouncement; observedAt: string };

/** The announcement still waiting for resets. */
export function openAnnouncement(announcements: QuotaResetAnnouncement[] | undefined): QuotaResetAnnouncement | null {
  return announcements?.find((announcement) => announcement.state !== "closed") ?? null;
}

/** Whether a Codex account's reset has been observed for the announcement. */
export function hasAnnouncedReset(announcement: QuotaResetAnnouncement, accountId: string): boolean {
  return announcement.observations.some((observation) => observation.accountId === accountId);
}

/** The announced resets observed on an account, at the time its weekly limit reset when that was seen. */
export function announcedResetMarkers(
  announcements: QuotaResetAnnouncement[] | undefined,
  accountId: string,
): AnnouncedResetMarker[] {
  return (announcements ?? []).flatMap((announcement) => {
    const own = announcement.observations.filter((observation) => observation.accountId === accountId);
    const observation = own.find((entry) => (entry.windowMinutes ?? 0) >= WEEK_MINUTES) ?? own[0];
    return observation ? [{ announcement, observedAt: observation.observedAt }] : [];
  });
}

export function useQuotaResetAnnouncements() {
  return useQuery({
    queryKey: QUOTA_RESET_ANNOUNCEMENTS_QUERY_KEY,
    queryFn: () => get("/api/quota-reset-announcements", AnnouncementsResponseSchema),
    select: (data) => data.announcements,
    refetchInterval: 60_000,
  });
}

function useAnnouncementMutation<T>(mutationFn: (input: T) => Promise<z.infer<typeof AnnouncementsResponseSchema>>, errorKey: string) {
  const { t } = useTranslation();
  const client = useQueryClient();
  return useMutation({
    mutationFn,
    onSuccess: (data) => {
      client.setQueryData(QUOTA_RESET_ANNOUNCEMENTS_QUERY_KEY, data);
      // The weekly pace (overview and projections) reads the announced time.
      void client.invalidateQueries({ queryKey: ["dashboard", "overview"] });
      void client.invalidateQueries({ queryKey: ["dashboard", "projections"] });
    },
    onError: (error: Error) => {
      toast.error(error.message || t(errorKey));
    },
  });
}

/** Create the open announcement, or edit it. */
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
