import { NextIntlClientProvider } from 'next-intl'
import enMessages from '../../../messages/en.json'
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

const ASYNC = 'agents.async_subagents'
const USER_STARTED = 'agents.async_subagents.user_started'
const NOTICES = 'chat.work_notifications'
const MAX_CONCURRENT = 'agents.async_subagents.max_concurrent'
const ROOM_OFFICE = 'projects.rooms.office'
const ROOM_PHOTOS = 'projects.rooms.profile_photos'

function feature(row: Partial<FeatureRow> & { key: string }): FeatureRow {
  return {
    value: true,
    source: 'default',
    blocked_by: null,
    reason: null,
    stored: null,
    own: true,
    allowed_above: true,
    ...row,
  }
}

/** A switch this layer has off itself, with nothing above in the way. */
function offHere(key: string, layer: 'company' | 'organization'): FeatureRow {
  return feature({ key, value: false, blocked_by: layer, reason: `${layer}_off`, own: false })
}

/** A switch that needs `needed`, which `by` has off. */
function needs(key: string, needed: string, by: FeatureRow['blocked_by']): FeatureRow {
  return feature({
    key,
    value: false,
    blocked_by: by,
    reason: `requires:${needed}`,
    allowed_above: false,
  })
}

function limit(row: Partial<LimitRow> = {}): LimitRow {
  return {
    key: MAX_CONCURRENT,
    value: '3',
    source: 'default',
    blocked_by: null,
    reason: null,
    stored: null,
    choices: ['1', '2', '3', '5', '10'],
    applies_to: [ASYNC],
    active: true,
    ...row,
  }
}

function screenOf(features: FeatureRow[], limits: LimitRow[] = []): FeatureSettingsView {
  return { features, limits, history: [], updated_at: VERSION }
}

describe('feature settings sections', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.mine.mockResolvedValue({ settings: [] })
  })

  it('lets a company admin enable the named 3D office feature in English', async () => {
    api.company.mockResolvedValue(screenOf([offHere(ROOM_OFFICE, 'company')]))
    api.putCompany.mockResolvedValue(screenOf([feature({ key: ROOM_OFFICE })]))
    render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <CompanyFeaturesSection tenantId="tenant-1" canEdit />
      </NextIntlClientProvider>,
    )

    const toggle = await screen.findByRole('switch', { name: 'Moldy Office' })
    expect(toggle).not.toBeChecked()
    expect(screen.getByText(/in the 3D office/)).toBeInTheDocument()
    await userEvent.click(toggle)
    expect(api.putCompany).toHaveBeenCalledWith('tenant-1', ROOM_OFFICE, true, VERSION)
  })

  it('lets an organization admin disable just Moldy Office in Korean', async () => {
    const rooms = feature({ key: 'projects.rooms' })
    api.organization.mockResolvedValue(screenOf([rooms, feature({ key: ROOM_OFFICE })]))
    api.putOrganization.mockResolvedValue(screenOf([rooms, offHere(ROOM_OFFICE, 'organization')]))
    render(<OrganizationFeaturesSection orgId="org-1" canEdit />)

    const toggle = await screen.findByRole('switch', { name: '몰디 오피스' })
    expect(toggle).toBeChecked()
    expect(screen.getByText(/3D 오피스에서/)).toBeInTheDocument()
    await userEvent.click(toggle)
    expect(api.putOrganization).toHaveBeenCalledWith('org-1', ROOM_OFFICE, false, VERSION)
    expect(screen.getByTestId('feature-projects.rooms')).toBeChecked()
  })

  it('lets the organization use initials in existing rooms while new rooms are disabled', async () => {
    const roomsOff = offHere('projects.rooms', 'organization')
    api.organization.mockResolvedValue(screenOf([roomsOff, feature({ key: ROOM_PHOTOS })]))
    api.putOrganization.mockResolvedValue(
      screenOf([roomsOff, offHere(ROOM_PHOTOS, 'organization')]),
    )
    render(<OrganizationFeaturesSection orgId="org-1" canEdit />)

    const toggle = await screen.findByRole('switch', { name: '룸 참여자 프로필 사진' })
    expect(toggle).toBeChecked()
    expect(screen.getByText(/끄면 사진 대신 이니셜과 색상을 표시합니다/)).toBeInTheDocument()
    await userEvent.click(toggle)
    expect(api.putOrganization).toHaveBeenCalledWith('org-1', ROOM_PHOTOS, false, VERSION)
  })

  it('lets a company administrator disable room photos in the English settings screen', async () => {
    api.company.mockResolvedValue(screenOf([feature({ key: ROOM_PHOTOS })]))
    api.putCompany.mockResolvedValue(screenOf([offHere(ROOM_PHOTOS, 'company')]))
    render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <CompanyFeaturesSection tenantId="tenant-1" canEdit />
      </NextIntlClientProvider>,
    )

    const toggle = await screen.findByRole('switch', { name: 'Room participant photos' })
    expect(toggle).toBeChecked()
    expect(screen.getByText(/Show profile photos to members of the same room/)).toBeInTheDocument()
    await userEvent.click(toggle)
    expect(api.putCompany).toHaveBeenCalledWith('tenant-1', ROOM_PHOTOS, false, VERSION)
  })

  it('explains a company photo restriction and prevents enabling photos in the organization', async () => {
    const blocked = feature({
      ...offHere(ROOM_PHOTOS, 'company'),
      source: 'company',
      allowed_above: false,
    })
    api.organization.mockResolvedValue(screenOf([blocked]))
    render(<OrganizationFeaturesSection orgId="org-1" canEdit />)

    const toggle = await screen.findByRole('switch', { name: '룸 참여자 프로필 사진' })
    expect(toggle).not.toBeChecked()
    expect(toggle).toHaveAccessibleDescription(/회사 정책.*룸 참여자 프로필 사진/)
    expect(toggle).toHaveAttribute('aria-disabled', 'true')
    await userEvent.click(toggle)
    expect(api.putOrganization).not.toHaveBeenCalled()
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
    const reason =
      '회사 정책 → 기능에서 ‘진행 중인 작업에 지시 추가’ 기능을 먼저 켜야 합니다. 회사 관리자에게 요청해 주세요.'
    expect(screen.getByTestId(`feature-${CHAT_STEER}-reason`)).toHaveTextContent(reason)
    expect(toggle).toHaveAccessibleDescription(reason)
  })

  it('says on the workspace row what the operator still owes before reuse runs', async () => {
    const workspace = feature({ key: 'chat.workspace' })
    api.organization.mockResolvedValue({
      ...view({}),
      features: [workspace],
      workspace: { readiness: 'no_evidence', approved_packages: 0 },
    })
    const { unmount } = render(<OrganizationFeaturesSection orgId="org-1" canEdit />)
    expect(await screen.findByTestId('feature-chat.workspace-readiness')).toHaveTextContent(
      '운영자가 재사용 측정 결과를 등록하지 않아 모든 스킬이 호출마다 새 작업환경에서 실행돼요.',
    )
    unmount()

    api.organization.mockResolvedValue({
      ...view({}),
      features: [workspace, feature({ key: ASYNC })],
      workspace: { readiness: 'ready', approved_packages: 2 },
    })
    render(<OrganizationFeaturesSection orgId="org-1" canEdit />)
    expect(await screen.findByTestId('feature-chat.workspace-readiness')).toHaveTextContent(
      '승인한 스킬 2개에만 적용돼요',
    )
    expect(screen.getAllByTestId('feature-chat.workspace-readiness')).toHaveLength(1)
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
          allowed_above: false,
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
      '설치 운영자가 ‘진행 중인 작업에 지시 추가’ 기능을 일시 중지했습니다. 운영자에게 문의해 주세요.',
    )
    expect(screen.getByTestId(`feature-${CHAT_STEER}`)).toHaveAttribute('aria-disabled', 'true')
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
    const reason =
      '설치 운영자가 ‘진행 중인 작업에 지시 추가’ 기능을 일시 중지했습니다. 운영자에게 문의해 주세요.'
    expect(screen.getByTestId(`feature-${CHAT_STEER}-reason`)).toHaveTextContent(reason)
    expect(toggle).toHaveAccessibleDescription(reason)
  })

  it('tells a company admin to turn the required feature on in this screen', async () => {
    api.company.mockResolvedValue(
      screenOf([offHere(ASYNC, 'company'), needs(USER_STARTED, ASYNC, 'company')]),
    )
    render(<CompanyFeaturesSection tenantId="tenant-1" canEdit />)

    const toggle = await screen.findByTestId(`feature-${USER_STARTED}`)
    expect(toggle).toHaveAttribute('aria-disabled', 'true')
    const reason = '이 화면에서 ‘백그라운드 서브에이전트’ 기능을 먼저 켜 주세요.'
    expect(screen.getByTestId(`feature-${USER_STARTED}-reason`)).toHaveTextContent(reason)
    expect(toggle).toHaveAccessibleDescription(reason)
    // The feature that is only off at this layer is how it is turned on: no reason, enabled.
    expect(screen.getByTestId(`feature-${ASYNC}`)).not.toHaveAttribute('aria-disabled', 'true')
    expect(screen.queryByTestId(`feature-${ASYNC}-reason`)).not.toBeInTheDocument()
  })

  it('sends an organization admin to the company screen for a feature the company has off', async () => {
    api.organization.mockResolvedValue(
      screenOf([
        feature({
          key: ASYNC,
          value: false,
          blocked_by: 'company',
          reason: 'company_off',
          stored: true,
          allowed_above: false,
        }),
        needs(USER_STARTED, ASYNC, 'company'),
      ]),
    )
    render(<OrganizationFeaturesSection orgId="org-1" canEdit />)

    const reason =
      '회사 정책 → 기능에서 ‘백그라운드 서브에이전트’ 기능을 먼저 켜야 합니다. 회사 관리자에게 요청해 주세요.'
    for (const key of [ASYNC, USER_STARTED]) {
      const toggle = await screen.findByTestId(`feature-${key}`)
      expect(toggle).toHaveAttribute('aria-disabled', 'true')
      expect(toggle).toHaveAccessibleDescription(reason)
      // Never "turn it on here" or "in the organization settings": the company has it off.
      expect(screen.getByTestId(`feature-${key}-reason`)).not.toHaveTextContent(/이 화면|조직 설정/)
    }
    expect(screen.getByTestId(`feature-${ASYNC}`)).toBeChecked()
    expect(screen.getByTestId(`feature-${USER_STARTED}`)).not.toBeChecked()
  })

  it('tells an organization admin to turn on here what only the organization has off', async () => {
    api.organization.mockResolvedValue(
      screenOf([offHere(ASYNC, 'organization'), needs(USER_STARTED, ASYNC, 'organization')]),
    )
    render(<OrganizationFeaturesSection orgId="org-1" canEdit />)

    expect(await screen.findByTestId(`feature-${USER_STARTED}-reason`)).toHaveTextContent(
      '이 화면에서 ‘백그라운드 서브에이전트’ 기능을 먼저 켜 주세요.',
    )
    expect(screen.getByTestId(`feature-${ASYNC}`)).not.toHaveAttribute('aria-disabled', 'true')
    expect(screen.queryByTestId(`feature-${ASYNC}-reason`)).not.toBeInTheDocument()
  })

  it('names the operator, not a setting, when the required feature is paused', async () => {
    api.company.mockResolvedValue(
      screenOf([
        feature({
          key: ASYNC,
          value: false,
          source: 'operator',
          blocked_by: 'operator',
          reason: 'operator_stop',
          allowed_above: false,
        }),
        needs(USER_STARTED, ASYNC, 'operator'),
      ]),
    )
    render(<CompanyFeaturesSection tenantId="tenant-1" canEdit />)

    const reason =
      '설치 운영자가 ‘백그라운드 서브에이전트’ 기능을 일시 중지했습니다. 운영자에게 문의해 주세요.'
    for (const key of [ASYNC, USER_STARTED]) {
      const toggle = await screen.findByTestId(`feature-${key}`)
      expect(toggle).toHaveAttribute('aria-disabled', 'true')
      expect(toggle).toHaveAccessibleDescription(reason)
    }
  })

  it('tells a read-only viewer that an administrator has to change it', async () => {
    api.company.mockResolvedValue(
      screenOf([offHere(ASYNC, 'company'), needs(USER_STARTED, ASYNC, 'company')]),
    )
    render(<CompanyFeaturesSection tenantId="tenant-1" canEdit={false} />)

    const blocked = await screen.findByTestId(`feature-${USER_STARTED}`)
    expect(blocked).toHaveAccessibleDescription(
      '회사 관리자가 이 화면에서 ‘백그라운드 서브에이전트’ 기능을 먼저 켜야 합니다.',
    )
    expect(screen.queryByText(/먼저 켜 주세요/)).not.toBeInTheDocument()
    // A row with nothing else in the way points at the section's notice.
    const plain = screen.getByTestId(`feature-${ASYNC}`)
    expect(plain).toHaveAttribute('aria-disabled', 'true')
    expect(plain).toHaveAccessibleDescription('회사 관리자만 바꿀 수 있습니다.')
    expect(screen.getAllByText('회사 관리자만 바꿀 수 있습니다.')).toHaveLength(1)
  })

  it('names the organization administrator on the organization screen', async () => {
    api.organization.mockResolvedValue(
      screenOf([offHere(ASYNC, 'organization'), needs(USER_STARTED, ASYNC, 'organization')]),
    )
    render(<OrganizationFeaturesSection orgId="org-1" canEdit={false} />)

    expect(await screen.findByTestId(`feature-${USER_STARTED}`)).toHaveAccessibleDescription(
      '조직 관리자가 이 화면에서 ‘백그라운드 서브에이전트’ 기능을 먼저 켜야 합니다.',
    )
    expect(screen.getByTestId(`feature-${ASYNC}`)).toHaveAccessibleDescription(
      '조직 관리자만 바꿀 수 있습니다.',
    )
  })

  it('still explains a switch the server locks without naming a reason', async () => {
    api.company.mockResolvedValue(screenOf([feature({ key: ASYNC, allowed_above: false })]))
    render(<CompanyFeaturesSection tenantId="tenant-1" canEdit />)

    const toggle = await screen.findByTestId(`feature-${ASYNC}`)
    expect(toggle).toHaveAttribute('aria-disabled', 'true')
    expect(toggle).toHaveAccessibleDescription('다른 설정 때문에 사용할 수 없습니다.')
  })

  it('keeps work-end notices and background subagents independent of each other', async () => {
    api.company.mockResolvedValue(
      screenOf([feature({ key: NOTICES, stored: true }), offHere(ASYNC, 'company')]),
    )
    const first = render(<CompanyFeaturesSection tenantId="tenant-1" canEdit />)

    const notices = await screen.findByTestId(`feature-${NOTICES}`)
    expect(notices).toBeChecked()
    expect(notices).not.toHaveAttribute('aria-disabled', 'true')
    expect(screen.getByTestId(`feature-${ASYNC}`)).not.toHaveAttribute('aria-disabled', 'true')
    expect(screen.queryByTestId(`feature-${NOTICES}-reason`)).not.toBeInTheDocument()
    await userEvent.click(notices)
    expect(api.putCompany).toHaveBeenCalledExactlyOnceWith('tenant-1', NOTICES, false, VERSION)
    first.unmount()

    api.company.mockResolvedValue(
      screenOf([offHere(NOTICES, 'company'), feature({ key: ASYNC, stored: true })]),
    )
    render(<CompanyFeaturesSection tenantId="tenant-1" canEdit />)

    const subagents = await screen.findByTestId(`feature-${ASYNC}`)
    expect(subagents).toBeChecked()
    expect(subagents).not.toHaveAttribute('aria-disabled', 'true')
    expect(screen.getByTestId(`feature-${NOTICES}`)).not.toHaveAttribute('aria-disabled', 'true')
    expect(screen.queryByTestId(`feature-${ASYNC}-reason`)).not.toBeInTheDocument()
    // Neither description says one needs the other.
    expect(screen.queryByText(/작업 종료 알림이 켜져 있어야/)).not.toBeInTheDocument()
  })

  it('writes only the feature that was switched, and leaves what depends on it as stored', async () => {
    const child = feature({ key: USER_STARTED, stored: true })
    const on = screenOf(
      [feature({ key: ASYNC, stored: true }), child],
      [limit({ value: '2', source: 'organization', stored: '2' })],
    )
    const off = screenOf(
      [
        feature({ ...offHere(ASYNC, 'organization'), stored: false }),
        { ...needs(USER_STARTED, ASYNC, 'organization'), stored: true },
      ],
      [
        limit({
          value: '2',
          source: 'organization',
          stored: '2',
          active: false,
          blocked_by: 'organization',
          reason: `requires:${ASYNC}`,
        }),
      ],
    )
    api.organization.mockResolvedValueOnce(on).mockResolvedValueOnce(off).mockResolvedValue(on)
    api.putOrganization.mockResolvedValueOnce(off).mockResolvedValue(on)
    render(<OrganizationFeaturesSection orgId="org-1" canEdit />)

    const parent = await screen.findByTestId(`feature-${ASYNC}`)
    const select = screen.getByTestId(`limit-${MAX_CONCURRENT}`)
    expect(select).toHaveValue('2')
    await userEvent.click(parent)

    await waitFor(() => expect(select).toBeDisabled())
    // The stored limit stays selected while it has nothing to limit.
    expect(select).toHaveValue('2')
    expect(screen.getByTestId(`feature-${USER_STARTED}`)).toHaveAttribute('aria-disabled', 'true')
    expect(api.putOrganization).toHaveBeenCalledExactlyOnceWith('org-1', ASYNC, false, VERSION)

    await userEvent.click(parent)
    await waitFor(() => expect(select).toBeEnabled())
    expect(select).toHaveValue('2')
    expect(screen.getByTestId(`feature-${USER_STARTED}`)).toBeChecked()
    expect(api.putOrganization.mock.calls).toEqual([
      ['org-1', ASYNC, false, VERSION],
      ['org-1', ASYNC, true, VERSION],
    ])
  })

  it('says which features a limit applies to', async () => {
    api.company.mockResolvedValue(
      screenOf(
        [feature({ key: ASYNC })],
        [
          limit(),
          limit({
            key: 'agents.async_subagents.parent_auto_runs',
            value: '5',
            choices: ['1', '3', '5', '10'],
            applies_to: [ASYNC, 'chat.conversation_messages'],
          }),
        ],
      ),
    )
    render(<CompanyFeaturesSection tenantId="tenant-1" canEdit />)

    expect(await screen.findByTestId(`limit-${MAX_CONCURRENT}-applies-to`)).toHaveTextContent(
      '적용 대상: 백그라운드 서브에이전트',
    )
    expect(
      screen.getByTestId('limit-agents.async_subagents.parent_auto_runs-applies-to'),
    ).toHaveTextContent('적용 대상: 백그라운드 서브에이전트, 다른 대화에 요청 보내기')
    // In use: the choice works as before and carries no reason.
    const select = screen.getByTestId(`limit-${MAX_CONCURRENT}`)
    expect(select).toBeEnabled()
    expect(select).not.toHaveAccessibleDescription()
    expect(screen.queryByTestId(`limit-${MAX_CONCURRENT}-reason`)).not.toBeInTheDocument()
    await userEvent.selectOptions(select, '5')
    expect(api.putCompany).toHaveBeenCalledExactlyOnceWith('tenant-1', MAX_CONCURRENT, '5', VERSION)
  })

  it('locks a limit whose feature is off, keeps its stored choice and says what to turn on', async () => {
    api.company.mockResolvedValue(
      screenOf(
        [offHere(ASYNC, 'company')],
        [
          limit({
            value: '5',
            source: 'company',
            stored: '5',
            active: false,
            blocked_by: 'company',
            reason: `requires:${ASYNC}`,
          }),
        ],
      ),
    )
    render(<CompanyFeaturesSection tenantId="tenant-1" canEdit />)

    const select = await screen.findByTestId(`limit-${MAX_CONCURRENT}`)
    expect(select).toBeDisabled()
    expect(select).toHaveValue('5')
    const reason = '이 화면에서 ‘백그라운드 서브에이전트’ 기능을 먼저 켜 주세요.'
    expect(screen.getByTestId(`limit-${MAX_CONCURRENT}-reason`)).toHaveTextContent(reason)
    expect(select).toHaveAccessibleDescription(reason)
    // What is stored is kept, and the row does not claim it is in effect.
    expect(screen.getByTestId(`limit-${MAX_CONCURRENT}-applied`)).toHaveTextContent(
      '지금은 쓰이지 않습니다. 기능을 켜면 5이(가) 적용됩니다.',
    )
    expect(api.putCompany).not.toHaveBeenCalled()
  })

  it('keeps an organization limit on "follow the company" while the company has the feature off', async () => {
    api.organization.mockResolvedValue(
      screenOf(
        [needs(USER_STARTED, ASYNC, 'company')],
        [limit({ active: false, blocked_by: 'company', reason: `requires:${ASYNC}` })],
      ),
    )
    render(<OrganizationFeaturesSection orgId="org-1" canEdit />)

    const select = await screen.findByTestId(`limit-${MAX_CONCURRENT}`)
    expect(select).toBeDisabled()
    expect(select).toHaveValue('')
    expect(select).toHaveDisplayValue('회사 설정 따르기')
    expect(select).toHaveAccessibleDescription(
      '회사 정책 → 기능에서 ‘백그라운드 서브에이전트’ 기능을 먼저 켜야 합니다. 회사 관리자에게 요청해 주세요.',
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
    expect(toggle).toHaveAccessibleDescription('회사 관리자만 바꿀 수 있습니다.')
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
