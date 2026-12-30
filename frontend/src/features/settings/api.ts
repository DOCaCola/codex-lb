import { del, get, post, put } from "@/lib/api-client";
import {
  AccountProxyBindingRequestSchema,
  AccountProxyBindingSchema,
  CompactionRouteUpsertRequestSchema,
  CompactionRoutesSchema,
  DashboardSettingsSchema,
  ModelContextWindowOverrideUpsertRequestSchema,
  ModelContextWindowOverridesSchema,
  ModelDisplayNameUpsertRequestSchema,
  ModelRedirectsSchema,
  ModelRedirectUpsertRequestSchema,
  NordVpnCatalogSchema,
  NordVpnDetectionSchema,
  NordVpnImportRequestSchema,
  NordVpnImportResponseSchema,
  NordVpnTestRequestSchema,
  NordVpnTestResponseSchema,
  SettingsUpdateRequestSchema,
  UpstreamProxyAdminSchema,
  UpstreamProxyEndpointCreateRequestSchema,
  UpstreamProxyEndpointSchema,
  UpstreamProxyEndpointTestResponseSchema,
  UpstreamProxyPoolCreateRequestSchema,
  UpstreamProxyPoolMemberRequestSchema,
  UpstreamProxyPoolSchema,
} from "@/features/settings/schemas";
import type { PredictionMode } from "@/features/settings/schemas";

const SETTINGS_PATH = "/api/settings";
const UPSTREAM_PROXY_PATH = `${SETTINGS_PATH}/upstream-proxy`;
const MODEL_CONTEXT_WINDOW_OVERRIDES_PATH = `${SETTINGS_PATH}/model-context-window-overrides`;
const MODEL_COMPACTION_ROUTES_PATH = `${SETTINGS_PATH}/model-compaction-routes`;
const MODEL_REDIRECTS_PATH = `${SETTINGS_PATH}/model-redirects`;
const HIDDEN_MODELS_PATH = `${SETTINGS_PATH}/hidden-models`;
const MODEL_DISPLAY_NAMES_PATH = `${SETTINGS_PATH}/model-display-names`;
const MODEL_PREDICTION_MODES_PATH = `${SETTINGS_PATH}/model-prediction-modes`;

export function getSettings() {
  return get(SETTINGS_PATH, DashboardSettingsSchema);
}

export function updateSettings(payload: unknown) {
  const validated = SettingsUpdateRequestSchema.parse(payload);
  return put(SETTINGS_PATH, DashboardSettingsSchema, {
    body: validated,
  });
}

export function getUpstreamProxyAdmin() {
  return get(UPSTREAM_PROXY_PATH, UpstreamProxyAdminSchema);
}

export function createUpstreamProxyEndpoint(payload: unknown) {
  const validated = UpstreamProxyEndpointCreateRequestSchema.parse(payload);
  return post(`${UPSTREAM_PROXY_PATH}/endpoints`, UpstreamProxyEndpointSchema, {
    body: validated,
  });
}

export function testUpstreamProxyEndpoint(endpointId: string) {
  return post(
    `${UPSTREAM_PROXY_PATH}/endpoints/${encodeURIComponent(endpointId)}/test`,
    UpstreamProxyEndpointTestResponseSchema,
  );
}

export function getNordVpnDetection() {
  return get(`${UPSTREAM_PROXY_PATH}/nordvpn/detection`, NordVpnDetectionSchema);
}

export function getNordVpnCatalog() {
  return get(`${UPSTREAM_PROXY_PATH}/nordvpn/catalog`, NordVpnCatalogSchema);
}

export function testNordVpnProxy(payload: unknown) {
  const validated = NordVpnTestRequestSchema.parse(payload);
  return post(`${UPSTREAM_PROXY_PATH}/nordvpn/test`, NordVpnTestResponseSchema, {
    body: validated,
  });
}

export function importNordVpn(payload: unknown) {
  const validated = NordVpnImportRequestSchema.parse(payload);
  return post(`${UPSTREAM_PROXY_PATH}/nordvpn/import`, NordVpnImportResponseSchema, {
    body: validated,
  });
}

export function createUpstreamProxyPool(payload: unknown) {
  const validated = UpstreamProxyPoolCreateRequestSchema.parse(payload);
  return post(`${UPSTREAM_PROXY_PATH}/pools`, UpstreamProxyPoolSchema, {
    body: validated,
  });
}

export function addUpstreamProxyPoolMember(poolId: string, payload: unknown) {
  const validated = UpstreamProxyPoolMemberRequestSchema.parse(payload);
  return post(`${UPSTREAM_PROXY_PATH}/pools/${encodeURIComponent(poolId)}/members`, UpstreamProxyPoolSchema, {
    body: validated,
  });
}

export function putAccountProxyBinding(accountId: string, payload: unknown) {
  const validated = AccountProxyBindingRequestSchema.parse(payload);
  return put(`${UPSTREAM_PROXY_PATH}/accounts/${encodeURIComponent(accountId)}/binding`, AccountProxyBindingSchema, {
    body: validated,
  });
}

// M4 model catalogue: per-model context window overrides (one dashboard row per slug).
export function getModelContextWindowOverrides() {
  return get(MODEL_CONTEXT_WINDOW_OVERRIDES_PATH, ModelContextWindowOverridesSchema);
}

export function putModelContextWindowOverride(slug: string, payload: unknown) {
  const validated = ModelContextWindowOverrideUpsertRequestSchema.parse(payload);
  return put(`${MODEL_CONTEXT_WINDOW_OVERRIDES_PATH}/${encodeURIComponent(slug)}`, ModelContextWindowOverridesSchema, {
    body: validated,
  });
}

export function deleteModelContextWindowOverride(slug: string) {
  return del(`${MODEL_CONTEXT_WINDOW_OVERRIDES_PATH}/${encodeURIComponent(slug)}`, ModelContextWindowOverridesSchema);
}

// Models hidden from client model lists; they stay usable by name.
export function putHiddenModel(slug: string) {
  return put(`${HIDDEN_MODELS_PATH}/${encodeURIComponent(slug)}`, ModelContextWindowOverridesSchema);
}

export function deleteHiddenModel(slug: string) {
  return del(`${HIDDEN_MODELS_PATH}/${encodeURIComponent(slug)}`, ModelContextWindowOverridesSchema);
}

export function putModelDisplayName(slug: string, payload: unknown) {
  const validated = ModelDisplayNameUpsertRequestSchema.parse(payload);
  return put(`${MODEL_DISPLAY_NAMES_PATH}/${encodeURIComponent(slug)}`, ModelContextWindowOverridesSchema, {
    body: validated,
  });
}

export function deleteModelDisplayName(slug: string) {
  return del(`${MODEL_DISPLAY_NAMES_PATH}/${encodeURIComponent(slug)}`, ModelContextWindowOverridesSchema);
}

export function putModelPredictionMode(slug: string, mode: PredictionMode) {
  return put(`${MODEL_PREDICTION_MODES_PATH}/${encodeURIComponent(slug)}`, ModelContextWindowOverridesSchema, {
    body: { mode },
  });
}

export function deleteModelPredictionMode(slug: string) {
  return del(`${MODEL_PREDICTION_MODES_PATH}/${encodeURIComponent(slug)}`, ModelContextWindowOverridesSchema);
}

// Native compaction model routes (one dashboard row per coding model).
export function getModelCompactionRoutes() {
  return get(MODEL_COMPACTION_ROUTES_PATH, CompactionRoutesSchema);
}

export function putModelCompactionRoute(slug: string, payload: unknown) {
  const validated = CompactionRouteUpsertRequestSchema.parse(payload);
  return put(`${MODEL_COMPACTION_ROUTES_PATH}/${encodeURIComponent(slug)}`, CompactionRoutesSchema, {
    body: validated,
  });
}

export function deleteModelCompactionRoute(slug: string) {
  return del(`${MODEL_COMPACTION_ROUTES_PATH}/${encodeURIComponent(slug)}`, CompactionRoutesSchema);
}

export function getModelRedirects() {
  return get(MODEL_REDIRECTS_PATH, ModelRedirectsSchema);
}

export function putModelRedirect(source: string, targetModel: string) {
  const body = ModelRedirectUpsertRequestSchema.parse({ targetModel });
  return put(`${MODEL_REDIRECTS_PATH}/${encodeURIComponent(source)}`, ModelRedirectsSchema, { body });
}

export function deleteModelRedirect(source: string) {
  return del(`${MODEL_REDIRECTS_PATH}/${encodeURIComponent(source)}`, ModelRedirectsSchema);
}
