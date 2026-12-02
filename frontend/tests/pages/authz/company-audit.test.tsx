import CompanyAuditPage from '@/app/settings/company/audit/page'
import { auditKeys } from '@/lib/hooks/use-audit-events'
import { isRetainedAcrossOrgSwitch } from '@/lib/query-keys/organizations'
import { makeOrganization } from '../../unit/hooks/organization-fixtures'
import { render, screen, userEvent, waitFor } from '../../test-utils'

const apiFetch = vi.hoisted(() => vi.fn())
const overview = vi.hoisted(() => vi.fn())
vi.mock('@/lib/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api/client')>()),
  apiFetch,
}))
vi.mock('@/lib/hooks/use-organizations', () => ({
  useActiveOrganization: () => ({ activeOrganization: makeOrganization(), isLoading: false }),
  useTenantOverview: () => overview(),
}))

describe('company audit access and scope', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    apiFetch.mockResolvedValue({ items: [], next_cursor: null })
  })

  it.each(['admin', 'auditor'])(
    'loads the current company summary for a company %s',
    async (access) => {
      overview.mockReturnValue({ data: { access } })
      render(<CompanyAuditPage />)
      const endpoint = '/api/tenants/tenant-1/audit-events?view=summary&limit=50'
      await waitFor(() => expect(apiFetch).toHaveBeenCalledWith(endpoint))
      const actionInput = screen.getByRole('textbox', { name: '기능' })
      await userEvent.type(actionInput, 'conversation_gate.policy_update')
      await userEvent.click(screen.getByRole('button', { name: '필터 적용' }))
      await waitFor(() =>
        expect(apiFetch).toHaveBeenCalledWith(`${endpoint}&action=conversation_gate.policy_update`),
      )
    },
  )

  it.each([
    { data: { access: 'member' } },
    { data: undefined, isLoading: true },
    { data: { access: 'admin' }, isError: true, error: new Error('unavailable') },
  ])('keeps direct access closed until current audit authority is available', (state) => {
    overview.mockReturnValue(state)
    render(<CompanyAuditPage />)
    expect(apiFetch).not.toHaveBeenCalled()
  })

  it('keys the audit list by company and clears it on organization switch', () => {
    const key = auditKeys.list({ scope: { tenantId: 'a' } })
    expect(key).not.toEqual(auditKeys.list({ scope: { tenantId: 'b' } }))
    expect(isRetainedAcrossOrgSwitch(key)).toBe(false)
  })
})
