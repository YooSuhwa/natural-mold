import { render, screen, userEvent, waitFor } from '../../test-utils'
import { AppearanceSettingsContent } from '@/app/settings/_components/appearance-settings-content'
import { CHAT_RUNNING_ENTER } from '@/lib/hooks/use-feature-settings'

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
