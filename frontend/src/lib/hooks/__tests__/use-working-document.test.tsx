import { renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { expect, it, vi } from 'vitest'
import { useWorkingDocument, workingKey } from '../use-working-document'

const load = vi.hoisted(() => vi.fn())
vi.mock('@/lib/api/client', () => ({ apiFetch: load }))
vi.mock('@/lib/chat/use-document-uploads', () => ({
  useDocumentCapabilities: () => ({ data: { editor_protocol: 1, revisions: true } }),
}))

it('shares the active version read when the conversion menu opens and refreshes after a run', async () => {
  const cache = new QueryClient()
  cache.setQueryData(workingKey('chat'), { generation: 1, document: null })
  const reads: AbortSignal[] = []
  const pending = Promise.withResolvers<{ generation: number; document: null }>()
  load.mockImplementation((_path, { signal }) => {
    reads.push(signal)
    return pending.promise
  })
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={cache}>{children}</QueryClientProvider>
  )
  const composer = renderHook(({ running }) => useWorkingDocument('chat', running), {
    wrapper,
    initialProps: { running: true },
  })
  const menu = renderHook(() => useWorkingDocument('chat'), { wrapper })
  expect(reads).toHaveLength(1)
  expect(reads[0].aborted).toBe(false)
  pending.resolve({ generation: 2, document: null })
  await waitFor(() =>
    expect(cache.getQueryData(workingKey('chat'))).toEqual({ generation: 2, document: null }),
  )
  composer.rerender({ running: false })
  await waitFor(() => expect(load).toHaveBeenCalledTimes(2))
  menu.unmount()
  composer.unmount()
  cache.clear()
})

it('keeps the working generation when asking for a second format of the same file', async () => {
  const cache = new QueryClient()
  const link = { id: 'form', version_id: 'v2' }
  const current = {
    generation: 7,
    document: {
      ...link,
      name: '신청서.hwpx',
      version_number: 2,
      current: true,
      policy: 'follow',
      edit_target_id: null,
    },
  }
  load.mockReset().mockResolvedValue(current)
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={cache}>{children}</QueryClientProvider>
  )
  const menu = renderHook(() => useWorkingDocument('forms'), { wrapper })
  await waitFor(() => expect(menu.result.current.loaded).toBe(true))
  await menu.result.current.action.mutateAsync(link)
  const writes = () => load.mock.calls.filter(([, options]) => options.method === 'PUT')
  expect(writes()).toHaveLength(0)
  expect(menu.result.current.reference?.working_generation).toBe(7)
  await menu.result.current.action.mutateAsync({ ...link, version_id: 'v3' })
  expect(writes()).toHaveLength(1)
  menu.unmount()
  cache.clear()
})

it.each(['session', 'organization'])(
  'discards a late document link after changing %s',
  async (change) => {
    const { beginOrgSwitch, finishOrgSwitch } = await import('@moldy/room-client/org-scope-signal')
    const { notifyAccessChange } = await import('@moldy/room-client/access-change')
    const pending = Promise.withResolvers<unknown>()
    const cache = new QueryClient()
    const key = workingKey('chat')
    load
      .mockReset()
      .mockImplementation((_path, opts) =>
        opts.method === 'PUT'
          ? pending.promise
          : Promise.resolve({ generation: 1, document: null }),
      )
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={cache}>{children}</QueryClientProvider>
    )
    const menu = renderHook(() => useWorkingDocument('chat'), { wrapper })
    await waitFor(() => expect(menu.result.current.loaded).toBe(true))
    const saving = menu.result.current.action.mutateAsync({ id: 'file', version_id: 'v2' })
    await waitFor(() =>
      expect(load.mock.calls.some(([, opts]) => opts.method === 'PUT')).toBe(true),
    )
    menu.unmount()
    if (change === 'organization') {
      beginOrgSwitch()
      cache.clear()
      finishOrgSwitch()
    } else {
      notifyAccessChange()
      cache.clear()
    }
    pending.resolve({ generation: 2, document: { name: 'previous-organization.pdf' } })
    await saving
    expect(cache.getQueryData(key)).toBeUndefined()
  },
)
