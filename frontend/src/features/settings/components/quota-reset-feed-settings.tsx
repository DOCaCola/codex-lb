import { Megaphone } from "lucide-react";
import { Fragment, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";

import { Switch } from "@/components/ui/switch";
import {
  FEED_LABELS,
  FEED_PROVIDERS,
  FEED_SITES,
  useQuotaResetFeeds,
  useSetQuotaResetFeeds,
  type QuotaResetFeed,
} from "@/features/accounts/quota-reset-announcements";
import { cn } from "@/lib/utils";
import { formatDuration } from "@/utils/formatters";

type Translate = ReturnType<typeof useTranslation>["t"];

/** When a tracker last answered, and whether its latest check failed. */
function feedStatus(feed: QuotaResetFeed, now: number, t: Translate): string {
  if (!feed.enabled) return t("settings.resetFeeds.off");
  const checked =
    feed.succeededAt === null
      ? t("settings.resetFeeds.neverChecked")
      : now - Date.parse(feed.succeededAt) < 60_000
        ? t("settings.resetFeeds.checkedSeconds", { count: Math.max(0, Math.round((now - Date.parse(feed.succeededAt)) / 1000)) })
        : t("settings.resetFeeds.checked", { duration: formatDuration(now - Date.parse(feed.succeededAt), "cooldown") });
  return feed.error === null ? checked : checked + " · " + t("settings.resetFeeds.failing");
}

/** Which public trackers create announced-reset entries. */
export function QuotaResetFeedSettings({ disabled = false }: { disabled?: boolean }) {
  const { t } = useTranslation();
  const { data: feeds } = useQuotaResetFeeds();
  const setFeeds = useSetQuotaResetFeeds();
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 10_000);
    return () => clearInterval(timer);
  }, []);
  const busy = disabled || setFeeds.isPending || feeds === undefined;
  const anyEnabled = feeds?.some((feed) => feed.enabled) ?? false;
  return (
    <section className="space-y-4 rounded-xl border bg-card p-5" aria-label={t("settings.resetFeeds.title")} data-testid="reset-feed-settings">
      <div className="flex items-center gap-2.5">
        <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-primary/10">
          <Megaphone className="h-4 w-4 text-primary" aria-hidden="true" />
        </div>
        <div>
          <h3 className="text-sm font-semibold">{t("settings.resetFeeds.title")}</h3>
          <p className="text-xs text-muted-foreground">{t("settings.resetFeeds.description")}</p>
        </div>
      </div>
      <div className="flex items-center justify-between gap-3">
        <div>
          <p className="text-sm">{t("settings.resetFeeds.enabled")}</p>
          <p className="text-xs text-muted-foreground">{t("settings.resetFeeds.enabledHint")}</p>
        </div>
        <Switch
          aria-label={t("settings.resetFeeds.enabled")}
          checked={anyEnabled}
          disabled={busy}
          onCheckedChange={(enabled) => setFeeds.mutate({ providers: FEED_PROVIDERS, enabled })}
        />
      </div>
      <ul className="divide-y divide-border/60 border-t">
        {(feeds ?? []).map((feed) => (
          <li key={feed.provider} className="flex items-center gap-3 py-2.5 pl-4" data-testid="reset-feed" data-provider={feed.provider}>
            <div className="min-w-0 flex-1">
              <p className="text-sm">{FEED_LABELS[feed.provider]}</p>
              <p className="text-xs text-muted-foreground">{t(`settings.resetFeeds.provider.${feed.provider}`)}</p>
            </div>
            <span
              className={cn(
                "shrink-0 text-right text-[11px] tabular-nums",
                feed.enabled && feed.error !== null ? "text-amber-700 dark:text-amber-400" : "text-muted-foreground",
              )}
              title={feed.error ?? undefined}
            >
              {feedStatus(feed, now, t)}
            </span>
            <Switch
              aria-label={FEED_LABELS[feed.provider]}
              checked={feed.enabled}
              disabled={busy}
              onCheckedChange={(enabled) => setFeeds.mutate({ providers: [feed.provider], enabled })}
            />
          </li>
        ))}
      </ul>
      <p className="text-xs text-muted-foreground">
        {t("settings.resetFeeds.credit")}{" "}
        {FEED_PROVIDERS.map((provider, index) => (
          <Fragment key={provider}>
            {index > 0 ? " · " : null}
            <a href={FEED_SITES[provider]} target="_blank" rel="noreferrer" className="hover:text-foreground hover:underline">
              {FEED_LABELS[provider]}
            </a>
          </Fragment>
        ))}
      </p>
    </section>
  );
}
