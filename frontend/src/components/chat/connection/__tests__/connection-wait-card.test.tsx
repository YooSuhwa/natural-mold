import { useMemo } from 'react'
import type { AssistantRuntime } from '@assistant-ui/react'
import { act, fireEvent } from '@testing-library/react'
import { toast } from 'sonner'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ThreadScope } from '@/components/chat/approval-navigation'
import { AgentReadinessGate } from '@/components/readiness/agent-readiness-gate'
import type { ConversationRunInput } from '@/lib/api/conversation-run-inputs'
import { csrfStore } from '@/lib/auth/csrf'
import {
  connectionRequirement,
  wireRequirement,
} from '@/lib/chat/__tests__/connection-requirement-fixtures'
import {
  announceConnectionWait,
  connectionWaitListSchema,
  type SnapshotConnectionWait,
} from '@/lib/chat/connection-wait'
import {
  message,
  queuedInput,
  queueList,
} from '@/lib/chat/message-queue/__tests__/server-message-queue-test-fixtures'
import { shouldRouteComposerToServerQueue } from '@/lib/chat/message-queue/server-message-queue'
import type { ServerMessageQueueOptions } from '@/lib/chat/message-queue/server-message-queue-contract'
import { useServerMessageQueue } from '@/lib/chat/message-queue/use-server-message-queue'

import { render, screen, within } from '../../../../../tests/test-utils'
import { ConnectionWaitCards } from '../connection-wait-card'
import { composerConnectionWaits, useConnectionWaits } from '../use-connection-waits'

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
const waitId = 'wait-input-1'
const inputId = 'input-1'
const continuedRunId = 'run-continued'
const sentText = '이번 주 일정 정리해 줘'
const failedCheck = '아직 연결되지 않았어요. 연결 창에서 마지막 단계까지 마쳤는지 확인해 주세요.'
const confluence = wireRequirement({}, { kind: 'oauth', credential_id: 'cred-1' })
const queuePath = `/api/conversations/${conversationId}/run-inputs`
const waitPath = (id: string) => `/api/conversations/${conversationId}/tool-connection-waits/${id}`

type Wire = Record<string, unknown>

function restWait(overrides: Wire = {}): Wire {
  return {
    wait_id: waitId,
    target_kind: 'input',
    status: 'waiting',
    continuation: null,
    last_outcome: null,
    continuation_run_id: null,
    requirements: [confluence],
    expires_at: '2026-12-13T09:00:00Z',
    input_text: null,
    ...overrides,
  }
}

function snapshotWaits(...items: Wire[]): readonly SnapshotConnectionWait[] {
  return connectionWaitListSchema.parse(
    (items.length ? items : [{}]).map((item) => ({
      waitId,
      targetKind: 'input',
      status: 'waiting',
      continuation: null,
      lastOutcome: null,
      sourceRunId: null,
      inputId,
      continuationRunId: null,
      requirements: [confluence],
      ...item,
    })),
  )
}

const waitingInput = (overrides: Partial<ConversationRunInput> = {}) =>
  queuedInput({
    id: inputId,
    connection_wait: { wait_id: waitId, status: 'waiting' },
    ...overrides,
  })

function serve() {
  const waits = new Map<string, Wire>()
  const cancels = new Map<string, () => Response | Promise<Response>>()
  const checks = new Map<string, () => Response>()
  const gets = new Map<string, () => Response | undefined>()
  let inputs: readonly ConversationRunInput[] = []
  const calls: { method: string; path: string }[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
      const url = new URL(input instanceof Request ? input.url : String(input), 'http://localhost')
      const method = (init.method ?? 'GET').toUpperCase()
      const path = url.pathname
      calls.push({ method, path })
      if (method === 'GET' && path === queuePath) return Response.json(queueList(inputs))
      for (const [id, wait] of waits) {
        if (method === 'GET' && path === waitPath(id))
          return gets.get(id)?.() ?? Response.json(wait)
        if (method === 'POST' && path === waitPath(id) + '/check') {
          const refused = checks.get(id)?.()
          if (refused) return refused
          const checked = { ...wait, status: 'verifying', check_requested: true }
          waits.set(id, checked)
          return Response.json(checked, { status: 202 })
        }
        if (method === 'POST' && path === waitPath(id) + '/cancel')
          return cancels.get(id)?.() ?? Response.json(wait)
      }
      return Response.json({ detail: 'Unconfigured test endpoint' }, { status: 404 })
    }),
  )
  return {
    waits,
    cancels,
    checks,
    gets,
    setInputs: (next: readonly ConversationRunInput[]) => {
      inputs = next
    },
    count: (method: string, path: string) =>
      calls.filter((call) => call.method === method && call.path === path).length,
    posts: () => calls.filter((call) => call.method === 'POST').map((call) => call.path),
  }
}

function fakeComposer(text = '') {
  const draft = { text }
  const composer = {
    getState: () => ({ text: draft.text, attachments: [] }),
    setText: vi.fn((next: string) => {
      draft.text = next
    }),
  }
  return composer
}

const submit = vi.fn<ServerMessageQueueOptions['submit']>()
const resumed = vi.fn<(runId: string) => void>()
const runCanceled = vi.fn()
const noSnapshotWaits: readonly SnapshotConnectionWait[] = []

function sendWaitsOnServer(api: ReturnType<typeof serve>) {
  submit.mockImplementation(async () => {
    api.setInputs([waitingInput()])
    announceConnectionWait({
      conversationId,
      inputId,
      waitId,
      requirements: [connectionRequirement({}, { kind: 'oauth', credential_id: 'cred-1' })],
    })
    return { inputId, inputStatus: 'pending', revision: 1, position: 1 }
  })
}

function Harness({
  waits,
  composer,
  onClaimedRun = vi.fn(),
  send,
}: {
  readonly waits: readonly SnapshotConnectionWait[]
  readonly composer: ReturnType<typeof fakeComposer>
  readonly onClaimedRun?: (runId: string) => void
  readonly send?: string
}) {
  const queue = useServerMessageQueue({ conversationId, submit, onClaimedRun })
  const runtime = useMemo(
    () => ({ thread: { composer } }) as unknown as Pick<AssistantRuntime, 'thread'>,
    [composer],
  )
  const connection = useConnectionWaits({
    conversationId,
    snapshotWaits: waits,
    runtime,
    messageQueue: queue.controller,
    onClaimedRun: resumed,
    onRunCanceled: runCanceled,
    running: false,
  })
  return (
    <>
      {send !== undefined && (
        <>
          <button
            type="button"
            onClick={() => void queue.controller.enqueue(message(send), 'request-queued')}
          >
            대기열로 보내기
          </button>
          <p>
            composer: {shouldRouteComposerToServerQueue(queue.snapshot, false) ? 'queue' : 'send'}
          </p>
        </>
      )}
      <ConnectionWaitCards
        store={connection.store}
        waits={composerConnectionWaits(connection.waits, null)}
        agentId="agent-1"
        failedRunId={null}
      />
    </>
  )
}

const flush = () => act(() => vi.advanceTimersByTimeAsync(0))
const advance = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms))
const card = (name: string) => screen.getByRole('region', { name })
const click = (element: HTMLElement) => act(() => fireEvent.click(element))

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
  vi.useFakeTimers()
  vi.clearAllMocks()
  submit.mockReset()
  window.localStorage.clear()
  csrfStore.set('synthetic-csrf')
  credentials.startOAuth2.mockResolvedValue({
    authorization_url: 'https://auth.example',
    state: 's',
  })
  const popup = { location: { href: 'about:blank' }, close: vi.fn(), focus: vi.fn(), closed: false }
  open = vi.spyOn(window, 'open').mockReturnValue(popup as unknown as Window)
})

afterEach(() => {
  open.mockRestore()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  csrfStore.clear()
})

describe('connection wait card (2-7)', () => {
  it('reads only the wait every 3 seconds for 10 minutes, then one queue read attaches to the run (2-A28)', async () => {
    const api = serve()
    api.waits.set(waitId, restWait({ last_outcome: 'unresolved' }))
    api.setInputs([waitingInput()])
    const claimed = vi.fn()
    render(<Harness waits={snapshotWaits()} composer={fakeComposer()} onClaimedRun={claimed} />)
    await flush()
    expect(card('Confluence 연결이 필요해요')).toBeVisible()
    expect(api.count('GET', queuePath)).toBe(1)

    await advance(600_000)
    expect(api.count('GET', queuePath)).toBe(1)
    expect(api.count('GET', waitPath(waitId))).toBe(200)
    expect(claimed).not.toHaveBeenCalled()

    api.waits.set(waitId, restWait({ status: 'released', continuation: 'dispatched' }))
    api.setInputs([
      queuedInput({
        id: inputId,
        status: 'claimed',
        run_id: continuedRunId,
        claimed_at: '2026-12-12T09:10:00Z',
      }),
    ])
    await advance(3_000)
    expect(api.count('GET', waitPath(waitId))).toBe(201)
    expect(api.count('GET', queuePath)).toBe(2)
    expect(claimed).toHaveBeenCalledExactlyOnceWith(continuedRunId)

    await advance(600_000)
    expect(api.count('GET', queuePath)).toBe(2)
    expect(api.count('GET', waitPath(waitId))).toBe(201)
    expect(screen.queryByRole('region')).toBeNull()
    expect(api.posts()).toEqual([])
  })

  it('holds a send from the queue composer behind its wait, reads only the wait, then one queue read attaches to the run (2-A28)', async () => {
    const api = serve()
    api.waits.set(waitId, restWait({ last_outcome: 'unresolved' }))
    sendWaitsOnServer(api)
    const claimed = vi.fn()
    render(
      <Harness
        waits={noSnapshotWaits}
        composer={fakeComposer()}
        onClaimedRun={claimed}
        send={sentText}
      />,
    )
    await flush()
    await click(screen.getByRole('button', { name: '대기열로 보내기' }))
    await flush()
    expect(card('Confluence 연결이 필요해요')).toBeVisible()
    expect(submit).toHaveBeenCalledOnce()
    const reads = api.count('GET', queuePath)

    await advance(600_000)
    expect(api.count('GET', queuePath)).toBe(reads)
    expect(api.count('GET', waitPath(waitId))).toBe(200)
    expect(claimed).not.toHaveBeenCalled()

    api.waits.set(waitId, restWait({ status: 'released', continuation: 'dispatched' }))
    api.setInputs([
      queuedInput({
        id: inputId,
        status: 'claimed',
        run_id: continuedRunId,
        claimed_at: '2026-12-12T09:10:00Z',
      }),
    ])
    await advance(3_000)
    expect(api.count('GET', queuePath)).toBe(reads + 1)
    expect(claimed).toHaveBeenCalledExactlyOnceWith(continuedRunId)
    expect(submit).toHaveBeenCalledOnce()
  })

  it('stops reading the queue once the wait of a queued send is canceled, and the composer sends directly again', async () => {
    const api = serve()
    api.waits.set(waitId, restWait())
    api.cancels.set(waitId, () => {
      api.setInputs([queuedInput({ id: inputId, status: 'canceled' })])
      return Response.json(restWait({ status: 'canceled', input_text: sentText }))
    })
    sendWaitsOnServer(api)
    const composer = fakeComposer()
    render(<Harness waits={noSnapshotWaits} composer={composer} send={sentText} />)
    await flush()
    await click(screen.getByRole('button', { name: '대기열로 보내기' }))
    await flush()
    expect(screen.getByText('composer: queue')).toBeVisible()

    await click(
      within(card('Confluence 연결이 필요해요')).getByRole('button', { name: '작업 취소' }),
    )
    await flush()
    expect(composer.setText).toHaveBeenCalledExactlyOnceWith(sentText)
    expect(card('이 요청을 취소했어요')).toBeVisible()
    const reads = api.count('GET', queuePath)
    await advance(60_000)
    expect(api.count('GET', queuePath)).toBe(reads)
    expect(screen.getByText('composer: send')).toBeVisible()
  })

  it('shows a different copy for each recorded outcome, from the snapshot and from GET (2-A27)', async () => {
    const jira = wireRequirement(
      {},
      { kind: 'oauth', credential_id: 'cred-2' },
      { id: 'srv-2', name: 'Jira' },
    )
    const slack = wireRequirement(
      {},
      { kind: 'oauth', credential_id: 'cred-3' },
      { id: 'srv-3', name: 'Slack' },
    )
    const api = serve()
    api.waits.set('wait-a', restWait({ wait_id: 'wait-a', last_outcome: 'unresolved' }))
    api.waits.set(
      'wait-b',
      restWait({ wait_id: 'wait-b', last_outcome: 'check_unavailable', requirements: [jira] }),
    )
    api.waits.set(
      'wait-c',
      restWait({ wait_id: 'wait-c', last_outcome: 'continue_unavailable', requirements: [slack] }),
    )
    const waits = snapshotWaits(
      { waitId: 'wait-a', lastOutcome: 'unresolved' },
      {
        waitId: 'wait-b',
        lastOutcome: 'check_unavailable',
        requirements: [jira],
        inputId: 'input-2',
      },
      {
        waitId: 'wait-c',
        lastOutcome: 'continue_unavailable',
        requirements: [slack],
        inputId: 'input-3',
      },
    )
    render(<Harness waits={waits} composer={fakeComposer()} />)
    await flush()

    const unresolved = card('Confluence 연결이 필요해요')
    const checkUnavailable = card('Jira 연결이 필요해요')
    const continueUnavailable = card('Slack 연결이 필요해요')
    expect(within(checkUnavailable).getByRole('status')).toHaveTextContent(
      '지금은 연결을 확인하지 못했어요. 잠시 뒤에 ‘다시 확인’을 눌러 주세요.',
    )
    expect(within(continueUnavailable).getByRole('status')).toHaveTextContent(
      '지금은 이어서 진행하지 못했어요. 잠시 뒤에 ‘다시 확인’을 눌러 주세요.',
    )
    expect(within(unresolved).queryByRole('status')).toBeNull()

    await click(within(unresolved).getByRole('button', { name: '다시 확인' }))
    await flush()
    expect(within(unresolved).getByRole('status')).toHaveTextContent('연결을 확인하고 있어요.')

    api.waits.set(
      'wait-a',
      restWait({ wait_id: 'wait-a', last_outcome: 'unresolved', check_requested: true }),
    )
    api.waits.set(
      'wait-b',
      restWait({ wait_id: 'wait-b', last_outcome: 'continue_unavailable', requirements: [jira] }),
    )
    await advance(3_000)
    expect(within(unresolved).getByRole('status')).toHaveTextContent(failedCheck)
    expect(within(checkUnavailable).getByRole('status')).toHaveTextContent(
      '지금은 이어서 진행하지 못했어요. 잠시 뒤에 ‘다시 확인’을 눌러 주세요.',
    )
  })

  it.each([
    { checkRequested: true, shown: true },
    { checkRequested: false, shown: false },
  ])(
    'restores the failed-check line on another device only when the server says a check was asked for (2-5, 2-A13, checkRequested $checkRequested)',
    async ({ checkRequested, shown }) => {
      const api = serve()
      api.waits.set(
        waitId,
        restWait({ last_outcome: 'unresolved', check_requested: checkRequested }),
      )
      api.setInputs([waitingInput()])
      render(
        <Harness
          waits={snapshotWaits({ lastOutcome: 'unresolved', checkRequested })}
          composer={fakeComposer()}
        />,
      )
      await flush()
      const status = within(card('Confluence 연결이 필요해요')).queryByRole('status')
      if (shown) expect(status).toHaveTextContent(failedCheck)
      else expect(status).toBeNull()
      expect(api.posts()).toEqual([])
    },
  )

  it('shows the failed-check line when a check started elsewhere leaves the connection unresolved (2-5, 2-A7)', async () => {
    const api = serve()
    api.waits.set(waitId, restWait({ last_outcome: 'unresolved' }))
    api.setInputs([waitingInput()])
    render(
      <Harness waits={snapshotWaits({ lastOutcome: 'unresolved' })} composer={fakeComposer()} />,
    )
    await flush()
    const shown = card('Confluence 연결이 필요해요')
    expect(within(shown).queryByRole('status')).toBeNull()

    api.waits.set(waitId, restWait({ last_outcome: 'unresolved', check_requested: true }))
    await advance(3_000)
    expect(within(shown).getByRole('status')).toHaveTextContent(failedCheck)
    expect(api.posts()).toEqual([])
  })

  it('asks the server to check when the connection window finishes and on 다시 확인, and never sends the input itself', async () => {
    const api = serve()
    api.waits.set(waitId, restWait())
    api.setInputs([waitingInput()])
    render(<Harness waits={snapshotWaits()} composer={fakeComposer()} />)
    await flush()
    const shown = card('Confluence 연결이 필요해요')

    await click(within(shown).getByRole('button', { name: 'Confluence 연결하기' }))
    await flush()
    expect(within(shown).getByRole('status')).toHaveTextContent('열린 창에서 연결을 마쳐 주세요.')
    completeOAuth()
    await flush()
    expect(api.posts()).toEqual([waitPath(waitId) + '/check'])
    expect(within(shown).getByRole('status')).toHaveTextContent('연결을 확인하고 있어요.')

    api.waits.set(waitId, restWait({ last_outcome: 'unresolved', check_requested: true }))
    await advance(3_000)
    expect(within(shown).getByRole('status')).toHaveTextContent(failedCheck)
    await click(within(shown).getByRole('button', { name: '다시 확인' }))
    await flush()
    expect(api.posts()).toEqual([waitPath(waitId) + '/check', waitPath(waitId) + '/check'])
    expect(readiness.get).not.toHaveBeenCalled()
  })

  describe('two items in one wait', () => {
    const jira = wireRequirement(
      {},
      { kind: 'oauth', credential_id: 'cred-2' },
      { id: 'srv-2', name: 'Jira' },
    )
    const both = [confluence, jira]

    async function finishConfluence(api: ReturnType<typeof serve>) {
      api.waits.set(waitId, restWait({ requirements: both }))
      api.setInputs([waitingInput()])
      render(<Harness waits={snapshotWaits({ requirements: both })} composer={fakeComposer()} />)
      await flush()
      const shown = card('연결이 필요한 도구가 2개 있어요')
      const [confluenceRow] = within(shown).getAllByRole('listitem')
      await click(within(confluenceRow).getByRole('button', { name: 'Confluence 연결하기' }))
      await flush()
      completeOAuth()
      await flush()
      expect(api.posts()).toEqual([waitPath(waitId) + '/check'])
      return shown
    }

    it('counts only the items still open and shows the finished item as done, without its button', async () => {
      const api = serve()
      const shown = await finishConfluence(api)

      expect(
        within(shown).getByRole('heading', { name: '연결이 필요한 도구가 1개 있어요' }),
      ).toBeVisible()
      const [confluenceRow, jiraRow] = within(shown).getAllByRole('listitem')
      expect(confluenceRow).toHaveTextContent('Confluence 연결을 마쳤어요')
      expect(within(confluenceRow).queryByRole('button')).toBeNull()
      expect(within(jiraRow).getByRole('button', { name: 'Jira 연결하기' })).toBeEnabled()

      api.waits.set(
        waitId,
        restWait({ last_outcome: 'unresolved', check_requested: true, requirements: [jira] }),
      )
      await advance(3_000)
      expect(card('Jira 연결이 필요해요')).toBeVisible()
    })

    it('offers the button again when the server still finds the finished item unconnected', async () => {
      const api = serve()
      const shown = await finishConfluence(api)

      api.waits.set(
        waitId,
        restWait({ last_outcome: 'unresolved', check_requested: true, requirements: both }),
      )
      await advance(3_000)
      expect(
        within(shown).getByRole('heading', { name: '연결이 필요한 도구가 2개 있어요' }),
      ).toBeVisible()
      const [confluenceRow] = within(shown).getAllByRole('listitem')
      expect(confluenceRow).toHaveTextContent('Confluence 연결이 필요해요')
      expect(
        within(confluenceRow).getByRole('button', { name: 'Confluence 연결하기' }),
      ).toBeEnabled()
    })
  })

  it('says to check again a little later when the server turns down 다시 확인 for too many checks, and the wait stays as it was', async () => {
    const api = serve()
    api.waits.set(waitId, restWait({ last_outcome: 'unresolved', check_requested: true }))
    api.checks.set(waitId, () =>
      Response.json({ error: 'Rate limit exceeded: 30 per 1 minute' }, { status: 429 }),
    )
    api.setInputs([waitingInput()])
    render(
      <Harness
        waits={snapshotWaits({ lastOutcome: 'unresolved', checkRequested: true })}
        composer={fakeComposer()}
      />,
    )
    await flush()
    const shown = card('Confluence 연결이 필요해요')
    expect(within(shown).getByRole('status')).toHaveTextContent(failedCheck)

    await click(within(shown).getByRole('button', { name: '다시 확인' }))
    await flush()
    expect(api.posts()).toEqual([waitPath(waitId) + '/check'])
    expect(within(shown).getByRole('status')).toHaveTextContent(
      '지금은 연결을 확인하지 못했어요. 잠시 뒤에 ‘다시 확인’을 눌러 주세요.',
    )
    expect(within(shown).getByRole('button', { name: '다시 확인' })).toBeEnabled()
    expect(submit).not.toHaveBeenCalled()
    expect(readiness.get).not.toHaveBeenCalled()
  })

  it('offers 다시 시도 when the connection is only briefly unavailable, and it only asks the server to check (1-4, 2-7)', async () => {
    const api = serve()
    const transient = wireRequirement({ reason: 'transient' }, { kind: 'none' })
    api.waits.set(
      waitId,
      restWait({ last_outcome: 'check_unavailable', requirements: [transient] }),
    )
    api.setInputs([waitingInput()])
    render(
      <Harness
        waits={snapshotWaits({ lastOutcome: 'check_unavailable', requirements: [transient] })}
        composer={fakeComposer()}
      />,
    )
    await flush()
    const shown = card('Confluence에 잠시 연결할 수 없어요')
    expect(shown).toHaveTextContent('잠시 뒤에 ‘다시 시도’를 눌러 주세요.')

    await click(within(shown).getByRole('button', { name: '다시 시도' }))
    await flush()
    expect(api.posts()).toEqual([waitPath(waitId) + '/check'])
    expect(within(shown).getByRole('status')).toHaveTextContent('연결을 확인하고 있어요.')
    expect(submit).not.toHaveBeenCalled()
    expect(readiness.get).not.toHaveBeenCalled()
  })

  it('cancels the wait, puts the sent text back, and reads the queue again', async () => {
    const api = serve()
    api.waits.set(waitId, restWait())
    api.cancels.set(waitId, () => {
      api.setInputs([])
      return Response.json(restWait({ status: 'canceled', input_text: sentText }))
    })
    api.setInputs([waitingInput()])
    const composer = fakeComposer()
    render(<Harness waits={snapshotWaits()} composer={composer} />)
    await flush()

    await click(
      within(card('Confluence 연결이 필요해요')).getByRole('button', { name: '작업 취소' }),
    )
    await flush()
    expect(api.posts()).toEqual([waitPath(waitId) + '/cancel'])
    expect(composer.setText).toHaveBeenCalledExactlyOnceWith(sentText)
    const ended = card('이 요청을 취소했어요')
    expect(ended).toHaveTextContent(
      '나중에 연결해도 자동으로 실행하지 않아요. 보낸 글은 입력창에 다시 넣어 두었어요.',
    )
    expect(api.count('GET', queuePath)).toBe(2)

    await click(within(ended).getByRole('button', { name: '연결 안내 닫기' }))
    expect(screen.queryByRole('region')).toBeNull()
  })

  it('wraps an ended notice and closes it from a touch-sized button that names what it closes', async () => {
    const api = serve()
    const retry = { wait_id: 'wait-retry', target_kind: 'retry', status: 'canceled' }
    api.waits.set('wait-retry', restWait(retry))
    render(
      <Harness
        waits={snapshotWaits({
          waitId: 'wait-retry',
          targetKind: 'retry',
          status: 'canceled',
          sourceRunId: 'run-failed',
          inputId: 'input-failed',
        })}
        composer={fakeComposer()}
      />,
    )
    await flush()
    const ended = card('이 요청을 취소했어요')
    expect(ended).toHaveClass('wrap-anywhere')
    expect(within(ended).queryByRole('button', { name: '닫기' })).toBeNull()
    const close = within(ended).getByRole('button', { name: '연결 안내 닫기' })
    expect(close).toHaveClass('size-7', 'pointer-coarse:size-11')

    await click(close)
    expect(screen.queryByRole('region')).toBeNull()
  })

  it('shows the cancel while it runs, sends it once, and announces the canceled request', async () => {
    const api = serve()
    const answer = Promise.withResolvers<Response>()
    api.waits.set(waitId, restWait())
    api.cancels.set(waitId, () => answer.promise)
    api.setInputs([waitingInput()])
    render(
      <ThreadScope conversationId={conversationId}>
        <Harness waits={snapshotWaits()} composer={fakeComposer()} />
      </ThreadScope>,
    )
    await flush()
    const shown = card('Confluence 연결이 필요해요')
    const cancel = within(shown).getByRole('button', { name: '작업 취소' })

    act(() => {
      fireEvent.click(cancel)
      fireEvent.click(cancel)
    })
    await flush()
    expect(api.count('POST', waitPath(waitId) + '/cancel')).toBe(1)
    expect(within(shown).getByRole('status')).toHaveTextContent('작업을 취소하고 있어요.')
    expect(cancel).toBeDisabled()
    expect(within(shown).getByRole('button', { name: 'Confluence 연결하기' })).toBeDisabled()

    await act(async () => {
      answer.resolve(Response.json(restWait({ status: 'canceled', input_text: sentText })))
    })
    await flush()
    expect(card('이 요청을 취소했어요')).toBeVisible()
    expect(
      screen.getByText('이 요청을 취소했어요', { selector: 'span[role="status"]' }),
    ).toBeInTheDocument()
    expect(api.count('POST', waitPath(waitId) + '/cancel')).toBe(1)
  })

  it('says in the card that the cancel failed, without a toast, and lets the user cancel again', async () => {
    const api = serve()
    let refusals = 1
    api.waits.set(waitId, restWait())
    api.cancels.set(waitId, () =>
      refusals-- > 0
        ? Response.json({ detail: 'Bad gateway' }, { status: 502 })
        : Response.json(restWait({ status: 'canceled', input_text: sentText })),
    )
    api.setInputs([waitingInput()])
    render(<Harness waits={snapshotWaits()} composer={fakeComposer()} />)
    await flush()
    const shown = card('Confluence 연결이 필요해요')

    await click(within(shown).getByRole('button', { name: '작업 취소' }))
    await flush()
    expect(within(shown).getByRole('status')).toHaveTextContent(
      '작업을 취소하지 못했어요. 다시 시도해 주세요.',
    )
    expect(toast.error).not.toHaveBeenCalled()
    const again = within(shown).getByRole('button', { name: '작업 취소' })
    expect(again).toBeEnabled()

    await click(again)
    await flush()
    expect(api.count('POST', waitPath(waitId) + '/cancel')).toBe(2)
    expect(card('이 요청을 취소했어요')).toBeVisible()
    expect(toast.error).not.toHaveBeenCalled()
  })

  it('says the request already continues when the cancel came too late, and attaches through the queue', async () => {
    const api = serve()
    api.waits.set(waitId, restWait({ status: 'continuing' }))
    api.cancels.set(waitId, () => {
      api.setInputs([
        queuedInput({
          id: inputId,
          status: 'claimed',
          run_id: continuedRunId,
          claimed_at: '2026-12-12T09:10:00Z',
        }),
      ])
      return Response.json(restWait({ status: 'released', continuation: 'dispatched' }))
    })
    api.setInputs([waitingInput({ connection_wait: { wait_id: waitId, status: 'continuing' } })])
    const claimed = vi.fn()
    const composer = fakeComposer()
    render(
      <Harness
        waits={snapshotWaits({ status: 'continuing' })}
        composer={composer}
        onClaimedRun={claimed}
      />,
    )
    await flush()
    const shown = card('Confluence 연결이 필요해요')
    expect(within(shown).getByRole('status')).toHaveTextContent('연결됐어요. 이어서 진행할게요.')

    await click(within(shown).getByRole('button', { name: '작업 취소' }))
    await flush()
    expect(within(shown).getByRole('status')).toHaveTextContent('이미 이어서 진행하고 있어요.')
    expect(claimed).toHaveBeenCalledExactlyOnceWith(continuedRunId)
    expect(api.count('GET', queuePath)).toBe(2)
    expect(composer.setText).not.toHaveBeenCalled()
  })

  it.each([
    { draft: '', restored: true },
    { draft: '새로 쓰던 글', restored: false },
  ])(
    'puts the text of a retry wait that another request overtook back only into an empty composer (2-A22, draft "$draft")',
    async ({ draft, restored }) => {
      const api = serve()
      const retry = { wait_id: 'wait-retry', target_kind: 'retry' }
      api.waits.set('wait-retry', restWait(retry))
      const composer = fakeComposer(draft)
      render(
        <Harness
          waits={snapshotWaits({
            waitId: 'wait-retry',
            targetKind: 'retry',
            sourceRunId: 'run-failed',
            inputId: 'input-failed',
          })}
          composer={composer}
        />,
      )
      await flush()
      expect(card('Confluence 연결이 필요해요')).toBeVisible()

      api.waits.set(
        'wait-retry',
        restWait({ ...retry, status: 'superseded', input_text: sentText }),
      )
      await advance(3_000)
      const ended = card('다른 요청이 먼저 처리돼서 이 요청은 이어서 진행하지 못했어요')
      if (restored) {
        expect(composer.setText).toHaveBeenCalledExactlyOnceWith(sentText)
        expect(ended).toHaveTextContent('보낸 글은 입력창에 다시 넣어 두었어요.')
      } else {
        expect(composer.setText).not.toHaveBeenCalled()
        expect(ended).toHaveTextContent(
          '입력창에 쓰던 글이 있어서 보낸 글은 넣지 않았어요. 아래에서 복사할 수 있어요.',
        )
        expect(within(ended).getByText(sentText)).toBeVisible()
        expect(within(ended).getByRole('button', { name: '보낸 글 복사' })).toBeVisible()
      }
      expect(screen.queryByRole('region', { name: 'Confluence 연결이 필요해요' })).toBeNull()
    },
  )

  it('shows no notice and leaves the composer alone when the user’s own retry ended the retry wait (2-A20h)', async () => {
    const api = serve()
    const retry = { wait_id: 'wait-retry', target_kind: 'retry' }
    api.waits.set('wait-retry', restWait(retry))
    const composer = fakeComposer()
    render(
      <Harness
        waits={snapshotWaits({
          waitId: 'wait-retry',
          targetKind: 'retry',
          sourceRunId: 'run-failed',
          inputId: 'input-failed',
        })}
        composer={composer}
      />,
    )
    await flush()
    expect(card('Confluence 연결이 필요해요')).toBeVisible()
    const reads = api.count('GET', queuePath)

    api.waits.set(
      'wait-retry',
      restWait({ ...retry, status: 'superseded', continuation: 'retry_submitted' }),
    )
    await advance(3_000)
    expect(screen.queryByRole('region')).toBeNull()
    expect(composer.setText).not.toHaveBeenCalled()
    expect(api.count('GET', queuePath)).toBe(reads + 1)
    await advance(60_000)
    expect(api.count('GET', waitPath('wait-retry'))).toBe(1)
  })

  it('says a canceled retry wait was canceled, without the 24-hour copy, after a reload or in another tab', async () => {
    const api = serve()
    const retry = { wait_id: 'wait-retry', target_kind: 'retry', status: 'canceled' }
    api.waits.set('wait-retry', restWait(retry))
    const composer = fakeComposer()
    render(
      <Harness
        waits={snapshotWaits({
          waitId: 'wait-retry',
          targetKind: 'retry',
          status: 'canceled',
          sourceRunId: 'run-failed',
          inputId: 'input-failed',
        })}
        composer={composer}
      />,
    )
    await flush()
    const ended = card('이 요청을 취소했어요')
    expect(ended).toHaveTextContent('나중에 연결해도 자동으로 실행하지 않아요.')
    expect(ended).not.toHaveTextContent('보낸 글은 입력창에 다시 넣어 두었어요.')
    expect(screen.queryByText(/24시간/)).toBeNull()
    expect(composer.setText).not.toHaveBeenCalled()
  })

  it('shows no notice above the composer when a direct answer on the in-run card supersedes its checkpoint wait, and still says when one expires (3-1)', async () => {
    serve()
    const paused = {
      waitId: 'wait-checkpoint',
      targetKind: 'checkpoint',
      sourceRunId: 'run-paused',
      inputId: null,
    }
    const expired = {
      ...paused,
      waitId: 'wait-checkpoint-old',
      sourceRunId: 'run-paused-old',
      status: 'expired',
    }
    const composer = fakeComposer()
    const { rerender } = render(<Harness waits={snapshotWaits(paused)} composer={composer} />)
    await flush()
    expect(screen.queryByRole('region')).toBeNull()

    rerender(
      <Harness
        waits={snapshotWaits({ ...paused, status: 'superseded' }, expired)}
        composer={composer}
      />,
    )
    await flush()
    expect(card('24시간 동안 연결되지 않아 자동으로 이어서 진행하지 않아요')).toHaveTextContent(
      '연결한 뒤 다시 시도해 주세요.',
    )
    expect(screen.getAllByRole('region')).toHaveLength(1)
    expect(screen.queryByText('상황이 바뀌어서 이 요청은 이어서 진행하지 않아요')).toBeNull()
    expect(composer.setText).not.toHaveBeenCalled()
  })

  it('puts the text of an input wait that expired back into the empty composer', async () => {
    const api = serve()
    api.waits.set(waitId, restWait({ status: 'expired', input_text: sentText }))
    const composer = fakeComposer()
    render(<Harness waits={snapshotWaits({ status: 'expired' })} composer={composer} />)
    await flush()
    const ended = card('24시간 동안 연결되지 않아 요청을 취소했어요')
    expect(ended).toHaveTextContent('보낸 글은 입력창에 다시 넣어 두었어요.')
    expect(composer.setText).toHaveBeenCalledExactlyOnceWith(sentText)
    expect(api.count('GET', waitPath(waitId))).toBe(1)
  })

  it('reads the text of an expired input wait again while its card shows, when the first read fails (2-7)', async () => {
    const api = serve()
    api.waits.set(waitId, restWait({ status: 'expired', input_text: sentText }))
    let reads = 0
    api.gets.set(waitId, () =>
      ++reads === 1 ? Response.json({ detail: 'Bad gateway' }, { status: 502 }) : undefined,
    )
    const composer = fakeComposer()
    render(<Harness waits={snapshotWaits({ status: 'expired' })} composer={composer} />)
    await flush()
    const ended = card('24시간 동안 연결되지 않아 요청을 취소했어요')
    expect(composer.setText).not.toHaveBeenCalled()

    await advance(3_000)
    expect(composer.setText).toHaveBeenCalledExactlyOnceWith(sentText)
    expect(ended).toHaveTextContent('보낸 글은 입력창에 다시 넣어 두었어요.')
    await advance(60_000)
    expect(api.count('GET', waitPath(waitId))).toBe(2)
  })

  it('restores the same card in two tabs from the snapshot, and both tabs only ask the server to check (2-A13)', async () => {
    const api = serve()
    api.waits.set(waitId, restWait({ last_outcome: 'unresolved' }))
    api.setInputs([waitingInput()])
    const waits = snapshotWaits({ lastOutcome: 'unresolved' })
    render(
      <>
        <Harness waits={waits} composer={fakeComposer()} />
        <Harness waits={waits} composer={fakeComposer()} />
      </>,
    )
    await flush()
    const tabs = screen.getAllByRole('region', { name: 'Confluence 연결이 필요해요' })
    expect(tabs).toHaveLength(2)

    for (const tab of tabs) await click(within(tab).getByRole('button', { name: '다시 확인' }))
    await flush()
    expect(api.posts()).toEqual([waitPath(waitId) + '/check', waitPath(waitId) + '/check'])
    expect(submit).not.toHaveBeenCalled()
  })
})

describe('readiness strip after a connection wait ends', () => {
  const strip = '필수 항목 1개 연결이 필요해요'
  const confluenceItem = { kind: 'tool', id: 'tool-1', name: 'Confluence', required: true }
  const needsOne = {
    overall: 'needs_connection',
    items: [{ ...confluenceItem, result: 'connect_by_me' }],
  }
  const ready = { overall: 'ready', items: [{ ...confluenceItem, result: 'ready' }] }

  function renderWithStrip() {
    const api = serve()
    api.waits.set(waitId, restWait({ last_outcome: 'unresolved' }))
    api.setInputs([waitingInput()])
    readiness.get.mockResolvedValue(needsOne)
    render(
      <>
        <AgentReadinessGate agentId="agent-1" conversationId={conversationId} />
        <Harness waits={snapshotWaits({ lastOutcome: 'unresolved' })} composer={fakeComposer()} />
      </>,
    )
    return api
  }

  it.each([
    ['released', { status: 'released', continuation: 'dispatched' }],
    ['superseded', { status: 'superseded' }],
  ])(
    'reads readiness once more when the wait ends as %s, so the strip stops asking to connect',
    async (_status, ended) => {
      const api = renderWithStrip()
      await flush()
      expect(screen.getByText(strip)).toBeVisible()
      expect(readiness.get).toHaveBeenCalledOnce()

      readiness.get.mockResolvedValue(ready)
      api.waits.set(waitId, restWait(ended))
      await advance(3_000)
      await advance(1_000)
      expect(api.count('GET', queuePath)).toBe(2)
      expect(screen.queryByText(strip)).toBeNull()
      expect(readiness.get).toHaveBeenCalledTimes(2)

      await advance(600_000)
      expect(readiness.get).toHaveBeenCalledTimes(2)
    },
  )

  it.each([
    ['canceled', { status: 'canceled', input_text: sentText }],
    ['expired', { status: 'expired', input_text: sentText }],
  ])(
    'leaves readiness as it was when the wait ends as %s, since nothing was connected',
    async (_status, ended) => {
      const api = renderWithStrip()
      await flush()
      expect(readiness.get).toHaveBeenCalledOnce()

      api.waits.set(waitId, restWait(ended))
      await advance(3_000)
      await advance(60_000)
      expect(api.count('GET', queuePath)).toBe(2)
      expect(readiness.get).toHaveBeenCalledOnce()
      expect(screen.getByText(strip)).toBeVisible()
    },
  )
})
