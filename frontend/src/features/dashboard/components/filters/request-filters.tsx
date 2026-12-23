import { RotateCcw, Search, X } from "lucide-react";
import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { MultiSelectFilter, type MultiSelectOption } from "@/features/dashboard/components/filters/multi-select-filter";
import type { FilterState } from "@/features/dashboard/schemas";

export type RequestFiltersProps = {
  filters: FilterState;
  accountOptions: MultiSelectOption[];
  apiKeyOptions: MultiSelectOption[];
  modelOptions: MultiSelectOption[];
  statusOptions: MultiSelectOption[];
  operationOptions: MultiSelectOption[];
  /** Hide the API key filter (read-only guests receive no key options). */
  showApiKeyFilter?: boolean;
  /** Controls placed at the end of the row, after the reset button. */
  trailing?: ReactNode;
  onSearchChange: (value: string) => void;
  onAccountChange: (values: string[]) => void;
  onApiKeyChange: (values: string[]) => void;
  onModelChange: (values: string[]) => void;
  onStatusChange: (values: string[]) => void;
  onOperationChange: (values: string[]) => void;
  onConversationDismiss: () => void;
  onReset: () => void;
};

export function RequestFilters({
  filters,
  accountOptions,
  apiKeyOptions,
  modelOptions,
  statusOptions,
  operationOptions,
  showApiKeyFilter = true,
  trailing,
  onSearchChange,
  onAccountChange,
  onApiKeyChange,
  onModelChange,
  onStatusChange,
  onOperationChange,
  onConversationDismiss,
  onReset,
}: RequestFiltersProps) {
  const { t } = useTranslation();

  return (
    <div className="flex flex-wrap items-center gap-2">
      <div className="relative min-w-[16rem] flex-1">
        <Search className="pointer-events-none absolute top-1/2 left-3 h-4 w-4 -translate-y-1/2 text-muted-foreground/60" aria-hidden="true" />
        <Input
          value={filters.search}
          onChange={(event) => onSearchChange(event.target.value)}
          className="h-8 pl-9"
          placeholder={t("dashboard.filters.searchPlaceholder")}
        />
      </div>
      <MultiSelectFilter
        label={t("dashboard.filters.accounts")}
        values={filters.accountIds}
        options={accountOptions}
        onChange={onAccountChange}
      />
      {showApiKeyFilter ? (
        <MultiSelectFilter
          label={t("dashboard.filters.apiKeys")}
          values={filters.apiKeyIds}
          options={apiKeyOptions}
          onChange={onApiKeyChange}
        />
      ) : null}
      <MultiSelectFilter
        label={t("dashboard.filters.models")}
        values={filters.modelOptions}
        options={modelOptions}
        onChange={onModelChange}
      />
      <MultiSelectFilter
        label={t("dashboard.filters.requestTypes")}
        values={filters.requestOperations}
        options={operationOptions}
        onChange={onOperationChange}
      />
      <MultiSelectFilter
        label={t("dashboard.filters.statuses")}
        values={filters.statuses}
        options={statusOptions}
        onChange={onStatusChange}
      />
      {filters.conversationId ? (
        <Badge variant="outline" className="h-8 gap-1.5 px-3 text-xs font-normal">
          <span className="max-w-[200px] truncate" title={filters.conversationId}>
            {t("dashboard.filters.conversationBadge", { id: filters.conversationId })}
          </span>
          <button
            type="button"
            className="ml-0.5 rounded-full p-0.5 hover:bg-muted-foreground/10 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
            onClick={onConversationDismiss}
            aria-label={t("dashboard.filters.conversationDismiss")}
          >
            <X className="h-3 w-3" aria-hidden="true" />
          </button>
        </Badge>
      ) : null}

      <Button type="button" variant="ghost" size="sm" onClick={onReset} className="h-8 gap-1.5 text-xs text-muted-foreground">
        <RotateCcw className="h-3 w-3" aria-hidden="true" />
        {t("common.actions.reset")}
      </Button>
      {trailing}
    </div>
  );
}
