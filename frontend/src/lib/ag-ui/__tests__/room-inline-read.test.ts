import { afterEach, describe, expect, it, vi } from 'vitest'
import { beginOrgSwitch, finishOrgSwitch } from '@/lib/org-scope/org-scope-signal'
import { loadRoomInlineWait } from '../room-client'
import { RoomSnapshotRequired } from '../room-observation'

const roomId = crypto.randomUUID()
const assignmentId = crypto.randomUUID()
const waitId = crypto.randomUUID()
const otherId = crypto.randomUUID()
const assignment = {
  id: assignmentId,
  requestId: crypto.randomUUID(),
  taskId: crypto.randomUUID(),
  messageId: crypto.randomUUID(),
  attemptNo: 1,
  version: 1,
  status: 'waiting',
  waitReason: 'question',
  assignee: { v: 1, kind: 'anonymous', isSelf: false },
  detailAllowed: true,
  canCancel: false,
  canPublish: false,
  canRetry: false,
}
const wait = {
  id: waitId,
  assignmentId,
  kind: 'wait',
  status: 'pending',
  version: 2,
  waitReason: 'question',
  canDecide: true,
  answer: { kind: 'text', prompt: '검토할 내용을 입력하세요', answerToken: 'ab'.repeat(32) },
}
const snapshot = {
  version: 1,
  roomId,
  assignmentId,
  messages: [],
  assignments: [assignment],
  items: [wait],
  participants: [],
  cursor: 'current',
}
const read = (signal = new AbortController().signal) =>
  loadRoomInlineWait(roomId, assignmentId, waitId, 2, signal)

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('inline room wait detail read', () => {
  it('rechecks the same pending approval after admission is temporarily busy', async () => {
    vi.useFakeTimers()
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(new Response(null, { status: 429, headers: { 'Retry-After': '1' } }))
      .mockResolvedValueOnce(Response.json(snapshot))
    vi.stubGlobal('fetch', fetch)
    try {
      const result = read()
      await vi.advanceTimersByTimeAsync(999)
      expect(fetch).toHaveBeenCalledTimes(1)
      await vi.advanceTimersToNextTimerAsync()
      expect(await result).toMatchObject(wait)
      expect(fetch).toHaveBeenCalledTimes(2)
      expect(fetch.mock.calls[0][0]).toBe(fetch.mock.calls[1][0])
    } finally {
      vi.useRealTimers()
    }
  })

  it('reads the currently authorized wait once per interaction without opening a stream or caching a descriptor', async () => {
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(Response.json(snapshot))
      .mockResolvedValueOnce(Response.json({ ...snapshot, items: [] }))
    vi.stubGlobal('fetch', fetch)
    expect(await read()).toMatchObject(wait)
    expect(await read()).toBeNull()
    expect(fetch).toHaveBeenCalledTimes(2)
    for (const [url, init] of fetch.mock.calls) {
      expect(new URL(url).pathname).toBe(
        `/api/rooms/${roomId}/assignments/${assignmentId}/snapshot`,
      )
      expect(init).toMatchObject({ method: 'GET', credentials: 'include', cache: 'no-store' })
      expect(new Headers(init.headers).get('Accept')).toBe('application/json')
    }
  })

  it.each(['current_datetime', 'naver_search_news'])(
    'returns the authorized %s approval for the selected wait',
    async (tool) => {
      const approval = {
        approvalId: waitId,
        tool,
        decisions: ['approve', 'reject'],
      }
      const item = { ...wait, waitReason: 'approval', answer: undefined, approval }
      vi.stubGlobal(
        'fetch',
        vi.fn().mockResolvedValue(Response.json({ ...snapshot, items: [item] })),
      )
      expect((await read())?.approval).toEqual(approval)
    },
  )

  it.each([
    [
      'detail permission removed',
      { ...snapshot, assignments: [{ ...assignment, detailAllowed: false }] },
    ],
    [
      'decision permission gone',
      { ...snapshot, items: [{ ...wait, canDecide: undefined, answer: undefined }] },
    ],
    ['assignment missing', { ...snapshot, assignments: [] }],
    ['wait replaced', { ...snapshot, items: [{ ...wait, id: otherId }] }],
    ['wait advanced', { ...snapshot, items: [{ ...wait, version: 3 }] }],
    [
      'wait expired',
      {
        ...snapshot,
        items: [{ ...wait, status: 'expired', answer: undefined, canDecide: undefined }],
      },
    ],
    [
      'item of a different kind',
      {
        ...snapshot,
        items: [{ id: waitId, assignmentId, version: 2, kind: 'result', status: 'pending' }],
      },
    ],
  ])('drops the action after %s', async (_reason, page) => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(Response.json(page)))
    expect(await read()).toBeNull()
  })

  it.each([403, 404])('discards unavailable details on HTTP %i', async (status) => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(new Response(null, { status })))
    expect(await read()).toBeNull()
  })

  it('rejects a different scope or a detail containing an unverified action', async () => {
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(Response.json({ ...snapshot, assignmentId: otherId }))
      .mockResolvedValueOnce(
        Response.json({ ...snapshot, items: [{ ...wait, assignmentId: otherId }] }),
      )
      .mockResolvedValueOnce(
        Response.json({
          ...snapshot,
          items: [{ ...wait, answer: { ...wait.answer, answerToken: 'invalid' } }],
        }),
      )
    vi.stubGlobal('fetch', fetch)
    await expect(read()).rejects.toBeInstanceOf(RoomSnapshotRequired)
    await expect(read()).rejects.toBeInstanceOf(RoomSnapshotRequired)
    await expect(read()).rejects.toThrow()
  })

  it('rechecks the active scope after the JSON body is read', async () => {
    let release!: (result: typeof snapshot) => void
    const response = Response.json(snapshot)
    const json = vi.spyOn(response, 'json').mockImplementation(
      () =>
        new Promise((resolve) => {
          release = resolve
        }),
    )
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response))
    const close = new AbortController()
    const loading = read(close.signal)
    await vi.waitFor(() => expect(json).toHaveBeenCalled())
    close.abort()
    release(snapshot)
    await expect(loading).rejects.toMatchObject({ name: 'AbortError' })
  })

  it.each(['room lifecycle', 'organization switch'])(
    'discards a late private response on %s',
    async (cause) => {
      let release!: (response: Response) => void
      const fetch = vi.fn(
        () =>
          new Promise<Response>((resolve) => {
            release = resolve
          }),
      )
      vi.stubGlobal('fetch', fetch)
      const close = new AbortController()
      const loading = read(close.signal)
      try {
        if (cause === 'organization switch') beginOrgSwitch()
        else close.abort()
        release(Response.json(snapshot))
        await expect(loading).rejects.toMatchObject({ name: 'AbortError' })
        expect(fetch).toHaveBeenCalledTimes(1)
      } finally {
        if (cause === 'organization switch') finishOrgSwitch()
      }
    },
  )
})
