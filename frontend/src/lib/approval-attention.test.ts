import { it, expect } from 'vitest'
import { approvalNotices } from './approval-attention'
const now = Date.UTC(2026, 0, 1)
const item = (ms: number, id = 'one') => ({ id, expires_at: new Date(now + ms).toISOString() })
it('announces arrival, one minute and expiry once across rerenders and reentry', () => {
  const seen = new Map()
  const list = [item(61000)]
  const tick = (ms: number) => approvalNotices(seen, list, now + ms)
  expect(tick(0)).toEqual(['arrival'])
  expect(tick(999)).toEqual([])
  expect(tick(1000)).toEqual(['minute'])
  expect(approvalNotices(seen, [], now + 2000)).toEqual([])
  expect(tick(60999)).toEqual([])
  expect(tick(61000)).toEqual(['elapsed'])
  expect(tick(61001)).toEqual([])
})
it('combines urgent arrivals, ignores invalid dates and never announces removed decisions', () => {
  const seen = new Map()
  const list = [item(60000), item(1, 'two'), { id: 'bad', expires_at: '2026-01-01' }]
  expect(approvalNotices(seen, list, now)).toEqual(['urgent'])
  expect(approvalNotices(seen, [list[0]], now + 1)).toEqual([])
  expect(approvalNotices(seen, [item(-1, 'late')], now)).toEqual(['elapsed'])
})

it('scopes decisions to the affected chat and understands older tabs', async () => {
  const { notifyApprovals, listenApprovals } = await import('./approval-attention')
  const ids: (string | undefined)[] = []
  const stop = listenApprovals((_reason, _peer, id) => ids.push(id))
  try {
    notifyApprovals('decision', 'chat1')
    notifyApprovals('decision')
    expect(ids).toEqual(['chat1', undefined])
  } finally {
    stop()
  }
})
