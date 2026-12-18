import { throwApiError } from './errors'
import { apiFetch, apiFetchResponse } from './client'
import { organizationVersionHeader } from './organizations'
import type { DirectoryPage, DirectoryQuery } from '@/lib/types/organization'
import type {
  CatalogImpactView,
  CatalogKind,
  CatalogOverride,
  CatalogPolicyView,
  InvitationCreate,
  InvitationCreated,
  InvitationView,
  OrgRetentionUpdate,
  OrgRetentionView,
  OrgRetentionWrite,
  WebPolicy,
  WebPolicyView,
  ResearchReadiness,
  ResearchSearchPolicy,
  ResearchSearchPolicyView,
  UsageLimitView,
  VersionedUsageLimit,
  MemberLimitChanges,
} from '@/lib/types/org-governance'

async function readPolicy(path: string): Promise<VersionedUsageLimit> {
  const response = await apiFetchResponse(path)
  if (!response.ok) await throwApiError(response, 'UNKNOWN_ERROR')
  const view: UsageLimitView = await response.json()
  const tag = response.headers.get('ETag')
  return { ...view, version: tag?.match(/^"([^"]+)"$/)?.[1] ?? null }
}

function orgPath(orgId: string): string {
  return `/api/orgs/${encodeURIComponent(orgId)}`
}

function pageQuery(query: DirectoryQuery): string {
  const params = new URLSearchParams()
  if (query.cursor) params.set('cursor', query.cursor)
  if (query.limit) params.set('limit', String(query.limit))
  const qs = params.toString()
  return qs ? `?${qs}` : ''
}

export const orgGovernanceApi = {
  getRetention: (orgId: string) => apiFetch<OrgRetentionView>(`${orgPath(orgId)}/retention`),
  putRetention: (orgId: string, data: OrgRetentionUpdate, version: string) =>
    apiFetch<OrgRetentionWrite>(`${orgPath(orgId)}/retention`, {
      method: 'PUT',
      headers: organizationVersionHeader(version),
      body: JSON.stringify(data),
    }),

  getWeb: (orgId: string) => apiFetch<WebPolicyView>(`${orgPath(orgId)}/research-web-policy`),
  getReadiness: (orgId: string) =>
    apiFetch<ResearchReadiness>(`${orgPath(orgId)}/research-readiness`),
  putWeb: (orgId: string, data: WebPolicy, version: string) =>
    apiFetch<WebPolicyView>(`${orgPath(orgId)}/research-web-policy`, {
      method: 'PUT',
      headers: organizationVersionHeader(version),
      body: JSON.stringify(data),
    }),
  getResearchSearch: (orgId: string) =>
    apiFetch<ResearchSearchPolicyView>(`${orgPath(orgId)}/research-search-policy`),
  putResearchSearch: (orgId: string, data: ResearchSearchPolicy, version: string) =>
    apiFetch<ResearchSearchPolicyView>(`${orgPath(orgId)}/research-search-policy`, {
      method: 'PUT',
      headers: organizationVersionHeader(version),
      body: JSON.stringify(data),
    }),

  getLimits: (orgId: string) => readPolicy(`${orgPath(orgId)}/limits`),
  putMemberDefault: (orgId: string, limits: MemberLimitChanges, version: string) =>
    apiFetch<UsageLimitView>(`${orgPath(orgId)}/limits`, {
      method: 'PUT',
      headers: organizationVersionHeader(version),
      body: JSON.stringify({
        default_member_limit: limits.month,
        default_member_weekly_limit: limits.week,
      }),
    }),
  getUserLimit: (orgId: string, userId: string) => {
    const params = new URLSearchParams({ scope: 'user', id: userId, org_id: orgId })
    return readPolicy(`/api/usage-limits?${params.toString()}`)
  },
  putUserLimit: (orgId: string, userId: string, limits: MemberLimitChanges, version: string) => {
    const params = new URLSearchParams({ scope: 'user', id: userId, org_id: orgId })
    return apiFetch<UsageLimitView>(`/api/usage-limits?${params.toString()}`, {
      method: 'PUT',
      headers: organizationVersionHeader(version),
      body: JSON.stringify({ monthly_spend_limit: limits.month, weekly_spend_limit: limits.week }),
    })
  },

  getCatalog: (orgId: string) => apiFetch<CatalogPolicyView>(`${orgPath(orgId)}/catalog-policy`),
  putCatalog: (orgId: string, items: CatalogOverride[], version: string) =>
    apiFetch<CatalogPolicyView>(`${orgPath(orgId)}/catalog-policy`, {
      method: 'PUT',
      headers: organizationVersionHeader(version),
      body: JSON.stringify({ items }),
    }),
  catalogImpact: (orgId: string, type: CatalogKind, id: string) => {
    const params = new URLSearchParams({ type, id })
    return apiFetch<CatalogImpactView>(
      `${orgPath(orgId)}/catalog-policy/impact?${params.toString()}`,
    )
  },

  listInvitations: (orgId: string, query: DirectoryQuery = {}) =>
    apiFetch<DirectoryPage<InvitationView>>(`${orgPath(orgId)}/invitations${pageQuery(query)}`),
  createInvitation: (orgId: string, data: InvitationCreate) =>
    apiFetch<InvitationCreated>(`${orgPath(orgId)}/invitations`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  revokeInvitation: (orgId: string, invitationId: string) =>
    apiFetch<void>(`${orgPath(orgId)}/invitations/${encodeURIComponent(invitationId)}`, {
      method: 'DELETE',
    }),
  resendInvitation: (orgId: string, invitationId: string) =>
    apiFetch<InvitationCreated>(
      `${orgPath(orgId)}/invitations/${encodeURIComponent(invitationId)}/resend`,
      { method: 'POST' },
    ),
}
