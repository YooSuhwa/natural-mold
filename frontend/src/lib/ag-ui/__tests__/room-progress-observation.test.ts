import { runHttpRequest, transformHttpEventStream, verifyEvents } from '@ag-ui/client'
import { lastValueFrom, tap } from 'rxjs'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { observeRoom } from '../room-client'
import { readRoomPage, RoomObservation } from '../room-observation'
import { RoomTimelineStore } from '../room-store'
import type { RoomTimelineAssignment, RoomTimelineProgress } from '../room-types'

const roomId = 'e4b1ff5f-38f7-4416-bc81-b534b532a971'
const assignmentId = '0009660c-5ce0-40c5-af5b-4813b381c6db'
const progressId = '987de9c7-5a01-4f20-a79d-b6e86716a7ed'
const nextId = '6e6bea7c-1a0e-4108-96a3-1f91f97082b2'
const messageId = '88924797-d615-490b-89f0-95e252146bd7'
const agent = {
  v: 1 as const,
  kind: 'agent' as const,
  id: crypto.randomUUID(),
  displayName: '담당자',
  isSelf: false,
}
const scope = { roomId, assignmentId, version: 1 }
const opened = () => ({
  type: 'RUN_STARTED',
  threadId: roomId,
  runId: `mroom1:subscribe:${crypto.randomUUID()}`,
})

function assignment(
  status: RoomTimelineAssignment['status'] = 'running',
  version = 1,
): RoomTimelineAssignment {
  return {
    id: assignmentId,
    requestId: messageId,
    messageId,
    taskId: nextId,
    attemptNo: 1,
    version,
    status,
    waitReason: null,
    assignee: agent,
    detailAllowed: true,
    canCancel: false,
    canPublish: false,
    canRetry: false,
    canFollowup: false,
  }
}

function prefix(version: number, text: string, id = progressId): RoomTimelineProgress {
  return { v: 1, id, assignmentId, version, text }
}

function page(progress: readonly RoomTimelineProgress[] = []) {
  return {
    ...scope,
    messages: [],
    assignments: [assignment()],
    items: [],
    participants: [],
    cursor: 'snapshot',
    nextCursor: null,
    progress,
  }
}

function restore(progress: readonly RoomTimelineProgress[] = []) {
  const store = new RoomTimelineStore(roomId, assignmentId)
  store.replace(readRoomPage(store, page(progress)))
  return store
}

function progressFrame(content: RoomTimelineProgress, wireId = content.id) {
  return {
    type: 'ACTIVITY_SNAPSHOT',
    activityType: 'moldy.room.progress',
    messageId: wireId,
    content,
  }
}

function assignmentFrame(status: RoomTimelineAssignment['status'], version: number) {
  return {
    type: 'ACTIVITY_SNAPSHOT',
    activityType: 'moldy.room.assignment',
    messageId: assignmentId,
    content: assignment(status, version),
  }
}

function commit(cursor: string) {
  return { type: 'CUSTOM', name: 'moldy.room.cursor', value: { ...scope, cursor } }
}

function stream(frames: object[]) {
  return new Response(
    [opened(), ...frames].map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''),
    {
      headers: { 'content-type': 'text/event-stream' },
    },
  )
}

async function observe(store: RoomTimelineStore, ...frames: object[]) {
  const receiver = new RoomObservation(store)
  await lastValueFrom(
    transformHttpEventStream(runHttpRequest(async () => stream(frames))).pipe(
      verifyEvents(),
      tap((event) => receiver.accept(event)),
    ),
  )
}

afterEach(() => vi.unstubAllGlobals())

describe('private room progress observation', () => {
  it('rehydrates a prefix and publishes only committed cumulative snapshots, including after a partial EOF', async () => {
    const first = prefix(1, '진행')
    const latest = prefix(3, '진행 중인 본문')
    const store = restore([first])
    await observe(store, progressFrame(latest))
    expect(store.getSnapshot()).toMatchObject({ cursor: 'snapshot', progress: [first] })
    await observe(store, progressFrame(latest), commit('published'))
    expect(store.getSnapshot().progress).toEqual([latest])
    await observe(
      store,
      progressFrame(prefix(2, '진행 중')),
      commit('older'),
      progressFrame(latest),
      commit('duplicate'),
    )
    expect(store.getSnapshot()).toMatchObject({ cursor: 'duplicate', progress: [latest] })
    expect(store.getSnapshot().messages).toEqual([])
  })

  it('clears an ambiguous same-version value and fetches a new snapshot without resuming its cursor', async () => {
    const first = prefix(1, '허용된 접두사')
    const bad = prefix(1, '다른 본문')
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(Response.json(page([first])))
      .mockResolvedValueOnce(stream([progressFrame(bad), commit('conflict')]))
      .mockResolvedValueOnce(new Response(null, { status: 404 }))
    vi.stubGlobal('fetch', fetch)
    const store = new RoomTimelineStore(roomId, assignmentId)
    await observeRoom(store, new AbortController().signal)
    const detail = `/api/rooms/${roomId}/assignments/${assignmentId}`
    expect(fetch.mock.calls.map(([url]) => new URL(url).pathname)).toEqual([
      `${detail}/snapshot`,
      `${detail}/ag-ui`,
      `${detail}/snapshot`,
    ])
    expect(store.getSnapshot()).toMatchObject({ status: 'denied', progress: [], cursor: null })
  })

  it('rejects private content on the room summary, foreign assignments and mismatched public identifiers', async () => {
    const privatePrefix = prefix(1, '허용된 진행 내용')
    const summary = new RoomTimelineStore(roomId)
    expect(() => readRoomPage(summary, { ...page([privatePrefix]), assignmentId: null })).toThrow()
    await expect(observe(summary, progressFrame(privatePrefix))).rejects.toThrow()
    const store = restore()
    const otherAssignment = { ...privatePrefix, assignmentId: nextId }
    expect(() => readRoomPage(store, page([otherAssignment]))).toThrow()
    await expect(observe(store, progressFrame(otherAssignment))).rejects.toThrow()
    await expect(observe(store, progressFrame(privatePrefix, nextId))).rejects.toThrow()
    await expect(
      observe(store, progressFrame({ ...privatePrefix, id: assignmentId })),
    ).rejects.toThrow()
    const hiddenIdentifier = { ...privatePrefix, runId: crypto.randomUUID() }
    expect(() => readRoomPage(store, page([hiddenIdentifier]))).toThrow()
    await expect(observe(store, progressFrame(hiddenIdentifier))).rejects.toThrow()
    expect(store.getSnapshot()).toMatchObject({ cursor: 'snapshot', progress: [] })
  })

  it('drops the original text on a wait and permits only a new public progress ID on resumption', async () => {
    const store = restore([prefix(1, '초기 허용 본문')])
    await observe(store, assignmentFrame('waiting', 2), commit('paused'))
    expect(store.getSnapshot().progress).toEqual([])
    await observe(
      store,
      assignmentFrame('running', 3),
      commit('resumed'),
      progressFrame(prefix(2, '폐기된 실행의 후속 본문')),
      commit('late'),
    )
    expect(store.getSnapshot().progress).toEqual([])
    const resumed = prefix(1, '재개한 실행의 허용 본문', nextId)
    await observe(
      store,
      progressFrame(resumed),
      commit('next'),
      progressFrame(prefix(3, '이전 실행 재생')),
      commit('replay'),
    )
    expect(store.getSnapshot().progress).toEqual([resumed])
  })

  it.each(['result', 'message', 'completed', 'failed', 'canceled'] as const)(
    'retires the prefix permanently after %s',
    async (kind) => {
      const store = restore([prefix(2, '최종본 전에 허용된 부분')])
      let frames: object[]
      if (kind === 'result') {
        frames = [
          {
            type: 'CUSTOM',
            name: 'moldy.room.item',
            value: {
              ...scope,
              item: {
                id: messageId,
                kind: 'result',
                assignmentId,
                version: 1,
                status: 'published',
                body: '최종 답변',
              },
            },
          },
        ]
      } else if (kind === 'message') {
        const message = {
          id: messageId,
          threadId: messageId,
          assignmentId,
          version: 1,
          state: 'posted',
          createdAt: '2026-12-03T09:04:15Z',
          body: '최종 답변',
          author: agent,
          mentions: [],
          canEdit: false,
          canDelete: false,
          canHide: false,
        }
        frames = [
          { type: 'CUSTOM', name: 'moldy.room.message', value: { ...scope, message } },
          { type: 'TEXT_MESSAGE_START', role: 'assistant', messageId },
          { type: 'TEXT_MESSAGE_CONTENT', messageId, delta: message.body },
          { type: 'TEXT_MESSAGE_END', messageId },
        ]
      } else frames = [assignmentFrame(kind, 2)]
      await observe(store, ...frames, commit('terminal'))
      expect(store.getSnapshot().progress).toEqual([])
      await observe(
        store,
        progressFrame(prefix(3, '늦게 도착한 본문')),
        commit('late'),
        progressFrame(prefix(1, '과거 본문')),
        commit('replayed'),
      )
      expect(store.getSnapshot()).toMatchObject({ cursor: 'replayed', progress: [] })
    },
  )
})
