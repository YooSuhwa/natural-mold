import type { Interrupt } from '@ag-ui/core'
import {
  fromThreadMessageLike,
  type ThreadAssistantMessage,
  type ThreadMessage,
} from '@assistant-ui/react'
import { describe, expect, it } from 'vitest'
import { restoreAgUiInterrupts } from '../chat-history-interrupts'

const complete = { type: 'complete', reason: 'stop' } as const

function assistant(id: string): ThreadAssistantMessage {
  return {
    role: 'assistant',
    id,
    createdAt: new Date(0),
    content: [],
    status: complete,
    metadata: {
      custom: {},
      unstable_state: null,
      unstable_data: [],
      unstable_annotations: [],
      steps: [],
    },
  }
}

function ask(id: string, question: string, subagentRunId?: string): Interrupt {
  return {
    id,
    subagentRunId,
    reason: 'moldy.ask_user',
    metadata: { moldy: { type: 'ask_user', question, options: ['yes', 'no'] } },
  }
}

const rootContext = { runId: 'run', headId: 'head', children: [] }

describe('restoring pending AG-UI interrupts', () => {
  it('adds a stable approval head to the active user turn and leaves earlier branches untouched', () => {
    const user = fromThreadMessageLike(
      { id: 'head', role: 'user', content: 'Ask' },
      'head',
      complete,
    )
    const past = assistant('same-role-other-branch')
    const source = [past, user]
    const interrupted = [ask('current', 'Choose a tool')]
    const result = restoreAgUiInterrupts(source, interrupted, rootContext)
    expect(result.slice(0, 2)).toEqual(source)
    expect(result[2]).toMatchObject({
      role: 'assistant',
      status: { type: 'requires-action', reason: 'interrupt' },
      metadata: { custom: { moldyInterruptParentId: 'head', agui: { interrupts: interrupted } } },
      content: [
        { type: 'tool-call', toolName: 'ask_user', args: { hitl_interrupt_id: 'current' } },
      ],
    })
    expect(restoreAgUiInterrupts(source, interrupted, rootContext)[2].id).toBe(result[2].id)
    expect(restoreAgUiInterrupts(source, interrupted, { ...rootContext, headId: 'gone' })).toEqual(
      source,
    )
  })

  it('uses a named call once, preserves the SDK interrupt set, and displays a workflow wait without an action', () => {
    const head = {
      ...assistant('head'),
      content: [
        {
          type: 'tool-call' as const,
          toolName: 'send',
          toolCallId: 'unrelated',
          args: {},
          argsText: '{}',
        },
        {
          type: 'tool-call' as const,
          toolName: 'send',
          toolCallId: 'approved',
          args: {},
          argsText: '{}',
        },
      ],
    }
    const interrupts = [
      {
        id: 'approval',
        reason: 'moldy.tool_approval',
        toolCallId: 'approved',
        metadata: {
          moldy: {
            action_requests: [{ name: 'send', args: { recipients: ['recipient'] } }],
            review_configs: [{ action_name: 'send', allowed_decisions: ['approve', 'reject'] }],
          },
        },
      },
      { id: 'wait', reason: 'moldy.workflow_wait', message: 'Workflow pending.' },
    ]
    const restored = restoreAgUiInterrupts([head], interrupts, rootContext)
    expect(restored[0]).toMatchObject({
      metadata: { custom: { agui: { interrupts } } },
      content: [
        head.content[0],
        {
          toolCallId: 'approval:0',
          toolName: 'request_approval',
          args: {
            approval_id: 'approved',
            hitl_interrupt_id: 'approval',
            hitl_action_index: 0,
            tool_args: { recipients: ['recipient'] },
          },
        },
        { type: 'text', text: 'Workflow pending.' },
      ],
    })
  })

  it('replaces only an unambiguous unresolved action when the checkpoint omits the tool call ID', () => {
    const raw = {
      type: 'tool-call' as const,
      toolName: 'search',
      toolCallId: 'candidate',
      args: { text: 'x', limit: 3 },
      argsText: '{"text":"x","limit":3}',
    }
    const approval: Interrupt = {
      id: 'approval',
      reason: 'moldy.tool_approval',
      metadata: {
        moldy: {
          action_requests: [{ name: 'search', args: { limit: 3, text: 'x' } }],
          review_configs: [{ action_name: 'search', allowed_decisions: ['approve'] }],
        },
      },
    }
    const head = assistant('head')
    const completed = { ...raw, toolCallId: 'old', result: 'completed' }
    const matched = restoreAgUiInterrupts(
      [{ ...head, content: [completed, raw] }],
      [approval],
      rootContext,
    )
    expect(matched[0]).toMatchObject({
      content: [
        completed,
        {
          toolName: 'request_approval',
          toolCallId: 'approval:0',
          args: { approval_id: 'candidate', hitl_interrupt_id: 'approval' },
        },
      ],
    })
    expect(restoreAgUiInterrupts(matched, [approval], rootContext)).toEqual(matched)
    expect(restoreAgUiInterrupts([head], [], rootContext)).toEqual([head])
    const duplicate = { ...raw, toolCallId: 'second' }
    const ambiguous = restoreAgUiInterrupts(
      [{ ...head, content: [raw, duplicate] }],
      [approval],
      rootContext,
    )
    expect(ambiguous[0]).toMatchObject({
      content: [
        raw,
        duplicate,
        {
          toolName: 'request_approval',
          toolCallId: 'approval:0',
        },
      ],
    })
  })

  it('binds the current builder approval while keeping the real recommendation card', () => {
    const first = {
      type: 'tool-call' as const,
      toolCallId: 'tools',
      toolName: 'recommendation_approval',
      args: { phase: 3, items: [{ name: 'search' }] },
      argsText: '{}',
    }
    const current = {
      ...first,
      toolCallId: 'middlewares',
      args: { phase: 4, items: [{ name: 'guardrails' }] },
    }
    const pending: Interrupt = {
      id: 'current-review',
      reason: 'moldy.tool_approval',
      metadata: {
        moldy: {
          action_requests: [{ name: 'builder_review', args: { phase: 4 } }],
          review_configs: [
            { action_name: 'builder_review', allowed_decisions: ['approve', 'reject'] },
          ],
        },
      },
    }
    const [message] = restoreAgUiInterrupts(
      [{ ...assistant('head'), content: [first, current] }],
      [pending],
      rootContext,
    )
    expect(message).toMatchObject({
      content: [
        first,
        {
          toolCallId: current.toolCallId,
          toolName: current.toolName,
          args: {
            ...current.args,
            hitl_interrupt_id: pending.id,
            hitl_action_index: 0,
          },
        },
      ],
    })
  })

  it.each(['image_choice', 'image_approval'])(
    'restores the pending %s response slot',
    (toolName) => {
      const card = {
        type: 'tool-call' as const,
        toolCallId: 'legacy-card',
        toolName,
        args: { phase: 6 },
        argsText: '{"phase":6}',
      }
      const pending: Interrupt = {
        id: 'legacy-review',
        reason: 'moldy.tool_approval',
        metadata: {
          moldy: {
            action_requests: [{ name: toolName, args: { phase: 6 } }],
            review_configs: [{ action_name: toolName, allowed_decisions: ['respond'] }],
          },
        },
      }
      const [message] = restoreAgUiInterrupts(
        [{ ...assistant('head'), content: [card] }],
        [pending],
        rootContext,
      )
      expect(message.content).toMatchObject([
        {
          toolName,
          toolCallId: card.toolCallId,
          args: { phase: 6, hitl_interrupt_id: pending.id, hitl_action_index: 0 },
        },
      ])
    },
  )

  it('moves a pending avatar card to the revision and look of the current interrupt', () => {
    const proposed = { tint: '#5b8def', shape: 'normal', top: 'none', head: 'beret' }
    const edited = { ...proposed, head: 'none' }
    const card = {
      type: 'tool-call' as const,
      toolCallId: 'avatar',
      toolName: 'avatar_proposal',
      args: {
        phase: 6,
        session_id: 'session',
        card_id: 'card-a',
        proposal_revision: 1,
        appearance: proposed,
        reason: 'Why',
      },
      argsText: '{}',
    }
    const pending: Interrupt = {
      id: 'avatar-review',
      reason: 'moldy.tool_approval',
      metadata: {
        moldy: {
          action_requests: [
            {
              name: 'avatar_proposal',
              args: { phase: 6, card_id: 'card-a', proposal_revision: 2, appearance: edited },
            },
          ],
          review_configs: [{ action_name: 'avatar_proposal', allowed_decisions: ['respond'] }],
        },
      },
    }
    const [message] = restoreAgUiInterrupts(
      [{ ...assistant('head'), content: [card] }],
      [pending],
      rootContext,
    )
    expect(message.content).toHaveLength(1)
    expect(message.content[0]).toMatchObject({
      toolCallId: 'avatar',
      toolName: 'avatar_proposal',
      args: {
        session_id: 'session',
        card_id: 'card-a',
        proposal_revision: 2,
        appearance: edited,
        reason: 'Why',
        hitl_interrupt_id: 'avatar-review',
        hitl_action_index: 0,
      },
    })
    expect((message.content[0] as { args: Record<string, unknown> }).args).not.toHaveProperty(
      'tool_args',
    )
  })

  it('shows a read-only batch as notices across root and child while retaining both SDK IDs', () => {
    const rawForm = {
      type: 'tool-call' as const,
      toolName: 'ask_user',
      toolCallId: 'native',
      args: { question: 'Choose' },
      argsText: '{"question":"Choose"}',
    }
    const child = { ...assistant('child'), content: [rawForm] }
    const task = {
      type: 'tool-call' as const,
      toolName: 'task',
      toolCallId: 'spawn',
      args: {},
      argsText: '{}',
      messages: [child],
    }
    const history = [{ ...assistant('head'), content: [rawForm, task] }]
    const interrupts: Interrupt[] = [
      { ...ask('ask', 'Choose'), message: 'Root question' },
      {
        id: 'old',
        subagentRunId: 'child',
        reason: 'moldy.ask_user',
        message: 'Historical child question',
        metadata: { moldy: { actionable: false } },
      },
    ]
    const restored = restoreAgUiInterrupts(history, interrupts, {
      ...rootContext,
      children: [
        {
          subagentRunId: 'child',
          parentToolCallId: 'spawn',
          parentMessageId: 'head',
          name: 'researcher',
          status: 'interrupted',
          interruptIds: ['old'],
        },
      ],
    })
    expect(restored[0]).toMatchObject({
      metadata: { custom: { agui: { interrupts } } },
      content: [
        {
          toolCallId: 'spawn',
          messages: [
            {
              id: 'child',
              content: [{ type: 'text', text: 'Historical child question' }],
              metadata: { custom: { agui: { interrupts: [interrupts[1]] } } },
            },
          ],
        },
        { type: 'text', text: 'Root question' },
      ],
    })
  })

  it('attaches current cards only to the verified nested execution', () => {
    const call = (owner: string) => ({
      type: 'tool-call' as const,
      toolName: 'task',
      toolCallId: 'spawn',
      args: {},
      argsText: '{}',
      messages: [assistant(owner)],
    })
    const source: ThreadMessage[] = [
      { ...assistant('previous'), content: [call('child')] },
      { ...assistant('head'), content: [call('child'), call('sibling')] },
    ]
    const interrupt = ask('pick', 'Choose', 'child')
    const restored = restoreAgUiInterrupts(source, [interrupt], {
      ...rootContext,
      children: [
        {
          subagentRunId: 'child',
          parentToolCallId: 'spawn',
          parentMessageId: 'head',
          name: 'researcher',
          status: 'interrupted',
          interruptIds: ['pick'],
        },
      ],
    })
    expect(restored[0]).toEqual(source[0])
    expect(restored[1]).toMatchObject({
      metadata: { custom: { agui: { interrupts: [interrupt] } } },
      content: [
        {
          toolCallId: 'spawn',
          messages: [
            {
              id: 'child',
              content: [{ toolName: 'ask_user', args: { hitl_interrupt_id: 'pick' } }],
            },
          ],
        },
        { toolCallId: 'spawn', messages: [{ id: 'sibling', content: [] }] },
      ],
    })
  })
})
