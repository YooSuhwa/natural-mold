import { useMemo, useState, type ReactNode } from 'react'
import { HttpAgent } from '@ag-ui/client'
import type { RunAgentInput } from '@ag-ui/core'
import type { AssistantRuntime, ThreadHistoryAdapter } from '@assistant-ui/react'
import { useAgUiRuntime } from '@assistant-ui/react-ag-ui'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { NextIntlClientProvider } from 'next-intl'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { useAgUiHitlActions } from '@/lib/ag-ui/chat-actions-interrupts'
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

const threadId = '2c7d9e4f-5a6b-4c1d-8e2f-3a4b5c6d7e8f'
const interruptedRun = 'run-interrupted'
const authId = 'interrupt-auth'
const approvalId = 'interrupt-approval'
const waitId = 'wait-checkpoint-1'
const waitPath = `/api/conversations/${threadId}/tool-connection-waits/${waitId}`
const slack = wireRequirement(
  { reason: 'expired', phase: 'in_run' },
  { kind: 'oauth', credential_id: 'cred-1' },
  { id: 'srv-slack', name: 'Slack' },
)
const items: readonly Record<string, unknown>[] = [
  { resource_name: 'Slack', resource_type: 'mcp_server', fixable_by: 'me', connection: slack },
]
const previousItems: readonly Record<string, unknown>[] = [
  {
    resource_name: 'Slack',
    resource_type: 'mcp_server',
    tool_names: ['post_message'],
    fixable_by: 'me',
    credential_id: 'cred-1',
    connect: { kind: 'oauth' },
  },
]

function authSlot(attempt: number, cardItems = items) {
  return {
    id: authId,
    reason: 'moldy.auth_required',
    metadata: {
      moldy: {
        type: 'auth_required',
        auth_request_id: 'auth-request-1',
        reason: 'auth_needed',
        items: cardItems,
        attempt,
      },
    },
  }
}

const approvalSlot = {
  id: approvalId,
  reason: 'moldy.tool_approval',
  metadata: {
    moldy: {
      action_requests: [{ name: 'send_message', args: { channel: 'general' } }],
      review_configs: [{ action_name: 'send_message', allowed_decisions: ['approve', 'reject'] }],
    },
  },
}

function checkpointWaits(overrides: Record<string, unknown>) {
  return connectionWaitListSchema.parse([
    {
      waitId,
      targetKind: 'checkpoint',
      status: 'released',
      continuation: 'awaiting_other_slots',
      lastOutcome: null,
      sourceRunId: interruptedRun,
      inputId: null,
      continuationRunId: null,
      requirements: [slack],
      checkRequested: true,
      slots: [{ interruptId: authId, authRequestId: 'auth-request-1', attempt: 1 }],
      ...overrides,
    },
  ])
}

function releasedWait(slotAttempt: number) {
  return checkpointWaits({
    slots: [{ interruptId: authId, authRequestId: 'auth-request-1', attempt: slotAttempt }],
  })
}

function restWait(overrides: Record<string, unknown>) {
  return {
    wait_id: waitId,
    target_kind: 'checkpoint',
    status: 'continuing',
    continuation: null,
    last_outcome: null,
    continuation_run_id: null,
    requirements: [slack],
    expires_at: '2026-12-15T09:00:00Z',
    input_text: null,
    check_requested: true,
    ...overrides,
  }
}

function historyFor(agent: HttpAgent, interrupts: HttpAgent['pendingInterrupts']) {
  const history: ThreadHistoryAdapter = {
    async load() {
      agent.pendingInterrupts = interrupts
      return {
        headId: 'paused-assistant',
        messages: [
          {
            parentId: null,
            message: {
              id: 'first-user',
              role: 'user',
              content: [{ type: 'text', text: 'Post the summary to Slack.' }],
              createdAt: new Date(0),
              metadata: { custom: {} },
              attachments: [],
            },
          },
          {
            parentId: 'first-user',
            message: {
              id: 'paused-assistant',
              role: 'assistant',
              status: { type: 'requires-action', reason: 'interrupt' },
              content: [{ type: 'text', text: 'Waiting for Slack.' }],
              createdAt: new Date(0),
              metadata: {
                unstable_state: null,
                unstable_annotations: [],
                unstable_data: [],
                steps: [],
                custom: { agui: { interrupts } },
              },
            },
          },
        ],
      }
    },
    append: vi.fn(),
  }
  return history
}

function interceptRuns(cancel: () => Response) {
  const posts: RunAgentInput[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn<typeof fetch>(async (url, init) => {
      const path = new URL(url instanceof Request ? url.url : String(url), 'http://localhost')
        .pathname
      if (path === waitPath + '/cancel') return cancel()
      if (path === waitPath) return Response.json(restWait({}))
      const request = new Request(url, init)
      if (path !== '/runs')
        return Response.json({ detail: 'Unconfigured test endpoint' }, { status: 404 })
      const input: RunAgentInput = await request.json()
      posts.push(input)
      const events = [
        { type: 'RUN_STARTED', threadId, runId: input.runId, protocolVersion: '1.0' },
        { type: 'TEXT_MESSAGE_START', messageId: 'done-assistant', role: 'assistant' },
        { type: 'TEXT_MESSAGE_CONTENT', messageId: 'done-assistant', delta: 'Posted.' },
        { type: 'TEXT_MESSAGE_END', messageId: 'done-assistant' },
        { type: 'RUN_FINISHED', threadId, runId: input.runId, outcome: { type: 'success' } },
      ]
      return new Response(
        events.map((event) => 'data: ' + JSON.stringify(event) + '\n\n').join(''),
        { headers: { 'content-type': 'text/event-stream' } },
      )
    }),
  )
  return posts
}

function Chat({
  interrupts,
  waits,
  children,
}: {
  readonly interrupts: HttpAgent['pendingInterrupts']
  readonly waits: ReturnType<typeof checkpointWaits>
  readonly children: (approve: () => void) => ReactNode
}) {
  const [agent] = useState(() => new HttpAgent({ threadId, url: 'http://localhost/runs' }))
  const [history] = useState(() => historyFor(agent, interrupts))
  const runtime = useAgUiRuntime({ agent, adapters: { history }, resumeTranscript: 'appended' })
  const hitl = useAgUiHitlActions({
    runtime,
    conversationId: threadId,
    agentId: 'agent-1',
    getReadyBatchKey: (native) => (native.length ? 'confirmed-checkpoint' : null),
  })
  const messageQueue = useMemo(() => ({ refresh: async () => {} }), [])
  const { store } = useConnectionWaits({
    conversationId: threadId,
    snapshotWaits: waits,
    runtime: runtime as unknown as Pick<AssistantRuntime, 'thread'>,
    messageQueue,
    onClaimedRun: vi.fn(),
    onRunCanceled: vi.fn(),
    running: false,
  })
  const scope = useMemo(() => ({ store, interruptRunId: interruptedRun }), [store])
  const approve = () =>
    void hitl.registerDecision(0, { type: 'approve' }, undefined, approvalId).catch(() => {})
  return (
    <HiTLContext.Provider value={hitl}>
      <ConnectionWaitContext.Provider value={scope}>
        {children(approve)}
      </ConnectionWaitContext.Provider>
    </HiTLContext.Provider>
  )
}

function openChat(
  cardAttempt: number,
  waits: ReturnType<typeof checkpointWaits>,
  cancel = () => Response.json(restWait({ status: 'canceled' })),
  cardItems = items,
) {
  const posts = interceptRuns(cancel)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <NextIntlClientProvider locale="ko" messages={messages}>
      <QueryClientProvider client={client}>
        <Chat interrupts={[authSlot(cardAttempt, cardItems), approvalSlot]} waits={waits}>
          {(approve) => (
            <>
              <AuthRequiredCard
                {...({
                  args: {
                    reason: 'auth_needed',
                    items: cardItems,
                    attempt: cardAttempt,
                    hitl_action_index: 0,
                    hitl_total_actions: 1,
                    hitl_interrupt_id: authId,
                  },
                  status: { type: 'requires-action' },
                } as unknown as Parameters<typeof AuthRequiredCard>[0])}
              />
              <button type="button" onClick={approve}>
                메시지 보내기 승인
              </button>
            </>
          )}
        </Chat>
      </QueryClientProvider>
    </NextIntlClientProvider>,
  )
  return posts
}

const settle = () => act(() => new Promise((resolve) => setTimeout(resolve, 50)))

beforeEach(() => {
  vi.clearAllMocks()
  window.localStorage.clear()
  csrfStore.set('synthetic-csrf')
  readiness.get.mockResolvedValue({ overall: 'ready', items: [] })
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  csrfStore.clear()
})

it('sends the connected auth retry with the approval in one resume once the approval is decided (3-A4, D7)', async () => {
  const posts = openChat(1, releasedWait(1))
  await settle()
  expect(screen.getByText('연결됐어요. 남은 확인을 마치면 이어서 진행할게요.')).toBeVisible()
  expect(posts).toEqual([])

  await userEvent.click(screen.getByRole('button', { name: '메시지 보내기 승인' }))
  await waitFor(() => expect(posts).toHaveLength(1))
  expect(posts[0]).toMatchObject({ threadId, messages: [] })
  expect(posts[0].resume).toEqual([
    {
      interruptId: authId,
      status: 'resolved',
      payload: { decisions: [{ type: 'respond', message: 'retry', attempt: 1 }] },
    },
    { interruptId: approvalId, status: 'resolved', payload: { decisions: [{ type: 'approve' }] } },
  ])
  expect(await screen.findByText('응답을 보냈어요.')).toBeVisible()
  await settle()
  expect(posts).toHaveLength(1)
})

it('does not answer for a card of another attempt, so the approval alone does not resume (3-2)', async () => {
  const posts = openChat(2, releasedWait(1))
  await waitFor(() => expect(screen.getByRole('button', { name: '다시 연결하기' })).toBeEnabled())
  expect(screen.queryByText('연결됐어요. 남은 확인을 마치면 이어서 진행할게요.')).toBeNull()

  await userEvent.click(screen.getByRole('button', { name: '메시지 보내기 승인' }))
  await settle()
  expect(posts).toEqual([])
})

it('sends the cancel with the approval, not the connected retry, when the cancel finds the wait released for the other answers (2-7, 3-A18, D7)', async () => {
  const cancel = vi.fn(() =>
    Response.json(restWait({ status: 'released', continuation: 'awaiting_other_slots' })),
  )
  const posts = openChat(1, checkpointWaits({ status: 'continuing', continuation: null }), cancel)
  await waitFor(() => expect(screen.getByRole('button', { name: '작업 취소' })).toBeEnabled())
  expect(screen.getByText('연결됐어요. 이어서 진행할게요.')).toBeVisible()
  await userEvent.click(screen.getByRole('button', { name: '작업 취소' }))
  await waitFor(() => expect(cancel).toHaveBeenCalledOnce())
  await settle()
  expect(screen.queryByText('연결됐어요. 남은 확인을 마치면 이어서 진행할게요.')).toBeNull()
  expect(posts).toEqual([])

  await userEvent.click(screen.getByRole('button', { name: '메시지 보내기 승인' }))
  await waitFor(() => expect(posts).toHaveLength(1))
  expect(posts[0].resume).toEqual([
    {
      interruptId: authId,
      status: 'resolved',
      payload: { decisions: [{ type: 'respond', message: 'cancel', attempt: 1 }] },
    },
    { interruptId: approvalId, status: 'resolved', payload: { decisions: [{ type: 'approve' }] } },
  ])
})

describe('the previous card while the card flag is off (rollback; 3-A4, 3-A5b)', () => {
  const keep = () => Response.json(restWait({ status: 'released' }))

  it('sends the connected auth retry with the approval in one resume once the approval is decided', async () => {
    const posts = openChat(1, releasedWait(1), keep, previousItems)
    await settle()
    expect(screen.getByText('연결이 필요합니다')).toBeVisible()
    expect(posts).toEqual([])

    await userEvent.click(screen.getByRole('button', { name: '메시지 보내기 승인' }))
    await waitFor(() => expect(posts).toHaveLength(1))
    expect(posts[0].resume).toEqual([
      {
        interruptId: authId,
        status: 'resolved',
        payload: { decisions: [{ type: 'respond', message: 'retry', attempt: 1 }] },
      },
      {
        interruptId: approvalId,
        status: 'resolved',
        payload: { decisions: [{ type: 'approve' }] },
      },
    ])
    await settle()
    expect(posts).toHaveLength(1)
  })

  it('leaves a card of another attempt to the user, so the approval alone does not resume', async () => {
    const posts = openChat(2, releasedWait(1), keep, previousItems)
    await waitFor(() => expect(screen.getByRole('button', { name: '다시 시도' })).toBeEnabled())
    await userEvent.click(screen.getByRole('button', { name: '메시지 보내기 승인' }))
    await settle()
    expect(posts).toEqual([])

    await userEvent.click(screen.getByRole('button', { name: '다시 시도' }))
    await waitFor(() => expect(posts).toHaveLength(1))
    expect(posts[0].resume).toEqual([
      {
        interruptId: authId,
        status: 'resolved',
        payload: { decisions: [{ type: 'respond', message: 'retry', attempt: 2 }] },
      },
      {
        interruptId: approvalId,
        status: 'resolved',
        payload: { decisions: [{ type: 'approve' }] },
      },
    ])
  })
})
