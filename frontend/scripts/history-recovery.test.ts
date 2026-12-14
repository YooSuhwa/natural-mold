import type { Response } from '@playwright/test'
import { beforeEach, expect, it } from 'vitest'
import { observeHistoryRecovery } from '../e2e/helpers/history-recovery'

const api = 'http://localhost:8101'
let history: ReturnType<typeof observeHistoryRecovery>
beforeEach(() => {
  history = observeHistoryRecovery(api)
})

function read(path: string, status: number, body: unknown, thread = 'first') {
  return history.observe({
    url: () => api + '/api/conversations/' + thread + '/ag-ui/' + path,
    request: () => ({ method: () => 'GET' }),
    status: () => status,
    json: async () => body,
  } as unknown as Response)
}
const conflict = { error: { code: 'AG_UI_SNAPSHOT_REQUIRED' } }
const snapshot = { threadId: 'first', protocolVersion: '1.0', messages: [] }

it('requires a later authoritative snapshot for the same thread', async () => {
  read('snapshot', 200, snapshot)
  expect(read('turn-delta', 409, conflict)).toBe(true)
  read('snapshot', 200, snapshot, 'other')
  read('snapshot', 200, { ...snapshot, threadId: 'other' })
  read('snapshot', 503, snapshot)
  read('history-page?before=older', 200, { history: snapshot })
  read('snapshot?runId=other', 200, snapshot)
  await Promise.resolve()
  expect(history.conflicts[0]).toMatchObject({ requiresSnapshot: true, restored: false })
  read('snapshot', 200, snapshot)
  await Promise.resolve()
  expect(history.conflicts[0].restored).toBe(true)
})
it('recovers from the current history page only when its history belongs to the same thread', async () => {
  read('turn-delta', 409, conflict)
  read('history-page', 200, { snapshot })
  read('history-page', 200, { history: { ...snapshot, threadId: 'other' } })
  await Promise.resolve()
  expect(history.conflicts[0].restored).toBe(false)
  read('history-page', 200, { history: snapshot })
  await Promise.resolve()
  expect(history.conflicts[0]).toMatchObject({ requiresSnapshot: true, restored: true })
})

it('retains unrelated conflicts after successful recovery', async () => {
  read('turn-delta', 409, { error: { code: 'PERMISSION_CHANGED' } })
  read('history-page', 200, { history: snapshot })
  await Promise.resolve()
  expect(history.conflicts[0]).toMatchObject({ requiresSnapshot: false, restored: true })
})

it.each(['(Conflict)', '()'])(
  'matches only one recovered Chromium 409 %s per URL',
  async (reason) => {
    const url = api + '/api/conversations/first/ag-ui/turn-delta'
    const text = 'Failed to load resource: the server responded with a status of 409 ' + reason
    const error = { url, text }
    read('turn-delta', 409, conflict)
    await Promise.resolve()
    expect(history.unexpectedConsoleErrors([error])).toEqual([text])
    read('history-page', 200, { history: snapshot })
    await Promise.resolve()
    expect(history.unexpectedConsoleErrors([error])).toEqual([])
    expect(
      history.unexpectedConsoleErrors([
        { url: url + '?other', text },
        { url, text: 'unrelated' },
        error,
        error,
      ]),
    ).toEqual([text, 'unrelated', text])
  },
)
