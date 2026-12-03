import { afterEach, describe, expect, it, vi } from 'vitest'
import { beginOrgSwitch, finishOrgSwitch } from '@/lib/org-scope/org-scope-signal'
import { loadOlderRoomMessages, observeRoom, submitRoomCommand } from '../room-client'
import { readRoomPage } from '../room-observation'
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
  }
}

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('room observation HTTP client', () => {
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
