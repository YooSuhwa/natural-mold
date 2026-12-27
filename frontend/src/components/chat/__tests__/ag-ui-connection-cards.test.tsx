import { act, cleanup } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { csrfStore } from '@/lib/auth/csrf'
import { QUEUE_RECEIPT_MEDIA_TYPE } from '@/lib/ag-ui/moldy-agent-receipt'
import { wireRequirement } from '@/lib/chat/__tests__/connection-requirement-fixtures'
import {
  queuedInput,
  queueList,
} from '@/lib/chat/message-queue/__tests__/server-message-queue-test-fixtures'

import { render, screen, userEvent, waitFor, within } from '../../../../tests/test-utils'
import { installChatApi, threadId } from '../../../../tests/ag-ui/ordinary-chat-api'
import { AgUiRuntimeSection } from '../ag-ui-runtime-section'

const agentId = 'synthetic-agent'
const failedRun = '2ec90d68-a572-4fc9-afb6-e683652a0f17'
const failedInputId = 'b3b1e9c4-07f2-4c71-9d0e-5f3f1a2b9c10'

function openChat() {
  return render(
    <AgUiRuntimeSection
      agentId={agentId}
      conversationId={threadId}
      serverMessages={[]}
      serverLatestRun={null}
      onRuntimeStatusChange={vi.fn()}
      onStreamEnd={vi.fn()}
      threadProps={{ conversationId: threadId, emptyContent: '대화를 시작하세요' }}
    />,
  )
}

function path(input: RequestInfo | URL) {
  return new URL(input instanceof Request ? input.url : String(input), 'http://localhost').pathname
}

type Server = {
  readonly snapshot: Record<string, unknown>
  readonly source?: string
  readonly refuseRetry?: readonly object[]
  readonly failLaterRetries?: boolean
}

function installFailedRun({ snapshot, source = 'chat', refuseRetry, failLaterRetries }: Server) {
  csrfStore.set('synthetic-csrf')
  installChatApi()
  const base = globalThis.fetch
  const retries: unknown[] = []
  let connected = false
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const at = path(input)
    const method = init?.method ?? 'GET'
    if (method === 'GET' && at.endsWith('/run-inputs'))
      return Response.json(
        queueList([
          queuedInput({
            id: failedInputId,
            conversation_id: threadId,
            run_id: failedRun,
            status: 'claimed',
            source: source as 'chat',
          }),
        ]),
      )
    if (method === 'GET' && at === `/api/agents/${agentId}/readiness`)
      return Response.json({
        overall: connected ? 'ready' : 'blocked',
        items: [
          {
            kind: 'mcp_server',
            id: 'srv-1',
            name: 'Confluence',
            required: true,
            result: connected ? 'ready' : 'needs_auth',
          },
        ],
      })
    if (method === 'POST' && at === '/api/oauth2-credential/auth/cred-1')
      return Response.json({ authorization_url: 'https://auth.example/start', state: 's' })
    if (method === 'POST' && at.endsWith('/ag-ui/runs')) {
      const command = JSON.parse(String(init?.body))
      if (command.forwardedProps?.moldy?.operation === 'retry') {
        retries.push(command.forwardedProps.moldy)
        if (failLaterRetries && retries.length > 1)
          return Response.json(
            { error: { code: 'internal_error', message: 'Server error' } },
            { status: 500 },
          )
        if (refuseRetry)
          return Response.json(
            {
              error: {
                code: 'credential_binding_required',
                message: 'Connect first',
                details: { connection: { requirements: refuseRetry } },
              },
            },
            { status: 409 },
          )
        return new Response(JSON.stringify({ inputId: failedInputId }), {
          headers: {
            'Content-Type': QUEUE_RECEIPT_MEDIA_TYPE,
            'X-Run-Id': command.runId,
            'X-Moldy-Input-Id': failedInputId,
            'X-Moldy-Input-Status': 'pending',
            'X-Moldy-Input-Position': '1',
            'X-Moldy-Input-Revision': '2',
          },
        })
      }
    }
    const response = await base(input, init)
    if (method !== 'GET' || !at.endsWith('/ag-ui/snapshot')) return response
    return Response.json({ ...(await response.json()), ...snapshot })
  })
  return {
    retries,
    connect() {
      connected = true
    },
  }
}

const failure = {
  runId: failedRun,
  runStatus: 'failed',
  errorCode: 'run_failed',
  failedPhysicalRunId: failedRun,
  latestPhysicalRunId: failedRun,
  selectedPhysicalRunId: failedRun,
}

const expired = wireRequirement(
  { reason: 'expired', phase: 'launch' },
  { kind: 'oauth', credential_id: 'cred-1' },
)

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  csrfStore.clear()
})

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

it('restores the failed-run card from history and retries the failed input once after connecting', async () => {
  const server = installFailedRun({
    snapshot: { ...failure, connection: { requirements: [expired] } },
  })
  const popup = { location: { href: 'about:blank' }, close: vi.fn(), focus: vi.fn(), closed: false }
  vi.spyOn(window, 'open').mockReturnValue(popup as unknown as Window)
  openChat()

  const card = await screen.findByRole('region', { name: 'Confluence에 다시 연결해 주세요' })
  expect(within(card).getByText(/다시 연결하면 이어서 진행할게요/)).toBeVisible()
  expect(screen.queryByText(/요청을 처리하지 못했어요/)).not.toBeInTheDocument()

  await userEvent.click(within(card).getByRole('button', { name: '다시 연결하기' }))
  await within(card).findByText('열린 창에서 연결을 마쳐 주세요.')
  expect(popup.location.href).toBe('https://auth.example/start')
  server.connect()
  completeOAuth()

  await waitFor(() => expect(server.retries).toHaveLength(1))
  expect(server.retries[0]).toMatchObject({ operation: 'retry', retryInputId: failedInputId })
  completeOAuth()
  await act(async () => {})
  expect(server.retries).toHaveLength(1)
})

it('keeps a refused re-check on the failed-run card: one card with the check-failed line (snapshot-1)', async () => {
  const owner = wireRequirement(
    { reason: 'owner_repair', fixable_by: 'owner' },
    { kind: 'notify_owner', owner_has_credential: true },
    { id: null, name: 'Slack' },
  )
  const server = installFailedRun({
    snapshot: { ...failure, connection: { requirements: [owner] } },
    refuseRetry: [owner],
  })
  openChat()
  const card = await screen.findByRole('region', { name: /Slack/ })
  await userEvent.click(within(card).getByRole('button', { name: '다시 확인' }))
  await waitFor(() => expect(server.retries).toHaveLength(1))

  expect(await screen.findByText('아직 소유자가 다시 연결하지 않았어요.')).toBeVisible()
  expect(screen.getAllByRole('region', { name: /Slack/ })).toHaveLength(1)
})

it('drops the check-failed line once a later retry fails for another reason', async () => {
  const owner = wireRequirement(
    { reason: 'owner_repair', fixable_by: 'owner' },
    { kind: 'notify_owner', owner_has_credential: true },
    { id: null, name: 'Slack' },
  )
  const server = installFailedRun({
    snapshot: { ...failure, connection: { requirements: [owner] } },
    refuseRetry: [owner],
    failLaterRetries: true,
  })
  openChat()
  const card = await screen.findByRole('region', { name: /Slack/ })
  await userEvent.click(within(card).getByRole('button', { name: '다시 확인' }))
  expect(await screen.findByText('아직 소유자가 다시 연결하지 않았어요.')).toBeVisible()

  const again = screen.getByRole('region', { name: /Slack/ })
  await userEvent.click(within(again).getByRole('button', { name: '다시 확인' }))
  await waitFor(() => expect(server.retries).toHaveLength(2))
  await waitFor(() =>
    expect(screen.queryByText('아직 소유자가 다시 연결하지 않았어요.')).not.toBeInTheDocument(),
  )
  expect(screen.getAllByRole('region', { name: /Slack/ })).toHaveLength(1)
})

it('shows the noContinue copy for a failed input that is not a chat input and never retries it', async () => {
  const server = installFailedRun({
    snapshot: { ...failure, connection: { requirements: [expired] } },
    source: 'steer',
  })
  openChat()
  expect(await screen.findByText('Confluence 계정을 연결한 뒤 다시 요청해 주세요.')).toBeVisible()
  expect(screen.queryByText(/이어서 진행할게요/)).not.toBeInTheDocument()
  expect(server.retries).toHaveLength(0)
})

it('restores the skipped card under the answer after reloading history (1-A26)', async () => {
  const run = '80dc9daa-96b0-4d45-9810-13163c2cf715'
  installFailedRun({
    snapshot: {
      checkpointId: 'c1',
      activeTipMessageId: 'answer',
      latestPhysicalRunId: run,
      messages: [
        { id: 'question', role: 'user', content: '이번 주 일정 정리해 줘' },
        { id: 'answer', role: 'assistant', content: '정리했어요.' },
      ],
      messageLinks: [
        {
          messageId: 'question',
          uiMessageId: 'question-ui',
          physicalRunId: run,
          checkpointId: 'c1',
        },
        {
          messageId: 'answer',
          uiMessageId: 'answer-ui',
          physicalRunId: run,
          checkpointId: 'c1',
          parentMessageId: 'question',
          connectionSkipped: [
            wireRequirement({ required: false }, {}, { id: 'srv-n', name: 'Notion' }),
            wireRequirement(
              { required: false, reason: 'transient' },
              { kind: 'none' },
              { id: 'srv-a', name: 'Asana' },
            ),
          ],
        },
      ],
    },
  })
  openChat()
  expect(await screen.findByText('정리했어요.')).toBeVisible()
  const card = await screen.findByRole('region', { name: '일부 도구 없이 답했어요' })
  expect(within(card).getAllByRole('listitem')).toHaveLength(2)
  expect(within(card).getByRole('button', { name: 'Notion 연결하기' })).toBeVisible()
})

it('starts a new request only on a manual retry of the selected partial text response', async () => {
  const server = installFailedRun({
    snapshot: {
      ...failure,
      errorCode: 'partial_model_stream',
      partialOutput: { text: '저장된 일부 답변', tools: [], truncated: false },
    },
  })
  openChat()
  expect(await screen.findByText('저장된 일부 답변')).toBeVisible()
  expect(screen.getByRole('button', { name: '이어서 작성' })).toBeEnabled()
  const retry = await screen.findByRole('button', { name: '다시 시도' })
  expect(server.retries).toEqual([])
  await userEvent.click(retry)
  await waitFor(() => expect(server.retries).toHaveLength(1))
  expect(server.retries[0]).toMatchObject({ operation: 'retry', retryInputId: failedInputId })
  expect(JSON.stringify(server.retries)).not.toContain('저장된 일부 답변')
})
