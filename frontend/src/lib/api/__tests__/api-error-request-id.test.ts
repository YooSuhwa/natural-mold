import { afterEach, describe, expect, it, vi } from 'vitest'

import { ApiError, apiFetch } from '@/lib/api/client'

afterEach(() => vi.unstubAllGlobals())

describe('request number of a failed call', () => {
  it.each([
    [{ 'X-Request-Id': 'req-483' }, 'req-483'],
    [{}, null],
  ])('keeps the server log number from %o', async (headers, expected) => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => Response.json({ error: { code: 'BOOM' } }, { status: 500, headers })),
    )

    const error = await apiFetch('/api/agents').catch((reason: unknown) => reason)

    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ status: 500, code: 'BOOM', requestId: expected })
  })
})
