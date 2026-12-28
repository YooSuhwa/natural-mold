import { apiFetch } from './client'
import type {
  BindableResourceType,
  CredentialBinding,
  CredentialMode,
  CredentialModeResult,
} from '@/lib/types/readiness'

const BASE = '/api/credential-bindings'

function path(resourceType: BindableResourceType, resourceId: string): string {
  return `${BASE}/${resourceType}/${encodeURIComponent(resourceId)}`
}

export const credentialBindingsApi = {
  list: (resourceType?: BindableResourceType) =>
    apiFetch<CredentialBinding[]>(resourceType ? `${BASE}?resource_type=${resourceType}` : BASE),
  bind: (resourceType: BindableResourceType, resourceId: string, credentialId: string) =>
    apiFetch<CredentialBinding>(path(resourceType, resourceId), {
      method: 'PUT',
      body: JSON.stringify({ credential_id: credentialId }),
    }),
  bindProfile: (
    resourceType: BindableResourceType,
    resourceId: string,
    profileId: string,
    isDefault: boolean,
    version: string,
  ) =>
    apiFetch<CredentialBinding>(path(resourceType, resourceId), {
      method: 'PUT',
      headers: { 'If-Match': version },
      body: JSON.stringify({ profile_id: profileId, is_default: isDefault }),
    }),
  unbind: (
    resourceType: BindableResourceType,
    resourceId: string,
    ...choice: [] | [profileId: string, version: string]
  ) => {
    const [profileId, version] = choice
    const suffix = profileId ? `?profile_id=${encodeURIComponent(profileId)}` : ''
    return apiFetch<void>(path(resourceType, resourceId) + suffix, {
      method: 'DELETE',
      ...(version ? { headers: { 'If-Match': version } } : {}),
    })
  },
  setMode: (
    resourceType: BindableResourceType,
    resourceId: string,
    mode: CredentialMode,
    definitionKey?: string | null,
  ) =>
    apiFetch<CredentialModeResult>(
      `/api/${resourceType === 'tool' ? 'tools' : 'mcp-servers'}/${encodeURIComponent(resourceId)}/credential-mode`,
      {
        method: 'PUT',
        body: JSON.stringify({
          credential_mode: mode,
          ...(definitionKey ? { credential_definition_key: definitionKey } : {}),
        }),
      },
    ),
}
