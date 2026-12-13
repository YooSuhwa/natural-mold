import { act, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Suspense } from 'react'
import { afterEach, expect, it, vi } from 'vitest'
import SharedConversationPage from '@/app/shared/[shareId]/page'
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

it('discards a hidden public transcript and waits for fresh authorization before redisplay', async () => {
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
      hidden.mockReturnValue(state)
      document.dispatchEvent(new Event('visibilitychange'))
    })
  change(true)
  expect(screen.queryByText('Private transcript')).toBeNull()
  change(false)
  expect(request).toHaveBeenCalledTimes(2)
  expect(screen.queryByText('Private transcript')).toBeNull()
  await act(async () => deny(new Error('revoked')))
  expect(await screen.findByText('error.title')).toBeVisible()
  expect(screen.queryByText('Private transcript')).toBeNull()
})
