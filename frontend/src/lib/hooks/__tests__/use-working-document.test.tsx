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
