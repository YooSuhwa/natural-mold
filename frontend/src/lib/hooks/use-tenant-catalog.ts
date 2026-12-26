'use client'

import { useQuery } from '@tanstack/react-query'

import { tenantCatalogApi, type SearchProbeInput } from '@/lib/api/tenant-catalog'
import { tenantAdminKeys } from '@/lib/query-keys/tenant-admin'
import type {
  CompanySearchChoice,
  CatalogOverride,
  RoutingSettings,
  TenantCredentialCreate,
  TenantCredentialUpdate,
  TenantLlmSettingUpdate,
  TenantModelCreate,
  TenantModelRouteInput,
  TenantModelUpdate,
} from '@/lib/types/tenant-admin'
import { useTenantMutation } from './use-tenant-admin'

export function useCompanySearch(tenantId: string) {
  const query = useQuery({
    queryKey: tenantAdminKeys.search(tenantId),
    queryFn: () => tenantCatalogApi.getSearch(tenantId),
    retry: false,
  })
  const save = useTenantMutation(
    tenantId,
    ({ data, version }: { data: CompanySearchChoice; version: string }) =>
      tenantCatalogApi.saveSearch(tenantId, data, version),
  )
  const probe = useTenantMutation(tenantId, (input: SearchProbeInput) =>
    tenantCatalogApi.probe(tenantId, input),
  )
  return { query, save, probe }
}
export function useTenantModels(tenantId: string) {
  return useQuery({
    queryKey: tenantAdminKeys.models(tenantId),
    queryFn: () => tenantCatalogApi.listModels(tenantId),
    retry: false,
  })
}

export function useTenantModelRoutes(tenantId: string, modelId: string) {
  const query = useQuery({
    queryKey: tenantAdminKeys.modelRoutes(tenantId, modelId),
    queryFn: () => tenantCatalogApi.modelRoutes(tenantId, modelId),
    refetchInterval: 30_000,
    retry: false,
  })
  const save = useTenantMutation(
    tenantId,
    ({ items, version }: { items: TenantModelRouteInput[]; version: string }) =>
      tenantCatalogApi.replaceModelRoutes(tenantId, modelId, items, version),
  )
  return { query, save }
}

export function useSavePromptCache(tenantId: string) {
  return useTenantMutation(
    tenantId,
    ({ orgIds, version }: { orgIds: string[] | null; version: string }) =>
      tenantCatalogApi.putPromptCache(tenantId, orgIds, version),
  )
}

export function useTenantCredentials(tenantId: string) {
  return useQuery({
    queryKey: tenantAdminKeys.credentials(tenantId),
    queryFn: () => tenantCatalogApi.listCredentials(tenantId),
    retry: false,
  })
}

export function useTenantCatalogPolicy(tenantId: string) {
  return useQuery({
    queryKey: tenantAdminKeys.catalog(tenantId),
    queryFn: () => tenantCatalogApi.getCatalogPolicy(tenantId),
    retry: false,
  })
}

export function useTenantLlmSettings(tenantId: string) {
  return useQuery({
    queryKey: tenantAdminKeys.llm(tenantId),
    queryFn: () => tenantCatalogApi.getLlmSettings(tenantId),
    retry: false,
  })
}

export function useTenantModelMutations(tenantId: string) {
  return {
    create: useTenantMutation(tenantId, (data: TenantModelCreate) =>
      tenantCatalogApi.createModel(tenantId, data),
    ),
    update: useTenantMutation(tenantId, ({ id, data }: { id: string; data: TenantModelUpdate }) =>
      tenantCatalogApi.updateModel(tenantId, id, data),
    ),
    remove: useTenantMutation(tenantId, (id: string) => tenantCatalogApi.deleteModel(tenantId, id)),
  }
}

export function useTenantCredentialMutations(tenantId: string) {
  return {
    create: useTenantMutation(tenantId, (data: TenantCredentialCreate) =>
      tenantCatalogApi.createCredential(tenantId, data),
    ),
    update: useTenantMutation(
      tenantId,
      ({ id, data, version }: { id: string; data: TenantCredentialUpdate; version: string }) =>
        tenantCatalogApi.updateCredential(tenantId, id, data, version),
    ),
    remove: useTenantMutation(tenantId, (id: string) =>
      tenantCatalogApi.deleteCredential(tenantId, id),
    ),
  }
}

export function useTenantModelRouting(tenantId: string) {
  const policy = useQuery({
    queryKey: tenantAdminKeys.routing(tenantId),
    queryFn: () => tenantCatalogApi.getModelRouting(tenantId),
    retry: false,
  })
  const summary = useQuery({
    queryKey: tenantAdminKeys.routingSummary(tenantId),
    queryFn: () => tenantCatalogApi.getModelRoutingSummary(tenantId),
    retry: false,
  })
  const save = useTenantMutation(
    tenantId,
    ({ data, version }: { data: RoutingSettings | { mode: 'off' }; version: string }) =>
      tenantCatalogApi.putModelRouting(tenantId, data, version),
  )
  return { policy, summary, save }
}

export function useUpdateTenantCatalogPolicy(tenantId: string) {
  return useTenantMutation(
    tenantId,
    ({ items, version }: { items: CatalogOverride[]; version: string }) =>
      tenantCatalogApi.putCatalogPolicy(tenantId, items, version),
  )
}

export function useUpdateTenantLlmSetting(tenantId: string) {
  return useTenantMutation(tenantId, (data: TenantLlmSettingUpdate) =>
    tenantCatalogApi.putLlmSetting(tenantId, data),
  )
}
