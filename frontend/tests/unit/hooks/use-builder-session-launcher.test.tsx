import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { useBuilderSessionLauncher } from '@/lib/hooks/use-skill-builder'

const { push, start } = vi.hoisted(() => ({ push: vi.fn(), start: vi.fn() }))
vi.mock('next/navigation', () => ({ useRouter: () => ({ push }) }))
vi.mock('next-intl', () => ({ useTranslations: () => (key: string) => key }))
vi.mock('@/lib/api/skill-builder', () => ({ skillBuilderApi: { start } }))

function setup() {
  const client = new QueryClient()
  return renderHook(
    () => ({ list: useBuilderSessionLauncher(), toolbar: useBuilderSessionLauncher() }),
    {
      wrapper: ({ children }: { children: ReactNode }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    },
  )
}

beforeEach(() => {
  vi.resetAllMocks()
  window.history.replaceState(null, '', '/skills')
})

it('submits only once when two launchers are clicked in the same tick', async () => {
  start.mockResolvedValue({ id: 'new' })
  const { result } = setup()
  await act(async () => {
    const outcomes = await Promise.all([
      result.current.list.startImprove('a'),
      result.current.toolbar.startImprove('a'),
    ])
    expect(outcomes).toEqual([true, false])
  })
  expect(start).toHaveBeenCalledTimes(1)
  expect(push).toHaveBeenCalledExactlyOnceWith('/skills/builder/new')
})

it('keeps the current page when the user navigated during the request', async () => {
  let finish!: (session: { id: string }) => void
  start.mockImplementation(
    () =>
      new Promise((resolve) => {
        finish = resolve
      }),
  )
  const { result } = setup()
  let pending!: Promise<boolean>
  act(() => {
    pending = result.current.list.startImprove('a')
  })
  await waitFor(() => expect(start).toHaveBeenCalledOnce())
  window.history.replaceState(null, '', '/skills?selected=b')
  await act(async () => {
    finish({ id: 'new' })
    expect(await pending).toBe(true)
  })
  expect(push).not.toHaveBeenCalled()
})
