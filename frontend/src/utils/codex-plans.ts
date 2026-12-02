import type { TFunction } from "i18next";

import { formatSlug } from "@/utils/formatters";

/** Codex plan name as the Codex client shows it, e.g. ``pro`` -> "Pro 200".
 * An upstream plan ID without a listed name keeps its own readable form. */
export function codexPlanLabel(planType: string, t: TFunction): string {
  const plan = planType.trim().toLowerCase();
  return t(`codex.plan.${plan}`, { defaultValue: formatSlug(plan) });
}
