import { apiFetch } from './client'
import { tenantPath, tenantVersionHeader } from './tenant-admin'
import type {
  CompanySearchView,
  CompanySearchChoice,
  ProbeResult,
  CatalogOverride,
  PromptCacheSetting,
  TenantCatalogPolicy,
  ModelRoutingSummary,
  ModelRoutingView,
  RoutingSettings,
  TenantCredential,
  TenantCredentialCreate,
  TenantCredentialUpdate,
  TenantLlmSettingUpdate,
  TenantLlmSettings,
  TenantModel,
  TenantModelCreate,
  TenantModelList,
  TenantModelRouteInput,
  TenantModelRoutes,
  TenantModelUpdate,
} from '@/lib/types/tenant-admin'

function json(method: string, body?: unknown, headers?: Record<string, string>): RequestInit {
  return { method, headers, body: body === undefined ? undefined : JSON.stringify(body) }
}

const idPath = (tenantId: string, kind: string, id: string) =>
  tenantPath(tenantId, `/${kind}/${encodeURIComponent(id)}`)

export interface SearchProbeInput {
  id: string
  token: string
  revision: string
  amount: string
}

export const tenantCatalogApi = {
  getSearch: (tenantId: string) =>
    apiFetch<CompanySearchView>(tenantPath(tenantId, '/search-settings/tavily')),
  saveSearch: (tenantId: string, data: CompanySearchChoice, version: string) =>
    apiFetch<CompanySearchView>(
      tenantPath(tenantId, '/search-settings/tavily'),
      json('PUT', data, tenantVersionHeader(version)),
    ),
  probe: (tenantId: string, { id, token, revision, amount }: SearchProbeInput) =>
    apiFetch<ProbeResult>(
      tenantPath(tenantId, '/search-settings/tavily/probe'),
      json(
        'POST',
        {
          credential_id: id,
          confirm_cost: true,
          expected_revision: revision,
          expected_price: { amount, currency: 'USD' },
        },
        { 'Idempotency-Key': token },
      ),
    ),
  listModels: (tenantId: string) => apiFetch<TenantModelList>(tenantPath(tenantId, '/models')),
  modelRoutes: (tenantId: string, modelId: string) =>
    apiFetch<TenantModelRoutes>(idPath(tenantId, 'models', modelId) + '/routes'),
  replaceModelRoutes: (
    tenantId: string,
    modelId: string,
    items: TenantModelRouteInput[],
    version: string,
  ) =>
    apiFetch<TenantModelRoutes>(
      idPath(tenantId, 'models', modelId) + '/routes',
      json('PUT', { items }, tenantVersionHeader(version)),
    ),
  putPromptCache: (tenantId: string, orgIds: string[] | null, version: string) =>
    apiFetch<PromptCacheSetting>(
      tenantPath(tenantId, '/models/prompt-cache'),
      json('PUT', { org_ids: orgIds }, tenantVersionHeader(version)),
    ),
  createModel: (tenantId: string, data: TenantModelCreate) =>
    apiFetch<TenantModel>(tenantPath(tenantId, '/models'), json('POST', data)),
  updateModel: (tenantId: string, modelId: string, { version, ...data }: TenantModelUpdate) =>
    apiFetch<TenantModel>(
      idPath(tenantId, 'models', modelId),
      json('PATCH', data, version ? { 'If-Match': version } : undefined),
    ),
  deleteModel: (tenantId: string, modelId: string) =>
    apiFetch<void>(idPath(tenantId, 'models', modelId), json('DELETE')),

  listCredentials: (tenantId: string) =>
    apiFetch<TenantCredential[]>(tenantPath(tenantId, '/credentials')),
  createCredential: (tenantId: string, data: TenantCredentialCreate) =>
    apiFetch<TenantCredential>(tenantPath(tenantId, '/credentials'), json('POST', data)),
  updateCredential: (
    tenantId: string,
    credentialId: string,
    data: TenantCredentialUpdate,
    version: string,
  ) =>
    apiFetch<TenantCredential>(
      idPath(tenantId, 'credentials', credentialId),
      json('PATCH', data, tenantVersionHeader(version)),
    ),
  deleteCredential: (tenantId: string, credentialId: string) =>
    apiFetch<void>(idPath(tenantId, 'credentials', credentialId), json('DELETE')),

  getModelRouting: (tenantId: string) =>
    apiFetch<ModelRoutingView>(tenantPath(tenantId, '/model-routing')),
  getModelRoutingSummary: (tenantId: string) =>
    apiFetch<ModelRoutingSummary>(tenantPath(tenantId, '/model-routing/summary?days=14')),
  putModelRouting: (tenantId: string, data: RoutingSettings | { mode: 'off' }, version: string) =>
    apiFetch<ModelRoutingView>(
      tenantPath(tenantId, '/model-routing'),
      json('PUT', data, tenantVersionHeader(version)),
    ),

  getCatalogPolicy: (tenantId: string) =>
    apiFetch<TenantCatalogPolicy>(tenantPath(tenantId, '/catalog-policy')),
  putCatalogPolicy: (tenantId: string, items: CatalogOverride[], version: string) =>
    apiFetch<TenantCatalogPolicy>(
      tenantPath(tenantId, '/catalog-policy'),
      json('PUT', { items }, tenantVersionHeader(version)),
    ),

  getLlmSettings: (tenantId: string) =>
    apiFetch<TenantLlmSettings>(tenantPath(tenantId, '/llm-settings')),
  putLlmSetting: (tenantId: string, data: TenantLlmSettingUpdate) =>
    apiFetch<TenantLlmSettings>(tenantPath(tenantId, '/llm-settings'), json('PUT', data)),
}
