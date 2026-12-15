import { useMemo, type ReactNode } from 'react'
import type { AssistantRuntime } from '@assistant-ui/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { NextIntlClientProvider } from 'next-intl'
import { toast } from 'sonner'
import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from 'vitest'

import { csrfStore } from '@/lib/auth/csrf'
import { wireRequirement } from '@/lib/chat/__tests__/connection-requirement-fixtures'
import { connectionWaitListSchema } from '@/lib/chat/connection-wait'
import { HiTLContext, type HiTLContextValue } from '@/lib/chat/hitl-context'
import type { AgentReadiness } from '@/lib/types/readiness'
import { ThreadScope } from '@/components/chat/approval-navigation'
import {
  ConnectionWaitContext,
  useConnectionWaits,
} from '@/components/chat/connection/use-connection-waits'
import messages from '../../../../../messages/ko.json'
import { AuthRequiredCard } from '../auth-required-card'

vi.mock('next/navigation', () => ({ useParams: () => ({}) }))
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

const conversationId = 'conversation-1'
const waitId = 'wait-checkpoint-1'
const interruptedRun = 'run-interrupted'
const authInterrupt = 'int-auth'
const waitPath = `/api/conversations/${conversationId}/tool-connection-waits/${waitId}`
const slack = wireRequirement(
  { reason: 'expired', phase: 'in_run' },
  { kind: 'oauth', credential_id: 'cred-1' },
  { id: 'srv-slack', name: 'Slack' },
)
const transient = wireRequirement(
  { reason: 'transient', phase: 'in_run' },
  { kind: 'none' },
  { id: 'srv-slack', name: 'Slack' },
)
const otherSlots = '연결됐어요. 남은 확인을 마치면 이어서 진행할게요.'
const canceledTitle = '이 요청을 취소했어요'
const canceledBody = '나중에 연결해도 자동으로 실행하지 않아요.'

type Wire = Record<string, unknown>

function snapshotWait(overrides: Wire = {}): Wire {
  return {
    waitId,
    targetKind: 'checkpoint',
    status: 'waiting',
    continuation: null,
    lastOutcome: null,
    sourceRunId: interruptedRun,
    inputId: null,
    continuationRunId: null,
    requirements: [slack],
    checkRequested: false,
    slots: [{ interruptId: authInterrupt, authRequestId: 'auth-request-1', attempt: 1 }],
    ...overrides,
  }
}

const awaitingOthers = (overrides: Wire = {}) =>
  snapshotWait({ status: 'released', continuation: 'awaiting_other_slots', ...overrides })

function restWait(overrides: Wire = {}): Wire {
  return {
    wait_id: waitId,
    target_kind: 'checkpoint',
    status: 'waiting',
    continuation: null,
    last_outcome: null,
    continuation_run_id: null,
    requirements: [slack],
    expires_at: '2026-12-15T09:00:00Z',
    input_text: null,
    check_requested: false,
    ...overrides,
  }
}

const cancelUnavailable = () =>
  Response.json(
    {
      error: {
        code: 'TOOL_CONNECTION_WAIT_CHECKPOINT_CANCEL_UNAVAILABLE',
        message: 'Use the cancel decision',
      },
    },
    { status: 409 },
  )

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

function serve(get: () => Wire, cancel: () => Response | Promise<Response>) {
  const calls: string[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
      const url = new URL(input instanceof Request ? input.url : String(input), 'http://localhost')
      const method = (init.method ?? 'GET').toUpperCase()
      if (url.pathname.startsWith(waitPath))
        calls.push(`${method} ${url.pathname.slice(waitPath.length) || '/'}`)
      if (method === 'POST' && url.pathname === waitPath + '/check')
        return Response.json(restWait({ status: 'verifying', check_requested: true }), {
          status: 202,
        })
      if (method === 'POST' && url.pathname === waitPath + '/cancel') return cancel()
      if (method === 'GET' && url.pathname === waitPath) return Response.json(get())
      return Response.json({ detail: 'Unconfigured test endpoint' }, { status: 404 })
    }),
  )
  return calls
}

function Scope({
  waits,
  children,
  onClaimedRun,
  onRunCanceled,
}: {
  readonly waits: readonly Wire[]
  readonly children: ReactNode
  readonly onClaimedRun: (runId: string) => void
  readonly onRunCanceled: () => void
}) {
  const runtime = useMemo(
    () =>
      ({
        thread: { composer: { getState: () => ({ text: '', attachments: [] }), setText: vi.fn() } },
      }) as unknown as Pick<AssistantRuntime, 'thread'>,
    [],
  )
  const messageQueue = useMemo(() => ({ refresh: vi.fn(async () => {}) }), [])
  const snapshotWaits = useMemo(() => connectionWaitListSchema.parse(waits), [waits])
  const { store } = useConnectionWaits({
    conversationId,
    snapshotWaits,
    runtime,
    messageQueue,
    onClaimedRun,
    onRunCanceled,
    running: false,
  })
  const scope = useMemo(() => ({ store, interruptRunId: interruptedRun }), [store])
  return <ConnectionWaitContext.Provider value={scope}>{children}</ConnectionWaitContext.Provider>
}

type Render = (props: { args: Record<string, unknown>; status: { type: string } }) => ReactNode
const Card = AuthRequiredCard as unknown as Render
type RegisterDecision = NonNullable<HiTLContextValue['registerDecision']>

function renderCard({
  waits,
  attempt = 1,
  requirement = slack,
  get = () => restWait(),
  cancel = () => Response.json(restWait({ status: 'canceled' })),
  registerDecision = vi.fn<RegisterDecision>(async () => {}),
  announcer = false,
}: {
  readonly waits: readonly Wire[]
  readonly attempt?: number
  readonly requirement?: Wire
  readonly get?: () => Wire
  readonly cancel?: () => Response | Promise<Response>
  readonly registerDecision?: Mock<RegisterDecision>
  readonly announcer?: boolean
}) {
  const calls = serve(get, cancel)
  const onResumeDecisions = vi.fn<HiTLContextValue['onResumeDecisions']>(async () => {})
  const onClaimedRun = vi.fn<(runId: string) => void>()
  const onRunCanceled = vi.fn()
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const shown = (
    <Card
      args={{
        reason: 'auth_needed',
        attempt,
        items: [
          {
            resource_name: 'Slack',
            resource_type: 'mcp_server',
            fixable_by: 'me',
            connection: requirement,
          },
        ],
        hitl_action_index: 0,
        hitl_total_actions: 1,
        hitl_interrupt_id: authInterrupt,
      }}
      status={{ type: 'requires-action' }}
    />
  )
  render(
    <NextIntlClientProvider locale="ko" messages={messages}>
      <QueryClientProvider client={client}>
        <HiTLContext.Provider value={{ onResumeDecisions, registerDecision, agentId: 'agent-1' }}>
          <Scope waits={waits} onClaimedRun={onClaimedRun} onRunCanceled={onRunCanceled}>
            {announcer ? <ThreadScope conversationId={conversationId}>{shown}</ThreadScope> : shown}
          </Scope>
        </HiTLContext.Provider>
      </QueryClientProvider>
    </NextIntlClientProvider>,
  )
  return { calls, registerDecision, onResumeDecisions, onClaimedRun, onRunCanceled }
}

function completeOAuth() {
  act(() => {
    window.dispatchEvent(
      new MessageEvent('message', {
        data: { type: 'moldy.oauth.completed', credentialId: 'cred-1' },
        origin: window.location.origin,
      }),
    )
  })
}

function readWaitAgain() {
  act(() => {
    document.dispatchEvent(new Event('visibilitychange'))
  })
}

const settle = () => act(() => new Promise((resolve) => setTimeout(resolve, 50)))
const pending = () => new Promise<void>(() => {})
const retryDecision = (attempt: number) =>
  [0, { type: 'respond', message: 'retry', attempt }, '다시 확인', authInterrupt] as const
const cancelDecision = [
  0,
  { type: 'respond', message: 'cancel', attempt: 1 },
  '작업 취소',
  authInterrupt,
] as const
const skipDecision = [
  0,
  { type: 'respond', message: 'skip', attempt: 1 },
  '연결 없이 계속',
  authInterrupt,
] as const
const posts = (calls: readonly string[]) => calls.filter((call) => call.startsWith('POST'))

let open: ReturnType<typeof vi.spyOn>

beforeEach(() => {
  vi.clearAllMocks()
  window.localStorage.clear()
  csrfStore.set('synthetic-csrf')
  readiness.get.mockResolvedValue(ready('srv-slack'))
  credentials.startOAuth2.mockResolvedValue({
    authorization_url: 'https://auth.example',
    state: 's',
  })
  const popup = { location: { href: 'about:blank' }, close: vi.fn(), focus: vi.fn(), closed: false }
  open = vi.spyOn(window, 'open').mockReturnValue(popup as unknown as Window)
})

afterEach(() => {
  open.mockRestore()
  vi.unstubAllGlobals()
  csrfStore.clear()
})

describe('in-run card with an active checkpoint wait (3-1)', () => {
  it('asks the server to check when the connection is done and follows its one resume run (3-A5)', async () => {
    let served = restWait({ status: 'verifying', check_requested: true })
    const card = renderCard({ waits: [snapshotWait()], get: () => served })
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: '다시 연결하기' }))
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
    completeOAuth()
    await waitFor(() => expect(card.calls).toEqual(['POST /check']))
    expect(await screen.findByText('연결을 확인하고 있어요.')).toBeVisible()

    served = restWait({
      status: 'released',
      continuation: 'resumed',
      continuation_run_id: 'run-resumed',
      check_requested: true,
    })
    readWaitAgain()
    await waitFor(() => expect(card.onClaimedRun).toHaveBeenCalledExactlyOnceWith('run-resumed'))
    expect(await screen.findByText('연결됐어요. 이어서 진행할게요.')).toBeVisible()
    const reads = card.calls.length
    readWaitAgain()
    await settle()
    expect(card.calls).toHaveLength(reads)
    expect(posts(card.calls)).toEqual(['POST /check'])
    expect(card.onClaimedRun).toHaveBeenCalledOnce()
    expect(card.registerDecision).not.toHaveBeenCalled()
    expect(card.onResumeDecisions).not.toHaveBeenCalled()
    expect(readiness.get).not.toHaveBeenCalled()
  })

  it('asks the server to check on “다시 확인” after a failed check (3-A5)', async () => {
    const card = renderCard({
      waits: [snapshotWait({ lastOutcome: 'unresolved', checkRequested: true })],
    })
    expect(
      await screen.findByText(
        '아직 연결되지 않았어요. 연결 창에서 마지막 단계까지 마쳤는지 확인해 주세요.',
      ),
    ).toBeVisible()
    await userEvent.click(screen.getByRole('button', { name: '다시 확인' }))
    await waitFor(() => expect(posts(card.calls)).toEqual(['POST /check']))
    expect(card.registerDecision).not.toHaveBeenCalled()
    expect(readiness.get).not.toHaveBeenCalled()
  })

  it('asks the server to check on “다시 시도” of a temporary failure (3-1)', async () => {
    const card = renderCard({
      waits: [snapshotWait({ requirements: [transient] })],
      requirement: transient,
    })
    await userEvent.click(await screen.findByRole('button', { name: '다시 시도' }))
    await waitFor(() => expect(posts(card.calls)).toEqual(['POST /check']))
    expect(card.registerDecision).not.toHaveBeenCalled()
  })
})

describe('in-run card without an active checkpoint wait (1-6)', () => {
  it.each([
    ['no wait in the snapshot', []],
    ['a wait of another run', [snapshotWait({ sourceRunId: 'run-other' })]],
    ['an expired wait', [snapshotWait({ status: 'expired' })]],
    ['a superseded wait', [snapshotWait({ status: 'superseded' })]],
    ['a wait canceled before this page saw it', [snapshotWait({ status: 'canceled' })]],
  ])('sends the retry decision as before with %s', async (_case, waits) => {
    const card = renderCard({ waits })
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: '다시 연결하기' }))
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
    completeOAuth()
    await waitFor(() =>
      expect(card.registerDecision).toHaveBeenCalledExactlyOnceWith(...retryDecision(1)),
    )
    expect(screen.queryByRole('heading', { name: canceledTitle })).toBeNull()
    expect(card.calls).toEqual([])
    expect(card.onRunCanceled).not.toHaveBeenCalled()
  })

  it('sends the cancel decision as before while no wait is recorded (1-6)', async () => {
    const card = renderCard({ waits: [] })
    await userEvent.click(await screen.findByRole('button', { name: '작업 취소' }))
    await waitFor(() =>
      expect(card.registerDecision).toHaveBeenCalledExactlyOnceWith(
        0,
        { type: 'respond', message: 'cancel', attempt: 1 },
        '작업 취소',
        authInterrupt,
      ),
    )
    expect(card.calls).toEqual([])
  })
})

describe('checkpoint cancel from the in-run card (3-A18)', () => {
  it('cancels on the server, shows the canceled card, and reloads the history once', async () => {
    const card = renderCard({ waits: [snapshotWait()] })
    await userEvent.click(await screen.findByRole('button', { name: '작업 취소' }))
    expect(await screen.findByRole('heading', { name: canceledTitle })).toBeVisible()
    expect(screen.getByText(canceledBody)).toBeVisible()
    expect(screen.queryAllByRole('button')).toEqual([])
    expect(posts(card.calls)).toEqual(['POST /cancel'])
    expect(card.onRunCanceled).toHaveBeenCalledOnce()
    expect(card.registerDecision).not.toHaveBeenCalled()
    expect(card.onClaimedRun).not.toHaveBeenCalled()
  })

  it('turns the in-run card’s buttons off while the cancel runs, says in the card when it fails, and announces the cancel', async () => {
    let answer = Promise.withResolvers<Response>()
    const card = renderCard({
      waits: [snapshotWait()],
      cancel: () => answer.promise,
      announcer: true,
    })
    const user = userEvent.setup()
    const cancel = await screen.findByRole('button', { name: '작업 취소' })
    await user.click(cancel)
    expect(await screen.findByText('작업을 취소하고 있어요.')).toBeVisible()
    expect(cancel).toBeDisabled()
    expect(screen.getByRole('button', { name: '다시 연결하기' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '연결 없이 계속' })).toBeDisabled()

    await act(async () => {
      answer.resolve(Response.json({ detail: 'Bad gateway' }, { status: 502 }))
    })
    expect(await screen.findByText('작업을 취소하지 못했어요. 다시 시도해 주세요.')).toBeVisible()
    expect(toast.error).not.toHaveBeenCalled()
    expect(cancel).toBeEnabled()
    expect(card.registerDecision).not.toHaveBeenCalled()

    answer = Promise.withResolvers<Response>()
    await user.click(cancel)
    await act(async () => {
      answer.resolve(Response.json(restWait({ status: 'canceled' })))
    })
    expect(await screen.findByRole('heading', { name: canceledTitle })).toBeVisible()
    expect(screen.getByText(canceledTitle, { selector: 'span[role="status"]' })).toBeInTheDocument()
    expect(posts(card.calls)).toEqual(['POST /cancel', 'POST /cancel'])
    expect(card.registerDecision).not.toHaveBeenCalled()
  })

  it('shows a cancel made in another tab and reloads the history once', async () => {
    const card = renderCard({
      waits: [snapshotWait()],
      get: () => restWait({ status: 'canceled' }),
    })
    await screen.findByRole('button', { name: '작업 취소' })
    readWaitAgain()
    expect(await screen.findByRole('heading', { name: canceledTitle })).toBeVisible()
    expect(card.onRunCanceled).toHaveBeenCalledOnce()
    expect(card.registerDecision).not.toHaveBeenCalled()
    expect(posts(card.calls)).toEqual([])
  })

  it.each([
    [
      'a release that waits for the other answers',
      { status: 'continuing' },
      { status: 'released', continuation: 'awaiting_other_slots' },
    ],
    [
      'the same release without this card’s slot',
      { status: 'continuing', slots: [] },
      { status: 'released', continuation: 'awaiting_other_slots' },
    ],
    ['a superseded wait', { status: 'verifying' }, { status: 'superseded' }],
    ['an expired wait', { status: 'waiting' }, { status: 'expired' }],
  ])(
    'sends the cancel decision of stage 1, never the retry, when the cancel finds %s (2-7, 3-A18)',
    async (_case, shown, found) => {
      const card = renderCard({
        waits: [snapshotWait(shown)],
        cancel: () => Response.json(restWait(found)),
        registerDecision: vi.fn<RegisterDecision>(pending),
      })
      await userEvent.click(await screen.findByRole('button', { name: '작업 취소' }))
      await waitFor(() =>
        expect(card.registerDecision).toHaveBeenCalledExactlyOnceWith(...cancelDecision),
      )
      await settle()
      expect(card.registerDecision).toHaveBeenCalledOnce()
      expect(screen.queryByText(otherSlots)).toBeNull()
      expect(screen.queryByText('이미 이어서 진행하고 있어요.')).toBeNull()
      expect(posts(card.calls)).toEqual(['POST /cancel'])
      expect(card.onClaimedRun).not.toHaveBeenCalled()
      expect(card.onRunCanceled).not.toHaveBeenCalled()
    },
  )
})

describe('in-run card of a wait released while other answers remain (3-2, D7)', () => {
  it('registers the retry of the same attempt by itself and says what remains (3-A4, 3-A5b)', async () => {
    const card = renderCard({
      waits: [awaitingOthers()],
      registerDecision: vi.fn<RegisterDecision>(pending),
    })
    expect(await screen.findByText(otherSlots)).toBeVisible()
    await waitFor(() =>
      expect(card.registerDecision).toHaveBeenCalledExactlyOnceWith(...retryDecision(1)),
    )
    await settle()
    expect(card.registerDecision).toHaveBeenCalledOnce()
    expect(card.onResumeDecisions).not.toHaveBeenCalled()
    expect(card.calls).toEqual([])
    expect(card.onClaimedRun).not.toHaveBeenCalled()
  })

  it.each([
    ['a slot of another attempt', [{ interruptId: authInterrupt, attempt: 1 }], 2],
    ['a slot of another interrupt', [{ interruptId: 'int-other', attempt: 1 }], 1],
    ['no slots', [], 1],
  ])('leaves the card to the user for %s', async (_case, slots, attempt) => {
    const card = renderCard({ waits: [awaitingOthers({ slots })], attempt })
    const user = userEvent.setup()
    const connect = await screen.findByRole('button', { name: '다시 연결하기' })
    await settle()
    expect(card.registerDecision).not.toHaveBeenCalled()
    expect(screen.queryByText(otherSlots)).toBeNull()
    await user.click(connect)
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
    completeOAuth()
    await waitFor(() =>
      expect(card.registerDecision).toHaveBeenCalledExactlyOnceWith(...retryDecision(attempt)),
    )
    expect(card.calls).toEqual([])
  })

  it('registers once and hands “다시 확인” back to the user when the registration fails', async () => {
    const registerDecision = vi
      .fn<RegisterDecision>()
      .mockRejectedValueOnce(new DOMException('replaced', 'AbortError'))
      .mockImplementation(pending)
    const card = renderCard({ waits: [awaitingOthers()], registerDecision })
    expect(await screen.findByRole('alert')).toHaveTextContent(
      '응답을 보내지 못했어요. 다시 시도해 주세요.',
    )
    await settle()
    expect(registerDecision).toHaveBeenCalledOnce()
    await userEvent.click(screen.getByRole('button', { name: '다시 확인' }))
    await waitFor(() => expect(registerDecision).toHaveBeenCalledTimes(2))
    expect(registerDecision).toHaveBeenLastCalledWith(...retryDecision(1))
    expect(card.calls).toEqual([])
  })

  it.each([
    ['연결 없이 계속', skipDecision, undefined],
    ['작업 취소', cancelDecision, cancelUnavailable],
  ])(
    'keeps the “%s” the user chose, without saying the run goes on with the connection, when the release comes after it (3-2)',
    async (button, decision, cancel) => {
      let served = restWait({ status: 'verifying', check_requested: true })
      const card = renderCard({
        waits: [snapshotWait({ status: 'verifying', checkRequested: true })],
        get: () => served,
        cancel,
        registerDecision: vi.fn<RegisterDecision>(pending),
      })
      expect(await screen.findByText('연결을 확인하고 있어요.')).toBeVisible()
      await userEvent.click(screen.getByRole('button', { name: button }))
      await waitFor(() =>
        expect(card.registerDecision).toHaveBeenCalledExactlyOnceWith(...decision),
      )

      served = restWait({
        status: 'released',
        continuation: 'awaiting_other_slots',
        check_requested: true,
      })
      readWaitAgain()
      await waitFor(() => expect(screen.queryByText('연결을 확인하고 있어요.')).toBeNull())
      await settle()
      expect(screen.queryByText(otherSlots)).toBeNull()
      expect(card.registerDecision).toHaveBeenCalledOnce()
    },
  )
})
