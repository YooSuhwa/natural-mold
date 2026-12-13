import { afterEach, describe, expect, it } from 'vitest'
import { http, HttpResponse } from 'msw'
import { server } from '../../setup'
import { notifyAccessChange } from '@moldy/room-client/access-change'
import { authApi } from '@/lib/api/auth'
import { resetRefreshBackoff, resetSessionExpiredFlag } from '@/lib/api/client'
import { csrfStore } from '@/lib/auth/csrf'

const root = 'http://localhost:8001/api/auth'
afterEach(() => {
  csrfStore.clear()
  resetRefreshBackoff()
  resetSessionExpiredFlag()
})
function scenario(status: number, code: string, nextContext = 'a'.repeat(64), refresh = 200) {
  const calls: string[] = []
  const posts: Array<[string | null, string | null]> = []
  const context = 'a'.repeat(64)
  server.use(
    http.get(root + '/me', () => {
      const first = calls.length === 0
      calls.push('me')
      return HttpResponse.json(
        { id: 'person' },
        { headers: { 'X-Logout-Context': first ? context : nextContext } },
      )
    }),
    http.post(root + '/logout', ({ request }) => {
      calls.push('logout')
      posts.push([request.headers.get('X-Logout-Context'), request.headers.get('X-CSRF-Token')])
      return posts.length === 1
        ? HttpResponse.json({ error: { code, message: 'no' } }, { status })
        : HttpResponse.json({ ok: true })
    }),
    http.post(root + '/refresh', () => {
      calls.push('refresh')
      return HttpResponse.json({ csrf_token: 'second' }, { status: refresh })
    }),
  )
  csrfStore.set('first')
  return { calls, posts, context }
}
describe('session-bound logout', () => {
  it.each([
    [401, 'expired'],
    [403, 'csrf_mismatch'],
  ] as const)('renews once on %i %s', async (status, code) => {
    const { calls, posts, context } = scenario(status, code)
    const actor = await authApi.me()
    await expect(authApi.logout(actor.id)).resolves.toEqual({ ok: true })
    expect(calls).toEqual(['me', 'logout', 'refresh', 'me', 'logout'])
    expect(posts).toEqual([
      [context, 'first'],
      [context, 'second'],
    ])
  })
  it.each([
    [403, 'forbidden'],
    [500, 'unexpected'],
  ] as const)('preserves failure on %i', async (status, code) => {
    const { calls } = scenario(status, code)
    const actor = await authApi.me()
    await expect(authApi.logout(actor.id)).rejects.toBeTruthy()
    expect(calls).toEqual(['me', 'logout'])
  })
  it('does not log out the next sign-in for the same user', async () => {
    const { calls } = scenario(401, 'expired', 'b'.repeat(64))
    const actor = await authApi.me()
    await expect(authApi.logout(actor.id)).rejects.toMatchObject({
      code: 'logout_context_mismatch',
    })
    expect(calls).toEqual(['me', 'logout', 'refresh', 'me'])
  })
  it('can immediately end the current login after switching organizations', async () => {
    const { calls } = scenario(401, 'expired')
    const actor = await authApi.me()
    notifyAccessChange('organization')
    await expect(authApi.logout(actor.id)).resolves.toEqual({ ok: true })
    expect(calls).toEqual(['me', 'logout', 'refresh', 'me', 'logout'])
  })
  it('still stops logout after a new login notification', async () => {
    const { calls } = scenario(401, 'expired')
    const actor = await authApi.me()
    notifyAccessChange()
    await expect(authApi.logout(actor.id)).rejects.toMatchObject({ code: 'logout_context_mismatch' })
    expect(calls).toEqual(['me'])
  })
  it('requires another explicit action when the session has no logout context', async () => {
    const calls: string[] = []
    server.use(
      http.get(root + '/me', () => {
        calls.push('me')
        return HttpResponse.json({ id: 'person' })
      }),
      http.post(root + '/logout', () => {
        calls.push('logout')
        return HttpResponse.json({ ok: true })
      }),
    )
    const actor = await authApi.me()
    await expect(authApi.logout(actor.id)).rejects.toMatchObject({ code: 'confirm_logout' })
    expect(calls).toEqual(['me', 'me'])
    await expect(authApi.logout(actor.id)).resolves.toEqual({ ok: true })
    expect(calls).toEqual(['me', 'me', 'logout'])
  })
  it('does not retry after server failure during refresh', async () => {
    const { calls } = scenario(401, 'expired', undefined, 503)
    const actor = await authApi.me()
    await expect(authApi.logout(actor.id)).rejects.toBeTruthy()
    expect(calls).toEqual(['me', 'logout', 'refresh'])
    expect(csrfStore.get()).toBe('first')
  })
})
