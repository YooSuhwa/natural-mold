import type { AssistantMessage } from '@ag-ui/core'
import { describe, expect, it } from 'vitest'
import { approvalDecisionsForMessage, indexApprovalDecisions } from '../approval-decisions'
import {
  parseWireChatSnapshot,
  type AgUiApprovalDecision,
  type AgUiMessageLink,
} from '../chat-history-types'
import { buildAgUiChatRepository } from '../chat-projection'

const receipt: AgUiApprovalDecision = {
  messageId: 'source-message',
  toolCallId: 'tool',
  physicalRunId: 'original-run',
  actionIndex: 1,
  interruptId: 'interrupt',
  decision: 'edit',
}
const link: AgUiMessageLink = {
  messageId: receipt.messageId,
  physicalRunId: receipt.physicalRunId,
  runId: 'public-run',
  uiMessageId: null,
  checkpointId: 'checkpoint',
  parentMessageId: null,
  parentCheckpointId: null,
}
const call = { id: 'tool', type: 'function' as const, function: { name: 'demo', arguments: '{}' } }
const message: AssistantMessage = { id: receipt.messageId, role: 'assistant', toolCalls: [call] }

describe('resumed skill outcomes', () => {
  const threadId = 'bbc2259c-ddac-49de-a11d-303b1980ff52'
  const run = 'becff067-7fdb-4dce-9199-fc1cfd2f11b8'

  function restore(
    outcome: unknown,
    changes: Record<string, unknown> = {},
    tool = 'execute_in_skill',
    selected = true,
  ) {
    const snapshot = parseWireChatSnapshot(
      {
        threadId,
        protocolVersion: '1.0',
        projectionVersion: '1',
        checkpointId: 'chosen',
        activeTipMessageId: selected ? message.id : 'before',
        activeRunId: null,
        physicalRunId: null,
        interruptRunId: null,
        physicalInterruptRunId: null,
        cursor: null,
        messages: [
          { id: 'before', role: 'user', content: 'help' },
          { ...message, toolCalls: [{ ...call, function: { name: tool, arguments: '' } }] },
        ],
        messageLinks: [
          { messageId: 'before', parentMessageId: null, physicalRunId: run },
          { ...link, parentMessageId: 'before', physicalRunId: run },
        ],
        approvalDecisions: [
          {
            ...receipt,
            physicalRunId: run,
            decision: 'approve',
            skillOutcome: outcome,
            ...changes,
          },
        ],
        interrupts: [],
        subagents: [],
      },
      threadId,
    )
    const row = buildAgUiChatRepository(snapshot, []).messages.find(
      ({ message: m }) => m.id === message.id,
    )
    const part = row?.message.content[0]
    if (part?.type !== 'tool-call') throw new Error('expected a restored invocation')
    expect(part.result).toBeUndefined()
    return part.providerMetadata?.moldy?.approvedSkillOutcome
  }

  it.each(['completed', 'failed'])(
    'restores the confirmed %s state without synthesizing content',
    (outcome) => {
      expect(restore(outcome)).toBe(outcome)
    },
  )
  it('does not treat an approval or a result from a different issuer as a receipt', () => {
    expect(restore(undefined)).toBeUndefined()
    expect(restore('untrusted')).toBeUndefined()
    expect(restore('completed', { decision: 'reject' })).toBeUndefined()
    expect(restore('completed', { physicalRunId: threadId })).toBeUndefined()
    expect(restore('completed', { toolCallId: 'other' })).toBeUndefined()
    expect(restore('completed', {}, 'other')).toBeUndefined()
    expect(restore('completed', {}, 'execute_in_skill', false)).toBeUndefined()
  })
})

describe('historical approval receipts', () => {
  it('marks only the unique issued call under the same original physical run and lane', () => {
    const index = indexApprovalDecisions([receipt])
    expect(approvalDecisionsForMessage(message, link, index)?.decisions.get(call.id)).toBe('edit')
    expect(
      approvalDecisionsForMessage({ ...message, id: 'different-issuer' }, link, index),
    ).toBeUndefined()
    expect(
      approvalDecisionsForMessage({ ...message, subagentRunId: 'hidden' }, link, index),
    ).toBeUndefined()
    expect(
      approvalDecisionsForMessage(message, { ...link, physicalRunId: 'resumed-run' }, index),
    ).toBeUndefined()
    expect(approvalDecisionsForMessage({ ...message, toolCalls: [] }, link, index)).toBeUndefined()
    expect(
      approvalDecisionsForMessage({ ...message, toolCalls: [call, call] }, link, index),
    ).toBeUndefined()
  })
  it('withholds a decision when one action claims two owners or two decisions claim one tool', () => {
    const repeatedAction = indexApprovalDecisions([
      receipt,
      { ...receipt, messageId: 'sibling', decision: 'reject' },
    ])
    expect(approvalDecisionsForMessage(message, link, repeatedAction)).toBeUndefined()
    const repeatedTool = indexApprovalDecisions([
      receipt,
      { ...receipt, actionIndex: 2, decision: 'reject' },
    ])
    expect(approvalDecisionsForMessage(message, link, repeatedTool)).toBeUndefined()
  })
})
