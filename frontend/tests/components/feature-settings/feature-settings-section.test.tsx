import { render, screen, userEvent, waitFor } from '../../test-utils'
import {
  CompanyFeaturesSection,
  OrganizationFeaturesSection,
} from '@/features/feature-settings/components/feature-settings-section'
import { CHAT_STEER, useFeatureEnabled } from '@/lib/hooks/use-feature-settings'
import type { FeatureRow, FeatureSettingsView } from '@/lib/types/feature-settings'

const api = vi.hoisted(() => ({
  mine: vi.fn(),
  patchMine: vi.fn(),
  company: vi.fn(),
  putCompany: vi.fn(),
  organization: vi.fn(),
  putOrganization: vi.fn(),
}))

vi.mock('@/lib/api/feature-settings', () => ({ featureSettingsApi: api }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const VERSION = '2026-11-28T00:00:00Z'

function view(row: Partial<FeatureRow>, history: FeatureSettingsView['history'] = []) {
  return {
    features: [
      {
        key: CHAT_STEER,
        value: false,
        source: 'default',
        blocked_by: 'company',
        reason: 'company_off',
        stored: null,
        own: false,
        allowed_above: true,
        ...row,
      },
    ],
    history,
    updated_at: VERSION,
  } satisfies FeatureSettingsView
}

describe('feature settings sections', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.mine.mockResolvedValue({ settings: [] })
  })

  it('lets a company admin turn a feature on', async () => {
    api.company.mockResolvedValue(view({}))
    api.putCompany.mockResolvedValue(
      view({ value: true, source: 'company', stored: true, own: true }),
    )
    render(<CompanyFeaturesSection tenantId="tenant-1" canEdit />)

    const toggle = await screen.findByTestId(`feature-${CHAT_STEER}`)
    expect(toggle).not.toBeChecked()
    // The company's own default is not a block from above, so no reason is shown.
    expect(screen.queryByTestId(`feature-${CHAT_STEER}-reason`)).not.toBeInTheDocument()
    await userEvent.click(toggle)

    expect(api.putCompany).toHaveBeenCalledWith('tenant-1', CHAT_STEER, true, VERSION)
  })

  it('shows an organization why it cannot turn on what the company has off', async () => {
    api.organization.mockResolvedValue(view({ allowed_above: false }))
    render(<OrganizationFeaturesSection orgId="org-1" canEdit />)

    const toggle = await screen.findByTestId(`feature-${CHAT_STEER}`)
    expect(toggle).toHaveAttribute('aria-disabled', 'true')
    expect(screen.getByTestId(`feature-${CHAT_STEER}-reason`)).toHaveTextContent(
      '회사 설정에서 꺼져 있습니다.',
    )
  })

  it('shows the operator stop and lets the organization go back to the company setting', async () => {
    api.organization.mockResolvedValue(
      view(
        {
          value: false,
          source: 'operator',
          blocked_by: 'operator',
          reason: 'operator_stop',
          stored: false,
        },
        [
          {
            key: CHAT_STEER,
            before: null,
            after: false,
            actor_email: 'admin@example.test',
            at: '2026-11-27T03:00:00Z',
          },
        ],
      ),
    )
    api.putOrganization.mockResolvedValue(view({ value: true, source: 'company' }))
    render(<OrganizationFeaturesSection orgId="org-1" canEdit />)

    expect(await screen.findByTestId(`feature-${CHAT_STEER}-reason`)).toHaveTextContent(
      '운영자가 이 기능을 일시 중지했습니다.',
    )
    expect(screen.getByText(/admin@example\.test.*기본값 → 끔/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: '회사 설정 따르기' }))

    expect(api.putOrganization).toHaveBeenCalledWith('org-1', CHAT_STEER, null, VERSION)
  })

  it('shows a saved company switch as off during an operator stop', async () => {
    api.company.mockResolvedValue(
      view({
        source: 'operator',
        blocked_by: 'operator',
        reason: 'operator_stop',
        own: true,
        stored: true,
        allowed_above: false,
      }),
    )
    render(<CompanyFeaturesSection tenantId="tenant-1" canEdit />)

    const toggle = await screen.findByTestId(`feature-${CHAT_STEER}`)
    expect(toggle).not.toBeChecked()
    expect(screen.getByTestId(`feature-${CHAT_STEER}-reason`)).toHaveTextContent(
      '운영자가 이 기능을 일시 중지했습니다.',
    )
  })

  it('is read-only for members', async () => {
    api.company.mockResolvedValue(view({ value: true, source: 'company', stored: true, own: true }))
    render(<CompanyFeaturesSection tenantId="tenant-1" canEdit={false} />)

    const toggle = await screen.findByTestId(`feature-${CHAT_STEER}`)
    expect(toggle).toBeChecked()
    expect(toggle).toHaveAttribute('aria-disabled', 'true')
    expect(screen.queryByRole('button', { name: '기본값으로 되돌리기' })).not.toBeInTheDocument()
  })
})

function Probe() {
  return <span data-testid="steer">{String(useFeatureEnabled(CHAT_STEER))}</span>
}

describe('useFeatureEnabled', () => {
  it('is off until the server says the feature is on', async () => {
    api.mine.mockResolvedValue({
      settings: [
        {
          key: CHAT_STEER,
          value: true,
          source: 'default',
          blocked_by: null,
          reason: null,
          choices: [false, true],
          editable: false,
        },
      ],
    })
    render(<Probe />)

    expect(screen.getByTestId('steer')).toHaveTextContent('false')
    await waitFor(() => expect(screen.getByTestId('steer')).toHaveTextContent('true'))
  })

  it('stays off when the settings cannot be read', async () => {
    api.mine.mockRejectedValue(new Error('offline'))
    render(<Probe />)

    await waitFor(() => expect(api.mine).toHaveBeenCalled())
    expect(screen.getByTestId('steer')).toHaveTextContent('false')
  })
})
