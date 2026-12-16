import type { AgentStateMutation } from '@ag-ui/client'
import { useAgUiRuntime } from '@assistant-ui/react-ag-ui'
import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { resetRefreshBackoff } from '@/lib/api/client'
import { csrfStore } from '@/lib/auth/csrf'
import { wireRequirement } from '@/lib/chat/__tests__/connection-requirement-fixtures'
import {
  isConnectionRequiredFailure,
  onConnectionRequired,
  type ConnectionRequiredSignal,
} from '@/lib/chat/connection-required-signal'
import { onConnectionWait, type ConnectionWaitSignal } from '@/lib/chat/connection-wait'

import { MoldyAgUiAgent } from '../moldy-agent'
import { useChatSession } from '../use-chat-session'
import { useDurableAgUiHistory } from '../use-durable-ag-ui-history'

const conversationId = '0b6f3c52-6f43-4a51-9d1e-2a8f6c1d7e40'
const runId = '6d2a9e10-3b7c-4f58-8e21-9c4b7a5d1f02'
const inputId = 'c41e7b90-52d8-4a6f-b3e5-7f0a2d9c8e13'
const waitId = '9a3f6d21-8c4e-4b7a-a5f0-3e1d7c9b2a64'
const base = `/api/conversations/${conversationId}/ag-ui`
const question = '이번 주 일정 정리해 줘'

function waiting(bodyInputId = inputId) {
  return new Response(
    JSON.stringify({
      inputId: bodyInputId,
      connectionWait: {
        waitId,
        requirements: [wireRequirement({}, { kind: 'oauth', credential_id: 'cred-1' })],
      },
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

function unavailable() {
  return Response.json(
    { error: { code: 'WORKER_UNAVAILABLE', message: 'unavailable' } },
    { status: 503 },
  )
}

const resources = [{ type: 'mcp_server', id: 'srv-1', name: 'Confluence' }]
const withConnection = { resources, connection: { requirements: [wireRequirement()] } }

function refused(details: Record<string, unknown>) {
  return Response.json(
    { error: { code: 'credential_binding_required', message: 'Connect first', details } },
    { status: 409 },
  )
}

function snapshot() {
  return Response.json({
    threadId: conversationId,
    protocolVersion: '1.0',
    projectionVersion: '1',
    checkpointId: null,
    activeTipMessageId: null,
    activeRunId: null,
    physicalRunId: null,
    cursor: null,
    messages: [],
    messageLinks: [],
    subagents: [],
    activities: [],
    interrupts: [],
  })
}

function intercept(command: () => Response) {
  const calls: { method: string; path: string }[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn<typeof fetch>(async (input, init = {}) => {
      const url = new URL(input instanceof Request ? input.url : input.toString())
      const method = (init.method ?? 'GET').toUpperCase()
      calls.push({ method, path: url.pathname })
      if (method === 'GET' && url.pathname === `${base}/snapshot`) return snapshot()
      if (method === 'POST' && url.pathname === `${base}/runs`) return command()
      return Response.json({ error: { code: 'NOT_FOUND', message: 'Not found' } }, { status: 404 })
    }),
  )
  return calls
}

const cleanups: (() => void)[] = []

function listenForWaits() {
  const waits: ConnectionWaitSignal[] = []
  cleanups.push(onConnectionWait((signal) => waits.push(signal)))
  return waits
}

function listenForRefusals() {
  const refusals: ConnectionRequiredSignal[] = []
  cleanups.push(onConnectionRequired((signal) => refusals.push(signal)))
  return refusals
}

function agentWithQuestion(onConnectionWaitAccepted?: () => void) {
  const agent = new MoldyAgUiAgent({ conversationId, onConnectionWaitAccepted })
  agent.messages = [{ id: 'user-1', role: 'user', content: question }]
  return agent
}

function callsCarrying(logged: unknown[][], error: unknown) {
  return logged.filter((args) => args.includes(error))
}

afterEach(() => {
  for (const cleanup of cleanups.splice(0)) cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  csrfStore.clear()
  resetRefreshBackoff()
})

describe('a chat input held for a connection stays out of the console', () => {
  it('hands the hold to the run subscribers and the caller without logging it', async () => {
    intercept(() => waiting())
    const waits = listenForWaits()
    const logged = vi.spyOn(console, 'error')
    const waitAccepted = vi.fn()
    const onRunFailed = vi.fn()
    const agent = agentWithQuestion(waitAccepted)
    try {
      const failure = await agent
        .runAgent({ runId }, { onRunFailed })
        .catch((error: unknown) => error)

      expect(isConnectionRequiredFailure(failure)).toBe(true)
      expect(failure).toMatchObject({
        message: 'The chat input needs a connection first.',
        code: 'connection_required',
      })
      expect(onRunFailed).toHaveBeenCalledOnce()
      expect(onRunFailed.mock.calls[0][0].error).toBe(failure)
      expect(waitAccepted).toHaveBeenCalledOnce()
      expect(waits.map((wait) => wait.waitId)).toEqual([waitId])
      expect(agent.isRunning).toBe(false)
      expect(logged).not.toHaveBeenCalledWith('Agent execution failed:', expect.anything())
      expect(callsCarrying(logged.mock.calls, failure)).toEqual([])
    } finally {
      agent.dispose()
    }
  })

  it('leaves the console empty of the hold when the composer sends', async () => {
    const calls = intercept(() => waiting())
    const waits = listenForWaits()
    const logged = vi.spyOn(console, 'error')
    const runtimeError = vi.fn()
    const view = renderHook(() => {
      const { agent, session } = useChatSession({ conversationId, serverMessages: [] })
      const runtime = useAgUiRuntime({
        agent,
        adapters: { history: session.history },
        onError: runtimeError,
      })
      useDurableAgUiHistory({ runtime, session, agent, conversationId })
      return { agent, runtime, session }
    })
    try {
      await waitFor(() => expect(view.result.current.session.getSnapshot().snapshot).toBeTruthy())
      const run = vi.spyOn(view.result.current.agent, 'runAgent')
      act(() => {
        const { composer } = view.result.current.runtime.thread
        composer.setText(question)
        composer.send()
      })
      await waitFor(() => expect(runtimeError).toHaveBeenCalledOnce())
      await waitFor(() =>
        expect(view.result.current.runtime.thread.getState().isRunning).toBe(false),
      )

      const held: unknown = runtimeError.mock.calls[0][0]
      expect(isConnectionRequiredFailure(held)).toBe(true)
      expect(run).toHaveBeenCalledOnce()
      await expect(run.mock.results[0].value).rejects.toBe(held)
      expect(waits.map((wait) => wait.waitId)).toEqual([waitId])
      expect(calls.filter(({ method }) => method === 'POST')).toEqual([
        { method: 'POST', path: `${base}/runs` },
      ])
      expect(logged).not.toHaveBeenCalledWith('Agent execution failed:', expect.anything())
      expect(callsCarrying(logged.mock.calls, held)).toEqual([])
    } finally {
      view.unmount()
    }
  })

  it('hands a start refusal to the start card and the caller without logging it', async () => {
    intercept(() => refused(withConnection))
    const refusals = listenForRefusals()
    const logged = vi.spyOn(console, 'error')
    const onRunFailed = vi.fn()
    const agent = agentWithQuestion()
    try {
      const failure = await agent
        .runAgent({ runId }, { onRunFailed })
        .catch((error: unknown) => error)

      expect(failure).toMatchObject({
        status: 409,
        code: 'credential_binding_required',
        details: withConnection,
      })
      expect(isConnectionRequiredFailure(failure)).toBe(true)
      expect(onRunFailed).toHaveBeenCalledOnce()
      expect(onRunFailed.mock.calls[0][0].error).toBe(failure)
      expect(refusals).toEqual([
        expect.objectContaining({
          conversationId,
          status: 409,
          command: expect.objectContaining({ kind: 'send', activate: true, text: question }),
          requirements: [expect.objectContaining({ reason: 'missing', resource: resources[0] })],
        }),
      ])
      expect(agent.isRunning).toBe(false)
      expect(logged).not.toHaveBeenCalledWith('Agent execution failed:', expect.anything())
      expect(callsCarrying(logged.mock.calls, failure)).toEqual([])
    } finally {
      agent.dispose()
    }
  })

  it('leaves the console empty of a start refusal when the composer sends', async () => {
    const calls = intercept(() => refused(withConnection))
    const refusals = listenForRefusals()
    const logged = vi.spyOn(console, 'error')
    const runtimeError = vi.fn()
    const view = renderHook(() => {
      const { agent, session } = useChatSession({ conversationId, serverMessages: [] })
      const runtime = useAgUiRuntime({
        agent,
        adapters: { history: session.history },
        onError: runtimeError,
      })
      useDurableAgUiHistory({ runtime, session, agent, conversationId })
      return { agent, runtime, session }
    })
    try {
      await waitFor(() => expect(view.result.current.session.getSnapshot().snapshot).toBeTruthy())
      const run = vi.spyOn(view.result.current.agent, 'runAgent')
      act(() => {
        const { composer } = view.result.current.runtime.thread
        composer.setText(question)
        composer.send()
      })
      await waitFor(() => expect(runtimeError).toHaveBeenCalledOnce())
      await waitFor(() =>
        expect(view.result.current.runtime.thread.getState().isRunning).toBe(false),
      )

      const refusal: unknown = runtimeError.mock.calls[0][0]
      expect(refusal).toMatchObject({ status: 409, details: withConnection })
      expect(run).toHaveBeenCalledOnce()
      await expect(run.mock.results[0].value).rejects.toBe(refusal)
      expect(refusals.map(({ command }) => command.kind)).toEqual(['send'])
      expect(calls.filter(({ method }) => method === 'POST')).toEqual([
        { method: 'POST', path: `${base}/runs` },
      ])
      expect(logged).not.toHaveBeenCalledWith('Agent execution failed:', expect.anything())
      expect(callsCarrying(logged.mock.calls, refusal)).toEqual([])
    } finally {
      view.unmount()
    }
  })

  it.each([
    { hold: 'a wait', reply: () => waiting() },
    { hold: 'a start refusal', reply: () => refused(withConnection) },
  ])('lets an earlier subscriber stop $hold', async ({ reply }) => {
    intercept(reply)
    const logged = vi.spyOn(console, 'error')
    const stop = { stopPropagation: true } as AgentStateMutation
    const agent = agentWithQuestion()
    try {
      await expect(agent.runAgent({ runId }, { onRunFailed: () => stop })).resolves.toMatchObject({
        newMessages: [],
      })
      expect(logged).not.toHaveBeenCalled()
    } finally {
      agent.dispose()
    }
  })

  it.each([
    { failure: 'a refused command', reply: unavailable },
    { failure: 'a wait for another input', reply: () => waiting('another-input') },
    { failure: 'a start refusal without details.connection', reply: () => refused({ resources }) },
    {
      failure: 'a network error',
      reply: (): Response => {
        throw new TypeError('Failed to fetch')
      },
    },
  ])('still logs $failure', async ({ reply }) => {
    intercept(reply)
    const logged = vi.spyOn(console, 'error')
    const agent = agentWithQuestion()
    try {
      const failure = await agent.runAgent({ runId }).catch((error: unknown) => error)

      expect(failure).toBeInstanceOf(Error)
      expect(isConnectionRequiredFailure(failure)).toBe(false)
      expect(logged).toHaveBeenCalledWith('Agent execution failed:', failure)
    } finally {
      agent.dispose()
    }
  })

  it('still ends a run stopped with a text reason quietly', async () => {
    const calls = intercept(() => waiting())
    const logged = vi.spyOn(console, 'error')
    const onRunFailed = vi.fn()
    const abortController = new AbortController()
    abortController.abort('component unmounted')
    const agent = agentWithQuestion()
    try {
      await expect(
        agent.runAgent({ runId, abortController }, { onRunFailed }),
      ).resolves.toMatchObject({ newMessages: [] })
      expect(onRunFailed).toHaveBeenCalledOnce()
      expect(calls).toEqual([])
      expect(logged).not.toHaveBeenCalled()
    } finally {
      agent.dispose()
    }
  })
})
