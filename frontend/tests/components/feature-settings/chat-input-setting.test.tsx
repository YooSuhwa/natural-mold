import { render, screen, userEvent, waitFor } from '../../test-utils'
import { AppearanceSettingsContent } from '@/app/settings/_components/appearance-settings-content'
import {
  CHAT_CONVERSATION_MESSAGES_RECEIVE,
  CHAT_GATE_REVIEW,
  CHAT_PAST_CONVERSATIONS,
  CHAT_RUNNING_ENTER,
  CHAT_STEER,
  CHAT_WORK_NOTIFICATIONS,
  WORK_NOTICE_DELIVERY,
} from '@/lib/hooks/use-feature-settings'
import type { MySetting, SettingLayer } from '@/lib/types/feature-settings'

const api = vi.hoisted(() => ({ mine: vi.fn(), patchMine: vi.fn() }))

vi.mock('@/lib/api/feature-settings', () => ({ featureSettingsApi: api }))
vi.mock('next/navigation', () => ({ useRouter: () => ({ refresh: vi.fn() }) }))
vi.mock('next-themes', () => ({ useTheme: () => ({ theme: 'system', setTheme: vi.fn() }) }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

function steerFeature(blockedBy: SettingLayer | null): MySetting {
  return {
    key: CHAT_STEER,
    value: blockedBy === null,
    source: blockedBy ?? 'default',
    blocked_by: blockedBy,
    reason:
      blockedBy === null ? null : blockedBy === 'operator' ? 'operator_stop' : `${blockedBy}_off`,
    choices: [false, true],
    editable: false,
  }
}

function mine(value: string, steerBlockedBy: SettingLayer | null = null) {
  return {
    settings: [
      {
        key: CHAT_RUNNING_ENTER,
        value,
        source: value === 'queue' ? 'default' : 'user',
        blocked_by: null,
        reason: null,
        choices: ['queue', 'steer'],
        editable: true,
      },
      steerFeature(steerBlockedBy),
    ],
  }
}

describe('채팅 입력 설정', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.mine.mockResolvedValue(mine('queue'))
    api.patchMine.mockResolvedValue(mine('steer'))
  })

  it('opts in to reviewing detections in personal messages only by request', async () => {
    const preference = {
      key: CHAT_GATE_REVIEW,
      value: false,
      source: 'default',
      blocked_by: null,
      reason: null,
      choices: [false, true],
      editable: true,
    }
    api.mine.mockResolvedValue({ settings: [preference] })
    api.patchMine.mockResolvedValue({ settings: [{ ...preference, source: 'user', value: true }] })
    render(<AppearanceSettingsContent />)
    const control = await screen.findByRole('switch', { name: '검토에 참여하기' })
    await waitFor(() => expect(control).not.toHaveAttribute('aria-disabled', 'true'))
    expect(control).not.toBeChecked()
    await userEvent.click(control)
    expect(api.patchMine).toHaveBeenCalledWith({ [CHAT_GATE_REVIEW]: true }, expect.anything())
    await waitFor(() => expect(control).toBeChecked())
  })

  it('saves what Enter does while the agent is working', async () => {
    render(<AppearanceSettingsContent />)

    const queue = await screen.findByTestId('running-enter-queue')
    await waitFor(() => expect(queue).toHaveAttribute('aria-pressed', 'true'))
    await userEvent.click(screen.getByTestId('running-enter-steer'))

    expect(api.patchMine).toHaveBeenCalledWith({ [CHAT_RUNNING_ENTER]: 'steer' }, expect.anything())
    await waitFor(() =>
      expect(screen.getByTestId('running-enter-steer')).toHaveAttribute('aria-pressed', 'true'),
    )
    expect(screen.getByTestId('running-enter-queue')).toHaveAttribute('aria-pressed', 'false')
  })

  it('does not save the choice that is already in effect', async () => {
    render(<AppearanceSettingsContent />)

    const queue = await screen.findByTestId('running-enter-queue')
    await waitFor(() => expect(queue).toHaveAttribute('aria-pressed', 'true'))
    await userEvent.click(queue)

    expect(api.patchMine).not.toHaveBeenCalled()
  })

  it('offers both choices with no reason while the steer feature is on', async () => {
    render(<AppearanceSettingsContent />)

    const steer = await screen.findByTestId('running-enter-steer')
    await waitFor(() => expect(steer).toBeEnabled())
    expect(steer).not.toHaveAccessibleDescription()
    expect(screen.queryByTestId('running-enter-steer-reason')).not.toBeInTheDocument()
  })

  it('locks the steer choice, keeps my saved choice shown and says where steer is turned on', async () => {
    api.mine.mockResolvedValue(mine('steer', 'organization'))
    render(<AppearanceSettingsContent />)

    const steer = await screen.findByTestId('running-enter-steer')
    await waitFor(() => expect(steer).toHaveAttribute('aria-pressed', 'true'))
    expect(steer).toBeDisabled()
    const reason =
      '조직 설정 → 기능에서 ‘진행 중인 작업에 지시 추가’ 기능을 먼저 켜야 합니다. 조직 관리자에게 요청해 주세요.'
    expect(screen.getByTestId('running-enter-steer-reason')).toHaveTextContent(reason)
    expect(steer).toHaveAccessibleDescription(reason)
    expect(screen.getByTestId('running-enter-queue')).toBeEnabled()
    expect(api.patchMine).not.toHaveBeenCalled()
  })

  it.each([
    [
      'company',
      '회사 정책 → 기능에서 ‘진행 중인 작업에 지시 추가’ 기능을 먼저 켜야 합니다. 회사 관리자에게 요청해 주세요.',
    ],
    [
      'operator',
      '설치 운영자가 ‘진행 중인 작업에 지시 추가’ 기능을 일시 중지했습니다. 운영자에게 문의해 주세요.',
    ],
  ] as const)('names the %s when it has steer off', async (blockedBy, reason) => {
    api.mine.mockResolvedValue(mine('queue', blockedBy))
    render(<AppearanceSettingsContent />)

    const steer = await screen.findByTestId('running-enter-steer')
    await waitFor(() => expect(steer).toHaveAccessibleDescription(reason))
    expect(steer).toBeDisabled()
  })
})

function past(value: boolean, blockedBy: string | null) {
  return {
    settings: [
      {
        key: CHAT_PAST_CONVERSATIONS,
        value,
        source: blockedBy ?? 'default',
        blocked_by: blockedBy,
        reason: blockedBy ? `${blockedBy}_off` : null,
        choices: [false, true],
        editable: true,
      },
    ],
  }
}

describe('과거 대화 참조 설정', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('lets me turn it off, and on again by following the organization', async () => {
    api.mine.mockResolvedValue(past(true, null))
    api.patchMine.mockResolvedValueOnce(past(false, 'user')).mockResolvedValueOnce(past(true, null))
    render(<AppearanceSettingsContent />)

    const toggle = await screen.findByTestId('past-conversations-switch')
    await waitFor(() => expect(toggle).toBeChecked())
    await userEvent.click(toggle)
    expect(api.patchMine).toHaveBeenLastCalledWith(
      { [CHAT_PAST_CONVERSATIONS]: false },
      expect.anything(),
    )
    await waitFor(() => expect(toggle).not.toBeChecked())

    await userEvent.click(toggle)
    expect(api.patchMine).toHaveBeenLastCalledWith(
      { [CHAT_PAST_CONVERSATIONS]: null },
      expect.anything(),
    )
  })

  it('offers no choice where the company or the organization has it off', async () => {
    api.mine.mockResolvedValue(past(false, 'company'))
    render(<AppearanceSettingsContent />)

    const toggle = await screen.findByTestId('past-conversations-switch')
    await waitFor(() =>
      expect(toggle).toHaveAccessibleDescription(
        '회사 정책 → 기능에서 ‘과거 대화 참조’ 기능을 먼저 켜야 합니다. 회사 관리자에게 요청해 주세요.',
      ),
    )
    expect(toggle).toHaveAttribute('aria-disabled', 'true')
    expect(toggle).not.toBeChecked()
    expect(api.patchMine).not.toHaveBeenCalled()
  })

  it('points at the organization settings when the organization has it off', async () => {
    api.mine.mockResolvedValue(past(false, 'organization'))
    render(<AppearanceSettingsContent />)

    const toggle = await screen.findByTestId('past-conversations-switch')
    await waitFor(() =>
      expect(toggle).toHaveAccessibleDescription(
        '조직 설정 → 기능에서 ‘과거 대화 참조’ 기능을 먼저 켜야 합니다. 조직 관리자에게 요청해 주세요.',
      ),
    )
    expect(toggle).toHaveAttribute('aria-disabled', 'true')
  })

  it('shows what I chose while the organization keeps it off', async () => {
    const locked = past(false, 'organization')
    api.mine.mockResolvedValue({ settings: [{ ...locked.settings[0], stored: null }] })
    const { unmount } = render(<AppearanceSettingsContent />)
    const toggle = await screen.findByTestId('past-conversations-switch')
    await waitFor(() => expect(toggle).toBeChecked())
    expect(toggle).toHaveAttribute('aria-disabled', 'true')
    unmount()

    api.mine.mockResolvedValue({ settings: [{ ...locked.settings[0], stored: false }] })
    render(<AppearanceSettingsContent />)
    const mine = await screen.findByTestId('past-conversations-switch')
    await waitFor(() => expect(mine).toHaveAttribute('aria-disabled', 'true'))
    expect(mine).not.toBeChecked()
  })

  it('stays my own choice, with no reason, when I turned it off myself', async () => {
    api.mine.mockResolvedValue(past(false, 'user'))
    render(<AppearanceSettingsContent />)

    const toggle = await screen.findByTestId('past-conversations-switch')
    await waitFor(() => expect(toggle).not.toHaveAttribute('aria-disabled', 'true'))
    expect(toggle).not.toBeChecked()
    expect(toggle).not.toHaveAccessibleDescription()
  })
})

function receive(value: boolean, blockedBy: string | null, reason: string | null = null) {
  return {
    settings: [
      {
        key: CHAT_CONVERSATION_MESSAGES_RECEIVE,
        value,
        source: blockedBy ?? 'default',
        blocked_by: blockedBy,
        reason,
        choices: [false, true],
        editable: true,
      },
    ],
  }
}

describe('다른 대화의 요청 받기 설정', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('records my explicit choice when enabling and disabling requests', async () => {
    api.mine.mockResolvedValue(receive(true, null))
    api.patchMine
      .mockResolvedValueOnce(receive(false, 'user', 'user_off'))
      .mockResolvedValueOnce(receive(true, null))
    render(<AppearanceSettingsContent />)

    const toggle = await screen.findByTestId('conversation-messages-receive-switch')
    await waitFor(() => expect(toggle).toBeChecked())
    await userEvent.click(toggle)
    expect(api.patchMine).toHaveBeenLastCalledWith(
      { [CHAT_CONVERSATION_MESSAGES_RECEIVE]: false },
      expect.anything(),
    )
    await waitFor(() => expect(toggle).not.toBeChecked())

    await userEvent.click(toggle)
    expect(api.patchMine).toHaveBeenLastCalledWith(
      { [CHAT_CONVERSATION_MESSAGES_RECEIVE]: true },
      expect.anything(),
    )
  })

  it('offers no choice while the feature it depends on is off', async () => {
    api.mine.mockResolvedValue(receive(false, 'company', 'requires:chat.conversation_messages'))
    render(<AppearanceSettingsContent />)

    const toggle = await screen.findByTestId('conversation-messages-receive-switch')
    await waitFor(() =>
      expect(toggle).toHaveAccessibleDescription(
        '회사 정책 → 기능에서 ‘다른 대화에 요청 보내기’ 기능을 먼저 켜야 합니다. 회사 관리자에게 요청해 주세요.',
      ),
    )
    expect(toggle).toHaveAttribute('aria-disabled', 'true')
    expect(toggle).not.toBeChecked()
  })

  it.each([
    [
      'organization',
      '조직 설정 → 기능에서 ‘다른 대화에 요청 보내기’ 기능을 먼저 켜야 합니다. 조직 관리자에게 요청해 주세요.',
    ],
    [
      'operator',
      '설치 운영자가 ‘다른 대화에 요청 보내기’ 기능을 일시 중지했습니다. 운영자에게 문의해 주세요.',
    ],
  ] as const)('names the %s that has the feature off', async (blockedBy, reason) => {
    api.mine.mockResolvedValue(receive(false, blockedBy, 'requires:chat.conversation_messages'))
    render(<AppearanceSettingsContent />)

    const toggle = await screen.findByTestId('conversation-messages-receive-switch')
    await waitFor(() => expect(toggle).toHaveAccessibleDescription(reason))
    expect(toggle).toHaveAttribute('aria-disabled', 'true')
    expect(api.patchMine).not.toHaveBeenCalled()
  })

  it('is mine to turn on, with no reason, while the feature is on', async () => {
    api.mine.mockResolvedValue(receive(false, 'user', 'user_off'))
    render(<AppearanceSettingsContent />)

    const toggle = await screen.findByTestId('conversation-messages-receive-switch')
    await waitFor(() => expect(toggle).not.toHaveAttribute('aria-disabled', 'true'))
    expect(toggle).not.toHaveAccessibleDescription()
    expect(screen.getByTestId('effective-chat.conversation_messages.receive')).toHaveTextContent(
      '현재 적용 · 끔 · 개인',
    )
  })
})

describe('작업 알림 설정', () => {
  function notices(value: string, blockedBy: SettingLayer | null = null) {
    return {
      settings: [
        {
          key: WORK_NOTICE_DELIVERY,
          value,
          source: value === 'all' ? 'default' : 'user',
          blocked_by: null,
          reason: null,
          choices: ['all', 'needs_me', 'off'],
          editable: true,
        },
        {
          key: CHAT_WORK_NOTIFICATIONS,
          value: blockedBy === null,
          source: blockedBy ?? 'default',
          blocked_by: blockedBy,
          reason: blockedBy === null ? null : `${blockedBy}_off`,
          choices: [false, true],
          editable: false,
        },
      ],
    }
  }

  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('saves which work notices reach my inbox', async () => {
    api.mine.mockResolvedValue(notices('all'))
    api.patchMine.mockResolvedValue(notices('needs_me'))
    render(<AppearanceSettingsContent />)

    const all = await screen.findByTestId('work-notices-all')
    await waitFor(() => expect(all).toHaveAttribute('aria-pressed', 'true'))
    expect(screen.queryByTestId('work-notices-reason')).not.toBeInTheDocument()
    await userEvent.click(screen.getByTestId('work-notices-needs_me'))

    expect(api.patchMine).toHaveBeenCalledWith(
      { [WORK_NOTICE_DELIVERY]: 'needs_me' },
      expect.anything(),
    )
    await waitFor(() =>
      expect(screen.getByTestId('work-notices-needs_me')).toHaveAttribute('aria-pressed', 'true'),
    )
  })

  it('keeps my choice and says why nothing arrives while the company has notices off', async () => {
    api.mine.mockResolvedValue(notices('off', 'company'))
    render(<AppearanceSettingsContent />)

    const off = await screen.findByTestId('work-notices-off')
    await waitFor(() => expect(off).toHaveAttribute('aria-pressed', 'true'))
    expect(await screen.findByTestId('work-notices-reason')).toHaveTextContent('작업 종료 알림')
  })
})
