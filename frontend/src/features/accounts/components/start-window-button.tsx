import { Timer } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";

/** Sends the warm-up message that starts an account's idle 5h countdown. */
export function StartWindowButton({ disabled, onClick }: { disabled: boolean; onClick: () => void }) {
  const { t } = useTranslation();
  return (
    <Button
      type="button"
      size="sm"
      variant="outline"
      className="h-8 gap-1.5 text-xs"
      title={t("providers.detail.startWindowHint")}
      disabled={disabled}
      onClick={onClick}
    >
      <Timer className="h-3.5 w-3.5" />
      {t("providers.detail.startWindow")}
    </Button>
  );
}
