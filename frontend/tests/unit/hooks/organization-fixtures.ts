import type { OrganizationSummary } from '@/lib/types/organization'

export function makeOrganization(
  overrides: Partial<OrganizationSummary> = {},
): OrganizationSummary {
  return {
    id: 'org-1',
    name: 'Alpha',
    slug: 'alpha',
    tenant_id: 'tenant-1',
    tenant_name: 'Sample Company',
    tenant_status: 'active',
    is_default: true,
    is_active: true,
    roles: ['admin'],
    capabilities: [],
    ...overrides,
  }
}
