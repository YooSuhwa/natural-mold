import { render, screen, userEvent, waitFor } from '../../test-utils'
import { AppearanceSettingsContent } from '@/app/settings/_components/appearance-settings-content'
import {
  CHAT_CONVERSATION_MESSAGES_RECEIVE,
  CHAT_PAST_CONVERSATIONS,
  CHAT_RUNNING_ENTER,
} from '@/lib/hooks/use-feature-settings'

const api = vi.hoisted(() => ({ mine: vi.fn(), patchMine: vi.fn() }))

vi.mock('@/lib/api/feature-settings', () => ({ featureSettingsApi: api }))
vi.mock('next/navigation', () => ({ useRouter: () => ({ refresh: vi.fn() }) }))
vi.mock('next-themes', () => ({ useTheme: () => ({ theme: 'system', setTheme: vi.fn() }) }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

function mine(value: string) {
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
    ],
  }
}

describe('채팅 입력 설정', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.mine.mockResolvedValue(mine('queue'))
    api.patchMine.mockResolvedValue(mine('steer'))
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
    await waitFor(() => expect(toggle).toHaveAttribute('aria-disabled', 'true'))
    expect(toggle).not.toBeChecked()
    expect(
      screen.getByText('회사 또는 조직 설정에서 꺼져 있어 사용할 수 없습니다.'),
    ).toBeInTheDocument()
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

  it('lets me stop receiving, and receive again by clearing my own value', async () => {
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
      { [CHAT_CONVERSATION_MESSAGES_RECEIVE]: null },
      expect.anything(),
    )
  })

  it('offers no choice while the feature it depends on is off', async () => {
    api.mine.mockResolvedValue(receive(false, 'company', 'requires:chat.conversation_messages'))
    render(<AppearanceSettingsContent />)

    const toggle = await screen.findByTestId('conversation-messages-receive-switch')
    await waitFor(() => expect(toggle).toHaveAttribute('aria-disabled', 'true'))
    expect(toggle).not.toBeChecked()
    expect(
      screen.getByText('회사 또는 조직 설정에서 꺼져 있어 사용할 수 없습니다.'),
    ).toBeInTheDocument()
  })
})
