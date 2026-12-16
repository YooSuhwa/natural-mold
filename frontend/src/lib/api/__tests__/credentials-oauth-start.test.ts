import { afterEach, describe, expect, it, vi } from 'vitest'

import { credentialsApi } from '../credentials'

function respond() {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ authorization_url: 'https://auth.example', state: 's' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    ),
  )
}

describe('credentialsApi.startOAuth2', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('sends the widened scope as the request body (1-A12)', async () => {
    respond()
    await credentialsApi.startOAuth2('cred-1', { scope: 'read:page:confluence' })
    const [url, init] = vi.mocked(fetch).mock.calls[0]
    expect(String(url)).toContain('/api/oauth2-credential/auth/cred-1')
    expect(init?.method).toBe('POST')
    expect(JSON.parse(String(init?.body))).toEqual({ scope: 'read:page:confluence' })
  })

  it('keeps the body-less start when there is no scope', async () => {
    respond()
    await credentialsApi.startOAuth2('cred-1')
    expect(vi.mocked(fetch).mock.calls[0][1]?.body).toBeUndefined()
  })
})
