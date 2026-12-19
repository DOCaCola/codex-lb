import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { browserTimeZone, fromLocalDateTimeInput, toLocalDateTimeInput } from "@/features/accounts/account-subscriptions";
import {
  ANNOUNCEMENT_COMMENT_MAX_LENGTH,
  FEED_LABELS,
  FEED_PROVIDERS,
  useRemoveQuotaResetAnnouncement,
  useSaveQuotaResetAnnouncement,
  type QuotaResetAnnouncement,
  type QuotaResetAnnouncementSource,
} from "@/features/accounts/quota-reset-announcements";
import { useDateDisplayFormatStore } from "@/hooks/use-date-format";
import { cn } from "@/lib/utils";
import { formatDateTimeInline, formatWeekdayTime } from "@/utils/formatters";

/** What each tracker last reported about the announcement. */
function AnnouncementSources({ sources }: { sources: QuotaResetAnnouncementSource[] }) {
  const { t } = useTranslation();
  const dateDisplayFormat = useDateDisplayFormatStore((s) => s.dateDisplayFormat);
  const reported = (source: QuotaResetAnnouncementSource): string => {
    if (source.expired) return t("dashboard.announcedReset.source.expired");
    if (source.role === "sighting") return t("dashboard.announcedReset.source.sighting");
    if (source.role === "confirmation") return t("dashboard.announcedReset.source.confirmation");
    return source.expectedAt
      ? t("dashboard.announcedReset.source.deadline", { time: formatWeekdayTime(Date.parse(source.expectedAt), dateDisplayFormat) })
      : t("dashboard.announcedReset.source.untimed");
  };
  return (
    <div className="space-y-1.5">
      <div className="flex items-baseline justify-between">
        <span className="text-sm font-medium">{t("dashboard.announcedReset.sources")}</span>
        <span className="text-[11px] text-muted-foreground">{t("dashboard.announcedReset.sourcesHint")}</span>
      </div>
      <ul className="divide-y divide-border/60 rounded-md border text-xs" data-testid="announced-reset-sources">
        {FEED_PROVIDERS.map((provider) => {
          const latest = sources.findLast((source) => source.provider === provider);
          return (
            <li
              key={provider}
              className={cn("grid grid-cols-[6rem_7.5rem_minmax(0,1fr)] gap-2 px-2.5 py-1.5", !latest && "text-muted-foreground")}
            >
              <span className="font-medium">{FEED_LABELS[provider]}</span>
              <span className="tabular-nums" title={latest ? formatDateTimeInline(latest.firstSeenAt, dateDisplayFormat) : undefined}>
                {latest ? formatWeekdayTime(Date.parse(latest.firstSeenAt), dateDisplayFormat) : "–"}
              </span>
              <span className="truncate">{latest ? reported(latest) : t("dashboard.announcedReset.source.none")}</span>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

/** Announces a reset of every Codex account, or edits or removes the open announcement. */
export function AnnouncedResetDialog({
  announcement,
  onClose,
}: {
  announcement: QuotaResetAnnouncement | null;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const save = useSaveQuotaResetAnnouncement();
  const remove = useRemoveQuotaResetAnnouncement();
  const savedTime = announcement?.resetsAt ? toLocalDateTimeInput(announcement.resetsAt) : "";
  const [time, setTime] = useState(savedTime);
  const [untimed, setUntimed] = useState(announcement !== null && announcement.resetsAt === null);
  const [comment, setComment] = useState(announcement?.comment ?? "");
  const [url, setUrl] = useState(announcement?.url ?? "");
  const busy = save.isPending || remove.isPending;
  const timeZone = browserTimeZone();
  const tracked = announcement !== null && announcement.sources.length > 0;

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    try {
      await save.mutateAsync({
        // An unchanged time keeps its saved instant, so a passed announcement can still be annotated.
        resetsAt: untimed ? null : announcement && time === savedTime ? announcement.resetsAt : fromLocalDateTimeInput(time),
        comment: comment.trim() || null,
        url: url.trim() || null,
      });
    } catch {
      return; // Stay open; the mutation reports the error.
    }
    onClose();
  };

  const discard = async () => {
    try {
      await remove.mutateAsync(undefined);
    } catch {
      return;
    }
    onClose();
  };

  return (
    <Dialog open onOpenChange={(open) => !open && !busy && onClose()}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>{t("dashboard.announcedReset.title")}</DialogTitle>
          <DialogDescription>{t("dashboard.announcedReset.description")}</DialogDescription>
        </DialogHeader>
        <form className="space-y-4" onSubmit={(event) => void submit(event)}>
          <div className="space-y-1.5">
            <Label htmlFor="announced-reset-time">{t("dashboard.announcedReset.time")}</Label>
            <Input
              id="announced-reset-time"
              type="datetime-local"
              required={!untimed}
              value={untimed ? "" : time}
              disabled={busy || untimed}
              onChange={(event) => setTime(event.target.value)}
            />
            <div className="flex items-center gap-2">
              <Checkbox
                id="announced-reset-untimed"
                checked={untimed}
                disabled={busy}
                onCheckedChange={(checked) => setUntimed(checked === true)}
              />
              <Label htmlFor="announced-reset-untimed" className="text-xs font-normal">
                {t("dashboard.announcedReset.untimed")}
              </Label>
            </div>
            <p className="text-[11px] text-muted-foreground">{t("dashboard.announcedReset.zoneHint", { zone: timeZone })}</p>
          </div>
          <div className="space-y-1.5">
            <div className="flex items-baseline justify-between">
              <Label htmlFor="announced-reset-comment">{t("dashboard.announcedReset.comment")}</Label>
              <span className="text-[11px] text-muted-foreground tabular-nums">
                {comment.length} / {ANNOUNCEMENT_COMMENT_MAX_LENGTH}
              </span>
            </div>
            <Input
              id="announced-reset-comment"
              maxLength={ANNOUNCEMENT_COMMENT_MAX_LENGTH}
              autoComplete="off"
              placeholder={tracked ? t("dashboard.announcedReset.commentPending") : undefined}
              value={comment}
              disabled={busy}
              onChange={(event) => setComment(event.target.value)}
            />
          </div>
          <div className="space-y-1.5">
            <div className="flex items-baseline justify-between">
              <Label htmlFor="announced-reset-link">{t("dashboard.announcedReset.link")}</Label>
              <span className="text-[11px] text-muted-foreground">{t("dashboard.announcedReset.optional")}</span>
            </div>
            <Input
              id="announced-reset-link"
              type="url"
              pattern="https?://.+"
              autoComplete="off"
              placeholder="https://"
              value={url}
              disabled={busy}
              onChange={(event) => setUrl(event.target.value)}
            />
          </div>
          {tracked ? <AnnouncementSources sources={announcement.sources} /> : null}
          <DialogFooter>
            {announcement ? (
              <Button type="button" variant="destructive" className="sm:mr-auto" disabled={busy} onClick={() => void discard()}>
                {t("common.actions.remove")}
              </Button>
            ) : null}
            <Button type="button" variant="outline" disabled={busy} onClick={onClose}>
              {t("common.cancel")}
            </Button>
            <Button type="submit" disabled={busy}>
              {t("common.actions.save")}
            </Button>
          </DialogFooter>
          {tracked ? <p className="text-[11px] text-muted-foreground">{t("dashboard.announcedReset.trackedHint")}</p> : null}
        </form>
      </DialogContent>
    </Dialog>
  );
}
