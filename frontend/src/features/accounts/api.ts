import { del, get, patch, post, put } from "@/lib/api-client";

import {
  AccountActionResponseSchema,
  AccountAliasRequestSchema,
  AccountAliasResponseSchema,
  AccountAuthExportResponseSchema,
  AccountCreditPolicyUpdateRequestSchema,
  AccountCreditPolicyUpdateResponseSchema,
  AccountImportResponseSchema,
  AccountModelSettingsSchema,
  AccountModelSelectionRequestSchema,
  AccountLimitWarmupUpdateRequestSchema,
  AccountLimitWarmupUpdateResponseSchema,
  AccountTurboUpdateRequestSchema,
  AccountTurboUpdateResponseSchema,
  type AccountTurboUpdateRequest,
  AccountUpdateRequestSchema,
  AccountsResponseSchema,
  AccountRoutingPolicyUpdateRequestSchema,
  AccountRoutingPolicyUpdateResponseSchema,
  AccountUsageResetConsumeRequestSchema,
  AccountUsageResetConsumeResponseSchema,
  AccountUsageResetCreditsResponseSchema,
  AccountTrendsResponseSchema,
  AccountProbeRequestSchema,
  AccountProbeResponseSchema,
  AccountRefreshResponseSchema,
  ConsumeRateLimitResetCreditResponseSchema,
  ManualOauthCallbackRequestSchema,
  ManualOauthCallbackResponseSchema,
  OauthCompleteRequestSchema,
  OauthCompleteResponseSchema,
  OauthStartRequestSchema,
  OauthStartResponseSchema,
  OauthStatusResponseSchema,
  RateLimitResetCreditsSnapshotSchema,
  RuntimeConnectAddressResponseSchema,
} from "@/features/accounts/schemas";
import type {
  AccountCreditPolicy,
  AccountModelSelectionRequest,
  AccountRoutingPolicy,
  AccountUsageResetConsumeRequest,
} from "@/features/accounts/schemas";

const ACCOUNTS_BASE_PATH = "/api/accounts";
const OAUTH_BASE_PATH = "/api/oauth";

export function getAccountModelSettings(accountId: string, options?: { signal: AbortSignal }) {
  return get(`${ACCOUNTS_BASE_PATH}/${encodeURIComponent(accountId)}/models`, AccountModelSettingsSchema, options);
}

export function updateAccountModels(accountId: string, body: AccountModelSelectionRequest) {
  return put(`${ACCOUNTS_BASE_PATH}/${encodeURIComponent(accountId)}/models`, AccountModelSettingsSchema, {
    body: AccountModelSelectionRequestSchema.parse(body),
  });
}

export function listAccounts() {
  return get(ACCOUNTS_BASE_PATH, AccountsResponseSchema);
}

export function importAccount(file: File) {
  const formData = new FormData();
  formData.append("auth_json", file);
  return post(`${ACCOUNTS_BASE_PATH}/import`, AccountImportResponseSchema, {
    body: formData,
  });
}

export function pauseAccount(accountId: string) {
  return post(
    `${ACCOUNTS_BASE_PATH}/${encodeURIComponent(accountId)}/pause`,
    AccountActionResponseSchema,
  );
}

export function reactivateAccount(accountId: string) {
  return post(
    `${ACCOUNTS_BASE_PATH}/${encodeURIComponent(accountId)}/reactivate`,
    AccountActionResponseSchema,
  );
}

export function setAccountAlias(accountId: string, alias: string | null) {
  const validated = AccountAliasRequestSchema.parse({ alias });
  return put(
    `${ACCOUNTS_BASE_PATH}/${encodeURIComponent(accountId)}/alias`,
    AccountAliasResponseSchema,
    { body: validated },
  );
}

export function updateAccount(accountId: string, payload: unknown) {
  const validated = AccountUpdateRequestSchema.parse(payload);
  return patch(
    `${ACCOUNTS_BASE_PATH}/${encodeURIComponent(accountId)}`,
    AccountActionResponseSchema,
    { body: validated },
  );
}

export function updateAccountLimitWarmup(accountId: string, enabled: boolean) {
  const payload = AccountLimitWarmupUpdateRequestSchema.parse({ enabled });
  return put(
    `${ACCOUNTS_BASE_PATH}/${encodeURIComponent(accountId)}/limit-warmup`,
    AccountLimitWarmupUpdateResponseSchema,
    { body: payload },
  );
}

export function updateAccountTurbo(accountId: string, request: AccountTurboUpdateRequest) {
  return put(
    `${ACCOUNTS_BASE_PATH}/${encodeURIComponent(accountId)}/turbo`,
    AccountTurboUpdateResponseSchema,
    { body: AccountTurboUpdateRequestSchema.parse(request) },
  );
}

export function updateAccountRoutingPolicy(
  accountId: string,
  routingPolicy: AccountRoutingPolicy,
) {
  const payload = AccountRoutingPolicyUpdateRequestSchema.parse({ routingPolicy });
  return put(
    `${ACCOUNTS_BASE_PATH}/${encodeURIComponent(accountId)}/routing-policy`,
    AccountRoutingPolicyUpdateResponseSchema,
    { body: payload },
  );
}

export function updateAccountCreditPolicy(
  accountId: string,
  creditPolicy: AccountCreditPolicy,
) {
  const payload = AccountCreditPolicyUpdateRequestSchema.parse({ creditPolicy });
  return put(
    `${ACCOUNTS_BASE_PATH}/${encodeURIComponent(accountId)}/credit-policy`,
    AccountCreditPolicyUpdateResponseSchema,
    { body: payload },
  );
}

export function getAccountTrends(accountId: string) {
  return get(
    `${ACCOUNTS_BASE_PATH}/${encodeURIComponent(accountId)}/trends`,
    AccountTrendsResponseSchema,
  );
}

export function getAccountUsageResetCredits(accountId: string) {
  return get(
    `${ACCOUNTS_BASE_PATH}/${encodeURIComponent(accountId)}/usage-reset-credits`,
    AccountUsageResetCreditsResponseSchema,
  );
}

export function consumeAccountUsageResetCredit(
  accountId: string,
  payload?: AccountUsageResetConsumeRequest,
) {
  const validated = payload === undefined ? undefined : AccountUsageResetConsumeRequestSchema.parse(payload);
  return post(
    `${ACCOUNTS_BASE_PATH}/${encodeURIComponent(accountId)}/usage-reset-credits/consume`,
    AccountUsageResetConsumeResponseSchema,
    validated ? { body: validated } : undefined,
  );
}

export function probeAccount(accountId: string, payload?: unknown) {
  const validated = payload === undefined ? undefined : AccountProbeRequestSchema.parse(payload);
  return post(
    `${ACCOUNTS_BASE_PATH}/${encodeURIComponent(accountId)}/probe`,
    AccountProbeResponseSchema,
    validated ? { body: validated } : undefined,
  );
}

/** Fetches the account's usage, limits and plan now; sends no model request. */
export function refreshAccount(accountId: string) {
  return post(`${ACCOUNTS_BASE_PATH}/${encodeURIComponent(accountId)}/refresh`, AccountRefreshResponseSchema);
}

export function exportAccountAuth(accountId: string) {
  return post(
    `${ACCOUNTS_BASE_PATH}/${encodeURIComponent(accountId)}/export/auth`,
    AccountAuthExportResponseSchema,
  );
}

export function getRateLimitResetCredits(accountId: string) {
  return get(
    `${ACCOUNTS_BASE_PATH}/${encodeURIComponent(accountId)}/rate-limit-reset-credits`,
    RateLimitResetCreditsSnapshotSchema.nullable(),
  );
}

export function consumeRateLimitResetCredit(
  accountId: string,
  payload?: AccountUsageResetConsumeRequest,
) {
  const validated = payload === undefined ? undefined : AccountUsageResetConsumeRequestSchema.parse(payload);
  return post(
    `${ACCOUNTS_BASE_PATH}/${encodeURIComponent(accountId)}/rate-limit-reset-credits/consume`,
    ConsumeRateLimitResetCreditResponseSchema,
    validated ? { body: validated } : undefined,
  );
}

export function deleteAccount(accountId: string, deleteHistory = false) {
  const qs = deleteHistory ? "?delete_history=true" : "";
  return del(
    `${ACCOUNTS_BASE_PATH}/${encodeURIComponent(accountId)}${qs}`,
    AccountActionResponseSchema,
  );
}

export function startOauth(payload: unknown) {
  const validated = OauthStartRequestSchema.parse(payload);
  return post(`${OAUTH_BASE_PATH}/start`, OauthStartResponseSchema, {
    body: validated,
  });
}

export function getOauthStatus(flowId?: string) {
  const query = flowId ? `?flowId=${encodeURIComponent(flowId)}` : "";
  return get(`${OAUTH_BASE_PATH}/status${query}`, OauthStatusResponseSchema);
}

export function completeOauth(payload?: unknown) {
  const validated = OauthCompleteRequestSchema.parse(payload ?? {});
  return post(`${OAUTH_BASE_PATH}/complete`, OauthCompleteResponseSchema, {
    body: validated,
  });
}

export function submitManualOauthCallback(payload: unknown) {
  const validated = ManualOauthCallbackRequestSchema.parse(payload);
  return post(`${OAUTH_BASE_PATH}/manual-callback`, ManualOauthCallbackResponseSchema, {
    body: validated,
  });
}

export function getRuntimeConnectAddress() {
  return get("/api/settings/runtime/connect-address", RuntimeConnectAddressResponseSchema);
}
