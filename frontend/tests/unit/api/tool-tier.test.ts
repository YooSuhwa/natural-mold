import { apiFetch, apiFetchResponse } from '@/lib/api/client'
import { toolPoliciesApi } from '@/lib/api/guardrails'
import { mcpApi } from '@/lib/api/mcp'
import { toolsApi } from '@/lib/api/tools'

vi.mock('@/lib/api/client', () => ({
  apiFetch: vi.fn(),
  apiFetchResponse: vi.fn(),
  throwApiError: vi.fn(),
}))

const payload = {
  risk_tier: 3,
  tool_fingerprint: 'a'.repeat(64),
}

it('sends exactly the company version read from the policy list', async () => {
  const version = '"2026-12-26T09:18:37.123456+00:00"'
  vi.mocked(apiFetchResponse).mockResolvedValueOnce(
    new Response(JSON.stringify({ policies: [] }), { headers: { ETag: version } }),
  )
  const listed = await toolPoliciesApi.list('tenant')
  expect(listed.version).toBe(version)
  const policy = {
    enabled: null,
    default_mode: null,
    allowed_modes: null,
    rule: null,
    preapprove_tier3: true,
    tool_fingerprint: payload.tool_fingerprint,
  }
  if (!listed.version) throw new Error('Missing ETag')
  await toolPoliciesApi.save('tenant', 'mcp:one', policy, listed.version)
  expect(apiFetch).toHaveBeenCalledWith('/api/tenants/tenant/guardrails/tool-policies/mcp%3Aone', {
    method: 'PUT',
    headers: { 'If-Match': version },
    body: JSON.stringify(policy),
  })
  await toolPoliciesApi.setTier('tenant', 'mcp:one', payload, listed.version)
  expect(apiFetch).toHaveBeenCalledWith('/api/tenants/tenant/guardrails/tool-tiers/mcp%3Aone', {
    method: 'PUT',
    headers: { 'If-Match': version },
    body: JSON.stringify(payload),
  })
})

it('keeps the version associated with the displayed company tool tiers', async () => {
  const version = '"2026-12-26T09:18:37.123456+00:00"'
  vi.mocked(apiFetchResponse).mockResolvedValueOnce(
    new Response(JSON.stringify([{ key: 'mcp:one', effective_tier: 2 }]), {
      headers: { ETag: version },
    }),
  )
  expect(await toolPoliciesApi.targets('tenant')).toEqual([
    { key: 'mcp:one', effective_tier: 2, tierVersion: version },
  ])
})

it('uses the version read with each reviewed resource on a tier increase', async () => {
  const first = '"2026-12-26T09:18:37.123456+00:00"'
  const next = '"2026-12-26T09:18:38.123456+00:00"'
  vi.mocked(apiFetchResponse)
    .mockResolvedValueOnce(
      new Response(JSON.stringify({ tools: [{ id: 'one' }, { id: 'another' }] }), {
        headers: { ETag: first },
      }),
    )
    .mockResolvedValueOnce(new Response(JSON.stringify({ id: 'two' }), { headers: { ETag: next } }))
  const server = await mcpApi.get('service')
  const tool = await toolsApi.get('two')
  expect(server.tools.map((item) => item.tierVersion)).toEqual([first, first])
  expect(tool.tierVersion).toBe(next)
  const reviewed = server.tools[0].tierVersion
  if (!reviewed || !tool.tierVersion) throw new Error('Missing ETag')
  await mcpApi.setToolTier('service', 'one', payload, reviewed)
  await toolsApi.setTier('two', payload, tool.tierVersion)
  const init = { method: 'PUT', body: JSON.stringify(payload) }
  expect(apiFetch).toHaveBeenCalledWith('/api/mcp-servers/service/tools/one/risk-tier', {
    ...init,
    headers: { 'If-Match': first },
  })
  expect(apiFetch).toHaveBeenCalledWith('/api/tools/two/risk-tier', {
    ...init,
    headers: { 'If-Match': next },
  })
})
