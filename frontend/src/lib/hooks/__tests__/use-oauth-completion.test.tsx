import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { NextIntlClientProvider } from 'next-intl'
import type { ReactNode } from 'react'
import { toast } from 'sonner'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { credentialsApi } from '@/lib/api/credentials'
import { mcpApi } from '@/lib/api/mcp'
import messages from '../../../../messages/ko.json'
import { useOAuthAuthorize, useOAuthCompletion, useOAuthOutcome } from '../use-oauth-completion'

vi.mock('@/lib/api/credentials', () => ({
  credentialsApi: { startOAuth2: vi.fn() },
}))

vi.mock('@/lib/api/mcp', () => ({
  mcpApi: { list: vi.fn(async () => []), discover: vi.fn() },
}))

function wrapper(queryClient: QueryClient) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return (
      <NextIntlClientProvider locale="ko" messages={messages}>
        <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
      </NextIntlClientProvider>
    )
  }
}

function post(data: unknown, origin = window.location.origin) {
  act(() => {
    window.dispatchEvent(new MessageEvent('message', { data, origin }))
  })
}

const completed = (credentialId?: string) => ({ type: 'moldy.oauth.completed', credentialId })

describe('useOAuthCompletion', () => {
  let queryClient: QueryClient
  beforeEach(() => {
    queryClient = new QueryClient()
    vi.clearAllMocks()
  })

  it('reports the completion of its credential and refreshes credential and readiness data', () => {
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const onCompleted = vi.fn()
    renderHook(() => useOAuthCompletion({ credentialId: 'cred-1', onCompleted }), {
      wrapper: wrapper(queryClient),
    })

    post(completed('cred-1'))

    expect(onCompleted).toHaveBeenCalledWith('cred-1')
    const keys = invalidate.mock.calls.map(([filters]) => filters?.queryKey)
    expect(keys).toEqual(
      expect.arrayContaining([['credentials'], ['credentials', 'cred-1'], ['readiness']]),
    )
  })

  it('ignores other origins, other credentials and unrelated messages', () => {
    const onCompleted = vi.fn()
    renderHook(() => useOAuthCompletion({ credentialId: 'cred-1', onCompleted }), {
      wrapper: wrapper(queryClient),
    })

    post(completed('cred-1'), 'https://evil.example')
    post(completed('cred-2'))
    post({ type: 'something.else', credentialId: 'cred-1' })

    expect(onCompleted).not.toHaveBeenCalled()
  })

  it('keeps a connection profile callback separate from the current credential flow', () => {
    const onCompleted = vi.fn()
    renderHook(() => useOAuthCompletion({ credentialId: 'cred-1', onCompleted }), {
      wrapper: wrapper(queryClient),
    })
    post({ type: 'moldy.oauth.completed', connectionId: 'profile-1' })
    expect(onCompleted).not.toHaveBeenCalled()
  })

  it('accepts a message without a credential id for the pending flow', () => {
    const onCompleted = vi.fn()
    renderHook(() => useOAuthCompletion({ credentialId: 'cred-1', onCompleted }), {
      wrapper: wrapper(queryClient),
    })

    post(completed())

    expect(onCompleted).toHaveBeenCalledWith('cred-1')
  })

  it('ends the wait of its own credential when the sign-in fails', () => {
    const onCompleted = vi.fn()
    const onFailed = vi.fn()
    renderHook(() => useOAuthCompletion({ credentialId: 'cred-1', onCompleted, onFailed }), {
      wrapper: wrapper(queryClient),
    })
    const failed = { type: 'moldy.oauth.failed', credentialId: 'cred-1', reason: 'access_denied' }

    post(failed, 'https://evil.example')
    post({ ...failed, credentialId: 'cred-2' })
    expect(onFailed).not.toHaveBeenCalled()

    post(failed)
    expect(onFailed).toHaveBeenCalledOnce()
    expect(onCompleted).not.toHaveBeenCalled()
  })

  it('does not listen while disabled', () => {
    const onCompleted = vi.fn()
    renderHook(() => useOAuthCompletion({ credentialId: 'cred-1', enabled: false, onCompleted }), {
      wrapper: wrapper(queryClient),
    })

    post(completed('cred-1'))

    expect(onCompleted).not.toHaveBeenCalled()
  })
})

describe('useOAuthOutcome', () => {
  let queryClient: QueryClient
  beforeEach(() => {
    queryClient = new QueryClient()
    vi.clearAllMocks()
  })

  it('imports the tools of the MCP servers that use the connected account', async () => {
    vi.mocked(mcpApi.list).mockResolvedValue([
      { id: 'mine', credential_id: 'cred-1' },
      { id: 'other', credential_id: 'cred-2' },
    ] as Awaited<ReturnType<typeof mcpApi.list>>)
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    renderHook(() => useOAuthOutcome(), { wrapper: wrapper(queryClient) })

    post(completed('cred-1'))

    await waitFor(() =>
      expect(invalidate.mock.calls.map(([filters]) => filters?.queryKey)).toContainEqual([
        'mcp-servers',
      ]),
    )
    expect(vi.mocked(mcpApi.discover).mock.calls).toEqual([['mine']])
  })

  it.each([
    ['access_denied', messages.common.oauth.cancelled],
    ['server_error', messages.common.oauth.failed],
  ])('explains a sign-in that failed with %s', (reason, notice) => {
    const error = vi.spyOn(toast, 'error')
    renderHook(() => useOAuthOutcome(), { wrapper: wrapper(queryClient) })
    const failed = { type: 'moldy.oauth.failed', credentialId: 'cred-1', reason }

    post(failed, 'https://evil.example')
    expect(error).not.toHaveBeenCalled()

    post(failed)
    expect(error).toHaveBeenCalledExactlyOnceWith(notice)
  })
})

describe('useOAuthAuthorize', () => {
  beforeEach(() => vi.clearAllMocks())

  it('opens the popup first, then sends it to the authorization URL', async () => {
    const popup = { location: { href: 'about:blank' }, close: vi.fn(), focus: vi.fn() }
    const open = vi.spyOn(window, 'open').mockReturnValue(popup as unknown as Window)
    vi.mocked(credentialsApi.startOAuth2).mockResolvedValue({
      authorization_url: 'https://auth.example/authorize?x=1',
      state: 's',
    })
    const { result } = renderHook(() => useOAuthAuthorize(), {
      wrapper: wrapper(new QueryClient()),
    })

    let outcome: string | undefined
    await act(async () => {
      outcome = await result.current.authorize('cred-1')
    })

    expect(outcome).toBe('started')
    expect(open).toHaveBeenCalledWith('about:blank', 'moldy-oauth', expect.any(String))
    expect(credentialsApi.startOAuth2).toHaveBeenCalledWith('cred-1')
    expect(popup.location.href).toBe('https://auth.example/authorize?x=1')
    open.mockRestore()
  })

  it('sends a widened scope as the OAuth start body (1-A12)', async () => {
    const popup = { location: { href: 'about:blank' }, close: vi.fn(), focus: vi.fn() }
    vi.mocked(credentialsApi.startOAuth2).mockResolvedValue({
      authorization_url: 'https://auth.example/authorize',
      state: 's',
    })
    const { result } = renderHook(() => useOAuthAuthorize(), {
      wrapper: wrapper(new QueryClient()),
    })

    await act(async () => {
      await result.current.authorize('cred-1', popup as unknown as Window, undefined, {
        scope: 'read:page:confluence',
      })
    })

    expect(credentialsApi.startOAuth2).toHaveBeenCalledWith('cred-1', {
      scope: 'read:page:confluence',
    })
  })

  it('reports a blocked popup without starting the flow', async () => {
    const open = vi.spyOn(window, 'open').mockReturnValue(null)
    const { result } = renderHook(() => useOAuthAuthorize(), {
      wrapper: wrapper(new QueryClient()),
    })

    let outcome: string | undefined
    await act(async () => {
      outcome = await result.current.authorize('cred-1')
    })

    expect(outcome).toBe('blocked')
    expect(credentialsApi.startOAuth2).not.toHaveBeenCalled()
    open.mockRestore()
  })

  it('closes the popup when the start request fails', async () => {
    const popup = { location: { href: 'about:blank' }, close: vi.fn(), focus: vi.fn() }
    const open = vi.spyOn(window, 'open').mockReturnValue(popup as unknown as Window)
    vi.mocked(credentialsApi.startOAuth2).mockRejectedValue(new Error('nope'))
    const { result } = renderHook(() => useOAuthAuthorize(), {
      wrapper: wrapper(new QueryClient()),
    })

    let outcome: string | undefined
    await act(async () => {
      outcome = await result.current.authorize('cred-1')
    })

    expect(outcome).toBe('failed')
    expect(popup.close).toHaveBeenCalled()
    open.mockRestore()
  })

  it('preserves a reused popup if a superseded authorization fails later', async () => {
    const popup = { location: { href: 'about:blank' }, close: vi.fn(), focus: vi.fn() }
    const open = vi.spyOn(window, 'open').mockReturnValue(popup as unknown as Window)
    const pending = Promise.withResolvers<Awaited<ReturnType<typeof credentialsApi.startOAuth2>>>()
    vi.mocked(credentialsApi.startOAuth2)
      .mockReturnValueOnce(pending.promise)
      .mockResolvedValueOnce({ authorization_url: 'https://auth.example/newer', state: 'newer' })
    const { result } = renderHook(() => useOAuthAuthorize(), {
      wrapper: wrapper(new QueryClient()),
    })
    const canContinue = vi.fn().mockReturnValue(true)
    try {
      let first!: Promise<string>
      await act(async () => {
        first = result.current.authorize('first', undefined, canContinue)
      })
      canContinue.mockReturnValue(false)
      await act(async () => {
        expect(await result.current.authorize('second')).toBe('started')
      })
      await act(async () => {
        pending.reject(new Error('old request failed'))
        expect(await first).toBe('failed')
      })
      expect(popup.location.href).toBe('https://auth.example/newer')
      expect(popup.close).not.toHaveBeenCalled()
    } finally {
      open.mockRestore()
    }
  })
})
