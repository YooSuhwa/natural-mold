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

function mockChatEvent(metadata: Record<string, unknown>) {
  apiFetch.mockResolvedValue({
    items: [
      {
        id: 'event-01',
        actor_type: 'user',
        actor_user_id: 'user-01',
        action: 'conversation.message_send',
        target_type: 'conversation',
        outcome: 'success',
        created_at: '2026-12-02T10:00:00Z',
        metadata,
      },
    ],
    next_cursor: null,
  })
}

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

  it('shows the auditor only typed observations for protected chat input', async () => {
    overview.mockReturnValue({ data: { access: 'auditor' } })
    const version = 'a'.repeat(64)
    mockChatEvent({
      policy_version: version,
      decision: 'allowed',
      observed_counts: { EMAIL: 2, PERSON: 1, PHONE: 'invalid-count', UNRECOGNIZED: 7 },
      body: 'untyped-content',
    })
    render(<CompanyAuditPage />)

    expect(await screen.findByRole('heading', { name: '관찰된 개인정보' })).toBeVisible()
    expect(screen.getByText('허용')).toBeVisible()
    expect(screen.getByText(version)).toBeVisible()
    expect(screen.getByText('이메일')).toBeVisible()
    expect(screen.getByText('2건')).toBeVisible()
    expect(screen.getByText('이름')).toBeVisible()
    expect(screen.getByText('1건')).toBeVisible()
    expect(screen.queryByText(/invalid-count|untyped-content|UNRECOGNIZED/)).not.toBeInTheDocument()
  })

  it.each([true, false])(
    'distinguishes zero findings from an unobserved event (%s)',
    async (checked) => {
      overview.mockReturnValue({ data: { access: 'auditor' } })
      mockChatEvent({
        policy_version: 'b'.repeat(64),
        decision: 'allowed',
        ...(checked && { observed_counts: {} }),
      })
      render(<CompanyAuditPage />)
      expect(await screen.findByText('허용')).toBeVisible()
      const heading = screen.queryByRole('heading', { name: '관찰된 개인정보' })
      if (checked) {
        expect(heading).toBeVisible()
        expect(screen.getByText('없음')).toBeVisible()
      } else {
        expect(heading).not.toBeInTheDocument()
      }
    },
  )

  it('keys the audit list by company and clears it on organization switch', () => {
    const key = auditKeys.list({ scope: { tenantId: 'a' } })
    expect(key).not.toEqual(auditKeys.list({ scope: { tenantId: 'b' } }))
    expect(isRetainedAcrossOrgSwitch(key)).toBe(false)
  })
})
