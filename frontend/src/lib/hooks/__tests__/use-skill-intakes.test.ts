import { renderHook, waitFor, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createElement, type ReactNode } from 'react'
import { expect, test, vi } from 'vitest'
import { useIntakes } from '../use-skill-intakes'
const api = vi.hoisted(() => vi.fn())
vi.mock('@/lib/api/client', () => ({ apiFetch: api }))
vi.mock('@/lib/auth/session', () => ({ useSession: () => ({ data: { id: 'member' } }) }))
vi.mock('@/lib/hooks/use-organizations', () => ({
  useActiveOrganization: () => ({ activeOrganization: { id: 'org' } }),
}))

const id = '11111111-2222-4333-8444-555555555555'
function start() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const rows = Array.from({ length: 100 }, (_, i) => ({ id: 'item-' + i, state: 'inspecting' }))
  api.mockImplementation(async (path: string) => {
    if (path.endsWith('/capabilities')) return { mode: 'enforce' }
    if (path.endsWith('/' + id)) return { id, state: 'approved' }
    if (path.endsWith('&cursor=item-99'))
      return [
        { id, state: 'approved' },
        { id: 'older', state: 'ready' },
      ]
    return rows
  })
  const hook = renderHook(() => useIntakes(id), {
    wrapper: ({ children }: { children: ReactNode }) =>
      createElement(QueryClientProvider, { client }, children),
  })
  return { ...hook, client }
}
test('알림으로 연 이전 요청은 맨 앞에 한 번만 표시하고 다음 100건도 조회한다', async () => {
  const { result, client, unmount } = start()
  await waitFor(() => expect(result.current.data?.[0].id).toBe(id))
  expect(result.current.hasNextPage).toBe(true)
  await act(async () => {
    await result.current.fetchNextPage()
  })
  await waitFor(() => expect(result.current.data?.at(-1)?.id).toBe('older'))
  expect(result.current.data?.filter((row) => row.id === id)).toHaveLength(1)
  expect(result.current.hasNextPage).toBe(false)
  unmount()
  client.clear()
})
test('검사 중 조회 간격은 2초에서 10초까지 늘리고 완료되면 멈춘다', async () => {
  const { result, client, unmount } = start()
  await waitFor(() => expect(result.current.data?.length).toBeGreaterThan(0))
  const query = client
    .getQueryCache()
    .findAll()
    .find((item) => item.queryKey.includes('mine'))
  if (!query) throw new Error('요청 목록이 없습니다.')
  const interval = query.getObserversCount() && Reflect.get(query.options, 'refetchInterval')
  expect(interval(query)).toBe(2000)
  await act(async () => {
    await result.current.refetch()
  })
  expect(interval(query)).toBe(4000)
  for (let i = 0; i < 4; i++)
    await act(async () => {
      await result.current.refetch()
    })
  expect(interval(query)).toBe(10000)
  api.mockImplementation(async (path: string) =>
    path.endsWith(id) ? { id, state: 'approved' } : [],
  )
  await act(async () => {
    await result.current.refetch()
  })
  expect(interval(query)).toBe(false)
  unmount()
  client.clear()
})
