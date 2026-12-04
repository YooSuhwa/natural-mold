import { describe, expect, it, vi } from 'vitest'

import { roomAssignment, roomMessage } from '@/lib/ag-ui/room-types'
import type { RoomFollowupAction } from './room-cards-followup'
import { dispatchRoomReply, planRoomReply, roomReplyRouting } from './room-composer-routing'
import type { RoomPostDraft } from './room-composer-types'

function id(serial: number) {
  return `00112233-4455-4677-8899-${String(serial).padStart(12, '0')}`
}

const author = { v: 1, kind: 'agent', id: id(1), displayName: '검토', isSelf: false }
const assignment = roomAssignment.parse({
  id: id(2),
  requestId: id(3),
  messageId: id(4),
  taskId: id(5),
  attemptNo: 2,
  version: 1,
  status: 'completed',
  assignee: author,
  detailAllowed: true,
  canCancel: false,
  canPublish: false,
  canRetry: false,
  canFollowup: true,
})
const other = roomAssignment.parse({
  ...assignment,
  id: id(6),
  taskId: id(7),
  attemptNo: 1,
  status: 'running',
})
const result = roomMessage.parse({
  id: id(8),
  threadId: assignment.messageId,
  assignmentId: assignment.id,
  state: 'posted',
  version: 1,
  createdAt: '2026-12-03T12:00:00Z',
  body: '검토 결과입니다.',
  author,
  mentions: [],
  canEdit: false,
  canDelete: false,
  canHide: false,
})
const draft: RoomPostDraft = {
  clientRequestId: id(9),
  text: '근거도 알려줘',
  audience: 'room',
  replyToMessageId: result.id,
  recipientIds: [],
  fileVersionIds: [],
}
const eligible = roomReplyRouting(result, [assignment])
const followup = planRoomReply(draft, eligible)

describe('routing a reply to a room result', () => {
  it('uses the result’s exact attempt even if another eligible attempt by the same agent is first', () => {
    expect(roomReplyRouting(result, [other, assignment])).toEqual({ kind: 'attempt', assignment })
    expect(followup).toEqual({ kind: 'followup', assignment })
  })

  it.each(['user', 'system', 'anonymous'] as const)(
    'keeps %s authors out of result routing',
    (kind) => {
      const source = roomMessage.parse({
        ...result,
        author: kind === 'user' ? { ...author, kind } : { v: 1, kind, isSelf: false },
      })
      expect(roomReplyRouting(source, [assignment])).toBeUndefined()
    },
  )

  it('cannot act on withdrawn result content', () => {
    const withdrawn = roomMessage.parse({ ...result, state: 'hidden', body: null })
    expect(roomReplyRouting(withdrawn, [assignment])).toBeUndefined()
  })

  it('retains the public reply when an attempt is missing or this viewer lacks its capability', () => {
    const viewer = roomAssignment.parse({ ...assignment, canFollowup: false, canCancel: true })
    expect(roomReplyRouting(result, [other])).toEqual({ kind: 'record' })
    expect(roomReplyRouting(result, [viewer, other])).toEqual({ kind: 'record' })
  })

  it('does not guess a result binding from a single eligible attempt, agent or another thread', () => {
    const unbound = roomMessage.parse({ ...result, assignmentId: null })
    const unrelated = roomAssignment.parse({ ...other, messageId: id(20) })
    expect(roomReplyRouting(unbound, [unrelated, assignment])).toEqual({ kind: 'record' })
  })

  it('requires clarification for two eligible assignments in the same thread without a result binding', () => {
    const unbound = roomMessage.parse({ ...result, assignmentId: null })
    const route = roomReplyRouting(unbound, [assignment, other])
    expect(route).toEqual({ kind: 'ambiguous' })
    expect(planRoomReply(draft, route)).toEqual({ kind: 'clarify', reason: 'ambiguous' })
    expect(planRoomReply({ ...draft, audience: 'humans' }, route)).toEqual({ kind: 'post' })
  })

  it('posts a human-only reply or text after its reply target is explicitly cleared', () => {
    expect(planRoomReply({ ...draft, audience: 'humans' }, eligible)).toEqual({ kind: 'post' })
    expect(planRoomReply({ ...draft, replyToMessageId: null }, eligible)).toEqual({ kind: 'post' })
  })

  const conflicting: Partial<RoomPostDraft>[] = [
    { recipientIds: [{ kind: 'agent', id: author.id }] },
    { recipientIds: [{ kind: 'user', id: id(10) }] },
    {
      recipientIds: [
        { kind: 'agent', id: id(11) },
        { kind: 'agent', id: id(12) },
      ],
    },
    { fileVersionIds: [id(13)] },
    { resultFileFormat: 'markdown' },
  ]
  it.each(conflicting)(
    'requires an explicit choice before dispatching a structured reply %j',
    (fields) => {
      expect(planRoomReply({ ...draft, ...fields }, eligible)).toEqual({
        kind: 'clarify',
        reason: 'conflict',
      })
    },
  )
})

describe('dispatching the selected room reply', () => {
  it('preserves a different viewer’s own explicit assignment and immutable file in a regular reply', async () => {
    const viewer = roomAssignment.parse({ ...assignment, canFollowup: false })
    const theirs: RoomPostDraft = {
      ...draft,
      recipientIds: [{ kind: 'agent', id: id(15) }],
      fileVersionIds: [id(16)],
    }
    const onPost = vi.fn(async () => undefined)
    const onFollowup = vi.fn<RoomFollowupAction>()
    const plan = planRoomReply(theirs, roomReplyRouting(result, [viewer]))
    await expect(dispatchRoomReply(theirs, plan, onPost, onFollowup)).resolves.toBeUndefined()
    expect(onPost).toHaveBeenCalledExactlyOnceWith(theirs)
    expect(onFollowup).not.toHaveBeenCalled()
  })

  it.each(['applied', 'held', 'waiting'] as const)(
    'returns the typed %s disposition for the exact original request',
    async (status) => {
      const onFollowup = vi.fn<RoomFollowupAction>().mockResolvedValue(status)
      const onPost = vi.fn(async () => undefined)
      await expect(dispatchRoomReply(draft, followup, onPost, onFollowup)).resolves.toBe(status)
      expect(onFollowup).toHaveBeenCalledExactlyOnceWith(
        assignment,
        draft.text,
        draft.clientRequestId,
      )
      expect(onPost).not.toHaveBeenCalled()
    },
  )

  it('replays an uncertain operation with its original UUID and attempt after capability changes', async () => {
    const onFollowup = vi
      .fn<RoomFollowupAction>()
      .mockRejectedValueOnce(new Error('EOF'))
      .mockResolvedValueOnce('applied')
    const onPost = vi.fn(async () => undefined)
    await expect(dispatchRoomReply(draft, followup, onPost, onFollowup)).rejects.toThrow('EOF')
    const current = roomReplyRouting(result, [{ ...assignment, canFollowup: false }, other])
    expect(planRoomReply(draft, current)).toEqual({ kind: 'post' })
    await expect(dispatchRoomReply(draft, followup, onPost, onFollowup)).resolves.toBe('applied')
    expect(onFollowup.mock.calls).toEqual([
      [assignment, draft.text, draft.clientRequestId],
      [assignment, draft.text, draft.clientRequestId],
    ])
    expect(onPost).not.toHaveBeenCalled()
  })

  it('cannot turn an unavailable followup handler or an unresolved choice into a regular post', async () => {
    const onPost = vi.fn(async () => undefined)
    const onFollowup = vi.fn<RoomFollowupAction>()
    await expect(dispatchRoomReply(draft, followup, onPost)).rejects.toThrow()
    await expect(
      dispatchRoomReply(draft, { kind: 'clarify', reason: 'conflict' }, onPost, onFollowup),
    ).rejects.toThrow()
    expect(onPost).not.toHaveBeenCalled()
    expect(onFollowup).not.toHaveBeenCalled()
  })
})
