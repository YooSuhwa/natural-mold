import { useMemo } from 'react'
import { act } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { ConversationRunInput } from '@/lib/api/conversation-run-inputs'
import { csrfStore } from '@/lib/auth/csrf'
import {
  connectionRequirement,
  wireRequirement,
} from '@/lib/chat/__tests__/connection-requirement-fixtures'
import { useFailedInputRetryAction } from '@/lib/chat/commands/failed-input-retry'
import { connectionWaitListSchema } from '@/lib/chat/connection-wait'
import {
  createConnectionWaitStore,
  type ConnectionWaitStore,
} from '@/lib/chat/connection-wait-store'
import { HiTLContext } from '@/lib/chat/hitl-context'
import { queuedInput } from '@/lib/chat/message-queue/__tests__/server-message-queue-test-fixtures'
import { ServerMessageQueueProvider } from '@/lib/chat/message-queue/server-message-queue-context'
import type { ServerMessageQueueController } from '@/lib/chat/message-queue/server-message-queue-contract'
import type { AgentReadiness } from '@/lib/types/readiness'
import { FailedMessageRetryProvider } from '@/components/chat/failed-message-retry'

import { render, screen, userEvent, waitFor, within } from '../../../../../tests/test-utils'
import { FailedRunConnectionCard } from '../failed-run-connection-card'
import { ConnectionWaitContext } from '../use-connection-waits'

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
const waitId = 'wait-retry-1'
let failedRun = ''
let runSeq = 0
const wire = wireRequirement(
  { reason: 'expired', phase: 'launch' },
  { kind: 'oauth', credential_id: 'cred-1' },
)
const waitPath = `/api/conversations/${conversationId}/tool-connection-waits/${waitId}`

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

function restWait(status: string) {
  return {
    wait_id: waitId,
    target_kind: 'retry',
    status,
    continuation: null,
    last_outcome: null,
    continuation_run_id: null,
    requirements: [wire],
    expires_at: '2026-12-13T09:00:00Z',
    input_text: null,
  }
}

function serve(cancel = () => Response.json(restWait('canceled'))) {
  const posts: string[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
      const url = new URL(input instanceof Request ? input.url : String(input), 'http://localhost')
      const method = (init.method ?? 'GET').toUpperCase()
      if (method === 'POST') posts.push(url.pathname)
      if (method === 'POST' && url.pathname === waitPath + '/check')
        return Response.json(restWait('verifying'), { status: 202 })
      if (method === 'POST' && url.pathname === waitPath + '/cancel') return cancel()
      if (method === 'GET' && url.pathname === waitPath) return Response.json(restWait('waiting'))
      return Response.json({ detail: 'Unconfigured test endpoint' }, { status: 404 })
    }),
  )
  return posts
}

function waitStore(status = 'waiting') {
  const store = createConnectionWaitStore(conversationId, () => ({
    onEnded: vi.fn(),
    onGone: vi.fn(),
    restoreText: () => ({ kind: 'restored' }),
  }))
  store.sync(
    connectionWaitListSchema.parse([
      {
        waitId,
        targetKind: 'retry',
        status,
        continuation: null,
        lastOutcome: null,
        sourceRunId: failedRun,
        inputId: 'input-failed',
        continuationRunId: null,
        requirements: [wire],
      },
    ]),
  )
  return store
}

const retried = vi.fn<(input: ConversationRunInput) => Promise<void>>()

function Harness({ store }: { readonly store: ConnectionWaitStore }) {
  const inputs = useMemo(
    () => [queuedInput({ id: 'input-failed', run_id: failedRun, status: 'claimed' })],
    [],
  )
  const controller = useMemo(
    () => ({ refresh: vi.fn(async () => {}) }) as unknown as ServerMessageQueueController,
    [],
  )
  const retryAction = useFailedInputRetryAction(inputs, failedRun, retried)
  const value = useMemo(() => ({ failedRunId: failedRun, retryAction }), [retryAction])
  const scope = useMemo(() => ({ store, interruptRunId: null }), [store])
  return (
    <HiTLContext.Provider value={{ agentId: 'agent-1', onResumeDecisions: vi.fn() }}>
      <ServerMessageQueueProvider controller={controller}>
        <FailedMessageRetryProvider value={value}>
          <ConnectionWaitContext.Provider value={scope}>
            <FailedRunConnectionCard
              messageId={`moldy-failed-${failedRun}`}
              requirements={[
                connectionRequirement(
                  { reason: 'expired', phase: 'launch' },
                  { kind: 'oauth', credential_id: 'cred-1' },
                ),
              ]}
              fallback={<p>plain failed bubble</p>}
            />
          </ConnectionWaitContext.Provider>
        </FailedMessageRetryProvider>
      </ServerMessageQueueProvider>
    </HiTLContext.Provider>
  )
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
  failedRun = `run-failed-wait-${++runSeq}`
  csrfStore.set('synthetic-csrf')
  retried.mockResolvedValue(undefined)
  readiness.get.mockResolvedValue(ready('srv-1'))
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

describe('FailedRunConnectionCard with a server retry wait (2-7)', () => {
  it('only asks the server to check after the connection, and never retries from the browser (2-A21)', async () => {
    const posts = serve()
    const user = userEvent.setup()
    render(<Harness store={waitStore()} />)
    const shown = screen.getByRole('region', { name: 'Confluence에 다시 연결해 주세요' })

    await user.click(within(shown).getByRole('button', { name: '다시 연결하기' }))
    await within(shown).findByText('열린 창에서 연결을 마쳐 주세요.')
    completeOAuth()
    await waitFor(() => expect(posts).toEqual([waitPath + '/check']))
    expect(await within(shown).findByText('연결을 확인하고 있어요.')).toBeVisible()

    completeOAuth()
    await act(async () => {})
    expect(retried).not.toHaveBeenCalled()
    expect(readiness.get).not.toHaveBeenCalled()
    expect(posts).toEqual([waitPath + '/check'])
  })

  it('cancels the wait from the bubble and closes the card like stage 1', async () => {
    const posts = serve()
    const user = userEvent.setup()
    render(<Harness store={waitStore()} />)
    const shown = screen.getByRole('region', { name: 'Confluence에 다시 연결해 주세요' })
    await user.click(within(shown).getByRole('button', { name: '작업 취소' }))
    expect(await screen.findByText('plain failed bubble')).toBeVisible()
    expect(posts).toEqual([waitPath + '/cancel'])
    expect(retried).not.toHaveBeenCalled()
  })

  it('keeps the plain bubble for a retry wait canceled in another tab or before a reload', () => {
    const posts = serve()
    render(<Harness store={waitStore('canceled')} />)
    expect(screen.getByText('plain failed bubble')).toBeVisible()
    expect(screen.queryByRole('region')).toBeNull()
    expect(posts).toEqual([])
  })
})
