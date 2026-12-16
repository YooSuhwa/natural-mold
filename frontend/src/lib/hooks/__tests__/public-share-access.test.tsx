import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Suspense } from 'react'
import { afterEach, expect, it, vi } from 'vitest'
import SharedConversationPage from '@/app/shared/[shareId]/page'
import { ApiError } from '@/lib/api/errors'
import { sharesApi } from '@/lib/api/shares'
import type { SharedConversationView } from '@/lib/types/share'

vi.mock('@/components/chat/moldy-chat', () => ({ MoldyChat: () => null }))
vi.mock('@/components/chat/moldy-shared-transcript', () => ({ isVisibleInPublic: () => true }))
vi.mock('next-intl', () => ({
  useLocale: () => 'ko',
  useTranslations: () => (key: string) => key,
}))

afterEach(() => {
  vi.restoreAllMocks()
})

it.each(['visibility', 'history'])(
  'discards a hidden public transcript and waits for fresh authorization after %s restoration',
  async (source) => {
    const request = vi.spyOn(sharesApi, 'getPublic')
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
    const data = {
      share_token: 'example',
      traces: [],
      conversation_title: 'Private transcript',
      agent: { name: 'Test agent', image_url: '/api/agents/private/image', description: null },
      messages: [],
      conversation_created_at: '2026-12-01T00:00:00Z',
      shared_at: '2026-12-01T00:00:00Z',
    } satisfies SharedConversationView
    let deny!: (error: Error) => void
    request.mockResolvedValueOnce(data).mockImplementationOnce(
      () =>
        new Promise((_, reject) => {
          deny = reject
        }),
    )
    const params = Promise.resolve({ shareId: 'example' })
    const client = new QueryClient()
    await act(async () => {
      render(
        <QueryClientProvider client={client}>
          <Suspense>
            <SharedConversationPage params={params} />
          </Suspense>
        </QueryClientProvider>,
      )
    })
    expect(await screen.findByText('Private transcript')).toBeVisible()
    expect(screen.queryByRole('img', { name: 'Test agent' })).toBeNull()
    const change = (state: boolean) =>
      act(() => {
        if (source === 'history') {
          window.dispatchEvent(
            new PageTransitionEvent(state ? 'pagehide' : 'pageshow', { persisted: true }),
          )
          return
        }
        hidden.mockReturnValue(state)
        document.dispatchEvent(new Event('visibilitychange'))
      })
    change(true)
    expect(screen.queryByText('Private transcript')).toBeNull()
    change(false)
    expect(request).toHaveBeenCalledTimes(2)
    expect(screen.queryByText('Private transcript')).toBeNull()
    await act(async () => deny(new ApiError(404, 'not_found', 'revoked')))
    expect(await screen.findByText('error.title')).toBeVisible()
    expect(screen.queryByText('Private transcript')).toBeNull()
  },
)

it('hides a visible transcript on window refocus and allows retry only for temporary errors', async () => {
  const request = vi.spyOn(sharesApi, 'getPublic')
  vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
  request
    .mockResolvedValueOnce({
      share_token: 'example',
      traces: [],
      conversation_title: 'Visible before refocus',
      agent: { name: 'Agent', image_url: null, description: null },
      messages: [],
      conversation_created_at: '2026-12-01T00:00:00Z',
      shared_at: '2026-12-01T00:00:00Z',
    })
    .mockRejectedValueOnce(new TypeError('offline'))
    .mockRejectedValueOnce(new ApiError(404, 'not_found', 'revoked'))
  const params = Promise.resolve({ shareId: 'example' })
  const client = new QueryClient()
  await act(async () => {
    render(
      <QueryClientProvider client={client}>
        <Suspense>
          <SharedConversationPage params={params} />
        </Suspense>
      </QueryClientProvider>,
    )
  })
  expect(await screen.findByText('Visible before refocus')).toBeVisible()
  fireEvent.focus(window)
  await waitFor(() => expect(request).toHaveBeenCalledTimes(2))
  const retry = await screen.findByRole('button', { name: 'error.retry' })
  expect(screen.queryByText('Visible before refocus')).toBeNull()
  fireEvent.click(retry)
  expect(await screen.findByText('error.title')).toBeVisible()
  expect(screen.queryByRole('button', { name: 'error.retry' })).toBeNull()
  expect(screen.queryByText('Visible before refocus')).toBeNull()
  expect(request).toHaveBeenCalledTimes(3)
})
