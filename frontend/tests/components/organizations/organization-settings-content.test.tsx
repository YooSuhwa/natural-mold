import { render, screen, userEvent, waitFor } from '../../test-utils'
import { OrganizationSettingsContent } from '@/features/organizations/components/organization-settings-content'
import { ApiError } from '@/lib/api/errors'
import { makeOrganization } from '../../unit/hooks/organization-fixtures'
import { makeOrgView, orgApiMock, resetGovernanceMocks } from './org-admin-mocks'

vi.mock('@/lib/api/organizations', async () => (await import('./org-admin-mocks')).orgApiMock)
vi.mock(
  '@/lib/api/org-governance',
  async () => (await import('./org-admin-mocks')).governanceApiMock,
)
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const { meOrganizationsApi, orgAdminApi, tenantOrganizationsApi } = orgApiMock

describe('OrganizationSettingsContent', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    resetGovernanceMocks()
    meOrganizationsApi.list.mockResolvedValue([makeOrganization()])
  })

  it('renames with the org version and surfaces stale_version after refetching', async () => {
    orgAdminApi.get
      .mockResolvedValueOnce(makeOrgView())
      .mockResolvedValue(makeOrgView({ name: 'Alpha (by someone else)', updated_at: 'v2' }))
    orgAdminApi.update.mockRejectedValue(new ApiError(409, 'stale_version', 'stale'))
    render(<OrganizationSettingsContent />)

    const input = await screen.findByLabelText('이름')
    await userEvent.clear(input)
    await userEvent.type(input, 'Renamed')
    await userEvent.click(screen.getByRole('button', { name: '이름 저장' }))

    expect(orgAdminApi.update).toHaveBeenCalledWith(
      'org-1',
      { name: 'Renamed' },
      '2026-10-16T00:00:00Z',
    )
    await waitFor(() => expect(orgAdminApi.get).toHaveBeenCalledTimes(2))
    expect(await screen.findByDisplayValue('Renamed')).toBeInTheDocument()
    expect(await screen.findByText(/Alpha \(by someone else\)/)).toBeVisible()
    expect(orgAdminApi.update).toHaveBeenCalledTimes(1)
    await userEvent.click(screen.getByRole('button', { name: '이름 저장' }))
    expect(orgAdminApi.update).toHaveBeenCalledTimes(1)
    await userEvent.click(screen.getByRole('button', { name: '내 입력으로 저장' }))
    await waitFor(() =>
      expect(orgAdminApi.update).toHaveBeenLastCalledWith('org-1', { name: 'Renamed' }, 'v2'),
    )
    expect(
      screen.getByText('다른 사람이 먼저 변경했습니다. 최신 내용을 불러왔으니 다시 시도해 주세요.'),
    ).toBeInTheDocument()
  })

  it('keeps the policy draft through rename and uses the refreshed version after review', async () => {
    const next = makeOrgView({ name: 'Beta', updated_at: 'v2' })
    orgAdminApi.get.mockResolvedValueOnce(makeOrgView()).mockResolvedValue(next)
    orgAdminApi.update.mockResolvedValue(next)
    render(<OrganizationSettingsContent />)
    const control = await screen.findByRole('switch', { name: '대화 공개 링크 허용' })
    await userEvent.click(control)
    const name = screen.getByLabelText('이름')
    await userEvent.clear(name)
    await userEvent.type(name, ' Beta ')
    await userEvent.click(screen.getByRole('button', { name: '이름 저장' }))
    await waitFor(() => expect(orgAdminApi.get).toHaveBeenCalledTimes(2))
    expect(screen.getByRole('switch', { name: '대화 공개 링크 허용' })).toHaveAttribute(
      'aria-checked',
      'false',
    )
    await userEvent.click(screen.getByRole('button', { name: '정책 저장' }))
    await userEvent.keyboard('{Escape}')
    expect(orgAdminApi.update).toHaveBeenCalledTimes(1)
    await userEvent.click(screen.getByRole('button', { name: '정책 저장' }))
    await userEvent.click(screen.getByRole('button', { name: '정책 적용' }))
    await waitFor(() =>
      expect(orgAdminApi.update).toHaveBeenLastCalledWith(
        'org-1',
        {
          settings: {
            default_member_role: 'member',
            registration_policy: null,
            allow_public_share_links: false,
          },
        },
        'v2',
      ),
    )
  })

  it('archives only after the exact name is typed', async () => {
    orgAdminApi.get.mockResolvedValue(makeOrgView())
    tenantOrganizationsApi.archive.mockResolvedValue({})
    render(<OrganizationSettingsContent />)

    await userEvent.click(await screen.findByRole('button', { name: '조직 보관' }))
    const submit = await screen.findByRole('button', { name: '보관' })
    const confirm = screen.getByLabelText('조직 이름 입력: Alpha')
    await userEvent.type(confirm, 'alpha')
    expect(submit).toBeDisabled()
    await userEvent.clear(confirm)
    await userEvent.type(confirm, 'Alpha')
    await userEvent.click(submit)

    await waitFor(() =>
      expect(tenantOrganizationsApi.archive).toHaveBeenCalledWith(
        'tenant-1',
        'org-1',
        { confirm_name: 'Alpha' },
        '2026-10-16T00:00:00Z',
      ),
    )
  })

  it('is read-only without policy permission', async () => {
    meOrganizationsApi.list.mockResolvedValue([makeOrganization({ roles: ['builder'] })])
    orgAdminApi.get.mockResolvedValue(makeOrgView({ permissions: [] }))
    render(<OrganizationSettingsContent />)
    expect(await screen.findByLabelText('이름')).toBeDisabled()
    expect(screen.queryByRole('button', { name: '이름 저장' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '조직 보관' })).not.toBeInTheDocument()
  })

  it('offers no archive control for the default organization (Policy A)', async () => {
    orgAdminApi.get.mockResolvedValue(makeOrgView({ is_default: true }))
    render(<OrganizationSettingsContent />)
    expect(await screen.findByLabelText('이름')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '조직 보관' })).not.toBeInTheDocument()
  })
})
