import type { RunAgentInput } from '@ag-ui/core'
import { describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/lib/api/errors'

import {
  announceConnectionRequired,
  connectionCommandOf,
  connectionRequiredQueueError,
  isConnectionRequiredFailure,
  onConnectionRequired,
} from '../connection-required-signal'
import { connectionRequirement, wireRequirement } from './connection-requirement-fixtures'

const threadId = 'thread-1'
const attachment = '9b2f2b0e-9f0e-4b38-8f6e-6a0b3f2f0c11'

function run(overrides: Partial<RunAgentInput>): RunAgentInput {
  return {
    threadId,
    runId: 'run-1',
    messages: [],
    state: {},
    tools: [],
    context: [],
    forwardedProps: {},
    ...overrides,
  }
}

describe('connection-required signal', () => {
  it('reaches every listener until it unsubscribes, and never fires without requirements', () => {
    const listener = vi.fn()
    const off = onConnectionRequired(listener)
    const signal = {
      conversationId: threadId,
      requirements: [connectionRequirement()],
      command: { kind: 'retry' as const, retryInputId: 'input-1' },
      status: 409,
      code: 'credential_binding_required',
    }
    announceConnectionRequired(signal)
    announceConnectionRequired({ ...signal, requirements: [] })
    off()
    announceConnectionRequired(signal)
    expect(listener).toHaveBeenCalledOnce()
    expect(listener).toHaveBeenCalledWith(signal)
  })

  it('tells connection refusals apart from other failures', () => {
    const details = { connection: { requirements: [wireRequirement()] } }
    expect(isConnectionRequiredFailure(new ApiError(409, 'x', 'm', details))).toBe(true)
    expect(isConnectionRequiredFailure(connectionRequiredQueueError())).toBe(true)
    // An old server, or the card flag off (1-A18): the code alone never makes a card.
    expect(
      isConnectionRequiredFailure(new ApiError(409, 'credential_binding_required', 'm', {})),
    ).toBe(false)
    expect(isConnectionRequiredFailure(new Error('The chat input has not been confirmed.'))).toBe(
      false,
    )
  })
})

describe('connectionCommandOf', () => {
  it('reads a composer send: text, attachment ids and resource context', () => {
    const resource = { kind: 'file', id: 'file-1', label: 'notes.md' }
    const command = run({
      messages: [
        {
          id: 'm-1',
          role: 'user',
          content: [
            { type: 'text', text: '회의록 요약해 줘' },
            {
              type: 'document',
              source: { type: 'file', value: attachment, provider: 'moldy' },
            },
          ],
        },
      ],
      forwardedProps: {
        moldy: { attachmentIds: [attachment], resourceContext: { resources: [resource] } },
      },
    })
    expect(connectionCommandOf(command, command, true)).toEqual({
      kind: 'send',
      activate: true,
      text: '회의록 요약해 줘',
      attachmentIds: [attachment],
      resourceContext: [resource],
    })
  })

  it('keeps the strategy of a queue command', () => {
    const command = run({
      messages: [{ id: 'm-1', role: 'user', content: '다음에 보내 줘' }],
      forwardedProps: { moldy: { strategy: 'interrupt' } },
    })
    expect(connectionCommandOf(command, command, false)).toEqual({
      kind: 'send',
      activate: false,
      text: '다음에 보내 줘',
      attachmentIds: [],
      resourceContext: [],
      strategy: 'interrupt',
    })
  })

  it('keeps the same moldy options and the parent of an edit and a regeneration (1-A14)', () => {
    const moldy = { operation: 'edit', checkpointId: 'cp-parent', expectedHead: 'cp-head' }
    const runConfig = { moldy, resource_context: [] }
    const transcript = [
      { id: 'u-0', role: 'user' as const, content: '첫 질문' },
      { id: 'a-0', role: 'assistant' as const, content: '첫 답' },
      {
        id: 'u-1',
        role: 'user' as const,
        content: [
          { type: 'text' as const, text: '고친 질문' },
          {
            type: 'image' as const,
            source: { type: 'file' as const, value: attachment, mimeType: 'image/png' },
          },
        ],
      },
    ]
    const edit = connectionCommandOf(
      run({ messages: transcript, forwardedProps: { runConfig } }),
      run({ messages: [transcript[2]], forwardedProps: { moldy } }),
      true,
    )
    expect(edit).toEqual({
      kind: 'edit',
      moldy,
      runConfig,
      messageId: 'u-1',
      parentId: 'a-0',
      text: '고친 질문',
      files: [{ id: attachment, type: 'image', mimeType: 'image/png' }],
    })

    const regenerate = { operation: 'regenerate', checkpointId: 'cp-a', expectedHead: 'cp-b' }
    expect(
      connectionCommandOf(
        run({
          messages: transcript.slice(0, 1),
          forwardedProps: { runConfig: { moldy: regenerate } },
        }),
        run({ forwardedProps: { moldy: regenerate } }),
        true,
      ),
    ).toEqual({
      kind: 'regenerate',
      moldy: regenerate,
      runConfig: { moldy: regenerate },
      parentId: 'u-0',
    })
  })

  it('takes the parent of an edit from the last user or assistant record (start-edit-parent-wire-record)', () => {
    const moldy = { operation: 'edit', checkpointId: 'cp-parent', expectedHead: 'cp-head' }
    const transcript = [
      { id: 'u-0', role: 'user' as const, content: '첫 질문' },
      {
        id: 'a-0',
        role: 'assistant' as const,
        content: '',
        toolCalls: [
          {
            id: 'call-1',
            type: 'function' as const,
            function: { name: 'search', arguments: '{}' },
          },
        ],
      },
      { id: 'call-1:tool', role: 'tool' as const, content: 'ok', toolCallId: 'call-1' },
      { id: 'a-0:reasoning-0', role: 'reasoning' as const, content: '' },
      { id: 'u-1', role: 'user' as const, content: '고친 질문' },
    ]
    const edit = connectionCommandOf(
      run({ messages: transcript }),
      run({ messages: [transcript[4]], forwardedProps: { moldy } }),
      true,
    )
    expect(edit).toMatchObject({ kind: 'edit', messageId: 'u-1', parentId: 'a-0' })
  })

  it('reads a failed-input retry and ignores resume submissions', () => {
    const retry = run({ forwardedProps: { moldy: { operation: 'retry', retryInputId: 'in-1' } } })
    expect(connectionCommandOf(retry, retry, false)).toEqual({
      kind: 'retry',
      retryInputId: 'in-1',
    })
    const resume = run({ resume: [{ interruptId: 'i-1', status: 'resolved', payload: {} }] })
    expect(connectionCommandOf(resume, resume, true)).toBeNull()
  })
})
