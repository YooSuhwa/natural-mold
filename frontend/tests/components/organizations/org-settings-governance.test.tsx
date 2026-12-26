import { render, screen, userEvent, waitFor, within } from '../../test-utils'
import { OrganizationSettingsContent } from '@/features/organizations/components/organization-settings-content'
import { ApiError } from '@/lib/api/errors'
import type { FeatureSettingsView } from '@/lib/types/feature-settings'
import { makeOrganization } from '../../unit/hooks/organization-fixtures'
import {
  governanceApiMock,
  makeLimitView,
  makeOrgView,
  orgApiMock,
  resetGovernanceMocks,
} from './org-admin-mocks'

vi.mock('@/lib/auth/session', () => ({ useSession: () => ({ data: { id: 'admin' } }) }))
vi.mock('@/lib/api/organizations', async () => (await import('./org-admin-mocks')).orgApiMock)
vi.mock(
  '@/lib/api/org-governance',
  async () => (await import('./org-admin-mocks')).governanceApiMock,
)
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
const featureApi = vi.hoisted(() => ({ organization: vi.fn(), putOrganization: vi.fn() }))
vi.mock('@/lib/api/feature-settings', () => ({
  featureSettingsApi: featureApi,
  timezoneApi: { get: async () => ({ timezone: null, updated_at: VERSION }) },
}))

const { meOrganizationsApi, orgAdminApi } = orgApiMock
const api = governanceApiMock.orgGovernanceApi
const VERSION = '2026-10-16T00:00:00Z'
const WORKSPACE = 'chat.workspace'
const WORKSPACE_LABEL = '대화 작업공간 재사용'

function workspaceFeatures(stored: boolean | null): FeatureSettingsView {
  return {
    updated_at: VERSION,
    history: [],
    features: [
      {
        key: WORKSPACE,
        value: stored ?? false,
        source: stored === null ? 'default' : 'organization',
        blocked_by: stored ? null : 'organization',
        reason: stored ? null : 'organization_off',
        stored,
        own: stored ?? false,
        allowed_above: true,
      },
    ],
  }
}

describe('OrganizationSettingsContent governance sections (S08)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    resetGovernanceMocks()
    meOrganizationsApi.list.mockResolvedValue([makeOrganization({ roles: ['admin'] })])
    orgAdminApi.get.mockResolvedValue(makeOrgView())
    featureApi.organization.mockResolvedValue(workspaceFeatures(null))
  })

  it('keeps provider readiness separate from the defaults of future web tools', async () => {
    api.getReadiness.mockResolvedValue({
      providers: {
        tavily: { ready: false, reason: 'price_required' },
        searxng: { ready: true, reason: null },
      },
      remaining: 6,
      resets_at: '2026-11-01T00:00:00Z',
    })
    render(<OrganizationSettingsContent />)
    expect(await screen.findByText('회사 관리자가 검색 단가를 설정해야 합니다.')).toBeVisible()
    expect(screen.getByText(/Tavily · 사용 불가 · 검색 비용은 회사가 부담합니다/)).toBeVisible()
    expect(screen.getByText(/SearXNG · 사용 가능 · 조직이 승인한 주소/)).toBeVisible()
    expect(screen.getByRole('switch', { name: '일반 채팅에서 검색 허용' })).toHaveAttribute(
      'aria-checked',
      'false',
    )
    expect(api.putWeb).not.toHaveBeenCalled()
  })

  it('saves the configured search order, endpoint and monthly budget against its version', async () => {
    const policy = {
      providers: ['searxng', 'tavily'],
      searxng_endpoint: 'https://search.example.com/search',
      monthly_attempt_limit: 250,
    }
    api.getResearchSearch.mockResolvedValue({ policy, updated_at: VERSION })
    render(<OrganizationSettingsContent />)
    expect(await screen.findByLabelText('제공자와 호출 순서')).toHaveTextContent('SearXNG 먼저')
    const endpoint = screen.getByLabelText('SearXNG 검색 주소(HTTPS)')
    expect(endpoint).toHaveValue(policy.searxng_endpoint)
    const limit = screen.getByLabelText('월 호출 한도')
    await userEvent.clear(limit)
    await userEvent.type(limit, '40')
    await userEvent.click(screen.getByRole('button', { name: '검색 정책 저장' }))
    expect(api.putResearchSearch).toHaveBeenCalledWith(
      'org-1',
      { ...policy, monthly_attempt_limit: 40 },
      VERSION,
    )
  })

  it('saves the public-link policy with the organization version', async () => {
    orgAdminApi.update.mockResolvedValue(makeOrgView())
    render(<OrganizationSettingsContent />)

    await userEvent.click(await screen.findByRole('switch', { name: '대화 공개 링크 허용' }))
    await userEvent.click(screen.getByRole('button', { name: '정책 저장' }))
    expect(orgAdminApi.update).not.toHaveBeenCalled()
    await userEvent.click(screen.getByRole('button', { name: '정책 적용' }))

    expect(orgAdminApi.update).toHaveBeenCalledWith(
      'org-1',
      {
        settings: {
          default_member_role: 'member',
          registration_policy: null,
          allow_public_share_links: false,
        },
      },
      VERSION,
    )
  })

  it.each([
    { savedConsent: null, expected: true },
    { savedConsent: true, expected: false },
  ])(
    'updates workspace consent from $savedConsent to $expected with the version',
    async ({ savedConsent, expected }) => {
      featureApi.organization.mockResolvedValue(workspaceFeatures(savedConsent))
      featureApi.putOrganization.mockResolvedValue(workspaceFeatures(expected))
      render(<OrganizationSettingsContent />)

      const workspace = await screen.findByRole('switch', { name: WORKSPACE_LABEL })
      expect(workspace).toHaveAttribute('aria-checked', String(savedConsent ?? false))
      const save = screen.getByRole('button', { name: '정책 저장' })
      expect(save).toBeDisabled()
      await userEvent.click(workspace)
      expect(featureApi.putOrganization).toHaveBeenCalledWith('org-1', WORKSPACE, expected, VERSION)
      expect(orgAdminApi.update).not.toHaveBeenCalled()
    },
  )

  it('previews deletions before a shorter retention is saved, then confirms', async () => {
    api.putRetention
      .mockResolvedValueOnce({
        saved: false,
        preview: {
          conversations: 1240,
          agents: 0,
          removed_member_conversations: 0,
          removed_member_memories: 0,
          audit_events: 0,
          expired_memories: 7,
        },
        policy: {
          conversation_days: null,
          archive_days: 0,
          agent_trash_days: 30,
          removed_member_days: 30,
          experience_memory_days: 'default',
          updated_at: VERSION,
        },
      })
      .mockResolvedValueOnce({
        saved: true,
        preview: null,
        policy: {
          conversation_days: 90,
          archive_days: 0,
          agent_trash_days: 30,
          removed_member_days: 30,
          experience_memory_days: 'default',
          updated_at: 'v2',
        },
      })
    render(<OrganizationSettingsContent />)

    await userEvent.click(await screen.findByRole('checkbox', { name: '대화 기록 무기한 보존' }))
    const days = screen.getByLabelText('대화 기록 보존(일)')
    await userEvent.clear(days)
    await userEvent.type(days, '90')
    await userEvent.click(screen.getByRole('button', { name: '보존 정책 저장' }))

    const dialog = await screen.findByRole('alertdialog')
    expect(within(dialog).getByText(/대화 1240건/)).toBeInTheDocument()
    expect(within(dialog).getByText(/기간이 지난 기억 7건/)).toBeInTheDocument()
    expect(api.putRetention).toHaveBeenLastCalledWith(
      'org-1',
      {
        conversation_days: 90,
        archive_days: 0,
        agent_trash_days: 30,
        removed_member_days: 30,
        experience_memory_days: 'default',
        confirm: false,
      },
      VERSION,
    )
    await userEvent.click(within(dialog).getByRole('button', { name: '줄이고 저장' }))
    await waitFor(() =>
      expect(api.putRetention).toHaveBeenLastCalledWith(
        'org-1',
        {
          conversation_days: 90,
          archive_days: 0,
          agent_trash_days: 30,
          removed_member_days: 30,
          experience_memory_days: 'default',
          confirm: true,
        },
        VERSION,
      ),
    )
  })

  it('sends the experience-memory period back with every retention save', async () => {
    api.getRetention.mockResolvedValue({
      conversation_days: null,
      archive_days: 0,
      agent_trash_days: 30,
      removed_member_days: 30,
      experience_memory_days: 120,
      updated_at: VERSION,
    })
    api.putRetention.mockResolvedValue({
      saved: true,
      preview: null,
      policy: {
        conversation_days: null,
        archive_days: 0,
        agent_trash_days: 30,
        removed_member_days: 30,
        experience_memory_days: 400,
        updated_at: 'v2',
      },
    })
    render(<OrganizationSettingsContent />)

    const days = await screen.findByLabelText('경험 기억 보존(일)')
    expect(days).toHaveValue('120')
    await userEvent.clear(days)
    await userEvent.type(days, '20')
    expect(screen.getByRole('button', { name: '보존 정책 저장' })).toBeDisabled()
    await userEvent.clear(days)
    await userEvent.type(days, '400')
    await userEvent.click(screen.getByRole('button', { name: '보존 정책 저장' }))
    expect(api.putRetention).toHaveBeenCalledWith(
      'org-1',
      {
        conversation_days: null,
        archive_days: 0,
        agent_trash_days: 30,
        removed_member_days: 30,
        experience_memory_days: 400,
        confirm: false,
      },
      VERSION,
    )
  })

  it('validates retention for new archives and lets an admin turn it off during an operator pause', async () => {
    const policy = {
      conversation_days: null,
      agent_trash_days: 30,
      removed_member_days: 30,
      experience_memory_days: 'default',
      archive_days: 3650,
    }
    const view = { ...policy, archive_writes_available: false, updated_at: VERSION }
    api.getRetention.mockResolvedValue(view)
    const after = { ...view, archive_days: 0, updated_at: 'v2' }
    api.putRetention.mockImplementation(async () => {
      api.getRetention.mockResolvedValue(after)
      return { saved: true, preview: null, policy: after }
    })
    render(<OrganizationSettingsContent />)
    const days = await screen.findByLabelText('요약 전 원문 보관(일)')
    expect(days).toHaveValue('3650')
    expect(screen.getByText(/운영자가 원문 보관을 중지했습니다/)).toBeVisible()
    const save = screen.getByRole('button', { name: '보존 정책 저장' })
    await userEvent.clear(days)
    await userEvent.type(days, '3651')
    expect(save).toBeDisabled()
    await userEvent.clear(days)
    await userEvent.type(days, '0')
    await userEvent.click(save)
    expect(api.putRetention).toHaveBeenCalledWith(
      'org-1',
      { ...policy, archive_days: 0, confirm: false },
      VERSION,
    )
    await waitFor(() =>
      expect(screen.getByRole('button', { name: '보존 정책 저장' })).toBeDisabled(),
    )
    expect(screen.getByLabelText('요약 전 원문 보관(일)')).toHaveValue('0')
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  })

  it('blocks out-of-range retention days', async () => {
    render(<OrganizationSettingsContent />)
    const trash = await screen.findByLabelText('에이전트 휴지통 기간(일)')
    await userEvent.clear(trash)
    await userEvent.type(trash, '120')
    expect(screen.getByText('허용 범위를 벗어났습니다.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '보존 정책 저장' })).toBeDisabled()
  })

  it('shows org usage and saves the member default limit under the org limit', async () => {
    api.getLimits.mockResolvedValue(makeLimitView({ held: '0.00001234' }))
    api.putMemberDefault.mockResolvedValue(makeLimitView({ default_member_limit: '20' }))
    render(<OrganizationSettingsContent />)

    expect(await screen.findByText('이번 달 사용 $12.50 / 한도 $100.00')).toBeInTheDocument()
    expect(screen.getByText(/사용 중 \$0\.00001234/)).toBeVisible()
    for (const name of ['검색 정책 저장', '보존 정책 저장', '기본 한도 저장']) {
      expect(await screen.findByRole('button', { name, exact: true })).not.toHaveClass(
        'bg-primary-strong',
      )
    }
    await userEvent.click(screen.getByRole('checkbox', { name: '구성원 기본 월간 한도' }))
    const input = screen.getByLabelText('구성원 기본 월간 한도 금액(USD)')
    await userEvent.type(input, '200')
    expect(screen.getByText('상위 월간 한도를 초과했어요.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '기본 한도 저장' })).toBeDisabled()
    await userEvent.clear(input)
    await userEvent.type(input, '20')
    await userEvent.click(screen.getByRole('button', { name: '기본 한도 저장' }))
    expect(api.putMemberDefault).toHaveBeenCalledWith('org-1', { month: '20' }, 'policy-version')
  })

  it('is read-only for members and hides usage limits (fail closed)', async () => {
    meOrganizationsApi.list.mockResolvedValue([makeOrganization({ roles: ['builder'] })])
    orgAdminApi.get.mockResolvedValue(makeOrgView({ permissions: [] }))
    render(<OrganizationSettingsContent />)

    expect(await screen.findByRole('switch', { name: '대화 공개 링크 허용' })).toHaveAttribute(
      'aria-disabled',
      'true',
    )
    expect(await screen.findByRole('switch', { name: WORKSPACE_LABEL })).toHaveAttribute(
      'aria-disabled',
      'true',
    )
    expect(screen.queryByRole('button', { name: '정책 저장' })).not.toBeInTheDocument()
    expect(await screen.findByLabelText('에이전트 휴지통 기간(일)')).toBeDisabled()
    expect(screen.queryByText('사용 한도')).not.toBeInTheDocument()
    expect(api.getLimits).not.toHaveBeenCalled()
  })

  it('renders the shared error state when a section fails to load', async () => {
    api.getRetention.mockRejectedValue(new ApiError(503, 'authz_unavailable', 'down'))
    render(<OrganizationSettingsContent />)
    expect(await screen.findByRole('alert')).toHaveAttribute('data-error-kind', 'authz_unavailable')
  })
})
