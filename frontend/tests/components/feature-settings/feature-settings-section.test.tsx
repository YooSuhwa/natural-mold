import { render, screen, userEvent, waitFor } from '../../test-utils'
import {
  CompanyFeaturesSection,
  OrganizationFeaturesSection,
} from '@/features/feature-settings/components/feature-settings-section'
import { CHAT_STEER, useFeatureEnabled } from '@/lib/hooks/use-feature-settings'
import type { FeatureRow, FeatureSettingsView, LimitRow } from '@/lib/types/feature-settings'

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

  it('says which feature has to be on first, at the layer that has it off too', async () => {
    api.company.mockResolvedValue(
      view({
        key: 'agents.async_subagents',
        blocked_by: 'company',
        reason: 'requires:chat.work_notifications',
        allowed_above: false,
      }),
    )
    render(<CompanyFeaturesSection tenantId="tenant-1" canEdit />)

    const toggle = await screen.findByTestId('feature-agents.async_subagents')
    expect(screen.getByText('백그라운드 서브에이전트')).toBeInTheDocument()
    expect(toggle).toHaveAttribute('aria-disabled', 'true')
    expect(screen.getByTestId('feature-agents.async_subagents-reason')).toHaveTextContent(
      '먼저 ‘작업 종료 알림’ 기능을 켜야 합니다.',
    )
  })

  it('saves a limit as its choice and clears it to follow the layer above', async () => {
    const limit: LimitRow = {
      key: 'agents.async_subagents.max_concurrent',
      value: '3',
      source: 'default',
      blocked_by: null,
      reason: null,
      stored: null,
      choices: ['1', '2', '3', '5', '10'],
    }
    const withLimit = (row: Partial<LimitRow>, history: FeatureSettingsView['history'] = []) => ({
      ...view({}, history),
      limits: [{ ...limit, ...row }],
    })
    const saved = withLimit({ value: '2', source: 'organization', stored: '2' }, [
      {
        key: limit.key,
        before: null,
        after: '2',
        actor_email: 'admin@example.test',
        at: '2026-11-27T03:00:00Z',
      },
    ])
    // The screen reads the saved view back after the write.
    api.organization.mockResolvedValueOnce(withLimit({})).mockResolvedValue(saved)
    api.putOrganization.mockResolvedValue(saved)
    render(<OrganizationFeaturesSection orgId="org-1" canEdit />)

    const select = await screen.findByTestId(`limit-${limit.key}`)
    expect(screen.getByLabelText('동시 백그라운드 작업 수')).toBe(select)
    expect(select).toHaveValue('')
    expect(screen.getByRole('option', { name: '회사 설정 따르기' })).toBeInTheDocument()
    expect(screen.getByTestId(`limit-${limit.key}-applied`)).toHaveTextContent('현재 적용: 3')

    await userEvent.selectOptions(select, '2')
    expect(api.putOrganization).toHaveBeenLastCalledWith('org-1', limit.key, '2', VERSION)
    await waitFor(() => expect(select).toHaveValue('2'))
    expect(screen.getByTestId(`limit-${limit.key}-applied`)).toHaveTextContent('현재 적용: 2')
    expect(
      screen.getByText(/admin@example\.test.*동시 백그라운드 작업 수: 기본값 → 2/),
    ).toBeInTheDocument()

    await userEvent.selectOptions(select, '')
    expect(api.putOrganization).toHaveBeenLastCalledWith('org-1', limit.key, null, VERSION)
  })

  it('shows an older organization limit above the current company cap until it is reset', async () => {
    const key = 'agents.async_subagents.max_concurrent'
    const row: LimitRow = {
      key,
      value: '2',
      source: 'company',
      blocked_by: null,
      reason: null,
      stored: '5',
      choices: ['1', '2'],
    }
    api.organization.mockResolvedValue({ ...view({}), limits: [row] })
    render(<OrganizationFeaturesSection orgId="org-1" canEdit />)

    const select = await screen.findByTestId(`limit-${key}`)
    expect(select).toHaveValue('5')
    expect(screen.getByRole('option', { name: '5' })).toBeDisabled()
    expect(screen.getByTestId(`limit-${key}-applied`)).toHaveTextContent('현재 적용: 2')

    await userEvent.selectOptions(select, '')
    expect(api.putOrganization).toHaveBeenCalledWith('org-1', key, null, VERSION)
  })

  it('names the limit on unfinished tasks next to the one on tasks at once', async () => {
    const limits: LimitRow[] = [
      {
        key: 'agents.async_subagents.max_concurrent',
        value: '3',
        source: 'default',
        blocked_by: null,
        reason: null,
        stored: null,
        choices: ['1', '2', '3', '5', '10'],
      },
      {
        key: 'agents.async_subagents.max_open',
        value: '20',
        source: 'default',
        blocked_by: null,
        reason: null,
        stored: null,
        choices: ['5', '10', '20', '50'],
      },
    ]
    api.company.mockResolvedValue({ ...view({}), limits })
    api.putCompany.mockResolvedValue({ ...view({}), limits })
    render(<CompanyFeaturesSection tenantId="tenant-1" canEdit />)

    const select = await screen.findByTestId('limit-agents.async_subagents.max_open')
    expect(screen.getByLabelText('끝나지 않은 백그라운드 작업 수')).toBe(select)
    expect(
      screen.getByText(
        '한 대화가 동시에 가질 수 있는 끝나지 않은 작업 수입니다. 실행 중, 차례 대기, 승인 대기 작업을 모두 셉니다. 넘으면 새 작업을 받지 않습니다.',
      ),
    ).toBeInTheDocument()
    expect(
      screen.getByText(
        '한 대화에서 동시에 실행되는 작업 수입니다. 더 많이 맡기면 나머지는 차례를 기다리고, 승인을 기다리는 작업은 자리를 내어 줍니다.',
      ),
    ).toBeInTheDocument()
    expect(screen.getByTestId('limit-agents.async_subagents.max_open-applied')).toHaveTextContent(
      '현재 적용: 20',
    )

    await userEvent.selectOptions(select, '50')
    expect(api.putCompany).toHaveBeenLastCalledWith(
      'tenant-1',
      'agents.async_subagents.max_open',
      '50',
      VERSION,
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
