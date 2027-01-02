import { afterEach, describe, expect, it, vi } from 'vitest'

import { resetRefreshBackoff } from '@/lib/api/client'
import { csrfStore } from '@/lib/auth/csrf'
import { wireRequirement } from '@/lib/chat/__tests__/connection-requirement-fixtures'
import {
  onConnectionRequired,
  type ConnectionRequiredSignal,
} from '@/lib/chat/connection-required-signal'

import { webComposerContext } from '../web-command-id'
import { onLinkRequired } from '../moldy-link-required'
import { MoldyAgUiAgent } from '../moldy-agent'

const threadId = 'af17af43-5337-41c0-a578-e541b1eca95b'
const runId = 'ddc6e709-37d2-4c6b-971d-42b51006907f'
const inputId = '1f0e8d5e-2f8c-4a43-9a52-5bd9c7f2c001'
const base = `/api/conversations/${threadId}/ag-ui`
const question = '이번 주 일정 정리해 줘'
const requirement = wireRequirement()

type Call = { url: URL; method: string; body: unknown }

function refuse(details: Record<string, unknown>, status = 409) {
  return Response.json(
    { error: { code: 'credential_binding_required', message: 'Connect first', details } },
    { status },
  )
}

function intercept(reply: (call: Call) => Response) {
  const calls: Call[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn<typeof fetch>(async (input, init = {}) => {
      const url = new URL(input instanceof Request ? input.url : input.toString())
      const call = {
        url,
        method: (init.method ?? 'GET').toUpperCase(),
        body: init.body ? JSON.parse(String(init.body)) : undefined,
      }
      calls.push(call)
      return reply(call)
    }),
  )
  return calls
}

function listen() {
  const signals: ConnectionRequiredSignal[] = []
  const off = onConnectionRequired((signal) => signals.push(signal))
  return { signals, off }
}

const withConnection = {
  resources: [{ type: 'mcp_server', id: 'srv-1', name: 'Confluence' }],
  connection: { requirements: [requirement] },
}

let off: (() => void) | undefined

afterEach(() => {
  off?.()
  off = undefined
  vi.unstubAllGlobals()
  csrfStore.clear()
  resetRefreshBackoff()
})

describe('Moldy main draft recovery', () => {
  it.each(['policy', 'thread', 'attachment', 'reference', 'same'])(
    'checks %s before keeping a refused message in memory',
    async (change) => {
      const onMainBlocked = vi.fn()
      const agent = new MoldyAgUiAgent({
        conversationId: threadId,
        main: {
          main_conversation_id: threadId,
          main_generation: 2,
          context_revision: 1,
          checkpoint_id: null,
        },
        onMainBlocked,
      })
      let version = 'previous'
      const unbind = agent.bindLocalInput({ policyVersion: () => version, replace: vi.fn() })
      const calls = intercept(() => {
        if (change === 'policy') version = 'current'
        if (change === 'thread') unbind()
        return Response.json(
          { error: { code: 'quota_exceeded', message: 'Unavailable' } },
          { status: 429 },
        )
      })
      try {
        const document = {
          type: 'document' as const,
          source: { type: 'file' as const, value: inputId, mimeType: 'application/pdf' },
        }
        const content =
          change === 'attachment' ? [{ type: 'text' as const, text: question }, document] : question
        const reference = {
          kind: 'artifact',
          id: threadId,
          version_id: inputId,
          label: 'Reference',
        }
        const forwardedProps =
          change === 'reference' ? { runConfig: { resource_context: [reference] } } : undefined
        agent.messages = [{ role: 'user', id: inputId, content }]
        const context = [...webComposerContext({ messages: agent.messages, runConfig: undefined })]
        await expect(agent.runAgent({ runId, context, forwardedProps })).rejects.toMatchObject({
          status: 429,
        })
        expect(onMainBlocked.mock.calls).toEqual(change === 'same' ? [[question, 'quota']] : [])
        expect(calls).toHaveLength(1)
      } finally {
        unbind()
        agent.dispose()
      }
    },
  )

  it.each([
    [409, 'MOLDY_CONTEXT_CHANGED', true, true, 1],
    [409, 'MOLDY_CONTEXT_CHANGED', true, false, 0],
    [409, 'MOLDY_CONTEXT_CHANGED', false, true, 0],
    [409, 'MOLDY_MAIN_REPLACED', true, true, 0],
    [404, 'NOT_FOUND', true, true, 0],
    [422, 'CONVERSATION_GATE_POLICY_BLOCKED', true, true, 0],
    [422, 'CONVERSATION_GATE_POLICY_BLOCKED', false, true, 0],
    [422, 'CONVERSATION_GATE_POLICY_BLOCKED', true, false, 0],
    [422, 'CONVERSATION_GATE_INVALID_ADMISSION', true, true, 0],
    [429, 'quota_exceeded', true, true, 0],
    [429, 'quota_exceeded', false, true, 0],
    [429, 'quota_exceeded', true, false, 0],
    [429, 'OTHER', true, true, 0],
  ] as const)('limits %s %s to main=%s and composer=%s', async (status, code, main, web, count) => {
    const calls = intercept(() =>
      Response.json({ error: { code, message: 'Unavailable' } }, { status }),
    )
    const onMainConflict = vi.fn()
    const onMainBlocked = vi.fn()
    const agent = new MoldyAgUiAgent({
      conversationId: threadId,
      main: main
        ? {
            main_conversation_id: threadId,
            main_generation: 2,
            context_revision: 1,
            checkpoint_id: null,
          }
        : undefined,
      onMainConflict,
      onMainBlocked,
    })
    try {
      agent.messages = [{ role: 'user', id: inputId, content: question }]
      const context = web
        ? [...webComposerContext({ messages: agent.messages, runConfig: undefined })]
        : []
      await expect(agent.runAgent({ runId, context })).rejects.toMatchObject({ status, code })
      expect(onMainConflict).toHaveBeenCalledTimes(count)
      if (count) expect(onMainConflict.mock.calls).toEqual([[question]])
      const editable = main && web && status === 422 && code === 'CONVERSATION_GATE_POLICY_BLOCKED'
      const quota = main && web && status === 429 && code === 'quota_exceeded'
      expect(onMainBlocked.mock.calls).toEqual(
        quota ? [[question, 'quota']] : editable ? [[question]] : [],
      )
      expect(calls).toHaveLength(1)
    } finally {
      agent.dispose()
    }
  })
})

describe('A refused branch', () => {
  it.each([
    ['regenerate', 'MOLDY_CONTEXT_CHANGED', 409, 1],
    ['edit', 'MOLDY_CONTEXT_CHANGED', 409, 1],
    ['regenerate', 'HTTP_409', 409, 1],
    ['retry', 'MOLDY_CONTEXT_CHANGED', 409, 0],
    [undefined, 'MOLDY_CONTEXT_CHANGED', 409, 0],
    ['regenerate', 'credential_binding_required', 409, 0],
    ['regenerate', 'MOLDY_MODEL_REQUIRED', 409, 0],
    ['regenerate', 'agent_not_ready', 409, 0],
    ['regenerate', 'HTTP_404', 404, 0],
  ])('tells %s with %s and %s apart', async (operation, code, status, count) => {
    intercept(() => Response.json({ error: { code, message: 'Unavailable' } }, { status }))
    const onBranchConflict = vi.fn()
    const agent = new MoldyAgUiAgent({ conversationId: threadId, onBranchConflict })
    try {
      const moldy = {
        ...(operation && { operation, checkpointId: 'cp-a', expectedHead: 'cp-b' }),
        ...(operation === 'retry' && { retryInputId: inputId }),
      }
      agent.messages = [{ role: 'user', id: inputId, content: question }]
      await expect(agent.runAgent({ runId, forwardedProps: { moldy } })).rejects.toMatchObject({
        status,
      })
      expect(onBranchConflict).toHaveBeenCalledTimes(count)
    } finally {
      agent.dispose()
    }
  })
})

describe('MoldyAgUiAgent connection-required signal', () => {
  it('announces a composer send refused for a connection, and keeps the error details (1-A2)', async () => {
    intercept(() => refuse(withConnection))
    const listener = listen()
    off = listener.off
    const onAccepted = vi.fn()
    const agent = new MoldyAgUiAgent({ conversationId: threadId, onAccepted })
    agent.messages = [{ id: 'user-1', role: 'user', content: question }]

    await expect(agent.runAgent({ runId })).rejects.toMatchObject({
      status: 409,
      code: 'credential_binding_required',
      details: withConnection,
    })
    expect(onAccepted).not.toHaveBeenCalled()
    expect(listener.signals).toHaveLength(1)
    expect(listener.signals[0]).toMatchObject({
      conversationId: threadId,
      status: 409,
      code: 'credential_binding_required',
      command: { kind: 'send', activate: true, text: question, attachmentIds: [] },
      requirements: [
        { reason: 'missing', resource: { type: 'mcp_server', id: 'srv-1', name: 'Confluence' } },
      ],
    })
  })

  it('stays silent when the refusal has no details.connection (card flag off, 1-A18)', async () => {
    intercept(() => refuse({ resources: withConnection.resources }))
    const listener = listen()
    off = listener.off
    const agent = new MoldyAgUiAgent({ conversationId: threadId })
    agent.messages = [{ id: 'user-1', role: 'user', content: question }]
    await expect(agent.runAgent({ runId })).rejects.toMatchObject({ status: 409 })
    expect(listener.signals).toEqual([])
  })

  it('carries the strategy of a queue command and the input of a failed-input retry', async () => {
    const calls = intercept(() => refuse(withConnection, 422))
    const listener = listen()
    off = listener.off
    const agent = new MoldyAgUiAgent({ conversationId: threadId })

    await expect(
      agent.submitQueuedInput(
        { id: 'request-1', text: question, attachmentIds: [] },
        'interrupt',
        'request-1',
      ),
    ).rejects.toMatchObject({ status: 422 })
    await expect(agent.retryFailedInput(inputId, 'request-2')).rejects.toMatchObject({
      status: 422,
    })

    expect(calls.map(({ method, url }) => [method, url.pathname])).toEqual([
      ['POST', `${base}/runs`],
      ['POST', `${base}/runs`],
    ])
    expect(listener.signals.map(({ command }) => command)).toEqual([
      {
        kind: 'send',
        activate: false,
        text: question,
        attachmentIds: [],
        resourceContext: [],
        strategy: 'interrupt',
      },
      { kind: 'retry', retryInputId: inputId },
    ])
  })

  it('carries the regenerate options and parent so the same command can run again (1-A14)', async () => {
    intercept(() => refuse(withConnection))
    const listener = listen()
    off = listener.off
    const agent = new MoldyAgUiAgent({ conversationId: threadId })
    agent.messages = [{ id: 'user-1', role: 'user', content: question }]
    const moldy = { operation: 'regenerate', checkpointId: 'cp-a', expectedHead: 'cp-b' }
    await expect(
      agent.runAgent({ runId, forwardedProps: { runConfig: { moldy } } }),
    ).rejects.toMatchObject({ status: 409 })
    expect(listener.signals.map(({ command }) => command)).toEqual([
      { kind: 'regenerate', moldy, runConfig: { moldy }, parentId: 'user-1' },
    ])
  })

  it('never announces for reads or resume submissions', async () => {
    const calls = intercept(() => refuse(withConnection))
    const listener = listen()
    off = listener.off
    const agent = new MoldyAgUiAgent({ conversationId: threadId })
    await expect(agent.readSnapshot()).rejects.toMatchObject({ status: 409 })

    const interruptId = 'approval-1'
    agent.pendingInterrupts = [{ id: interruptId, reason: 'credential_required' }]
    await expect(
      agent.runAgent({
        runId,
        resume: [{ interruptId, status: 'resolved', payload: { decision: 'retry' } }],
      }),
    ).rejects.toMatchObject({ status: 409 })
    expect(calls.map(({ method }) => method)).toEqual(['GET', 'POST'])
    expect(calls[1].body).toMatchObject({ resume: [{ interruptId }] })
    expect(listener.signals).toEqual([])
  })
})

it('offers the exact tool from the refused command without replaying its text', async () => {
  const calls = intercept(() =>
    Response.json(
      { error: { code: 'MOLDY_LINK_REQUIRED', message: 'Check', details: { position: 0 } } },
      { status: 409 },
    ),
  )
  const show = vi.fn()
  off = onLinkRequired(show)
  const main = {
    main_conversation_id: threadId,
    main_generation: 2,
    context_revision: 1,
    checkpoint_id: null,
  }
  const agent = new MoldyAgUiAgent({ conversationId: threadId, main })
  const id = crypto.randomUUID()
  try {
    await expect(
      agent.submitQueuedInput(
        {
          id: inputId,
          text: '/weather 날씨',
          attachmentIds: [],
          composerRefs: {
            version: 1,
            bindings: [{ key: 'w', kind: 'mcp_tool', id, revision: 'new' }],
            segments: [{ ref: 'w', display: '/weather' }, { text: ' 날씨' }],
          },
        },
        'enqueue',
        runId,
      ),
    ).rejects.toMatchObject({ status: 409, code: 'MOLDY_LINK_REQUIRED' })
    expect(calls).toHaveLength(1)
    expect(show.mock.calls).toEqual([
      [{ main, conversation: threadId, target: id, revision: 'new' }],
    ])
  } finally {
    agent.dispose()
  }
})
