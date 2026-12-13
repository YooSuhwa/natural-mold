import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { useApprovalDeadline } from '../use-approval-deadline'

describe('useApprovalDeadline', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-09-05T00:00:00Z'))
  })

  afterEach(() => {
    vi.clearAllTimers()
    vi.useRealTimers()
  })

  it('uses server time across rerenders and expires once even after a suspended tab', () => {
    const onExpire = vi.fn()
    const expiresAt = new Date(Date.now() + 61000).toISOString()
    const { result, rerender } = renderHook(() =>
      useApprovalDeadline({ approvalId: 'a', expiresAt, onExpire }),
    )
    expect(result.current.formatted).toBe('1:01')
    expect(result.current.isUrgent).toBe(false)
    act(() => vi.advanceTimersByTime(1000))
    expect(result.current.isUrgent).toBe(true)
    rerender()
    act(() => {
      vi.setSystemTime(Date.now() + 62000)
      document.dispatchEvent(new Event('visibilitychange'))
    })
    expect(result.current.expired).toBe(true)
    act(() => vi.advanceTimersByTime(9000))
    expect(onExpire).toHaveBeenCalledTimes(1)
    expect(result.current.formatted).toBe('0:00')
  })

  it('stops at the exact millisecond even with a fractional second and timezone', () => {
    const { result } = renderHook(() =>
      useApprovalDeadline({ approvalId: 'b', expiresAt: '2026-09-05T09:00:01.321+09:00' }),
    )
    act(() => vi.advanceTimersByTime(1320))
    expect(result.current.expired).toBe(false)
    act(() => vi.advanceTimersByTime(1))
    expect(result.current.expired).toBe(true)
  })
  it.each(['2099-02-29T00:00:00Z', '2099-01-01T24:00:00Z', '2099-01-01T12:00:00'])(
    'rejects %s',
    (expiresAt) => {
      const { result } = renderHook(() => useApprovalDeadline({ approvalId: 'bad', expiresAt }))
      expect(result.current.invalid).toBe(true)
    },
  )

  it('never invents a clock for an untimed question', () => {
    const { result } = renderHook(() => useApprovalDeadline({ approvalId: 'b' }))
    expect(result.current.hasDeadline).toBe(false)
    expect(result.current.expired).toBe(false)
    expect(result.current.formatted).toBe('')
  })

  it('locks an invalid clock and switches immediately to a new deadline', () => {
    const { result, rerender } = renderHook(
      (expiresAt: string) => useApprovalDeadline({ approvalId: 'c', expiresAt }),
      { initialProps: 'invalid' },
    )
    expect(result.current.expired).toBe(true)
    rerender(new Date(Date.now() + 3600000).toISOString())
    expect(result.current.remaining).toBe(3600)
    expect(result.current.expired).toBe(false)
  })
})
