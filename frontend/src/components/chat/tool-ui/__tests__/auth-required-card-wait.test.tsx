import { useMemo, type ReactNode } from 'react'
import type { AssistantRuntime } from '@assistant-ui/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { NextIntlClientProvider } from 'next-intl'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { csrfStore } from '@/lib/auth/csrf'
import { wireRequirement } from '@/lib/chat/__tests__/connection-requirement-fixtures'
import { connectionWaitListSchema } from '@/lib/chat/connection-wait'
import { HiTLContext } from '@/lib/chat/hitl-context'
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
const waitPath = `/api/conversations/${conversationId}/tool-connection-waits/${waitId}`
const slack = wireRequirement(
  { reason: 'expired', phase: 'in_run' },
  { kind: 'oauth', credential_id: 'cred-1' },
  { id: 'srv-slack', name: 'Slack' },
)
const notion = wireRequirement(
  { reason: 'expired', phase: 'in_run' },
  { kind: 'oauth', credential_id: 'cred-2' },
  { id: 'srv-notion', name: 'Notion' },
)
const snapshotWaitsOf = (requirements: (typeof slack)[]) =>
  connectionWaitListSchema.parse([
    {
      waitId,
      targetKind: 'checkpoint',
      status: 'waiting',
      continuation: null,
      lastOutcome: null,
      sourceRunId: interruptedRun,
      inputId: null,
      continuationRunId: null,
      requirements,
    },
  ])
let served: Record<string, unknown> = {}

type Render = (props: { args: Record<string, unknown>; status: { type: string } }) => ReactNode
const renderCard = AuthRequiredCard as unknown as Render

function restWait(overrides: Record<string, unknown> = {}) {
  return {
    wait_id: waitId,
    target_kind: 'checkpoint',
    status: 'waiting',
    continuation: null,
    last_outcome: null,
    continuation_run_id: null,
    requirements: [slack],
    expires_at: '2026-12-13T09:00:00Z',
    input_text: null,
    ...overrides,
  }
}

function serve(cancel: () => Response) {
  const posts: string[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
      const url = new URL(input instanceof Request ? input.url : String(input), 'http://localhost')
      const method = (init.method ?? 'GET').toUpperCase()
      if (method === 'POST') posts.push(url.pathname)
      if (method === 'POST' && url.pathname === waitPath + '/check')
        return Response.json(restWait({ ...served, status: 'verifying' }), { status: 202 })
      if (method === 'POST' && url.pathname === waitPath + '/cancel') return cancel()
      if (method === 'GET' && url.pathname === waitPath) return Response.json(restWait(served))
      return Response.json({ detail: 'Unconfigured test endpoint' }, { status: 404 })
    }),
  )
  return posts
}

function Scope({
  children,
  onClaimedRun,
  snapshotWaits,
}: {
  readonly children: ReactNode
  readonly onClaimedRun: (runId: string) => void
  readonly snapshotWaits: ReturnType<typeof snapshotWaitsOf>
}) {
  const runtime = useMemo(
    () =>
      ({
        thread: { composer: { getState: () => ({ text: '', attachments: [] }), setText: vi.fn() } },
      }) as unknown as Pick<AssistantRuntime, 'thread'>,
    [],
  )
  const messageQueue = useMemo(() => ({ refresh: vi.fn(async () => {}) }), [])
  const { store } = useConnectionWaits({
    conversationId,
    snapshotWaits,
    runtime,
    messageQueue,
    onClaimedRun,
    onRunCanceled: vi.fn(),
    running: false,
  })
  const scope = useMemo(() => ({ store, interruptRunId: interruptedRun }), [store])
  return <ConnectionWaitContext.Provider value={scope}>{children}</ConnectionWaitContext.Provider>
}

function renderWaiting(
  cancel: () => Response = () => Response.json(restWait()),
  requirements: (typeof slack)[] = [slack],
) {
  served = { requirements }
  const posts = serve(cancel)
  const registerDecision = vi.fn().mockResolvedValue(undefined)
  const onClaimedRun = vi.fn()
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <NextIntlClientProvider locale="ko" messages={messages}>
      <QueryClientProvider client={client}>
        <HiTLContext.Provider
          value={{ onResumeDecisions: vi.fn(), registerDecision, agentId: 'agent-1' }}
        >
          <Scope onClaimedRun={onClaimedRun} snapshotWaits={snapshotWaitsOf(requirements)}>
            {renderCard({
              args: {
                reason: 'auth_needed',
                attempt: 1,
                items: requirements.map((connection) => ({
                  resource_name: (connection.resource as { name: string }).name,
                  resource_type: 'mcp_server',
                  fixable_by: 'me',
                  connection,
                })),
                hitl_action_index: 0,
                hitl_total_actions: 1,
                hitl_interrupt_id: 'int-1',
              },
              status: { type: 'requires-action' },
            })}
          </Scope>
        </HiTLContext.Provider>
      </QueryClientProvider>
    </NextIntlClientProvider>,
  )
  return { posts, registerDecision, onClaimedRun }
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

let open: ReturnType<typeof vi.spyOn>

beforeEach(() => {
  vi.clearAllMocks()
  csrfStore.set('synthetic-csrf')
  readiness.get.mockResolvedValue({ overall: 'ready', items: [] })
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
  vi.useRealTimers()
  csrfStore.clear()
})

describe('in-run connection card with a checkpoint wait (2-7)', () => {
  it('asks the server to check instead of sending the retry decision', async () => {
    const { posts, registerDecision } = renderWaiting()
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: '다시 연결하기' }))
    await screen.findByText('열린 창에서 연결을 마쳐 주세요.')
    completeOAuth()
    await waitFor(() => expect(posts).toEqual([waitPath + '/check']))
    expect(await screen.findByText('연결을 확인하고 있어요.')).toBeVisible()
    expect(registerDecision).not.toHaveBeenCalled()
    expect(readiness.get).not.toHaveBeenCalled()
  })

  it('falls back to the cancel decision while the server cannot cancel a checkpoint wait', async () => {
    const { posts, registerDecision } = renderWaiting(() =>
      Response.json(
        {
          error: {
            code: 'TOOL_CONNECTION_WAIT_CHECKPOINT_CANCEL_UNAVAILABLE',
            message: 'Use the cancel decision',
          },
        },
        { status: 409 },
      ),
    )
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: '작업 취소' }))
    await waitFor(() =>
      expect(registerDecision).toHaveBeenCalledWith(
        0,
        { type: 'respond', message: 'cancel', attempt: 1 },
        '작업 취소',
        'int-1',
      ),
    )
    expect(posts).toEqual([waitPath + '/cancel'])
  })

  it('says the run already continues and attaches to it when the cancel came after the release', async () => {
    const { registerDecision, onClaimedRun } = renderWaiting(() =>
      Response.json(
        restWait({
          status: 'released',
          continuation: 'resumed',
          continuation_run_id: 'run-resumed',
        }),
      ),
    )
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: '작업 취소' }))
    expect(await screen.findByText('이미 이어서 진행하고 있어요.')).toBeVisible()
    expect(onClaimedRun).toHaveBeenCalledExactlyOnceWith('run-resumed')
    expect(registerDecision).not.toHaveBeenCalled()
  })
})

describe('two items in one checkpoint wait', () => {
  const flush = () => act(() => vi.advanceTimersByTimeAsync(0))
  const row = (name: string) => {
    const found = screen.getAllByRole('listitem').find((item) => item.textContent?.includes(name))
    if (!found) throw new Error(`No row for ${name}`)
    return found
  }

  it('counts only the open item and offers the finished one again when the server still finds it unconnected', async () => {
    vi.useFakeTimers()
    const { posts, registerDecision } = renderWaiting(undefined, [slack, notion])
    await flush()
    expect(screen.getByRole('heading', { name: '연결이 필요한 도구가 2개 있어요' })).toBeVisible()

    fireEvent.click(within(row('Slack')).getByRole('button'))
    await flush()
    completeOAuth()
    await flush()
    expect(posts).toEqual([waitPath + '/check'])
    expect(screen.getByRole('heading', { name: '연결이 필요한 도구가 1개 있어요' })).toBeVisible()
    expect(row('Slack')).toHaveTextContent('Slack 연결을 마쳤어요')
    expect(within(row('Slack')).queryByRole('button')).toBeNull()
    expect(within(row('Notion')).getByRole('button')).toBeEnabled()

    served = { requirements: [slack, notion], last_outcome: 'unresolved', check_requested: true }
    await act(() => vi.advanceTimersByTimeAsync(3_000))
    expect(screen.getByRole('heading', { name: '연결이 필요한 도구가 2개 있어요' })).toBeVisible()
    expect(row('Slack')).not.toHaveTextContent('Slack 연결을 마쳤어요')
    expect(within(row('Slack')).getByRole('button')).toBeEnabled()
    expect(registerDecision).not.toHaveBeenCalled()
  })
})
