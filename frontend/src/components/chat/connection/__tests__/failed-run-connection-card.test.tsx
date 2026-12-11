import { useCallback, useMemo, useState } from 'react'
import { act } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { toast } from 'sonner'

import { ApiError } from '@/lib/api/errors'
import type { ConversationRunInput } from '@/lib/api/conversation-run-inputs'
import {
  connectionRequirement,
  wireRequirement,
} from '@/lib/chat/__tests__/connection-requirement-fixtures'
import { isConnectionRetryClaimed } from '@/lib/chat/connection-required-signal'
import { useFailedInputRetryAction } from '@/lib/chat/commands/failed-input-retry'
import { HiTLContext } from '@/lib/chat/hitl-context'
import { queuedInput } from '@/lib/chat/message-queue/__tests__/server-message-queue-test-fixtures'
import { ServerMessageQueueProvider } from '@/lib/chat/message-queue/server-message-queue-context'
import type { ServerMessageQueueController } from '@/lib/chat/message-queue/server-message-queue-contract'
import type { ConnectionRequirement } from '@/lib/chat/connection-requirement'
import type { AgentReadiness } from '@/lib/types/readiness'
import { FailedMessageRetryProvider } from '@/components/chat/failed-message-retry'

import { render, screen, userEvent, waitFor } from '../../../../../tests/test-utils'
import { FailedRunConnectionCard } from '../failed-run-connection-card'

const readiness = vi.hoisted(() => ({ get: vi.fn(), notifyOwner: vi.fn(), summary: vi.fn() }))
const credentials = vi.hoisted(() => ({
  list: vi.fn(),
  listTypes: vi.fn(),
  create: vi.fn(),
  startOAuth2: vi.fn(),
}))
vi.mock('@/lib/api/readiness', () => ({ readinessApi: readiness }))
vi.mock('@/lib/api/credentials', () => ({ credentialsApi: credentials, systemCredentialsApi: {} }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

// A closed card stays closed per failed bubble id, so every test gets its own failed run.
let runSeq = 0
let failedRun = ''

function ready(...ids: string[]): AgentReadiness {
  return {
    overall: 'ready',
    items: ids.map((id) => ({
      kind: 'mcp_server',
      id,
      name: 'x',
      required: true,
      result: 'ready',
    })),
  }
}

function completeOAuth(credentialId = 'cred-1') {
  act(() => {
    window.dispatchEvent(
      new MessageEvent('message', {
        data: { type: 'moldy.oauth.completed', credentialId },
        origin: window.location.origin,
      }),
    )
  })
}

const oauthItem = (overrides = {}, connect = {}, resource = {}) =>
  connectionRequirement(
    { reason: 'expired', phase: 'launch', ...overrides },
    { kind: 'oauth', credential_id: 'cred-1', ...connect },
    resource,
  )

const chatInput = (overrides: Partial<ConversationRunInput> = {}) =>
  queuedInput({ id: 'input-failed', run_id: failedRun, status: 'claimed', ...overrides })

type Harness = {
  readonly requirements?: readonly ConnectionRequirement[]
  /** What the queue holds; `loaded` is what it holds after a refresh. */
  readonly inputs?: readonly ConversationRunInput[]
  readonly loaded?: readonly ConversationRunInput[]
  readonly refresh?: () => Promise<void>
  readonly retry?: (input: ConversationRunInput) => Promise<void>
}

const retried = vi.fn<(input: ConversationRunInput) => Promise<void>>()

function CardHarness({
  requirements = [oauthItem()],
  inputs: initial = [chatInput()],
  loaded,
  refresh,
  retry = retried,
}: Harness) {
  const [inputs, setInputs] = useState(initial)
  const controller = useMemo(
    () =>
      ({
        refresh: async () => {
          await refresh?.()
          if (loaded) setInputs(loaded)
        },
      }) as unknown as ServerMessageQueueController,
    [loaded, refresh],
  )
  const run = useCallback((input: ConversationRunInput) => retry(input), [retry])
  const retryAction = useFailedInputRetryAction(inputs, failedRun, run)
  const value = useMemo(() => ({ failedRunId: failedRun, retryAction }), [retryAction])
  return (
    <HiTLContext.Provider value={{ agentId: 'agent-1', onResumeDecisions: vi.fn() }}>
      <ServerMessageQueueProvider controller={controller}>
        <FailedMessageRetryProvider value={value}>
          <FailedRunConnectionCard
            messageId={`moldy-failed-${failedRun}`}
            requirements={requirements}
            fallback={<p>plain failed bubble</p>}
          />
        </FailedMessageRetryProvider>
      </ServerMessageQueueProvider>
    </HiTLContext.Provider>
  )
}

let open: ReturnType<typeof vi.spyOn>

beforeEach(() => {
  vi.clearAllMocks()
  failedRun = `run-failed-${++runSeq}`
  retried.mockResolvedValue(undefined)
  const popup = { location: { href: 'about:blank' }, close: vi.fn(), focus: vi.fn(), closed: false }
  open = vi.spyOn(window, 'open').mockReturnValue(popup as unknown as Window)
  credentials.startOAuth2.mockResolvedValue({
    authorization_url: 'https://auth.example',
    state: 's',
  })
  readiness.get.mockResolvedValue(ready())
})

afterEach(() => open.mockRestore())

async function connectOAuth(name = '다시 연결하기') {
  await userEvent.click(screen.getByRole('button', { name }))
  await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
}

describe('FailedRunConnectionCard (spec 1-5)', () => {
  it('retries the same failed input exactly once after the connection is confirmed', async () => {
    render(<CardHarness />)
    expect(screen.getByText('Confluence에 다시 연결해 주세요')).toBeInTheDocument()
    expect(screen.getByText(/다시 연결하면 이어서 진행할게요/)).toBeInTheDocument()

    readiness.get.mockResolvedValue(ready('srv-1'))
    await connectOAuth()
    completeOAuth()
    await waitFor(() => expect(retried).toHaveBeenCalledTimes(1))
    expect(retried.mock.calls[0][0].id).toBe('input-failed')
    expect(screen.getByRole('status')).toHaveTextContent('연결됐어요. 이어서 진행할게요.')

    // More completion signals and checks never send a second retry.
    completeOAuth()
    await act(async () => {})
    expect(retried).toHaveBeenCalledTimes(1)
    for (const button of screen.queryAllByRole('button')) expect(button).toBeDisabled()
  })

  it('does not retry while readiness still says the item is not connected', async () => {
    readiness.get.mockResolvedValue({
      overall: 'needs_connection',
      items: [
        { kind: 'mcp_server', id: 'srv-1', required: true, result: 'connect_by_me', name: 'x' },
      ],
    })
    render(<CardHarness />)
    await connectOAuth()
    completeOAuth()
    expect(await screen.findByText(/연결 창에서 마지막 단계까지 마쳤는지/)).toBeInTheDocument()
    expect(retried).not.toHaveBeenCalled()
  })

  it('shows noContinue copy for an input that cannot be retried and never runs it', async () => {
    const steer = chatInput({ source: 'steer' })
    render(<CardHarness inputs={[]} loaded={[steer]} />)
    expect(await screen.findByText('Confluence 계정을 연결한 뒤 다시 요청해 주세요.')).toBeVisible()
    expect(screen.getByText('Confluence에 다시 연결해 주세요')).toBeInTheDocument()
    expect(screen.queryByText(/이어서 진행할게요/)).not.toBeInTheDocument()

    readiness.get.mockResolvedValue(ready('srv-1'))
    await connectOAuth()
    completeOAuth()
    await act(async () => {})
    expect(retried).not.toHaveBeenCalled()
    expect(readiness.get).not.toHaveBeenCalled()
    expect(screen.queryByRole('button', { name: '다시 확인' })).not.toBeInTheDocument()
  })

  it('uses the owner and transient noContinue bodies for a resume run without an input', async () => {
    const owner = connectionRequirement(
      { reason: 'owner_repair', fixable_by: 'owner' },
      { kind: 'notify_owner', owner_notified: true },
      { id: null, name: 'Slack' },
    )
    render(<CardHarness inputs={[]} loaded={[]} requirements={[owner]} />)
    expect(
      await screen.findByText('소유자가 계정을 고친 뒤에 한 번 더 요청해 주세요.'),
    ).toBeVisible()
    expect(screen.queryByRole('button', { name: '다시 확인' })).not.toBeInTheDocument()
  })

  it('waits for the queue read before choosing the noContinue copy', async () => {
    const gate = Promise.withResolvers<void>()
    render(<CardHarness inputs={[]} loaded={[chatInput()]} refresh={() => gate.promise} />)
    expect(screen.queryByText(/다시 요청해 주세요/)).not.toBeInTheDocument()
    expect(screen.queryByText('Confluence에 다시 연결해 주세요')).not.toBeInTheDocument()
    await act(async () => gate.resolve())
    expect(await screen.findByText(/다시 연결하면 이어서 진행할게요/)).toBeVisible()
    expect(screen.queryByText(/다시 요청해 주세요/)).not.toBeInTheDocument()
  })

  it('closes to the plain failed bubble on 작업 취소 and does not retry', async () => {
    const { unmount } = render(<CardHarness />)
    readiness.get.mockResolvedValue(ready('srv-1'))
    await connectOAuth()
    await userEvent.click(screen.getByRole('button', { name: '작업 취소' }))
    expect(screen.getByText('plain failed bubble')).toBeInTheDocument()
    completeOAuth()
    await act(async () => {})
    expect(retried).not.toHaveBeenCalled()

    // The closed card stays closed when the bubble mounts again.
    unmount()
    render(<CardHarness />)
    expect(screen.getByText('plain failed bubble')).toBeInTheDocument()
  })

  it('retries a transient failure once from 다시 시도', async () => {
    const transient = connectionRequirement({ reason: 'transient' }, { kind: 'none' })
    render(<CardHarness requirements={[transient]} />)
    expect(screen.getByText('Confluence에 잠시 연결할 수 없어요')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: '다시 시도' }))
    await waitFor(() => expect(retried).toHaveBeenCalledTimes(1))
    expect(screen.getByRole('status')).toHaveTextContent('다시 시도할게요.')
    expect(screen.getByRole('button', { name: '다시 시도' })).toBeDisabled()
  })

  it('lets the server decide an item without a resource id: 다시 확인 retries once', async () => {
    const owner = connectionRequirement(
      { reason: 'owner_repair', fixable_by: 'owner' },
      { kind: 'notify_owner', owner_notified: true },
      { id: null, name: 'Slack' },
    )
    render(<CardHarness requirements={[owner]} />)
    await userEvent.click(screen.getByRole('button', { name: '다시 확인' }))
    await waitFor(() => expect(retried).toHaveBeenCalledTimes(1))
  })

  it('does not toast a retry blocked by a connection error and allows a new attempt', async () => {
    const blocked = new ApiError(409, 'credential_binding_required', 'blocked', {
      connection: { requirements: [{ ...oauthItem() }] },
    })
    retried.mockRejectedValueOnce(blocked)
    render(<CardHarness />)
    readiness.get.mockResolvedValue(ready('srv-1'))
    await connectOAuth()
    completeOAuth()
    await waitFor(() => expect(retried).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.getByRole('button', { name: '다시 연결하기' })).toBeEnabled())
    expect(toast.error).not.toHaveBeenCalled()

    await connectOAuth()
    completeOAuth()
    await waitFor(() => expect(retried).toHaveBeenCalledTimes(2))
  })

  it('shows a refusal of its own re-check with the new items and the check-failed line (snapshot-1)', async () => {
    const owner = connectionRequirement(
      { reason: 'owner_repair', fixable_by: 'owner' },
      { kind: 'notify_owner', owner_notified: true },
      { id: null, name: 'Slack' },
    )
    const refused = wireRequirement(
      { reason: 'owner_repair', fixable_by: 'owner' },
      { kind: 'notify_owner', owner_notified: true },
      { id: null, name: 'Jira' },
    )
    const claimed: boolean[] = []
    retried.mockImplementationOnce(async (input) => {
      claimed.push(isConnectionRetryClaimed(input.id))
      throw new ApiError(409, 'credential_binding_required', 'blocked', {
        connection: { requirements: [refused] },
      })
    })
    render(<CardHarness requirements={[owner]} />)
    await userEvent.click(screen.getByRole('button', { name: '다시 확인' }))
    expect(await screen.findByText('아직 소유자가 다시 연결하지 않았어요.')).toBeVisible()
    expect(screen.getByRole('region', { name: /Jira/ })).toBeVisible()
    expect(screen.queryByRole('region', { name: /Slack/ })).not.toBeInTheDocument()
    expect(claimed).toEqual([true])
    expect(isConnectionRetryClaimed('input-failed')).toBe(false)
    expect(toast.error).not.toHaveBeenCalled()
  })

  it('shows no check-failed line when 다시 시도 is refused again', async () => {
    const transient = connectionRequirement({ reason: 'transient' }, { kind: 'none' })
    const owner = wireRequirement(
      { reason: 'owner_repair', fixable_by: 'owner' },
      { kind: 'notify_owner', owner_notified: true },
      { id: null, name: 'Jira' },
    )
    retried.mockRejectedValueOnce(
      new ApiError(409, 'credential_binding_required', 'blocked', {
        connection: { requirements: [owner] },
      }),
    )
    render(<CardHarness requirements={[transient]} />)
    await userEvent.click(screen.getByRole('button', { name: '다시 시도' }))
    expect(await screen.findByRole('region', { name: /Jira/ })).toBeVisible()
    expect(screen.queryByText('아직 소유자가 다시 연결하지 않았어요.')).not.toBeInTheDocument()
  })

  it('toasts any other retry failure', async () => {
    retried.mockRejectedValueOnce(new Error('network'))
    const transient = connectionRequirement({ reason: 'transient' }, { kind: 'none' })
    render(<CardHarness requirements={[transient]} />)
    await userEvent.click(screen.getByRole('button', { name: '다시 시도' }))
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1))
    expect(await screen.findByRole('button', { name: '다시 시도' })).toBeEnabled()
  })
})
