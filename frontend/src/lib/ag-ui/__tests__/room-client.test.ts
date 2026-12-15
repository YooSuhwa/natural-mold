import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { beginOrgSwitch, finishOrgSwitch } from '@/lib/org-scope/org-scope-signal'
import {
  loadOlderRoomMessages,
  observeRoom,
  readRoomHistory,
  submitRoomCommand,
} from '../room-client'
import { readRoomPage, RoomReadDenied } from '../room-observation'
import { RoomTimelineStore } from '../room-store'

const roomId = 'af17af43-5337-41c0-a578-e541b1eca95b'
const messageId = 'ddc6e709-37d2-4c6b-971d-42b51006907f'
const member = '8172cd72-4d91-4623-b113-5581652ca445'
const another = 'd1756062-fb43-497d-a9bf-aab3cc472b04'
const base = `/api/rooms/${roomId}`
const author = { v: 1, kind: 'user', id: member, displayName: '현우', isSelf: false }
const message = {
  id: messageId,
  threadId: messageId,
  version: 1,
  state: 'posted',
  createdAt: '2026-12-03T03:04:05Z',
  body: '게시된 내용',
  author,
  mentions: [],
  canEdit: false,
  canDelete: false,
  canHide: true,
}
const scope = { version: 1, roomId, assignmentId: null }
const snapshot = {
  ...scope,
  messages: [],
  assignments: [],
  items: [],
  participants: [],
  cursor: 'first',
  nextCursor: null,
}
const open = () => ({
  type: 'RUN_STARTED',
  protocolVersion: '1.0',
  threadId: roomId,
  runId: `mroom1:subscribe:${crypto.randomUUID()}`,
})
const custom = (name: string, value: unknown) => ({ type: 'CUSTOM', name, value })
const commit = (cursor: string) => custom('moldy.room.cursor', { ...scope, cursor })
const posted = [
  custom('moldy.room.message', { ...scope, message }),
  { type: 'TEXT_MESSAGE_START', role: 'user', messageId },
  { type: 'TEXT_MESSAGE_CONTENT', messageId, delta: message.body },
  { type: 'TEXT_MESSAGE_END', messageId },
]
function source() {
  let writer!: ReadableStreamDefaultController<Uint8Array>
  const response = new Response(
    new ReadableStream({
      start(controller) {
        writer = controller
      },
    }),
    {
      headers: { 'Content-Type': 'text/event-stream' },
    },
  )
  return {
    response,
    send: (...frames: object[]) =>
      writer.enqueue(
        new TextEncoder().encode(
          frames.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''),
        ),
      ),
    end: () => writer.close(),
    interrupt: (error: Error | DOMException) => writer.error(error),
  }
}

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('room observation HTTP client', () => {
  it.each([
    new DOMException('The response body was aborted', 'AbortError'),
    new TypeError('Network connection interrupted'),
  ])('keeps committed live groups across a transport interruption and 429 (%s)', async (error) => {
    const first = source()
    const second = source()
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(Response.json(snapshot))
      .mockResolvedValueOnce(first.response)
      .mockResolvedValueOnce(new Response(null, { status: 429, headers: { 'Retry-After': '0' } }))
      .mockResolvedValueOnce(second.response)
    vi.stubGlobal('fetch', fetch)
    const store = new RoomTimelineStore(roomId)
    const controller = new AbortController()
    const onLiveCommit = vi.fn()
    const onLiveReady = vi.fn()
    const done = observeRoom(store, controller.signal, undefined, { onLiveReady, onLiveCommit })
    const live = custom('moldy.room.live', scope)
    const post = (id: string) =>
      custom('moldy.room.message', { ...scope, message: { ...message, id, body: null } })
    try {
      await vi.waitFor(() => expect(store.getSnapshot().cursor).toBe(snapshot.cursor))
      expect(onLiveReady).not.toHaveBeenCalled()
      first.send(open())
      await vi.waitFor(() => expect(onLiveReady).toHaveBeenCalledTimes(1))
      expect(onLiveCommit).not.toHaveBeenCalled()
      first.send(post(messageId), commit('caught-up'), live, post(member))
      await vi.waitFor(() => expect(store.getSnapshot().cursor).toBe('caught-up'))
      expect(onLiveCommit).not.toHaveBeenCalled()
      first.send(commit('first-live'))
      await vi.waitFor(() => expect(onLiveCommit).toHaveBeenCalledTimes(1))
      expect(onLiveCommit.mock.calls[0][0].cursor).toBe('caught-up')
      expect(onLiveCommit.mock.calls[0][1]).toMatchObject([
        { kind: 'message', data: { id: member } },
      ])
      first.interrupt(error)
      await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(3))
      expect(onLiveReady).toHaveBeenCalledTimes(1)
      expect(store.getSnapshot()).toMatchObject({ status: 'retrying', cursor: 'first-live' })
      expect(store.getSnapshot().messages.map((post) => post.id)).toEqual([messageId, member])
      await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(4), { timeout: 5000 })
      expect(fetch.mock.calls[3][0]).toContain('after=first-live&live_provenance=true')
      second.send(open(), post(another), commit('reconnected'))
      await vi.waitFor(() => expect(store.getSnapshot().cursor).toBe('reconnected'))
      expect(onLiveReady).toHaveBeenCalledTimes(2)
      expect(onLiveCommit).toHaveBeenCalledTimes(1)
      second.send(live, post(crypto.randomUUID()), commit('second-live'))
      await vi.waitFor(() => expect(onLiveCommit).toHaveBeenCalledTimes(2))
    } finally {
      controller.abort()
      await done
    }
  })

  it('resumes from the applied cursor, discards a partial bundle and preserves author and versions', async () => {
    const first = source()
    const second = source()
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(Response.json(snapshot))
      .mockResolvedValueOnce(first.response)
      .mockResolvedValueOnce(second.response)
    vi.stubGlobal('fetch', fetch)
    const store = new RoomTimelineStore(roomId)
    const controller = new AbortController()
    const done = observeRoom(store, controller.signal)
    first.send(open(), ...posted)
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(2))
    expect(store.getSnapshot().messages).toEqual([])
    expect(store.getSnapshot().cursor).toBe('first')
    first.send(
      commit('published'),
      custom('moldy.room.message', {
        ...scope,
        message: { ...message, version: 2, body: 'partial' },
      }),
    )
    first.end()
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(3))
    expect(fetch.mock.calls[2][0]).toContain(`${base}/ag-ui?after=published`)
    expect(store.getSnapshot().messages[0]).toMatchObject({
      body: message.body,
      author,
      version: 1,
    })
    second.send(
      open(),
      ...posted,
      commit('replayed'),
      custom('moldy.room.message', {
        ...scope,
        message: { ...message, version: 2, state: 'deleted', body: null, canHide: false },
      }),
      commit('removed'),
      ...posted,
      commit('older-replay'),
    )
    await vi.waitFor(() => expect(store.getSnapshot().cursor).toBe('older-replay'))
    expect(store.getSnapshot().messages).toHaveLength(1)
    expect(store.getSnapshot().messages[0]).toMatchObject({
      body: null,
      version: 2,
      state: 'deleted',
    })
    controller.abort()
    await done
    expect(store.getSnapshot().messages).toEqual([])
    expect(
      fetch.mock.calls.every(
        ([, init]) => init.cache === 'no-store' && init.credentials === 'include',
      ),
    ).toBe(true)
  })

  it.each([
    [
      'an abort reported by the server rather than the local response body',
      () => [
        { type: 'RUN_ERROR', code: 'abort', message: 'aborted', rawEvent: { name: 'AbortError' } },
      ],
    ],
    [
      'a different room',
      () => [custom('moldy.room.cursor', { ...scope, roomId: another, cursor: 'unsafe' })],
    ],
    [
      'an unknown custom field',
      () => [
        custom('moldy.room.message', { ...scope, message: { ...message, privateId: another } }),
      ],
    ],
    [
      'text that disagrees with the protected projection',
      () => [posted[0], posted[1], { type: 'TEXT_MESSAGE_CONTENT', messageId, delta: 'different' }],
    ],
    [
      'a delta without an admitted assignment version',
      () => [
        { type: 'ACTIVITY_DELTA', messageId, activityType: 'moldy.room.assignment', patch: [] },
      ],
    ],
    [
      'a completed run with a mismatched ID',
      () => [
        { type: 'RUN_FINISHED', threadId: roomId, runId: another, outcome: { type: 'success' } },
      ],
    ],
  ])('purges both the pending bundle and the old projection on %s', async (_label, frames) => {
    const stream = source()
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(Response.json({ ...snapshot, messages: [message] }))
      .mockResolvedValueOnce(stream.response)
      .mockResolvedValueOnce(new Response(null, { status: 404 }))
    vi.stubGlobal('fetch', fetch)
    const store = new RoomTimelineStore(roomId)
    const done = observeRoom(store, new AbortController().signal)
    await vi.waitFor(() => expect(store.getSnapshot().messages).toHaveLength(1))
    stream.send(open(), ...frames())
    await vi.waitFor(() => expect(store.getSnapshot().messages).toHaveLength(0))
    expect(store.getSnapshot().cursor).toBeNull()
    await done
    expect(fetch.mock.calls[2][0]).toContain(`${base}/snapshot`)
    expect(store.getSnapshot().status).toBe('denied')
  })

  it('applies two concurrent assignments independently and ignores an older status replay', async () => {
    const stream = source()
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValueOnce(Response.json(snapshot)).mockResolvedValueOnce(stream.response),
    )
    const store = new RoomTimelineStore(roomId)
    const close = new AbortController()
    const done = observeRoom(store, close.signal)
    const task = (assignmentId: string, version: number, status: string) => ({
      type: 'ACTIVITY_SNAPSHOT',
      messageId: assignmentId,
      activityType: 'moldy.room.assignment',
      content: {
        id: assignmentId,
        requestId: messageId,
        messageId,
        taskId: crypto.randomUUID(),
        attemptNo: 1,
        version,
        status,
        waitReason: null,
        assignee: { ...author, kind: 'agent' },
        detailAllowed: true,
        canCancel: status === 'running',
        canPublish: false,
        canRetry: false,
      },
    })
    stream.send(
      open(),
      task(member, 1, 'queued'),
      task(another, 1, 'running'),
      commit('opened'),
      task(member, 2, 'completed'),
      commit('one-done'),
      task(member, 1, 'queued'),
      commit('duplicate'),
    )
    await vi.waitFor(() => expect(store.getSnapshot().cursor).toBe('duplicate'))
    expect(
      store.getSnapshot().assignments.map(({ id, status, version }) => [id, status, version]),
    ).toEqual([
      [member, 'completed', 2],
      [another, 'running', 1],
    ])
    close.abort()
    await done
  })

  it('rechecks the snapshot after a stale-cursor response and pauses when the authority is unavailable', async () => {
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(Response.json({ ...snapshot, messages: [message] }))
      .mockResolvedValueOnce(new Response(null, { status: 409 }))
      .mockResolvedValueOnce(new Response(null, { status: 503, headers: { 'Retry-After': '60' } }))
    vi.stubGlobal('fetch', fetch)
    const store = new RoomTimelineStore(roomId)
    const close = new AbortController()
    const done = observeRoom(store, close.signal)
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(3))
    expect(new URL(fetch.mock.calls[2][0]).pathname).toBe(`${base}/snapshot`)
    expect(store.getSnapshot()).toMatchObject({ status: 'retrying', cursor: null, messages: [] })
    close.abort()
    await done
    expect(fetch).toHaveBeenCalledTimes(3)
  })

  it.each(['sse', 'http'])(
    'keeps an explicit %s reset through read throttling until the next snapshot',
    async (sourceKind) => {
      const stream = source()
      const final = source()
      const fetch = vi
        .fn()
        .mockResolvedValueOnce(Response.json({ ...snapshot, messages: [message] }))
        .mockResolvedValueOnce(
          sourceKind === 'sse'
            ? stream.response
            : Response.json(
                {
                  error: { code: 'AG_UI_SNAPSHOT_REQUIRED' },
                },
                { status: 409 },
              ),
        )
        .mockResolvedValueOnce(new Response(null, { status: 429 }))
        .mockResolvedValueOnce(Response.json({ ...snapshot, cursor: 'fresh' }))
        .mockResolvedValueOnce(final.response)
      vi.stubGlobal('fetch', fetch)
      const store = new RoomTimelineStore(roomId)
      const close = new AbortController()
      const done = observeRoom(store, close.signal)
      try {
        if (sourceKind === 'sse') {
          stream.send(open(), {
            type: 'RUN_ERROR',
            code: 'AG_UI_SNAPSHOT_REQUIRED',
            message: 'Reload',
          })
          stream.end()
        }
        await vi.waitFor(() =>
          expect(store.getSnapshot()).toMatchObject({
            resetReason: 'snapshot-required',
            cursor: null,
            messages: [],
            status: 'retrying',
          }),
        )
        await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(3))
        expect(store.getSnapshot()).toMatchObject({
          resetReason: 'snapshot-required',
          cursor: null,
        })
        await vi.waitFor(() => expect(store.getSnapshot().cursor).toBe('fresh'), { timeout: 2000 })
        expect(store.getSnapshot()).not.toHaveProperty('resetReason')
      } finally {
        close.abort()
        await done
      }
    },
  )

  it.each(['503', 'transport', 'malformed snapshot', 'unsupported content', 'denied'])(
    'removes the explicit reset marker when recovery encounters %s without a cursor',
    async (failure) => {
      const store = new RoomTimelineStore(roomId)
      store.clear('retrying', 'snapshot-required')
      const fetch = vi.fn()
      if (failure === 'transport') fetch.mockRejectedValue(new TypeError('Disconnected'))
      else if (failure === 'malformed snapshot') fetch.mockResolvedValue(Response.json({}))
      else if (failure === 'unsupported content')
        fetch.mockResolvedValue(new Response('Unsupported'))
      else fetch.mockResolvedValue(new Response(null, { status: failure === '503' ? 503 : 403 }))
      vi.stubGlobal('fetch', fetch)
      const close = new AbortController()
      const done = observeRoom(store, close.signal)
      try {
        await vi.waitFor(() => expect(store.getSnapshot()).not.toHaveProperty('resetReason'))
        expect(store.getSnapshot().cursor).toBeNull()
        expect(store.getSnapshot().status).toBe(failure === 'denied' ? 'denied' : 'retrying')
      } finally {
        close.abort()
        await done
      }
    },
  )

  it('clears a pending reset when a closed lifetime is observed', async () => {
    const store = new RoomTimelineStore(roomId)
    store.clear('retrying', 'snapshot-required')
    await observeRoom(store, AbortSignal.abort())
    expect(store.getSnapshot()).not.toHaveProperty('resetReason')
    expect(store.getSnapshot().status).toBe('connecting')
  })

  it.each(['unrelated conflict', 'malformed stream', 'unknown stream error'])(
    'does not report a server-requested reset for %s',
    async (failure) => {
      const stream = source()
      const fetch = vi
        .fn()
        .mockResolvedValueOnce(Response.json(snapshot))
        .mockResolvedValueOnce(
          failure === 'unrelated conflict'
            ? Response.json({ error: { code: 'ROOM_PAGE_CONFLICT' } }, { status: 409 })
            : stream.response,
        )
      vi.stubGlobal('fetch', fetch)
      const store = new RoomTimelineStore(roomId)
      const close = new AbortController()
      const done = observeRoom(store, close.signal)
      try {
        if (failure !== 'unrelated conflict') {
          stream.send(
            open(),
            failure === 'malformed stream'
              ? custom('moldy.room.cursor', {})
              : {
                  type: 'RUN_ERROR',
                  code: 'OTHER',
                  message: 'Invalid',
                },
          )
          stream.end()
        }
        await vi.waitFor(() => expect(store.getSnapshot().resetGeneration).toBeGreaterThan(0))
        expect(store.getSnapshot()).not.toHaveProperty('resetReason')
      } finally {
        close.abort()
        await done
      }
    },
  )

  it('uses the applied cursor after a normal observation close with no explicit outcome', async () => {
    const stream = source()
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(Response.json(snapshot))
      .mockResolvedValueOnce(stream.response)
      .mockResolvedValueOnce(new Response(null, { status: 404 }))
    vi.stubGlobal('fetch', fetch)
    const store = new RoomTimelineStore(roomId)
    const opened = open()
    const done = observeRoom(store, new AbortController().signal)
    stream.send(opened, ...posted, commit('applied'), {
      type: 'RUN_FINISHED',
      threadId: roomId,
      runId: opened.runId,
    })
    stream.end()
    await done
    expect(fetch.mock.calls[2][0]).toContain('/ag-ui?after=applied')
  })

  it('closes a detail reader on revocation without issuing a cancel or reopening it', async () => {
    const stream = source()
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(Response.json({ ...snapshot, assignmentId: another }))
      .mockResolvedValueOnce(stream.response)
    vi.stubGlobal('fetch', fetch)
    const store = new RoomTimelineStore(roomId, another)
    const done = observeRoom(store, new AbortController().signal)
    stream.send(open(), { type: 'RUN_ERROR', code: 'AG_UI_READ_DENIED', message: 'Unavailable' })
    await done
    expect(fetch.mock.calls.map(([url]) => new URL(url).pathname)).toEqual([
      `${base}/assignments/${another}/snapshot`,
      `${base}/assignments/${another}/ag-ui`,
    ])
    expect(store.getSnapshot()).toMatchObject({
      status: 'denied',
      cursor: null,
      messages: [],
      items: [],
    })
  })

  it('purges history synchronously on organization change and ignores a late snapshot', async () => {
    let release!: (response: Response) => void
    const fetch = vi.fn().mockImplementation(
      () =>
        new Promise<Response>((resolve) => {
          release = resolve
        }),
    )
    vi.stubGlobal('fetch', fetch)
    const store = new RoomTimelineStore(roomId)
    const done = observeRoom(store, new AbortController().signal)
    try {
      beginOrgSwitch()
      release(Response.json({ ...snapshot, messages: [message] }))
      await done
      expect(store.getSnapshot().messages).toEqual([])
      expect(fetch).toHaveBeenCalledTimes(1)
    } finally {
      finishOrgSwitch()
    }
  })

  it('prepends older rows without changing the applied cursor or overwriting a live tombstone', async () => {
    const store = new RoomTimelineStore(roomId)
    store.replace(
      readRoomPage(store, {
        ...snapshot,
        messages: [{ ...message, version: 2, state: 'hidden', body: null }],
        nextCursor: 'older',
      }),
    )
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        Response.json({
          ...snapshot,
          messages: [{ ...message, id: another }, message],
          cursor: 'historical-upper-bound',
        }),
      ),
    )
    await loadOlderRoomMessages(store, new AbortController().signal)
    expect(store.getSnapshot().messages.map((row) => [row.id, row.state])).toEqual([
      [another, 'posted'],
      [messageId, 'hidden'],
    ])
    expect(store.getSnapshot().cursor).toBe('first')
    expect(store.getSnapshot().nextCursor).toBeNull()
  })

  it('discards a delayed history page after policy invalidation', async () => {
    const store = new RoomTimelineStore(roomId)
    store.replace(readRoomPage(store, { ...snapshot, nextCursor: 'before' }))
    let release!: (response: Response) => void
    vi.stubGlobal(
      'fetch',
      vi.fn(
        () =>
          new Promise<Response>((resolve) => {
            release = resolve
          }),
      ),
    )
    const done = loadOlderRoomMessages(store, new AbortController().signal)
    store.clear('denied')
    release(Response.json({ ...snapshot, messages: [message] }))
    await done
    expect(store.getSnapshot().messages).toEqual([])
  })

  it('accepts the three typed pending waits only for the open detail and drops actions on closure', async () => {
    const token = 'ab'.repeat(32)
    const detail = { ...scope, assignmentId: another }
    const wait = {
      id: messageId,
      kind: 'wait',
      status: 'pending',
      assignmentId: another,
      version: 1,
      waitReason: 'question',
      answer: { kind: 'text', prompt: '답변해 주세요', answerToken: token },
    }
    const option = {
      ...wait,
      id: member,
      answer: {
        kind: 'option',
        prompt: '하나를 골라 주세요',
        answerToken: token,
        options: [{ index: 0, label: '계속' }],
      },
    }
    const connection = {
      ...wait,
      id: crypto.randomUUID(),
      waitReason: 'connection',
      answer: {
        kind: 'connection',
        attempt: 1,
        actions: ['retry', 'cancel'],
        answerToken: token,
      },
    }
    const stream = source()
    vi.stubGlobal(
      'fetch',
      vi
        .fn()
        .mockResolvedValueOnce(
          Response.json({ ...snapshot, ...detail, items: [wait, option, connection] }),
        )
        .mockResolvedValueOnce(stream.response),
    )
    const store = new RoomTimelineStore(roomId, another)
    const close = new AbortController()
    const done = observeRoom(store, close.signal)
    await vi.waitFor(() =>
      expect(store.getSnapshot().items.map((item) => item.answer?.kind)).toEqual([
        'text',
        'option',
        'connection',
      ]),
    )
    const { answer: ignored, ...closed } = wait
    expect(ignored.answerToken).toBe(token)
    stream.send(
      open(),
      custom('moldy.room.item', { ...detail, item: { ...closed, version: 2, status: 'answered' } }),
      custom('moldy.room.cursor', { ...detail, cursor: 'closed' }),
    )
    await vi.waitFor(() => expect(store.getSnapshot().items[0].answer).toBeUndefined())
    close.abort()
    await done
  })

  it('counts the native prompt limit in Unicode code points', () => {
    const store = new RoomTimelineStore(roomId, another)
    function page(length: number) {
      return {
        ...snapshot,
        assignmentId: another,
        items: [
          {
            id: messageId,
            kind: 'wait',
            assignmentId: another,
            version: 1,
            status: 'pending',
            waitReason: 'question',
            answer: { kind: 'text', prompt: '🗂'.repeat(length), answerToken: 'ab'.repeat(32) },
          },
        ],
      }
    }
    expect(readRoomPage(store, page(8000)).items[0].answer?.kind).toBe('text')
    expect(() => readRoomPage(store, page(8001))).toThrow()
  })

  it('discards unauthorized answer descriptors in snapshots and live room summaries', async () => {
    const token = '12'.repeat(32)
    const wait = {
      id: messageId,
      kind: 'wait',
      status: 'pending',
      assignmentId: another,
      version: 1,
      waitReason: 'question',
      answer: {
        kind: 'option',
        prompt: '도움을 요청합니다',
        answerToken: token,
        options: [{ index: 1, label: '계속' }],
      },
    }
    const store = new RoomTimelineStore(roomId)
    expect(() => readRoomPage(store, { ...snapshot, items: [wait] })).toThrow()
    const safeHandle = { ...wait, answer: undefined, canDecide: true }
    expect(readRoomPage(store, { ...snapshot, items: [safeHandle] }).items[0].canDecide).toBe(true)
    expect(() =>
      readRoomPage(store, { ...snapshot, items: [{ ...safeHandle, body: 'private prompt' }] }),
    ).toThrow()
    for (const unsafe of [
      { ...wait, assignmentId: member },
      { ...wait, status: 'closed' },
      { ...wait, waitReason: 'approval' },
      { ...wait, answer: { ...wait.answer, options: [{ index: 32, label: 'too many' }] } },
      { ...wait, answer: { ...wait.answer, answerToken: 'invalid' } },
      { ...wait, answer: { ...wait.answer, redirect: 'https://example.org' } },
    ]) {
      expect(() =>
        readRoomPage(new RoomTimelineStore(roomId, another), {
          ...snapshot,
          assignmentId: another,
          items: [unsafe],
        }),
      ).toThrow()
    }
    const stream = source()
    vi.stubGlobal(
      'fetch',
      vi
        .fn()
        .mockResolvedValueOnce(Response.json(snapshot))
        .mockResolvedValueOnce(stream.response)
        .mockResolvedValueOnce(new Response(null, { status: 404 })),
    )
    const done = observeRoom(store, new AbortController().signal)
    stream.send(open(), custom('moldy.room.item', { ...scope, item: wait }), commit('unapproved'))
    await done
    expect(store.getSnapshot()).toMatchObject({ status: 'denied', items: [], cursor: null })
  })

  it('accepts an undelivered supplement status with its assignment and rejects body-bearing variants', () => {
    const item = {
      id: messageId,
      kind: 'supplement',
      status: 'needs_review',
      assignmentId: another,
      version: 1,
    }
    const store = new RoomTimelineStore(roomId)
    expect(readRoomPage(store, { ...snapshot, items: [item] }).items[0]).toMatchObject({
      ...item,
      body: null,
    })
    for (const extra of [
      { body: 'sensitive' },
      { version: 2 },
      { status: 'done' },
      { canPublish: true },
      { name: 'private' },
    ]) {
      expect(() => readRoomPage(store, { ...snapshot, items: [{ ...item, ...extra }] })).toThrow()
    }
  })

  it('normalizes nullable projection fields from a history page to the streamed representation', () => {
    const store = new RoomTimelineStore(roomId)
    const page = readRoomPage(store, {
      ...snapshot,
      messages: [
        {
          ...message,
          author: {
            v: 1,
            kind: 'anonymous',
            isSelf: false,
            id: null,
            displayName: null,
            avatarRef: null,
          },
        },
      ],
      items: [
        {
          id: another,
          kind: 'wait',
          version: 1,
          status: 'open',
          waitReason: 'question',
          assignmentId: member,
          fileVersionId: null,
          sha256: null,
          byteSize: null,
          name: null,
        },
      ],
    })
    expect(page.messages[0].author.id).toBeUndefined()
    expect(page.messages[0].author.avatarRef).toBeUndefined()
    expect(page.items[0].waitReason).toBe('question')
    expect(page.items[0].fileVersionId).toBeUndefined()
  })

  it('accepts only a room-bound avatar with an optional signed version and projected color', () => {
    const store = new RoomTimelineStore(roomId)
    const path = `/api/rooms/${roomId}/authors/user/${member}/avatar`
    const profile = {
      ...author,
      avatarColor: 'sky',
      avatarInitials: '현',
      avatarRef: path + '?v=0123456789abcdef',
    }
    const page = (person: object) => ({
      ...snapshot,
      messages: [{ ...message, author: person }],
      participants: [{ ...person, canMention: true, canRequest: false }],
    })
    expect(readRoomPage(store, page(profile)).messages[0].author.avatarRef).toBe(profile.avatarRef)
    expect(
      readRoomPage(store, page({ ...profile, avatarRef: path })).participants[0].avatarInitials,
    ).toBe('현')
    for (const avatarRef of [
      path + '?v=0123456789ABCDEF',
      path + '?v=0123456789abcdef&x=1',
      path + '?v=0123456789abcdef#fragment',
      path + '/asset',
    ]) {
      expect(() => readRoomPage(store, page({ ...profile, avatarRef }))).toThrow()
    }
    expect(() => readRoomPage(store, page({ ...profile, avatarColor: 'not-a-color' }))).toThrow()
    expect(() =>
      readRoomPage(store, {
        ...snapshot,
        messages: [
          { ...message, author: { v: 1, kind: 'anonymous', isSelf: false, avatarInitials: '현' } },
        ],
      }),
    ).toThrow()
  })

  it('shows a checked roster description only for an agent, including an agent in a read-only room', () => {
    const store = new RoomTimelineStore(roomId)
    const row = {
      ...author,
      kind: 'agent',
      canMention: false,
      canRequest: false,
      description: '승인된 역할 소개',
    }
    expect(
      readRoomPage(store, { ...snapshot, participants: [row] }).participants[0].description,
    ).toBe(row.description)
    for (const entry of [
      { ...row, kind: 'user' },
      { ...row, description: '두\n줄' },
      { ...row, description: '한'.repeat(161) },
    ]) {
      expect(() => readRoomPage(store, { ...snapshot, participants: [entry] })).toThrow()
    }
    expect(() =>
      readRoomPage(store, {
        ...snapshot,
        messages: [{ ...message, author: { ...author, kind: 'agent', description: '설명' } }],
      }),
    ).toThrow()
  })

  it('rejects forged anonymous identity and a different room avatar endpoint', () => {
    const store = new RoomTimelineStore(roomId)
    for (const badAuthor of [
      { ...author, kind: 'anonymous' },
      { ...author, avatarRef: `/api/rooms/${another}/authors/user/${member}/avatar` },
    ]) {
      expect(() =>
        readRoomPage(store, { ...snapshot, messages: [{ ...message, author: badAuthor }] }),
      ).toThrow()
    }
  })

  it('surfaces policy refusal as an API error with one protected POST and no projection or retry', async () => {
    const fetch = vi
      .fn()
      .mockResolvedValue(
        Response.json({ error: { code: 'ROOM_POLICY_BLOCKED', message: '거절' } }, { status: 422 }),
      )
    vi.stubGlobal('fetch', fetch)
    await expect(
      submitRoomCommand(
        roomId,
        { operation: 'room_delete', messageId, expectedVersion: 1 },
        crypto.randomUUID(),
      ),
    ).rejects.toMatchObject({ status: 422, code: 'ROOM_POLICY_BLOCKED' })
    expect(fetch).toHaveBeenCalledTimes(1)
    expect(new URL(fetch.mock.calls[0][0]).pathname).toBe(`${base}/commands`)
    expect(fetch.mock.calls[0][1].method).toBe('POST')
  })
})

it('reads the requested thread page and rejects a reply attributed to another thread', async () => {
  const payload = { ...snapshot, threadId: messageId, messages: [message], afterCursor: 'forward' }
  const fetch = vi
    .fn()
    .mockResolvedValueOnce(Response.json(payload))
    .mockResolvedValueOnce(
      Response.json({ ...payload, messages: [{ ...message, threadId: another }] }),
    )
    .mockResolvedValueOnce(Response.json(payload))
  vi.stubGlobal('fetch', fetch)
  const thread = { roomId, assignmentId: null, threadId: messageId }
  const at = { direction: 'around' as const, value: messageId }
  const signal = new AbortController().signal
  expect((await readRoomHistory(thread, at, signal)).afterCursor).toBe('forward')
  expect(String(fetch.mock.calls[0][0])).toContain(
    `/history?thread=${messageId}&around=${messageId}`,
  )
  await expect(readRoomHistory(thread, at, signal)).rejects.toThrow()
  await expect(readRoomHistory({ roomId, assignmentId: null }, at, signal)).rejects.toThrow()
})

describe('room history admission retries', () => {
  const thread = { roomId, assignmentId: null, threadId: messageId }
  const at = { direction: 'around' as const, value: another }
  const reply = { ...message, id: another }
  const payload = { ...snapshot, threadId: messageId, messages: [reply], afterCursor: 'forward' }
  function unavailable(status: 429 | 503, seconds: number) {
    return new Response(null, { status, headers: { 'Retry-After': String(seconds) } })
  }

  beforeEach(() => {
    vi.useFakeTimers()
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('retries a busy earlier page in place without advancing the live cursor', async () => {
    const store = new RoomTimelineStore(roomId)
    store.replace(readRoomPage(store, { ...snapshot, nextCursor: 'earlier' }))
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(unavailable(429, 1))
      .mockResolvedValueOnce(Response.json({ ...snapshot, messages: [message], cursor: 'old' }))
    vi.stubGlobal('fetch', fetch)
    const read = loadOlderRoomMessages(store, new AbortController().signal)
    await vi.advanceTimersByTimeAsync(999)
    expect(fetch).toHaveBeenCalledTimes(1)
    await vi.advanceTimersToNextTimerAsync()
    await read
    expect(fetch).toHaveBeenCalledTimes(2)
    expect(fetch.mock.calls[0][0]).toEqual(fetch.mock.calls[1][0])
    expect(store.getSnapshot().messages.map((row) => row.id)).toEqual([messageId])
    expect(store.getSnapshot().cursor).toBe('first')
  })

  it.each(['cancel', 'reset'])('abandons pending pagination after %s', async (reason) => {
    const store = new RoomTimelineStore(roomId)
    store.replace(readRoomPage(store, { ...snapshot, nextCursor: 'earlier' }))
    const close = new AbortController()
    const fetch = vi.fn().mockResolvedValueOnce(unavailable(503, 1))
    vi.stubGlobal('fetch', fetch)
    const read = loadOlderRoomMessages(store, close.signal)
    await vi.advanceTimersByTimeAsync(500)
    if (reason === 'cancel') close.abort()
    else store.clear('denied')
    await vi.advanceTimersByTimeAsync(10_000)
    await read
    expect(fetch).toHaveBeenCalledTimes(1)
    expect(store.getSnapshot().messages).toEqual([])
  })

  it('honors each Retry-After and reads the same anchored thread page on admission', async () => {
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(unavailable(429, 1))
      .mockResolvedValueOnce(unavailable(503, 2))
      .mockResolvedValueOnce(Response.json(payload))
    vi.stubGlobal('fetch', fetch)
    const close = new AbortController()
    const onAdmissionWait = vi.fn()
    const page = readRoomHistory(thread, at, close.signal, { onAdmissionWait, limit: 17 })
    await vi.advanceTimersByTimeAsync(999)
    expect(onAdmissionWait).toHaveBeenCalledTimes(1)
    expect(fetch).toHaveBeenCalledTimes(1)
    await vi.advanceTimersToNextTimerAsync()
    expect(fetch).toHaveBeenCalledTimes(2)
    await vi.advanceTimersByTimeAsync(1999)
    expect(onAdmissionWait).toHaveBeenCalledTimes(2)
    expect(fetch).toHaveBeenCalledTimes(2)
    await vi.advanceTimersToNextTimerAsync()
    expect(await page).toMatchObject({ ...thread, messages: [reply], afterCursor: 'forward' })
    expect(fetch).toHaveBeenCalledTimes(3)
    const url = new URL(fetch.mock.calls[0][0])
    expect(url.pathname).toBe(`${base}/history`)
    expect(Object.fromEntries(url.searchParams)).toEqual({
      around: another,
      thread: messageId,
      bidirectional: 'true',
      limit: '17',
    })
    close.abort()
    for (const [path, init] of fetch.mock.calls) {
      expect(path).toBe(url.href)
      expect(init).toMatchObject({ method: 'GET', credentials: 'include', cache: 'no-store' })
      expect(init.signal.aborted).toBe(true)
    }
  })

  it.each([403, 404])('ends the read immediately on a %s access decision', async (status) => {
    const fetch = vi.fn().mockResolvedValueOnce(new Response(null, { status }))
    vi.stubGlobal('fetch', fetch)
    const onAdmissionWait = vi.fn()
    await expect(
      readRoomHistory(thread, at, new AbortController().signal, { onAdmissionWait }),
    ).rejects.toBeInstanceOf(RoomReadDenied)
    expect(onAdmissionWait).not.toHaveBeenCalled()
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it.each(['panel close', 'organization switch'])(
    'cancels the waiting read on %s',
    async (event) => {
      const fetch = vi.fn().mockResolvedValueOnce(unavailable(503, 60))
      vi.stubGlobal('fetch', fetch)
      const close = new AbortController()
      const onAdmissionWait = vi.fn()
      const page = readRoomHistory(thread, at, close.signal, { onAdmissionWait })
      await vi.advanceTimersByTimeAsync(1)
      expect(onAdmissionWait).toHaveBeenCalledTimes(1)
      try {
        if (event === 'panel close') close.abort()
        else beginOrgSwitch()
        await expect(page).rejects.toMatchObject({ name: 'AbortError' })
        expect(fetch.mock.calls[0][1].signal.aborted).toBe(true)
        await vi.advanceTimersByTimeAsync(65_000)
        expect(fetch).toHaveBeenCalledTimes(1)
      } finally {
        if (event === 'organization switch') finishOrgSwitch()
      }
    },
  )

  it.each([429, 503] as const)(
    'keeps one-shot reads on %s when retry is omitted',
    async (status) => {
      const fetch = vi.fn().mockResolvedValueOnce(unavailable(status, 1))
      vi.stubGlobal('fetch', fetch)
      await expect(readRoomHistory(thread, at, new AbortController().signal)).rejects.toThrow()
      await vi.advanceTimersByTimeAsync(5000)
      expect(fetch).toHaveBeenCalledTimes(1)
    },
  )
})
