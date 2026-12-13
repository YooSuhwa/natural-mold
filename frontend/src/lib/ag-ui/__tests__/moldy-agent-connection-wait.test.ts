import { afterEach, describe, expect, it, vi } from 'vitest'

import { resetRefreshBackoff } from '@/lib/api/client'
import { csrfStore } from '@/lib/auth/csrf'
import { wireRequirement } from '@/lib/chat/__tests__/connection-requirement-fixtures'
import { onConnectionRequired } from '@/lib/chat/connection-required-signal'
import { onConnectionWait, type ConnectionWaitSignal } from '@/lib/chat/connection-wait'

import { MoldyAgUiAgent } from '../moldy-agent'

const threadId = 'af17af43-5337-41c0-a578-e541b1eca95b'
const runId = 'ddc6e709-37d2-4c6b-971d-42b51006907f'
const inputId = '1f0e8d5e-2f8c-4a43-9a52-5bd9c7f2c001'
const waitId = '5c0d7f0e-61a4-4c8e-a0a4-0b7f0c3e9d10'
const base = `/api/conversations/${threadId}/ag-ui`
const question = '이번 주 일정 정리해 줘'
const requirement = wireRequirement({}, { kind: 'oauth', credential_id: 'cred-1' })

type Call = { url: URL; method: string; headers: Headers; body: unknown }

function intercept(reply: (call: Call) => Response) {
  const calls: Call[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn<typeof fetch>(async (input, init = {}) => {
      const call = {
        url: new URL(input instanceof Request ? input.url : input.toString()),
        method: (init.method ?? 'GET').toUpperCase(),
        headers: new Headers(init.headers),
        body: typeof init.body === 'string' ? JSON.parse(init.body) : undefined,
      }
      calls.push(call)
      return reply(call)
    }),
  )
  return calls
}

function waiting(bodyInputId = inputId) {
  return new Response(
    JSON.stringify({
      inputId: bodyInputId,
      connectionWait: { waitId, requirements: [requirement] },
    }),
    {
      headers: {
        'Content-Type': 'application/vnd.moldy.run-receipt+json',
        'X-Moldy-Input-Id': inputId,
        'X-Moldy-Input-Status': 'pending',
        'X-Moldy-Input-Position': '1',
        'X-Moldy-Input-Revision': '1',
      },
    },
  )
}

function refused() {
  return Response.json(
    { error: { code: 'credential_binding_required', message: 'Connect first', details: {} } },
    { status: 409 },
  )
}

function listen() {
  const waits: ConnectionWaitSignal[] = []
  const refusals: unknown[] = []
  const offWait = onConnectionWait((signal) => waits.push(signal))
  const offRefusal = onConnectionRequired((signal) => refusals.push(signal))
  cleanups.push(offWait, offRefusal)
  return { waits, refusals }
}

const cleanups: (() => void)[] = []

afterEach(() => {
  for (const cleanup of cleanups.splice(0)) cleanup()
  vi.unstubAllGlobals()
  csrfStore.clear()
  resetRefreshBackoff()
})

function agent(onAccepted = vi.fn(), onConnectionWaitAccepted = vi.fn()) {
  const moldy = new MoldyAgUiAgent({
    conversationId: threadId,
    onAccepted,
    onConnectionWaitAccepted,
  })
  moldy.messages = [{ id: 'user-1', role: 'user', content: question }]
  return moldy
}

describe('MoldyAgUiAgent connection wait (2-2, 2-7)', () => {
  it('asks for the wait in the address of every chat command and sends no wait header (2-2, 2-A8c)', async () => {
    const calls = intercept(() => refused())
    const moldy = agent()
    const branch = (operation: 'edit' | 'regenerate') => ({
      runConfig: { moldy: { operation, checkpointId: 'checkpoint-1', expectedHead: 'head-1' } },
    })
    await expect(moldy.runAgent({ runId })).rejects.toMatchObject({ status: 409 })
    await expect(
      moldy.submitQueuedInput(
        { id: 'request-1', text: question, attachmentIds: [] },
        'enqueue',
        'request-1',
      ),
    ).rejects.toMatchObject({ status: 409 })
    await expect(moldy.retryFailedInput(inputId, 'request-2')).rejects.toMatchObject({
      status: 409,
    })
    await expect(
      moldy.runAgent({ runId: 'edit-run', forwardedProps: branch('edit') }),
    ).rejects.toMatchObject({ status: 409 })
    await expect(
      moldy.runAgent({ runId: 'regenerate-run', forwardedProps: branch('regenerate') }),
    ).rejects.toMatchObject({ status: 409 })
    moldy.pendingInterrupts = [{ id: 'approval-1', reason: 'approval' }]
    await expect(
      moldy.runAgent({
        runId: 'resume-run',
        resume: [
          { interruptId: 'approval-1', status: 'resolved', payload: { decision: 'approve' } },
        ],
      }),
    ).rejects.toMatchObject({ status: 409 })

    expect(
      calls.map(({ body }) => {
        const command = body as {
          resume?: unknown[]
          forwardedProps?: { moldy?: { operation?: string; strategy?: string } }
        }
        const moldyProps = command.forwardedProps?.moldy
        return command.resume ? 'resume' : (moldyProps?.operation ?? moldyProps?.strategy ?? 'send')
      }),
    ).toEqual(['send', 'enqueue', 'retry', 'edit', 'regenerate', 'resume'])
    expect(calls.map(({ method, url }) => [method, url.pathname, url.search])).toEqual(
      Array(6).fill(['POST', `${base}/runs`, '?connectionWait=1']),
    )
    expect(calls.map(({ headers }) => headers.has('X-Moldy-Connection-Wait'))).toEqual(
      Array(6).fill(false),
    )
  })

  it('shows the wait instead of starting a run when a composer send waits', async () => {
    const calls = intercept(() => waiting())
    const signals = listen()
    const onAccepted = vi.fn()
    const waitAccepted = vi.fn()
    const moldy = agent(onAccepted, waitAccepted)

    await expect(moldy.runAgent({ runId })).rejects.toMatchObject({
      code: 'connection_required',
    })
    expect(calls).toHaveLength(1)
    expect(onAccepted).not.toHaveBeenCalled()
    expect(waitAccepted).toHaveBeenCalledOnce()
    expect(signals.refusals).toEqual([])
    expect(signals.waits).toEqual([
      {
        conversationId: threadId,
        inputId,
        waitId,
        requirements: [
          expect.objectContaining({
            reason: 'missing',
            resource: { type: 'mcp_server', id: 'srv-1', name: 'Confluence' },
          }),
        ],
      },
    ])
  })

  it('returns the pending input of a queue send that waits', async () => {
    const calls = intercept(() => waiting())
    const signals = listen()
    const waitAccepted = vi.fn()
    const moldy = agent(vi.fn(), waitAccepted)
    const receipt = await moldy.submitQueuedInput(
      { id: 'request-1', text: question, attachmentIds: [] },
      'interrupt',
      'request-1',
    )
    expect(receipt).toMatchObject({ inputId, inputStatus: 'pending', position: 1, revision: 1 })
    expect(calls).toHaveLength(1)
    expect(signals.waits.map((signal) => signal.waitId)).toEqual([waitId])
    expect(waitAccepted).not.toHaveBeenCalled()
  })

  it('refuses a wait body that names another input', async () => {
    intercept(() => waiting('another-input'))
    const signals = listen()
    await expect(agent().runAgent({ runId })).rejects.toThrow(
      'Chat queue receipt does not match the accepted input.',
    )
    expect(signals.waits).toEqual([])
  })
})
