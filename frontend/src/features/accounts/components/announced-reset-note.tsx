import { ExternalLink } from "lucide-react";

import type { QuotaResetAnnouncement } from "@/features/accounts/quota-reset-announcements";

/** The comment and link of an announced reset, inline. Renders nothing when the announcement has neither. */
export function AnnouncedResetNote({ announcement }: { announcement: Pick<QuotaResetAnnouncement, "comment" | "url"> }) {
  if (announcement.comment === null && announcement.url === null) return null;
  return (
    <span data-testid="announced-reset-note">
      {announcement.comment}
      {announcement.comment !== null && announcement.url !== null ? " · " : null}
      {announcement.url !== null ? (
        <a
          href={announcement.url}
          target="_blank"
          rel="noreferrer"
          className="inline-flex items-center gap-1 hover:text-foreground hover:underline"
        >
          {new URL(announcement.url).hostname}
          <ExternalLink aria-hidden="true" className="size-3" />
        </a>
      ) : null}
    </span>
  );
}
