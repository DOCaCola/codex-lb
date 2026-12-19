import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { browserTimeZone, fromLocalDateTimeInput, toLocalDateTimeInput } from "@/features/accounts/account-subscriptions";
import {
  ANNOUNCEMENT_COMMENT_MAX_LENGTH,
  useRemoveQuotaResetAnnouncement,
  useSaveQuotaResetAnnouncement,
  type QuotaResetAnnouncement,
} from "@/features/accounts/quota-reset-announcements";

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
  const savedTime = announcement ? toLocalDateTimeInput(announcement.resetsAt) : "";
  const [time, setTime] = useState(savedTime);
  const [comment, setComment] = useState(announcement?.comment ?? "");
  const [url, setUrl] = useState(announcement?.url ?? "");
  const busy = save.isPending || remove.isPending;
  const timeZone = browserTimeZone();

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    try {
      await save.mutateAsync({
        // An unchanged time keeps its saved instant, so a passed announcement can still be annotated.
        resetsAt: announcement && time === savedTime ? announcement.resetsAt : fromLocalDateTimeInput(time),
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
              required
              value={time}
              disabled={busy}
              onChange={(event) => setTime(event.target.value)}
            />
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
        </form>
      </DialogContent>
    </Dialog>
  );
}
