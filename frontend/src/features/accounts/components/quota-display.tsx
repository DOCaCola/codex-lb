import { Clock } from "lucide-react";
import { useTranslation } from "react-i18next";
import { UsageQuotaBar, UsageQuotaSummary } from "@/components/usage-quota-bar";
import { cn } from "@/lib/utils";
import { formatPercentNullable, formatQuotaResetLabel } from "@/utils/formatters";
import { quotaBreakdown } from "@/utils/quota";

export function QuotaRow({
  label,
  percent,
  cap,
  resetAt,
}: {
  label: string;
  percent: number | null;
  /** Highest used share codex-lb may reach; the rest stays reserved. */
  cap?: number | null;
  resetAt: string | null | undefined;
}) {
  const { t } = useTranslation();
  const { usable } = quotaBreakdown(percent ?? 0, cap);
  const hasPercent = percent !== null;
  return (
    <div className="space-y-1.5">
      <div className="flex items-center justify-between text-xs">
        <span className="font-medium">{t("accounts.usage.remainingLabel", { label })}</span>
        <span
          className={cn(
            "tabular-nums font-medium",
            !hasPercent
              ? "text-muted-foreground"
              : usable >= 70
                ? "text-emerald-600 dark:text-emerald-400"
                : usable >= 30
                  ? "text-amber-600 dark:text-amber-400"
                  : "text-red-600 dark:text-red-400",
          )}
        >
          {formatPercentNullable(percent, 1)}
        </span>
      </div>
      <UsageQuotaBar percent={percent} cap={cap} aria-label={label} />
      <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
        <Clock className="h-3 w-3 shrink-0" />
        <span>{t("accounts.usage.resetAt", { label: formatQuotaResetLabel(resetAt ?? null) })}</span>
      </div>
      <UsageQuotaSummary percent={percent} cap={cap} />
    </div>
  );
}
