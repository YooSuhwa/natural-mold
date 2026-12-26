import type { TenantOverviewDetail } from '@/lib/types/tenant-admin'

export const tenantAdminApiMock = {
  tenantAdminApi: {
    rename: vi.fn(),
    getPolicies: vi.fn(),
    getLimits: vi.fn(),
    putPolicies: vi.fn(),
    listPublicationRequests: vi.fn(),
    approvePublication: vi.fn(),
    rejectPublication: vi.fn(),
    listMembers: vi.fn(),
    setMemberStatus: vi.fn(),
    removeMember: vi.fn(),
    replaceRoles: vi.fn(),
    listInvitations: vi.fn(),
    createInvitation: vi.fn(),
    revokeInvitation: vi.fn(),
    resendInvitation: vi.fn(),
  },
}

export const tenantCatalogApiMock = {
  tenantCatalogApi: {
    listModels: vi.fn(),
    putPromptCache: vi.fn(),
    createModel: vi.fn(),
    updateModel: vi.fn(),
    deleteModel: vi.fn(),
    listCredentials: vi.fn(),
    getSearch: vi.fn(),
    probe: vi.fn(),
    createCredential: vi.fn(),
    updateCredential: vi.fn(),
    deleteCredential: vi.fn(),
    getModelRouting: vi.fn(),
    getModelRoutingSummary: vi.fn(),
    putModelRouting: vi.fn(),
    getCatalogPolicy: vi.fn(),
    putCatalogPolicy: vi.fn(),
    getLlmSettings: vi.fn(),
    putLlmSetting: vi.fn(),
  },
}

export const VERSION = '2026-10-18T01:02:03.456789Z'

export function makeOverview(
  access: TenantOverviewDetail['access'],
  overrides: Partial<TenantOverviewDetail> = {},
): TenantOverviewDetail {
  const counts =
    access === 'member'
      ? {}
      : {
          active_member_count: 12,
          organization_count: 3,
          ...(access === 'admin' ? { active_admin_count: 2 } : {}),
        }
  return {
    id: 'tenant-1',
    name: 'Sample Company',
    slug: 'sample-company',
    status: 'active',
    updated_at: VERSION,
    access,
    ...counts,
    ...overrides,
  }
}

export function pending<T>(): Promise<T> {
  return new Promise<T>(() => undefined)
}
