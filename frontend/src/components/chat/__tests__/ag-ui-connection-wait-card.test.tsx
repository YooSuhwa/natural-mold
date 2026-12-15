import { act, cleanup } from '@testing-library/react'
import type { RunAgentInput } from '@ag-ui/core'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { render, screen, userEvent, waitFor, within } from '../../../../tests/test-utils'
import { installChatApi, question, threadId } from '../../../../tests/ag-ui/ordinary-chat-api'
import type { ConversationRunInput } from '@/lib/api/conversation-run-inputs'
import type { ConversationRun } from '@/lib/types'
import { csrfStore } from '@/lib/auth/csrf'
import { wireRequirement } from '@/lib/chat/__tests__/connection-requirement-fixtures'
import { queuedInput } from '@/lib/chat/message-queue/__tests__/server-message-queue-test-fixtures'
import { AgUiRuntimeSection } from '../ag-ui-runtime-section'

const toast = vi.hoisted(() => ({ error: vi.fn(), success: vi.fn() }))
vi.mock('sonner', () => ({ toast }))

const agentId = 'synthetic-agent'
const waitId = '3a9c1e52-5b7d-4f1e-9c0a-7e2d4b6f8a10'
const inputId = '9e3b5d17-2c4a-4b8e-a1f0-6d7c8e9f0a21'
const oauthItem = wireRequirement({}, { kind: 'oauth', credential_id: 'cred-1' })
const waitsRoot = `/api/conversations/${threadId}/tool-connection-waits/`
const waitBase = waitsRoot + waitId
const failedRun = '6f1d2c3b-4a5e-4f60-8b7a-9c0d1e2f3a4b'
const expired = wireRequirement(
  { reason: 'expired', phase: 'launch' },
  { kind: 'oauth', credential_id: 'cred-1' },
)

const failedSnapshot = (runId: string) => ({
  runId,
  runStatus: 'failed',
  errorCode: 'run_failed',
  failedPhysicalRunId: runId,
  latestPhysicalRunId: runId,
  selectedPhysicalRunId: runId,
  connection: { requirements: [expired] },
})

type Wire = Record<string, unknown>

function restWait(overrides: Wire = {}): Wire {
  return {
    wait_id: waitId,
    target_kind: 'input',
    status: 'waiting',
    continuation: null,
    last_outcome: null,
    continuation_run_id: null,
    requirements: [oauthItem],
    expires_at: '2026-12-13T09:00:00Z',
    input_text: null,
    ...overrides,
  }
}

function snapshotWait(overrides: Wire = {}): Wire {
  return {
    waitId,
    targetKind: 'input',
    status: 'waiting',
    continuation: null,
    lastOutcome: null,
    sourceRunId: null,
    inputId,
    continuationRunId: null,
    requirements: [oauthItem],
    ...overrides,
  }
}

const pendingInput = (status: string) =>
  queuedInput({
    id: inputId,
    conversation_id: threadId,
    attachment_ids: [],
    input_payload: { messages: [{ role: 'user', content: question }] },
    connection_wait: { wait_id: waitId, status },
  })

function waitingSend(command: RunAgentInput) {
  return Response.json(
    { inputId, connectionWait: { waitId, requirements: [oauthItem] } },
    {
      headers: {
        'Content-Type': 'application/vnd.moldy.run-receipt+json',
        'X-Run-Id': command.runId,
        'X-Moldy-Input-Id': inputId,
        'X-Moldy-Input-Status': 'pending',
        'X-Moldy-Input-Position': '1',
        'X-Moldy-Input-Revision': '1',
      },
    },
  )
}

function queuedSend(command: RunAgentInput, id: string) {
  return Response.json(
    { inputId: id },
    {
      headers: {
        'Content-Type': 'application/vnd.moldy.run-receipt+json',
        'X-Run-Id': command.runId,
        'X-Moldy-Input-Id': id,
        'X-Moldy-Input-Status': 'pending',
        'X-Moldy-Input-Position': '2',
        'X-Moldy-Input-Revision': '1',
      },
    },
  )
}

function serve({
  runs,
  wait,
  otherWaits = {},
  waits,
  inputs,
  snapshot,
}: {
  readonly runs?: (command: RunAgentInput) => Response
  readonly wait: () => Wire
  readonly otherWaits?: Readonly<Record<string, () => Wire>>
  readonly waits?: () => readonly Wire[]
  readonly inputs?: () => readonly ConversationRunInput[]
  readonly snapshot?: () => Wire
}) {
  const posts: RunAgentInput[] = []
  const waitCalls: string[] = []
  const readinessReads = vi.fn()
  const base = globalThis.fetch
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(input instanceof Request ? input.url : String(input), 'http://localhost')
    const method = (init?.method ?? 'GET').toUpperCase()
    if (method === 'GET' && url.pathname === `/api/agents/${agentId}/readiness`) {
      readinessReads()
      return Response.json({ overall: 'blocked', items: [] })
    }
    if (method === 'POST' && url.pathname === '/api/oauth2-credential/auth/cred-1')
      return Response.json({ authorization_url: 'https://auth.example/start', state: 's' })
    if (url.pathname.startsWith(waitBase)) {
      waitCalls.push(method + ' ' + (url.pathname.slice(waitBase.length) || '/'))
      if (method === 'POST' && url.pathname === waitBase + '/check')
        return Response.json({ ...wait(), status: 'verifying' }, { status: 202 })
      return Response.json(wait())
    }
    const [otherId = '', action = ''] = url.pathname.slice(waitsRoot.length).split('/')
    const other = url.pathname.startsWith(waitsRoot) ? otherWaits[otherId] : undefined
    if (other) {
      waitCalls.push(`${method} ${otherId}/${action}`)
      if (method === 'POST' && action === 'check')
        return Response.json({ ...other(), status: 'verifying' }, { status: 202 })
      return Response.json(other())
    }
    if (method === 'GET' && url.pathname.endsWith('/run-inputs') && inputs)
      return Response.json({ queue_paused: false, items: inputs() })
    if (method === 'POST' && url.pathname.endsWith('/ag-ui/runs')) {
      const command: RunAgentInput = JSON.parse(String(init?.body))
      posts.push(command)
      const reply = runs?.(command)
      if (reply) return reply
    }
    const response = await base(input, init)
    if ((!waits && !snapshot) || method !== 'GET' || !url.pathname.endsWith('/ag-ui/snapshot'))
      return response
    return Response.json({
      ...(await response.json()),
      ...snapshot?.(),
      ...(waits && { connectionWaits: waits() }),
    })
  })
  return { posts, waitCalls, readinessReads }
}

function openChat(onNewMessageAccepted?: () => void) {
  return render(
    <AgUiRuntimeSection
      agentId={agentId}
      conversationId={threadId}
      serverMessages={[]}
      serverLatestRun={null}
      onRuntimeStatusChange={vi.fn()}
      onStreamEnd={vi.fn()}
      onNewMessageAccepted={onNewMessageAccepted}
      threadProps={{ conversationId: threadId, emptyContent: '대화를 시작하세요' }}
    />,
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

const card = (name: string) => screen.findByRole('region', { name })

beforeEach(() => {
  csrfStore.set('synthetic-csrf')
  window.localStorage.clear()
  toast.error.mockReset()
  vi.spyOn(window, 'open').mockReturnValue({
    location: { href: 'about:blank' },
    close: vi.fn(),
    focus: vi.fn(),
    closed: false,
  } as unknown as Window)
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  csrfStore.clear()
})

it('keeps a send that waits for a connection on the server, shows the wait card, and only asks the server to check', async () => {
  installChatApi({ textOnly: true })
  let accepted = false
  const api = serve({
    runs: (command) => {
      accepted = true
      return waitingSend(command)
    },
    wait: () => restWait({ status: 'verifying' }),
    inputs: () => (accepted ? [pendingInput('verifying')] : []),
  })
  const user = userEvent.setup()
  openChat()
  const composer = await screen.findByRole('textbox')
  await waitFor(() => expect(composer).toBeEnabled())
  await user.type(composer, question + '{Enter}')

  const shown = await card('Confluence 연결이 필요해요')
  expect(within(shown).getByRole('status')).toHaveTextContent('연결을 확인하고 있어요.')
  expect(await screen.findByText('연결 기다리는 중')).toBeVisible()
  expect(composer).toHaveValue('')
  expect(screen.queryByText('보낸 내용은 입력창에 다시 넣어 두었어요.')).toBeNull()
  expect(toast.error).not.toHaveBeenCalled()

  await user.click(within(shown).getByRole('button', { name: 'Confluence 연결하기' }))
  completeOAuth()
  await waitFor(() => expect(api.waitCalls).toEqual(['POST /check']))
  expect(api.posts).toHaveLength(1)
  expect(api.readinessReads).not.toHaveBeenCalled()
})

it('tells the page that a send the server keeps waiting was accepted, so a new chat is kept for the reload that restores its card (2-7, 2-A13)', async () => {
  installChatApi({ textOnly: true })
  let sent = false
  serve({
    runs: (command) => {
      sent = true
      return waitingSend(command)
    },
    wait: () => restWait({ status: 'verifying' }),
    inputs: () => (sent ? [pendingInput('verifying')] : []),
  })
  const accepted = vi.fn()
  const user = userEvent.setup()
  openChat(accepted)
  const composer = await screen.findByRole('textbox')
  await waitFor(() => expect(composer).toBeEnabled())
  await user.type(composer, question + '{Enter}')

  expect(await card('Confluence 연결이 필요해요')).toBeVisible()
  await waitFor(() => expect(accepted).toHaveBeenCalledOnce())
  await act(() => new Promise((resolve) => setTimeout(resolve, 100)))
  expect(accepted).toHaveBeenCalledOnce()
})

it('restores the wait card from the snapshot after a reload or on another device (2-A13)', async () => {
  installChatApi({ textOnly: true })
  const api = serve({
    wait: () => restWait({ last_outcome: 'check_unavailable' }),
    waits: () => [snapshotWait({ lastOutcome: 'check_unavailable' })],
    inputs: () => [pendingInput('waiting')],
  })
  const user = userEvent.setup()
  openChat()

  const shown = await card('Confluence 연결이 필요해요')
  expect(within(shown).getByRole('status')).toHaveTextContent(
    '지금은 연결을 확인하지 못했어요. 잠시 뒤에 ‘다시 확인’을 눌러 주세요.',
  )
  await user.click(within(shown).getByRole('button', { name: '다시 확인' }))
  await waitFor(() =>
    expect(api.waitCalls.filter((call) => call.startsWith('POST '))).toEqual(['POST /check']),
  )
  expect(api.posts).toEqual([])
})

it('keeps the wait card in a bounded area that scrolls, with the composer outside it (composer-hint-cards-unbounded)', async () => {
  installChatApi({ textOnly: true })
  serve({
    wait: () => restWait({ last_outcome: 'check_unavailable' }),
    waits: () => [snapshotWait({ lastOutcome: 'check_unavailable' })],
    inputs: () => [pendingInput('waiting')],
  })
  openChat()

  const shown = await card('Confluence 연결이 필요해요')
  const composer = await screen.findByRole('textbox')
  const area = shown.closest('.max-h-72')
  expect(area).toHaveClass('overflow-y-auto')
  expect(area).not.toHaveClass('min-h-0')
  expect(area?.contains(composer)).toBe(false)
  expect(area?.parentElement).toHaveClass('flex', 'min-h-0', 'flex-col')
  expect(area?.parentElement?.contains(composer)).toBe(true)
})

it('puts the text of a retry wait that another request overtook back into the composer (2-A22)', async () => {
  installChatApi({ textOnly: true })
  serve({
    wait: () => restWait({ target_kind: 'retry', status: 'superseded', input_text: question }),
    waits: () => [
      snapshotWait({
        targetKind: 'retry',
        status: 'superseded',
        sourceRunId: 'a5f0c2d4-7b1e-4c3a-9d8f-0e1f2a3b4c5d',
      }),
    ],
  })
  openChat()
  const composer = await screen.findByRole('textbox')
  const ended = await card('다른 요청이 먼저 처리돼서 이 요청은 이어서 진행하지 못했어요')
  await waitFor(() => expect(composer).toHaveValue(question))
  expect(ended).toHaveTextContent('보낸 글은 입력창에 다시 넣어 두었어요.')
})

it('names the true reason and stops continuing from the failed bubble when the server ended the retry wait of the latest run (2-7)', async () => {
  installChatApi({ textOnly: true })
  const failedInput = '0c9b8a7d-6e5f-4a3b-9c2d-1e0f9a8b7c6d'
  serve({
    wait: () =>
      restWait({
        target_kind: 'retry',
        status: 'superseded',
        requirements: [expired],
        input_text: question,
      }),
    waits: () => [
      snapshotWait({
        targetKind: 'retry',
        status: 'superseded',
        sourceRunId: failedRun,
        inputId: failedInput,
        requirements: [expired],
      }),
    ],
    snapshot: () => failedSnapshot(failedRun),
    inputs: () => [
      queuedInput({
        id: failedInput,
        conversation_id: threadId,
        attachment_ids: [],
        input_payload: { messages: [{ role: 'user', content: question }] },
        status: 'failed',
        run_id: failedRun,
        claimed_at: '2026-12-12T09:10:00Z',
      }),
    ],
  })
  openChat()
  const composer = await screen.findByRole('textbox')
  const ended = await card('상황이 바뀌어서 이 요청은 이어서 진행하지 않아요')
  await waitFor(() => expect(composer).toHaveValue(question))
  expect(ended).toHaveTextContent('보낸 글은 입력창에 다시 넣어 두었어요.')
  await waitFor(() =>
    expect(
      screen.getByRole('region', { name: 'Confluence에 다시 연결해 주세요' }),
    ).toHaveTextContent('Confluence 계정을 연결한 뒤 다시 요청해 주세요.'),
  )
  expect(
    screen.queryByRole('region', {
      name: '다른 요청이 먼저 처리돼서 이 요청은 이어서 진행하지 못했어요',
    }),
  ).toBeNull()
})

it('queues a composer send behind the retry wait of the failed request, so it shows as waiting its turn and not as a running answer (2-4, 2-7)', async () => {
  installChatApi({ textOnly: true })
  const failedInput = '0c9b8a7d-6e5f-4a3b-9c2d-1e0f9a8b7c6d'
  const laterInput = '7d6c5b4a-3e2f-4a1b-8c9d-0e1f2a3b4c5d'
  const later = '다음 주 일정도 정리해 줘'
  let sent = false
  const api = serve({
    runs: (command) => {
      sent = true
      return queuedSend(command, laterInput)
    },
    wait: () => restWait({ target_kind: 'retry', requirements: [expired] }),
    waits: () => [
      snapshotWait({
        targetKind: 'retry',
        sourceRunId: failedRun,
        inputId: failedInput,
        requirements: [expired],
      }),
    ],
    snapshot: () => failedSnapshot(failedRun),
    inputs: () => [
      queuedInput({
        id: failedInput,
        conversation_id: threadId,
        attachment_ids: [],
        input_payload: { messages: [{ role: 'user', content: question }] },
        status: 'failed',
        run_id: failedRun,
        claimed_at: '2026-12-12T09:10:00Z',
      }),
      ...(sent
        ? [
            queuedInput({
              id: laterInput,
              conversation_id: threadId,
              attachment_ids: [],
              input_payload: { messages: [{ role: 'user', content: later }] },
              position: 2,
            }),
          ]
        : []),
    ],
  })
  const user = userEvent.setup()
  openChat()
  await card('Confluence에 다시 연결해 주세요')
  const composer = await screen.findByRole('textbox')
  await waitFor(() => expect(composer).toBeEnabled())
  await user.type(composer, later + '{Enter}')

  expect(
    await screen.findByText('앞 요청이 연결을 기다리고 있어요. 그다음 차례로 보낼게요.'),
  ).toBeVisible()
  expect(api.posts).toHaveLength(1)
  expect(api.posts[0].forwardedProps).toMatchObject({ moldy: { strategy: 'enqueue' } })
  expect(composer).toHaveValue('')
})

it('shows no notice and leaves the composer alone for a retry wait the user’s own retry ended, after a reload or in another tab (2-A20h)', async () => {
  const chat = installChatApi({ textOnly: true })
  const api = serve({
    wait: () =>
      restWait({ target_kind: 'retry', status: 'superseded', continuation: 'retry_submitted' }),
    waits: () => [
      snapshotWait({
        targetKind: 'retry',
        status: 'superseded',
        continuation: 'retry_submitted',
        sourceRunId: 'a5f0c2d4-7b1e-4c3a-9d8f-0e1f2a3b4c5d',
      }),
    ],
  })
  openChat()
  const composer = await screen.findByRole('textbox')
  await waitFor(() => expect(chat.snapshotReads).toHaveBeenCalled())
  await act(() => new Promise((resolve) => setTimeout(resolve, 100)))
  expect(screen.queryAllByRole('region')).toEqual([])
  expect(composer).toHaveValue('')
  expect(api.waitCalls).toEqual([])
})

it('shows the failed bubble and its retry wait once a queued send fails between two queue reads (2-A9)', async () => {
  installChatApi({ textOnly: true })
  const sentId = '0c9b8a7d-6e5f-4a3b-9c2d-1e0f9a8b7c6d'
  const sent = (status: 'pending' | 'failed') =>
    queuedInput({
      id: sentId,
      conversation_id: threadId,
      attachment_ids: [],
      input_payload: { messages: [{ role: 'user', content: question }] },
      status,
      ...(status === 'failed' && { run_id: failedRun, claimed_at: '2026-12-12T09:10:00Z' }),
    })
  let accepted = false
  let failed = false
  let reads = 0
  const api = serve({
    runs: (command) => {
      accepted = true
      return queuedSend(command, sentId)
    },
    wait: () => restWait({ target_kind: 'retry', requirements: [expired] }),
    waits: () =>
      failed
        ? [
            snapshotWait({
              targetKind: 'retry',
              sourceRunId: failedRun,
              inputId: sentId,
              requirements: [expired],
            }),
          ]
        : [],
    snapshot: () => (failed ? failedSnapshot(failedRun) : {}),
    inputs: () => {
      if (!accepted)
        return [
          queuedInput({
            id: 'input-earlier',
            conversation_id: threadId,
            attachment_ids: [],
            input_payload: { messages: [{ role: 'user', content: '앞선 요청' }] },
          }),
        ]
      reads += 1
      if (reads === 1) return [sent('pending')]
      failed = true
      return [sent('failed')]
    },
  })
  const user = userEvent.setup()
  openChat()
  const composer = await screen.findByRole('textbox')
  expect(await screen.findByText('앞선 요청')).toBeVisible()
  await user.type(composer, question + '{Enter}')
  await waitFor(() => expect(api.posts).toHaveLength(1))

  const shown = await screen.findByRole(
    'region',
    { name: 'Confluence에 다시 연결해 주세요' },
    { timeout: 4_000 },
  )
  expect(shown).toBeVisible()
  expect(screen.getAllByRole('region')).toEqual([shown])
  await user.click(within(shown).getByRole('button', { name: '다시 확인' }))
  await waitFor(() => expect(api.waitCalls).toContain('POST /check'))
  expect(api.posts).toHaveLength(1)
})

it('shows the retry wait of a queued send that fails while two later sends wait behind it, and stops reading the queue every second (2-A9)', async () => {
  installChatApi({ textOnly: true })
  const sentIds = [
    '0c9b8a7d-6e5f-4a3b-9c2d-1e0f9a8b7c6d',
    '1d9b8a7d-6e5f-4a3b-9c2d-1e0f9a8b7c6e',
    '2e9b8a7d-6e5f-4a3b-9c2d-1e0f9a8b7c6f',
  ]
  const texts = ['첫 번째 요청', '두 번째 요청', '세 번째 요청']
  const row = (index: number, extra: Partial<ConversationRunInput> = {}) =>
    queuedInput({
      id: sentIds[index],
      conversation_id: threadId,
      attachment_ids: [],
      input_payload: { messages: [{ role: 'user', content: texts[index] }] },
      position: index + 1,
      ...extra,
    })
  let accepted = 0
  let failed = false
  let readsAfterAll = 0
  const api = serve({
    runs: (command) => queuedSend(command, sentIds[accepted++]),
    wait: () => restWait({ target_kind: 'retry', requirements: [expired] }),
    waits: () =>
      failed
        ? [
            snapshotWait({
              targetKind: 'retry',
              sourceRunId: failedRun,
              inputId: sentIds[0],
              requirements: [expired],
            }),
          ]
        : [],
    snapshot: () => (failed ? failedSnapshot(failedRun) : {}),
    inputs: () => {
      if (accepted === 0)
        return [
          queuedInput({
            id: 'input-earlier',
            conversation_id: threadId,
            attachment_ids: [],
            input_payload: { messages: [{ role: 'user', content: '앞선 요청' }] },
          }),
        ]
      const sent = sentIds.slice(0, accepted).map((_, index) => row(index))
      if (accepted < sentIds.length) return sent
      readsAfterAll += 1
      if (readsAfterAll === 1) return sent
      failed = true
      return [
        row(0, { status: 'failed', run_id: failedRun, claimed_at: '2026-12-12T09:10:00Z' }),
        ...sent.slice(1),
      ]
    },
  })
  const user = userEvent.setup()
  openChat()
  const composer = await screen.findByRole('textbox')
  expect(await screen.findByText('앞선 요청')).toBeVisible()
  for (const [index, text] of texts.entries()) {
    await user.type(composer, text + '{Enter}')
    await waitFor(() => expect(api.posts).toHaveLength(index + 1))
    await waitFor(() => expect(composer).toHaveValue(''))
  }

  const shown = await screen.findByRole(
    'region',
    { name: 'Confluence에 다시 연결해 주세요' },
    { timeout: 4_000 },
  )
  expect(shown).toBeVisible()
  await waitFor(() =>
    expect(
      screen.getAllByText('앞 요청이 연결을 기다리고 있어요. 그다음 차례로 보낼게요.'),
    ).toHaveLength(2),
  )
  const reads = readsAfterAll
  await act(() => new Promise((resolve) => setTimeout(resolve, 2_500)))
  expect(readsAfterAll).toBe(reads)
  expect(api.posts).toHaveLength(3)
}, 10_000)

it('shows the retry wait of a send that waited for a connection and failed at launch right after the wait was released (2-7, 2-A9)', async () => {
  const chat = installChatApi({ textOnly: true })
  const retryWaitId = '7a9c1e52-5b7d-4f1e-9c0a-7e2d4b6f8a11'
  let accepted = false
  let released = false
  const api = serve({
    runs: (command) => {
      accepted = true
      return waitingSend(command)
    },
    wait: () =>
      released
        ? restWait({
            status: 'released',
            continuation: 'dispatched',
            continuation_run_id: failedRun,
          })
        : restWait({ status: 'verifying' }),
    otherWaits: {
      [retryWaitId]: () =>
        restWait({ wait_id: retryWaitId, target_kind: 'retry', requirements: [expired] }),
    },
    waits: () =>
      released
        ? [
            snapshotWait({
              status: 'released',
              continuation: 'dispatched',
              continuationRunId: failedRun,
            }),
            snapshotWait({
              waitId: retryWaitId,
              targetKind: 'retry',
              sourceRunId: failedRun,
              requirements: [expired],
            }),
          ]
        : [],
    snapshot: () => (released ? failedSnapshot(failedRun) : {}),
    inputs: () => {
      if (!accepted) return []
      if (!released) return [pendingInput('verifying')]
      return [
        queuedInput({
          id: inputId,
          conversation_id: threadId,
          attachment_ids: [],
          input_payload: { messages: [{ role: 'user', content: question }] },
          status: 'failed',
          run_id: failedRun,
          claimed_at: '2026-12-12T09:10:00Z',
        }),
      ]
    },
  })
  const user = userEvent.setup()
  openChat()
  const composer = await screen.findByRole('textbox')
  await waitFor(() => expect(composer).toBeEnabled())
  await user.type(composer, question + '{Enter}')
  await card('Confluence 연결이 필요해요')
  const snapshotReads = chat.snapshotReads.mock.calls.length

  released = true
  const shown = await screen.findByRole(
    'region',
    { name: 'Confluence에 다시 연결해 주세요' },
    { timeout: 6_000 },
  )
  expect(chat.snapshotReads.mock.calls.length).toBeGreaterThan(snapshotReads)
  expect(screen.queryByRole('region', { name: 'Confluence 연결이 필요해요' })).toBeNull()
  await user.click(within(shown).getByRole('button', { name: '다시 확인' }))
  await waitFor(() => expect(api.waitCalls).toContain(`POST ${retryWaitId}/check`))
  expect(api.posts).toHaveLength(1)
}, 10_000)

it('shows the new retry wait once the retry the server started fails again before the queue is read (2-A29)', async () => {
  const chat = installChatApi({ textOnly: true })
  const failedInput = '0c9b8a7d-6e5f-4a3b-9c2d-1e0f9a8b7c6d'
  const retryInput = '2f9b8a7d-6e5f-4a3b-9c2d-1e0f9a8b7c6f'
  const retryRun = '2e1d2c3b-4a5e-4f60-8b7a-9c0d1e2f3a4c'
  const nextWaitId = '8b9c1e52-5b7d-4f1e-9c0a-7e2d4b6f8a12'
  const failedRow = (id: string, runId: string, extra: Partial<ConversationRunInput> = {}) =>
    queuedInput({
      id,
      conversation_id: threadId,
      attachment_ids: [],
      input_payload: { messages: [{ role: 'user', content: question }] },
      status: 'failed',
      run_id: runId,
      claimed_at: '2026-12-12T09:10:00Z',
      ...extra,
    })
  const retryWait = (overrides: Wire = {}) =>
    snapshotWait({
      targetKind: 'retry',
      sourceRunId: failedRun,
      inputId: failedInput,
      requirements: [expired],
      ...overrides,
    })
  let released = false
  const api = serve({
    wait: () =>
      restWait({
        target_kind: 'retry',
        requirements: [expired],
        ...(released && {
          status: 'released',
          continuation: 'retry_submitted',
          continuation_run_id: retryRun,
        }),
      }),
    otherWaits: {
      [nextWaitId]: () =>
        restWait({ wait_id: nextWaitId, target_kind: 'retry', requirements: [expired] }),
    },
    waits: () =>
      released
        ? [
            retryWait({
              status: 'released',
              continuation: 'retry_submitted',
              continuationRunId: retryRun,
            }),
            retryWait({ waitId: nextWaitId, sourceRunId: retryRun, inputId: retryInput }),
          ]
        : [retryWait()],
    snapshot: () => failedSnapshot(released ? retryRun : failedRun),
    inputs: () => [
      failedRow(failedInput, failedRun),
      ...(released
        ? [
            failedRow(retryInput, retryRun, {
              client_request_id: 'agui-retry:' + failedInput,
              claimed_at: '2026-12-12T09:11:00Z',
            }),
          ]
        : []),
    ],
  })
  const user = userEvent.setup()
  openChat()
  await card('Confluence에 다시 연결해 주세요')
  const snapshotReads = chat.snapshotReads.mock.calls.length

  released = true
  await waitFor(() => expect(chat.snapshotReads.mock.calls.length).toBeGreaterThan(snapshotReads), {
    timeout: 6_000,
  })
  await waitFor(() => {
    const shown = screen.getByRole('region', { name: 'Confluence에 다시 연결해 주세요' })
    expect(shown).not.toHaveTextContent('연결됐어요. 이어서 진행할게요.')
    expect(within(shown).getByRole('button', { name: '다시 확인' })).toBeEnabled()
  })
  await user.click(
    within(screen.getByRole('region', { name: 'Confluence에 다시 연결해 주세요' })).getByRole(
      'button',
      { name: '다시 확인' },
    ),
  )
  await waitFor(() => expect(api.waitCalls).toContain(`POST ${nextWaitId}/check`))
  expect(api.posts).toEqual([])
}, 10_000)

it('shows the wait card of a queued input this tab did not send, and reads the queue once its wait is released (2-A13, 2-A28)', async () => {
  const chat = installChatApi({ textOnly: true })
  let released = false
  let reads = 0
  const api = serve({
    wait: () =>
      released ? restWait({ status: 'released', continuation: 'dispatched' }) : restWait(),
    inputs: () => {
      reads += 1
      return released
        ? [
            queuedInput({
              id: inputId,
              conversation_id: threadId,
              status: 'claimed',
              run_id: '1b2c3d4e-5f60-4a7b-8c9d-0e1f2a3b4c5d',
              claimed_at: '2026-12-12T09:10:00Z',
            }),
          ]
        : [pendingInput('waiting')]
    },
  })
  openChat()
  await card('Confluence 연결이 필요해요')
  expect(api.waitCalls).toEqual(['GET /'])
  const queueReads = reads
  const snapshotReads = chat.snapshotReads.mock.calls.length

  released = true
  await waitFor(
    () => expect(screen.queryByRole('region', { name: 'Confluence 연결이 필요해요' })).toBeNull(),
    { timeout: 5_000 },
  )
  await waitFor(() => expect(reads).toBe(queueReads + 1))
  await waitFor(() => expect(chat.snapshotReads.mock.calls.length).toBeGreaterThan(snapshotReads))
  expect(api.waitCalls).toEqual(['GET /', 'GET /'])
  expect(api.posts).toEqual([])
})

it('still shows the wait card of a queued input this tab did not send when the first read of its wait fails (2-A13)', async () => {
  installChatApi({ textOnly: true })
  let waitReads = 0
  let reads = 0
  const api = serve({
    wait: () => {
      waitReads += 1
      if (waitReads === 1) throw new TypeError('Failed to fetch')
      return restWait()
    },
    inputs: () => {
      reads += 1
      return [pendingInput('waiting')]
    },
  })
  openChat()
  await waitFor(() => expect(api.waitCalls).toEqual(['GET /']))
  const queueReads = reads

  const shown = await screen.findByRole(
    'region',
    { name: 'Confluence 연결이 필요해요' },
    { timeout: 5_000 },
  )
  expect(shown).toBeVisible()
  expect(api.waitCalls).toEqual(['GET /', 'GET /'])
  expect(reads).toBe(queueReads)
}, 10_000)

it('closes the ended card once its text is sent again through the queue, so a reload does not put it back', async () => {
  installChatApi({ textOnly: true })
  const earlier = '앞선 요청'
  const api = serve({
    runs: (command) => queuedSend(command, 'input-resent'),
    wait: () => restWait({ status: 'canceled', input_text: question }),
    waits: () => [snapshotWait({ status: 'canceled' })],
    inputs: () => [
      queuedInput({
        id: 'input-earlier',
        conversation_id: threadId,
        attachment_ids: [],
        input_payload: { messages: [{ role: 'user', content: earlier }] },
      }),
    ],
  })
  const user = userEvent.setup()
  const view = openChat()
  const composer = await screen.findByRole('textbox')
  await waitFor(() => expect(composer).toHaveValue(question))
  const ended = await card('이 요청을 취소했어요')
  expect(ended).toHaveTextContent('보낸 글은 입력창에 다시 넣어 두었어요.')
  expect(await screen.findByText(earlier)).toBeVisible()

  await user.type(composer, '{Enter}')
  await waitFor(() => expect(api.posts).toHaveLength(1))
  await waitFor(() =>
    expect(screen.queryByRole('region', { name: '이 요청을 취소했어요' })).toBeNull(),
  )
  await waitFor(() => expect(composer).toHaveValue(''))
  view.unmount()

  openChat()
  const reopened = await screen.findByRole('textbox')
  await waitFor(() => expect(reopened).toBeEnabled())
  expect(await screen.findByText(earlier)).toBeVisible()
  await act(() => new Promise((resolve) => setTimeout(resolve, 100)))
  expect(reopened).toHaveValue('')
  expect(screen.queryByRole('region', { name: '이 요청을 취소했어요' })).toBeNull()
})

it('reads the queue again when the snapshot already shows the wait released but the queue list still shows it waiting', async () => {
  installChatApi({ textOnly: true })
  let reads = 0
  serve({
    wait: () => restWait({ status: 'released', continuation: 'dispatched' }),
    waits: () => [snapshotWait({ status: 'released', continuation: 'dispatched' })],
    inputs: () => {
      reads += 1
      return reads === 1 ? [pendingInput('waiting')] : []
    },
  })
  openChat()
  await screen.findByRole('textbox')
  await waitFor(() => expect(reads).toBeGreaterThan(1), { timeout: 3_000 })
})

const pausedRun = '5b8e2c1d-7f3a-4e6b-9c0d-1a2b3c4d5e6f'
const pausedPhysicalRun = 'c3d4e5f6-a7b8-4c9d-8e0f-1a2b3c4d5e6f'
const slackInRun = wireRequirement(
  { reason: 'expired', phase: 'in_run' },
  { kind: 'oauth', credential_id: 'cred-1' },
  { id: 'srv-slack', name: 'Slack' },
)
const stoppedAt = '2026-12-14T00:00:01Z'
const canceledPausedRun: ConversationRun = {
  id: pausedPhysicalRun,
  conversation_id: threadId,
  agent_id: agentId,
  parent_run_id: null,
  status: 'canceled',
  source: 'chat',
  worker_instance_id: null,
  interrupt_id: null,
  last_event_id: null,
  input_preview: null,
  error_code: null,
  error_message: null,
  cancel_requested_at: stoppedAt,
  started_at: stoppedAt,
  heartbeat_at: null,
  completed_at: stoppedAt,
  created_at: stoppedAt,
  updated_at: stoppedAt,
  metrics: null,
}

function pausedOnConnection(canceled: boolean): Wire {
  const messages = [
    { id: 'paused-user', role: 'user', content: question },
    {
      id: 'paused-assistant',
      role: 'assistant',
      content: 'Slack에 올리기 전에 연결을 확인할게요.',
    },
  ]
  return {
    checkpointId: 'paused-checkpoint',
    activeTipMessageId: 'paused-assistant',
    runId: pausedRun,
    latestPhysicalRunId: pausedPhysicalRun,
    runStatus: canceled ? 'canceled' : 'interrupted',
    activeRunId: null,
    physicalRunId: null,
    interruptRunId: canceled ? null : pausedRun,
    physicalInterruptRunId: canceled ? null : pausedPhysicalRun,
    messages,
    messageLinks: messages.map((message, index) => ({
      messageId: message.id,
      uiMessageId: message.id,
      parentMessageId: messages[index - 1]?.id ?? null,
      runId: pausedRun,
      physicalRunId: pausedPhysicalRun,
    })),
    approvalDecisions: [],
    interrupts: canceled
      ? []
      : [
          {
            id: 'interrupt-auth-paused',
            reason: 'moldy.auth_required',
            metadata: {
              moldy: {
                type: 'auth_required',
                auth_request_id: 'auth-request-paused',
                reason: 'auth_needed',
                attempt: 1,
                items: [
                  {
                    resource_name: 'Slack',
                    resource_type: 'mcp_server',
                    fixable_by: 'me',
                    connection: slackInRun,
                  },
                ],
              },
            },
          },
        ],
  }
}

it('cancels the paused run from its in-run card, reads the history again, and shows the run stopped (3-A18)', async () => {
  const chat = installChatApi({ textOnly: true })
  const canceled = () => api.waitCalls.includes('POST /cancel')
  const checkpoint = { target_kind: 'checkpoint', requirements: [slackInRun] }
  const api = serve({
    wait: () => restWait({ ...checkpoint, status: canceled() ? 'canceled' : 'waiting' }),
    snapshot: () => pausedOnConnection(canceled()),
    waits: () => [
      snapshotWait({
        targetKind: 'checkpoint',
        status: canceled() ? 'canceled' : 'waiting',
        sourceRunId: pausedPhysicalRun,
        inputId: null,
        requirements: [slackInRun],
        slots: [
          {
            interruptId: 'interrupt-auth-paused',
            authRequestId: 'auth-request-paused',
            attempt: 1,
          },
        ],
      }),
    ],
  })
  const served = globalThis.fetch
  vi.stubGlobal('fetch', (input: RequestInfo | URL, init?: RequestInit) =>
    new URL(input instanceof Request ? input.url : String(input), 'http://localhost').pathname ===
    `/api/conversations/${threadId}/runs/${pausedPhysicalRun}`
      ? Promise.resolve(Response.json(canceledPausedRun))
      : served(input, init),
  )
  const user = userEvent.setup()
  openChat()
  expect(await card('Slack에 다시 연결해 주세요')).toBeVisible()
  const cancel = screen.getByRole('button', { name: '작업 취소' })
  await waitFor(() => expect(cancel).toBeEnabled())
  const reads = chat.snapshotReads.mock.calls.length
  expect(screen.queryByText('중단됨')).toBeNull()

  await user.click(cancel)
  expect(await screen.findByText('중단됨')).toBeVisible()
  expect(chat.snapshotReads).toHaveBeenCalledTimes(reads + 1)
  expect(api.waitCalls.filter((call) => call.startsWith('POST '))).toEqual(['POST /cancel'])
  expect(screen.queryByRole('region', { name: 'Slack에 다시 연결해 주세요' })).toBeNull()
  expect(screen.queryByRole('button', { name: '작업 취소' })).toBeNull()
  expect(screen.getByText('Slack에 올리기 전에 연결을 확인할게요.')).toBeVisible()
  expect(api.posts).toEqual([])
})
