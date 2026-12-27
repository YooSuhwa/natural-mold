import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { NextIntlClientProvider } from 'next-intl'
import type { ReactNode } from 'react'
import { ApiError } from '@/lib/api/errors'
import { useBuilderSessionLauncher } from '@/lib/hooks/use-skill-builder'
import messages from '../../../messages/ko.json'

const { push, start, showError } = vi.hoisted(() => ({
  push: vi.fn(),
  start: vi.fn(),
  showError: vi.fn(),
}))
vi.mock('next/navigation', () => ({ useRouter: () => ({ push }) }))
vi.mock('sonner', () => ({ toast: { error: showError } }))
vi.mock('@/lib/api/skill-builder', () => ({ skillBuilderApi: { start } }))

function setup() {
  const client = new QueryClient()
  return renderHook(
    () => ({ list: useBuilderSessionLauncher(), toolbar: useBuilderSessionLauncher() }),
    {
      wrapper: ({ children }: { children: ReactNode }) => (
        <NextIntlClientProvider locale="ko" messages={messages}>
          <QueryClientProvider client={client}>{children}</QueryClientProvider>
        </NextIntlClientProvider>
      ),
    },
  )
}

beforeEach(() => {
  vi.resetAllMocks()
  window.history.replaceState(null, '', '/skills')
})

it.each(['create', 'improve'] as const)(
  'explains the missing company model and permits retry for %s',
  async (mode: 'create' | 'improve') => {
    start
      .mockRejectedValueOnce(new ApiError(409, 'SYSTEM_LLM_NOT_CONFIGURED', 'model missing'))
      .mockResolvedValueOnce({ id: 'ready' })
    const { result } = setup()
    const launch = () =>
      mode === 'create'
        ? result.current.list.startCreate('회의록 정리')
        : result.current.toolbar.startImprove('memo')
    await act(async () => {
      expect(await launch()).toBe(false)
    })
    expect(showError).toHaveBeenCalledWith(
      '스킬 빌더를 사용하려면 회사 관리자가 서비스 LLM에서 기본 텍스트 모델을 설정해야 합니다.',
    )
    expect(push).not.toHaveBeenCalled()
    await act(async () => {
      expect(await launch()).toBe(true)
    })
    expect(push).toHaveBeenCalledWith('/skills/builder/ready')
  },
)

it.each([new ApiError(403, 'FORBIDDEN', 'access denied'), new Error('connection lost')])(
  'preserves the general error for unrelated start failures (%s)',
  async (error: Error) => {
    start.mockRejectedValueOnce(error)
    const { result } = setup()
    await act(async () => {
      expect(await result.current.list.startCreate('회의록 정리')).toBe(false)
    })
    expect(showError).toHaveBeenCalledWith('빌더 세션을 시작하지 못했습니다.')
    expect(push).not.toHaveBeenCalled()
  },
)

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
