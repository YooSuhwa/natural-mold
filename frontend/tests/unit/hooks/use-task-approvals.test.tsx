import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'

import { useTaskApprovals } from '@/lib/hooks/use-approvals'

const list = vi.hoisted(() => vi.fn())
vi.mock('@/lib/api/approvals', () => ({
  approvalsApi: { list },
  emergencyStopsApi: {},
}))

function wrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>
  }
}

const request = { id: 'req-1', kind: 'tool', conversation_id: 'child-1' }

describe('useTaskApprovals', () => {
  beforeEach(() => {
    list.mockReset()
    vi.useFakeTimers({ shouldAdvanceTime: true })
  })
  afterEach(() => vi.useRealTimers())

  it('asks for the requests of one conversation and keeps asking while a task waits', async () => {
    // The task just started waiting; its request shows up a moment later.
    list.mockResolvedValueOnce({ items: [] }).mockResolvedValue({ items: [request] })
    const { result, rerender } = renderHook(({ on }) => useTaskApprovals('conv-1', on), {
      wrapper: wrapper(),
      initialProps: { on: true },
    })
    await waitFor(() => expect(list).toHaveBeenCalledTimes(1))
    expect(list).toHaveBeenLastCalledWith('pending', 'conv-1')
    expect(result.current.data).toEqual({ items: [] })

    await act(() => vi.advanceTimersByTimeAsync(3_000))
    await waitFor(() => expect(result.current.data).toEqual({ items: [request] }))
    // Found, but it may be decided elsewhere: polling goes on.
    await act(() => vi.advanceTimersByTimeAsync(3_000))
    await waitFor(() => expect(list).toHaveBeenCalledTimes(3))

    // No task waits any more: polling stops.
    rerender({ on: false })
    await act(() => vi.advanceTimersByTimeAsync(9_000))
    expect(list).toHaveBeenCalledTimes(3)
  })

  it('asks nothing while no task waits for approval', async () => {
    list.mockResolvedValue({ items: [request] })
    renderHook(() => useTaskApprovals('conv-1', false), { wrapper: wrapper() })
    await act(() => vi.advanceTimersByTimeAsync(9_000))
    expect(list).not.toHaveBeenCalled()
  })
})
