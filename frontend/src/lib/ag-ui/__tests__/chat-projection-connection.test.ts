import { describe, expect, it } from 'vitest'

import { wireRequirement } from '@/lib/chat/__tests__/connection-requirement-fixtures'

import { parseWireChatSnapshot } from '../chat-history-types'
import { buildAgUiChatRepository } from '../chat-projection'

const threadId = '9a28c114-5ba9-4208-b511-a191e59ee1f4'
const physical = '3d32c52f-8020-4e32-a0ba-dd86e469a46a'

function repository(fields: Record<string, unknown> = {}) {
  const snapshot = parseWireChatSnapshot(
    {
      threadId,
      protocolVersion: '1.0',
      projectionVersion: '1',
      checkpointId: null,
      activeTipMessageId: null,
      activeRunId: null,
      physicalRunId: null,
      interruptRunId: null,
      physicalInterruptRunId: null,
      cursor: null,
      messages: [],
      messageLinks: [],
      interrupts: [],
      subagents: [],
      ...fields,
    },
    threadId,
  )
  return buildAgUiChatRepository(snapshot, [])
}

const failure = {
  failedPhysicalRunId: physical,
  latestPhysicalRunId: physical,
  runStatus: 'failed',
  errorCode: 'run_failed',
}

const skipped = [
  wireRequirement({ required: false, phase: 'admission' }, {}, { id: 'srv-b', name: 'Notion' }),
  wireRequirement(
    { required: false, reason: 'transient' },
    { kind: 'none' },
    { id: 'srv-a', name: 'Asana' },
  ),
]

function answered(links: Record<string, unknown> = {}) {
  const messages = [
    { id: 'q', role: 'user', content: '이번 주 일정 정리해 줘' },
    { id: 'a', role: 'assistant', content: '정리했어요.' },
  ]
  return {
    messages,
    messageLinks: [
      { messageId: 'q', uiMessageId: 'q-ui', physicalRunId: physical, checkpointId: 'c1' },
      {
        messageId: 'a',
        uiMessageId: 'a-ui',
        physicalRunId: physical,
        checkpointId: 'c1',
        parentMessageId: 'q',
        ...links,
      },
    ],
    checkpointId: 'c1',
    activeTipMessageId: 'a',
  }
}

describe('connection fields on restored history (1-A26)', () => {
  it('puts the snapshot connection on the failed bubble, keyed off the field', () => {
    const requirement = wireRequirement(
      { reason: 'expired' },
      { kind: 'oauth', credential_id: 'c' },
    )
    const { messages, headId } = repository({
      ...failure,
      connection: { requirements: [requirement] },
    })
    const [notice] = messages
    expect(notice.message.id).toBe(`moldy-failed-${physical}`)
    expect(headId).toBe(notice.message.id)
    const custom = notice.message.metadata.custom
    expect(custom.terminalNotice).toBe('failed')
    expect(custom.connection).toEqual([
      expect.objectContaining({
        reason: 'expired',
        resource: { type: 'mcp_server', id: 'srv-1', name: 'Confluence' },
        connect: expect.objectContaining({ kind: 'oauth', credential_id: 'c' }),
      }),
    ])
  })

  it('keeps the plain failed bubble when there is no connection field (1-A18)', () => {
    for (const extra of [{}, { connection: { requirements: [] } }, { connection: 'broken' }]) {
      const [notice] = repository({ ...failure, ...extra }).messages
      expect(notice.message.metadata.custom.terminalNotice).toBe('failed')
      expect(notice.message.metadata.custom).not.toHaveProperty('connection')
    }
  })

  it('puts skipped items on the answer they belong to, and nowhere else', () => {
    const { messages } = repository(answered({ connectionSkipped: skipped }))
    const byId = new Map(messages.map(({ message }) => [message.id, message.metadata.custom]))
    expect(byId.get('a')?.connectionSkipped).toHaveLength(2)
    expect(byId.get('a')?.connectionSkipped).toEqual([
      expect.objectContaining({
        required: false,
        resource: expect.objectContaining({ name: 'Notion' }),
      }),
      expect.objectContaining({
        reason: 'transient',
        resource: expect.objectContaining({ name: 'Asana' }),
      }),
    ])
    expect(byId.get('q')).not.toHaveProperty('connectionSkipped')
  })

  it('adds no skipped items when the link has none or a malformed list', () => {
    for (const links of [{}, { connectionSkipped: [] }, { connectionSkipped: 'broken' }]) {
      const answer = repository(answered(links)).messages.find(({ message }) => message.id === 'a')
      expect(answer?.message.metadata.custom).not.toHaveProperty('connectionSkipped')
    }
  })
})

describe('historical search recovery', () => {
  it('keeps an unconfirmed effect on the linked answer after the latest run changes', () => {
    const { messages } = repository({
      ...answered({ unconfirmedEffect: true }),
      latestPhysicalRunId: 'later',
      runStatus: 'completed',
    })
    expect(messages).toHaveLength(2)
    expect(messages[0].message.metadata.custom).not.toHaveProperty('unconfirmedEffect')
    expect(messages[1].message.metadata.custom.unconfirmedEffect).toBe(true)
  })

  it.each([{}, { unconfirmedEffect: 'true' }, { physicalRunId: null, unconfirmedEffect: true }])(
    'ignores absent, malformed or unbound markers %o',
    (link) => {
      const { messages } = repository(answered(link))
      expect(messages[1].message.metadata.custom).not.toHaveProperty('unconfirmedEffect')
    },
  )
})
