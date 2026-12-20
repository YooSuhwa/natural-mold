import { describe, it, expect, vi } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import { ApiError, apiFetch } from '@/lib/api/client'
import { chartPage, percent, usd, requestPath, updateFilters } from './model'
import { useReport } from './use-report'

vi.mock('@/lib/api/client', () => ({ apiFetch: vi.fn(), ApiError: class extends Error {} }))

describe('dashboard views', () => {
  it('resets dependent filters on scope and period changes', () => {
    expect(
      updateFilters(
        'scope=tenant&cursor=abc&as_of=old&attention=fail&tab=agents&sort=n&period=7d',
        { scope: 'org', org_id: 'a' },
        true,
      ),
    ).toBe('scope=org&period=7d&tab=agents&org_id=a')
    expect(requestPath('people', 'tab=people&scope=tenant')).toBe(
      '/api/analytics/v1/organizations?scope=tenant',
    )
  })
  it('keeps the cursor bound to page size and blocks unexpected query fields', () => {
    expect(updateFilters('tab=agents&limit=10', { cursor: 'next' })).toBe(
      'tab=agents&limit=10&cursor=next',
    )
    for (const query of [
      'tab=bad',
      'scope=self&scope=tenant',
      'user_id=other',
      'tab=overview&tab=overview',
      'sort=n',
      'period=all',
    ]) {
      expect(requestPath('overview', query)).toBeNull()
    }
  })
  it('rounds decimal percentage ties only at display time', () => {
    expect([percent(0.4915), percent(0.6615), percent(0.49149), percent(1.125)]).toEqual([
      '49.2%',
      '66.2%',
      '49.1%',
      '112.5%',
    ])
  })
  it('distinguishes missing values from zero', () => {
    expect([percent(null), percent(0), usd(null), usd('0'), usd('0.000001')]).toEqual([
      '—',
      '0%',
      '—',
      '$0.00',
      '$0.000001',
    ])
  })
  it('discards old requests and drops data immediately on revocation', async () => {
    const pending = Promise.withResolvers<string>()
    const call = vi.mocked(apiFetch)
    call
      .mockReturnValueOnce(pending.promise)
      .mockResolvedValueOnce('second')
      .mockRejectedValueOnce(new Error('unavailable'))
    const { result, rerender } = renderHook(({ scope }) => useReport<string>('/test', scope, 0), {
      initialProps: { scope: 'first' },
    })
    rerender({ scope: 'second' })
    expect(call.mock.calls[0][1]?.signal?.aborted).toBe(true)
    await waitFor(() => expect(result.current.data).toBe('second'))
    pending.resolve('first')
    await pending.promise
    expect(result.current.data).toBe('second')
    rerender({ scope: 'revoked' })
    expect(result.current.data).toBeUndefined()
    await waitFor(() => expect(result.current.error).toBe(503))
  })
})

it('retries the same snapshot without unmounting the chart and discards it on denial', async () => {
  const call = vi.mocked(apiFetch)
  call.mockClear()
  const pending = Promise.withResolvers<string>()
  call.mockResolvedValueOnce('partial').mockReturnValueOnce(pending.promise)
  const { result } = renderHook(() => useReport<string>('/test?period=7d', 'user', 0))
  await waitFor(() => expect(result.current.data).toBe('partial'))
  const origin = result.current.key
  act(() => result.current.retryAt('2026-12-19T10:00:00Z', 'self'))
  await waitFor(() => expect(call).toHaveBeenCalledTimes(2))
  expect(call.mock.calls[1][0]).toBe('/test?period=7d&as_of=2026-12-19T10%3A00%3A00Z&scope=self')
  expect(result.current.data).toBe('partial')
  expect(result.current.key).toBe(origin)
  pending.reject(Object.assign(Object.create(ApiError.prototype), { status: 404 }))
  await waitFor(() => expect(result.current.error).toBe(404))
  expect(result.current.data).toBeUndefined()
})

it('keeps every date reachable and each chart target inside the measured panel', () => {
  for (const width of [180, 232, 310, 632, 1096, 1320]) {
    for (const count of [7, 13, 30, 90]) {
      const earlier: number[] = []
      for (let selected = count - 1; selected >= 0; ) {
        const { first, limit } = chartPage(count, selected, width)
        expect(limit).toBe(selected + 1)
        expect((limit - first) * 56).toBeLessThanOrEqual(width)
        for (let index = limit - 1; index >= first; index--) {
          expect(chartPage(count, index, width)).toEqual({ first, limit })
          earlier.push(index)
        }
        selected = first - 1
      }
      const later: number[] = []
      for (let selected = 0; selected < count; ) {
        const { first, limit } = chartPage(count, selected, width)
        expect(first).toBe(selected)
        for (let index = first; index < limit; index++) later.push(index)
        selected = limit
      }
      expect(later).toEqual(Array.from({ length: count }, (_, i) => i))
      expect(earlier.reverse()).toEqual(later)
    }
  }
})
