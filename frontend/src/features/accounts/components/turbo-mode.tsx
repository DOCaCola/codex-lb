import { Fan, Gauge, RotateCcw } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";

import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Switch } from "@/components/ui/switch";
import { SettingRow } from "@/features/accounts/components/provider-detail";
import type { AccountSummary, AccountTurboUpdateRequest } from "@/features/accounts/schemas";
import { useDateDisplayFormatStore } from "@/hooks/use-date-format";
import { cn } from "@/lib/utils";
import { formatDateTimeInline, formatResetCountdown } from "@/utils/formatters";
import { modelDisplayName } from "@/utils/model-display";

/** Weekly windows last at least this long; their reset is the latest point auto-off ends turbo. */
const WEEKLY_WINDOW_MINUTES = 7 * 24 * 60;

type TurboTier = "ultrafast" | "fast" | "unchanged";

type TurboSpeed = {
  /** Per model with a fast tier, the tier turbo sends it at. */
  models: { model: string; name: string; tier: TurboTier }[];
  /** Whether this account's catalog offers Ultrafast on any model, regardless of the switch. */
  ultrafastOffered: boolean;
  /** Whether turbo currently sends any model at Ultrafast. */
  ultrafastUsed: boolean;
};

export type TurboChange = "on" | "off" | "options";

function turboSpeed(account: AccountSummary): TurboSpeed {
  const models = account.turboModels.map((entry) => ({
    model: entry.model,
    name: modelDisplayName(entry.model),
    tier: (entry.ultrafast && account.turboUltrafast ? "ultrafast" : entry.fast ? "fast" : "unchanged") as TurboTier,
  }));
  return {
    models,
    ultrafastOffered: account.turboModels.some((entry) => entry.ultrafast),
    ultrafastUsed: models.some((entry) => entry.tier === "ultrafast"),
  };
}

type WeeklyWindow = { resetAt: string | null; remainingPercent: number | null };

/** The account's weekly window; auto-off ends turbo at its reset at the latest. */
function weeklyWindow(account: AccountSummary): WeeklyWindow | null {
  if ((account.windowMinutesSecondary ?? 0) >= WEEKLY_WINDOW_MINUTES) {
    return {
      resetAt: account.resetAtSecondary ?? null,
      remainingPercent: account.usage?.secondaryRemainingPercent ?? null,
    };
  }
  if ((account.windowMinutesPrimary ?? 0) >= WEEKLY_WINDOW_MINUTES) {
    return {
      resetAt: account.resetAtPrimary ?? null,
      remainingPercent: account.usage?.primaryRemainingPercent ?? null,
    };
  }
  return null;
}

/** Whether the weekly quota is used up. Turbo ends then and can only be enabled again to spend credits. */
function isWeeklyQuotaDrained(account: AccountSummary): boolean {
  const weekly = weeklyWindow(account);
  return (
    weekly?.remainingPercent === 0 && (weekly.resetAt === null || new Date(weekly.resetAt).getTime() > Date.now())
  );
}

function hasSpendableCredits(account: AccountSummary): boolean {
  return account.creditPolicy === "spend" && (account.creditsUnlimited === true || (account.creditsBalance ?? 0) > 0);
}

function useTurboText(account: AccountSummary) {
  const { t } = useTranslation();
  const speed = turboSpeed(account);
  const ultrafastNames = speed.models.filter((entry) => entry.tier === "ultrafast").map((entry) => entry.name);
  const anyFast = speed.models.some((entry) => entry.tier === "fast");
  const summary =
    speed.models.length === 0 || (!speed.ultrafastUsed && !anyFast)
      ? t("accounts.turbo.summary.none")
      : speed.ultrafastUsed
        ? anyFast
          ? t("accounts.turbo.summary.mixed", { models: ultrafastNames.join(", ") })
          : t("accounts.turbo.summary.ultrafastOnly")
        : t(speed.ultrafastOffered ? "accounts.turbo.summary.fastUltrafastOff" : "accounts.turbo.summary.fastNoUltrafast");
  const line = speed.ultrafastUsed
    ? anyFast
      ? t("accounts.turbo.line.mixed", { models: ultrafastNames.join(", ") })
      : t("accounts.turbo.line.ultrafast")
    : t("accounts.turbo.line.fast");
  const resetAt = weeklyWindow(account)?.resetAt;
  const countdown = resetAt ? formatResetCountdown(resetAt) : null;
  return { speed, summary, line, countdown };
}

/** The spinning fan of turbo mode; it turns slower when turbo only reaches Fast. */
export function TurboFan({ fast, className }: { fast: boolean; className?: string }) {
  return <Fan aria-hidden className={cn("turbo-fan shrink-0", !fast && "turbo-fan-slow", className)} />;
}

/** Animated badge of an account in turbo mode; it opens the turbo details and the cancel action. */
export function TurboBadge({
  account,
  readOnly,
  onCancel,
}: {
  account: AccountSummary;
  readOnly: boolean;
  onCancel: (account: AccountSummary) => void;
}) {
  const { t } = useTranslation();
  const dateDisplayFormat = useDateDisplayFormatStore((s) => s.dateDisplayFormat);
  const [open, setOpen] = useState(false);
  const { speed, line, countdown } = useTurboText(account);
  if (!account.turboEnabledAt) return null;
  const tierLabel = t(speed.ultrafastUsed ? "accounts.turbo.tier.ultrafast" : "accounts.turbo.tier.fast");
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          type="button"
          data-testid="turbo-badge"
          title={t("accounts.turbo.badgeTitle", { tier: tierLabel })}
          className="turbo-badge relative z-10 inline-flex h-[18px] shrink-0 cursor-pointer items-center gap-[3px] rounded-[5px] pr-1.5 pl-1 text-[10.5px] font-semibold focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
        >
          <TurboFan fast={speed.ultrafastUsed} className="size-3" />
          {t("accounts.turbo.badge")}
        </button>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-72 p-3.5 text-xs" aria-label={t("accounts.turbo.popover.title")}>
        <h4 className="flex items-center gap-1.5 text-[13px] font-semibold">
          <TurboFan fast={speed.ultrafastUsed} className="turbo-accent size-3.5" />
          {t("accounts.turbo.popover.title")}
        </h4>
        <p className="mt-1 text-muted-foreground">{line}</p>
        <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
          <dt className="text-muted-foreground">{t("accounts.turbo.popover.since")}</dt>
          <dd>{formatDateTimeInline(account.turboEnabledAt, dateDisplayFormat)}</dd>
          <dt className="text-muted-foreground">{t("accounts.turbo.popover.turnsOff")}</dt>
          <dd>
            {account.turboAutoOff
              ? countdown
                ? t("accounts.turbo.popover.atResetIn", { countdown })
                : t("accounts.turbo.popover.atReset")
              : t("accounts.turbo.popover.whenCancelled")}
          </dd>
        </dl>
        <div className="mt-3 flex justify-end gap-2">
          <Button type="button" size="sm" variant="outline" className="h-7 text-xs" onClick={() => setOpen(false)}>
            {t("accounts.turbo.close")}
          </Button>
          {readOnly ? null : (
            <Button
              type="button"
              size="sm"
              variant="destructive"
              className="h-7 text-xs"
              onClick={() => {
                setOpen(false);
                onCancel(account);
              }}
            >
              {t("accounts.turbo.cancel")}
            </Button>
          )}
        </div>
      </PopoverContent>
    </Popover>
  );
}

function TierTag({ tier }: { tier: TurboTier }) {
  const { t } = useTranslation();
  return (
    <span
      className={cn(
        "inline-block rounded-[5px] px-[5px] text-[10.5px] font-semibold",
        tier === "ultrafast" ? "turbo-tag" : "bg-muted",
        tier === "unchanged" && "text-muted-foreground",
      )}
    >
      {t("accounts.turbo.tier." + tier)}
    </span>
  );
}

function TurboTiers({ account }: { account: AccountSummary }) {
  const { t } = useTranslation();
  const { speed, summary } = useTurboText(account);
  return (
    <div className="mt-1 space-y-1.5">
      <p>{summary}</p>
      <dl className="grid grid-cols-[minmax(0,auto)_1fr] gap-x-4 gap-y-1">
        {speed.models.map((entry) => (
          <div key={entry.model} className="contents">
            <dt className="truncate">{entry.name}</dt>
            <dd>
              <TierTag tier={entry.tier} />
            </dd>
          </div>
        ))}
        <dt>{t("accounts.turbo.otherModels")}</dt>
        <dd>
          <TierTag tier="unchanged" />
        </dd>
      </dl>
    </div>
  );
}

function CreditsNote() {
  const { t } = useTranslation();
  return <p className="mt-1.5 text-amber-600 dark:text-amber-400">{t("accounts.turbo.onCredits")}</p>;
}

/** Account settings card that turns turbo mode on or off and holds its two options. */
export function TurboModeCardContent({
  account,
  disabled,
  fastModeProhibited,
  onChange,
}: {
  account: AccountSummary;
  disabled: boolean;
  fastModeProhibited: boolean;
  onChange: (request: AccountTurboUpdateRequest, change: TurboChange) => void;
}) {
  const { t } = useTranslation();
  const dateDisplayFormat = useDateDisplayFormatStore((s) => s.dateDisplayFormat);
  const { speed, countdown } = useTurboText(account);
  const on = Boolean(account.turboEnabledAt);
  const weeklyDrained = isWeeklyQuotaDrained(account);
  const onCredits = weeklyDrained && hasSpendableCredits(account);
  const options = { enabled: on, ultrafast: account.turboUltrafast, autoOff: account.turboAutoOff };
  const ultrafastId = "turbo-ultrafast-" + account.accountId;
  const autoOffId = "turbo-auto-off-" + account.accountId;
  const since = formatDateTimeInline(account.turboEnabledAt, dateDisplayFormat);
  return (
    <div className="flex min-w-0 flex-col divide-y [&>*]:py-3 [&>*:first-child]:pt-0 [&>*:last-child]:pb-0">
      {on ? (
        <div className="min-w-0">
          <div className="turbo-live flex items-center gap-3 rounded-[10px] px-3.5 py-3">
            <TurboFan fast={speed.ultrafastUsed} className="turbo-accent size-7" />
            <div className="min-w-0 flex-1">
              <b className="block text-[13px]">{t("accounts.turbo.live.title")}</b>
              <span className="text-xs text-muted-foreground">
                {account.turboAutoOff
                  ? countdown
                    ? t("accounts.turbo.live.endsAtResetIn", { since, countdown })
                    : t("accounts.turbo.live.endsAtReset", { since })
                  : t("accounts.turbo.live.untilCancelled", { since })}
              </span>
            </div>
            <Button
              type="button"
              size="sm"
              variant="destructive"
              className="h-8 text-xs"
              disabled={disabled}
              onClick={() => onChange({ ...options, enabled: false }, "off")}
            >
              {t("accounts.turbo.cancel")}
            </Button>
          </div>
          <div className="mt-1.5 text-[11px] text-muted-foreground">
            <TurboTiers account={account} />
            {onCredits ? <CreditsNote /> : null}
          </div>
        </div>
      ) : (
        <SettingRow
          label={t("accounts.turbo.label")}
          icon={<Fan className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />}
          description={
            <>
              <p>{t("accounts.turbo.description")}</p>
              <TurboTiers account={account} />
              {fastModeProhibited ? (
                <p className="mt-1.5 text-amber-600 dark:text-amber-400">
                  {t("accounts.turbo.fastModeProhibited")}{" "}
                  <Link to="/settings" className="underline underline-offset-2 hover:text-foreground">
                    {t("nav.settings")}
                  </Link>
                </p>
              ) : onCredits ? (
                <CreditsNote />
              ) : weeklyDrained ? (
                <p className="mt-1.5 text-amber-600 dark:text-amber-400">{t("accounts.turbo.weeklyDrained")}</p>
              ) : null}
            </>
          }
          control={
            <Button
              type="button"
              size="sm"
              className="turbo-enable h-8 gap-1.5 text-xs font-semibold text-white"
              disabled={disabled || fastModeProhibited || (weeklyDrained && !onCredits) || speed.models.length === 0}
              onClick={() => onChange({ ...options, enabled: true }, "on")}
            >
              <TurboFan fast className="size-3.5" />
              {t("accounts.turbo.enable")}
            </Button>
          }
        />
      )}
      <SettingRow
        label={t("accounts.turbo.ultrafast.label")}
        htmlFor={ultrafastId}
        icon={<Gauge className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />}
        description={
          speed.ultrafastOffered
            ? t(account.turboUltrafast ? "accounts.turbo.ultrafast.on" : "accounts.turbo.ultrafast.off")
            : t("accounts.turbo.ultrafast.unavailable")
        }
        control={
          <Switch
            id={ultrafastId}
            checked={speed.ultrafastOffered && account.turboUltrafast}
            disabled={disabled || !speed.ultrafastOffered}
            onCheckedChange={(ultrafast) => onChange({ ...options, ultrafast }, "options")}
          />
        }
      />
      <SettingRow
        label={t("accounts.turbo.autoOff.label")}
        htmlFor={autoOffId}
        icon={<RotateCcw className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />}
        description={
          account.turboAutoOff
            ? countdown
              ? t("accounts.turbo.autoOff.onWithReset", { countdown })
              : t("accounts.turbo.autoOff.on")
            : t("accounts.turbo.autoOff.off")
        }
        control={
          <Switch
            id={autoOffId}
            checked={account.turboAutoOff}
            disabled={disabled}
            onCheckedChange={(autoOff) => onChange({ ...options, autoOff }, "options")}
          />
        }
      />
    </div>
  );
}
