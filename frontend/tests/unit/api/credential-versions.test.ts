import { describe, expect, it, vi } from 'vitest'

const { apiFetch } = vi.hoisted(() => ({ apiFetch: vi.fn() }))
vi.mock('@/lib/api/client', () => ({ apiFetch }))

import { credentialsApi, systemCredentialsApi } from '@/lib/api/credentials'
import { tenantCatalogApi } from '@/lib/api/tenant-catalog'

describe('conditional credential writes', () => {
  const version = '2026-12-26T01:02:03.123456Z'
  const patch = { expires_on: null }
  const sent = {
    method: 'PATCH',
    headers: { 'If-Match': '"2026-12-26T01:02:03.123456+00:00"' },
    body: JSON.stringify(patch),
  }
  it('sends the exact version the user viewed without putting it in the payload', async () => {
    await credentialsApi.update('personal', patch, version)
    expect(apiFetch).toHaveBeenCalledWith('/api/credentials/personal', sent)
    await systemCredentialsApi.update('system', patch, version)
    expect(apiFetch).toHaveBeenCalledWith('/api/system-credentials/system', sent)
    await tenantCatalogApi.updateCredential('tenant', 'shared', patch, version)
    expect(apiFetch).toHaveBeenCalledWith('/api/tenants/tenant/credentials/shared', sent)
  })
})
