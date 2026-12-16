import { describe, expect, it } from 'vitest'

import { roomItem } from '@/lib/ag-ui/room-types'

const token = 'ab'.repeat(32)
const stored = {
  id: crypto.randomUUID(),
  kind: 'wait',
  status: 'pending',
  assignmentId: crypto.randomUUID(),
  version: 1,
  waitReason: 'connection',
  answer: {
    kind: 'connection',
    attempt: 1,
    actions: ['retry', 'skip', 'cancel'],
    answerToken: token,
  },
}
const connection = {
  version: 1,
  reason: 'expired',
  phase: 'in_run',
  required: true,
  resource: { type: 'tool', id: crypto.randomUUID(), name: 'naver_search_news' },
  tool_names: ['naver_search_news'],
  fixable_by: 'me',
  connect: {
    kind: 'api_key',
    credential_id: null,
    definition_key: null,
    scope: null,
    owner_notified: false,
    owner_has_credential: false,
  },
}

describe('Room connection wait (stage 5)', () => {
  it('reads a stored wait without the connection field as before', () => {
    const parsed = roomItem.parse(stored)
    expect(parsed.answer).toEqual(stored.answer)
  })

  it('reads the connection field next to the fields the wait always had', () => {
    const parsed = roomItem.parse({ ...stored, answer: { ...stored.answer, connection } })
    expect(parsed.answer).toEqual({ ...stored.answer, connection })
  })

  it('still rejects an answer that drops one of its old fields', () => {
    const withoutAttempt = {
      kind: 'connection',
      actions: ['retry'],
      answerToken: token,
      connection,
    }
    expect(roomItem.safeParse({ ...stored, answer: withoutAttempt }).success).toBe(false)
  })
})
