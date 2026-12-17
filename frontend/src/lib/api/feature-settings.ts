import { apiFetch } from './client'
import { organizationVersionHeader } from './organizations'
import { tenantPath, tenantVersionHeader } from './tenant-admin'
import type { FeatureSettingsView, MySettings, SettingValue } from '@/lib/types/feature-settings'

function featurePath(base: string, key?: string): string {
  return key ? `${base}/features/${encodeURIComponent(key)}` : `${base}/features`
}

function orgPath(orgId: string): string {
  return `/api/orgs/${encodeURIComponent(orgId)}`
}

export const featureSettingsApi = {
  mine: () => apiFetch<MySettings>('/api/me/settings'),
  patchMine: (values: Record<string, SettingValue | null>) =>
    apiFetch<MySettings>('/api/me/settings', {
      method: 'PATCH',
      body: JSON.stringify({ values }),
    }),

  company: (tenantId: string) => apiFetch<FeatureSettingsView>(featurePath(tenantPath(tenantId))),
  putCompany: (tenantId: string, key: string, value: SettingValue | null, version: string) =>
    apiFetch<FeatureSettingsView>(featurePath(tenantPath(tenantId), key), {
      method: 'PUT',
      headers: tenantVersionHeader(version),
      body: JSON.stringify({ value }),
    }),

  organization: (orgId: string) => apiFetch<FeatureSettingsView>(featurePath(orgPath(orgId))),
  putOrganization: (orgId: string, key: string, value: SettingValue | null, version: string) =>
    apiFetch<FeatureSettingsView>(featurePath(orgPath(orgId), key), {
      method: 'PUT',
      headers: organizationVersionHeader(version),
      body: JSON.stringify({ value }),
    }),
}

export type TimezoneView = { timezone: string | null; updated_at?: string }
function timezonePath(orgId?: string) {
  return (orgId ? orgPath(orgId) : '/api/me') + '/execution-timezone'
}
export const timezoneApi = {
  get: (orgId?: string) => apiFetch<TimezoneView>(timezonePath(orgId)),
  save: (value: TimezoneView, orgId?: string) =>
    apiFetch<TimezoneView>(timezonePath(orgId), {
      method: 'PUT',
      headers: orgId && value.updated_at ? organizationVersionHeader(value.updated_at) : {},
      body: JSON.stringify({ timezone: value.timezone }),
    }),
}
