import { describe, expect, it } from 'vitest'
import { sourceMessageIdFromThreadMessageId } from '../message-list'

describe('sourceMessageIdFromThreadMessageId', () => {
  it('returns the stored message id of a reply that reuses an id in a later turn', () => {
    expect(sourceMessageIdFromThreadMessageId('lc_run--1::moldy-turn-1')).toBe('lc_run--1')
  })

  it.each(['lc_run--1', 'lc_run--1::moldy-turn-', 'lc_run--1::moldy-turn-x'])(
    'leaves %s unchanged',
    (id) => {
      expect(sourceMessageIdFromThreadMessageId(id)).toBe(id)
    },
  )

  it.each([undefined, null, '', 1])('has no stored id for %s', (id) => {
    expect(sourceMessageIdFromThreadMessageId(id)).toBeNull()
  })
})
