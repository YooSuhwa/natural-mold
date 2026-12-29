import { apiFetch, API_BASE } from './client'
import { tenantVersionHeader } from './tenant-admin'
import type {
  CompanySharedCredential,
  Credential,
  CredentialAuditLog,
  CredentialCreateRequest,
  CredentialDefinition,
  CredentialTestResult,
  CredentialUpdateRequest,
  OAuth2AuthStartResponse,
  PreviewTestRequest,
} from '@/lib/types/credential'

export const credentialsApi = {
  listTypes: () => apiFetch<CredentialDefinition[]>('/api/credential-types'),
  getType: (key: string) => apiFetch<CredentialDefinition>(`/api/credential-types/${key}`),

  list: () => apiFetch<Credential[]>('/api/credentials'),
  listCompanyShared: () => apiFetch<CompanySharedCredential[]>('/api/credentials/company-shared'),
  get: (id: string) => apiFetch<Credential>(`/api/credentials/${id}`),
  create: (data: CredentialCreateRequest) =>
    apiFetch<Credential>('/api/credentials', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  update: (id: string, data: CredentialUpdateRequest, version: string) =>
    apiFetch<Credential>(`/api/credentials/${id}`, {
      method: 'PATCH',
      headers: tenantVersionHeader(version),
      body: JSON.stringify(data),
    }),
  delete: (id: string) => apiFetch<void>(`/api/credentials/${id}`, { method: 'DELETE' }),

  test: (id: string) =>
    apiFetch<CredentialTestResult>(`/api/credentials/${id}/test`, { method: 'POST' }),
  previewTest: (data: PreviewTestRequest) =>
    apiFetch<CredentialTestResult>('/api/credentials/preview-test', {
      method: 'POST',
      body: JSON.stringify(data),
    }),

  listAuditLogs: (id: string, limit = 50) =>
    apiFetch<CredentialAuditLog[]>(`/api/credentials/${id}/audit-logs?limit=${limit}`),

  startOAuth2: (id: string, options?: { readonly scope?: string | null }) =>
    apiFetch<OAuth2AuthStartResponse>(`/api/oauth2-credential/auth/${id}`, {
      method: 'POST',
      ...(options?.scope ? { body: JSON.stringify({ scope: options.scope }) } : {}),
    }),

  oauth2CallbackUrl: () => `${API_BASE}/api/oauth2-credential/callback`,
}

export const systemCredentialsApi = {
  list: () => apiFetch<Credential[]>('/api/system-credentials'),
  get: (id: string) => apiFetch<Credential>(`/api/system-credentials/${id}`),
  create: (data: CredentialCreateRequest) =>
    apiFetch<Credential>('/api/system-credentials', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  update: (id: string, data: CredentialUpdateRequest, version: string) =>
    apiFetch<Credential>(`/api/system-credentials/${id}`, {
      method: 'PATCH',
      headers: tenantVersionHeader(version),
      body: JSON.stringify(data),
    }),
  delete: (id: string) => apiFetch<void>(`/api/system-credentials/${id}`, { method: 'DELETE' }),
}
