import { accessRevision } from '@moldy/room-client/access-change'
import type { User } from '@/lib/types/user'
import {
  API_BASE,
  ApiError,
  apiFetch,
  apiFetchResponse,
  fireSessionExpired,
  refreshForLogout,
  throwApiError,
} from './client'

type Login = { user: string; context: string | null; revision: number; confirmed?: boolean }
let login: Login | null = null
export function forgetLogin() {
  login = null
}

async function snapshot(response: Response, revision: number) {
  if (!response.ok) await throwApiError(response, 'SESSION_CHECK_FAILED')
  const user: User = await response.json()
  if (!user?.id) throw new Error('Missing user')
  const identity = { user: user.id, context: response.headers.get('X-Logout-Context'), revision }
  return { user, identity }
}

export async function readSession() {
  const revision = accessRevision()
  const { user, identity } = await snapshot(await apiFetchResponse('/api/auth/me'), revision)
  if (revision === accessRevision() && typeof window !== 'undefined') login = identity
  return user
}

function changed(): never {
  throw new ApiError(403, 'logout_context_mismatch', 'Login changed')
}

async function recheck(revision: number) {
  const res = await fetch(API_BASE + '/api/auth/me', { credentials: 'include', cache: 'no-store' })
  if (revision !== accessRevision()) changed()
  if (res.status === 401) {
    fireSessionExpired()
    throw new ApiError(401, 'session_expired', 'Login expired')
  }
  return (await snapshot(res, revision)).identity
}

export function logoutDestination(value?: string | null) {
  if (!value) return '/login'
  try {
    const url = new URL(value)
    if (
      url.protocol === 'https:' &&
      !url.username &&
      !url.password &&
      url.searchParams.get('post_logout_redirect_uri') === window.location.origin + '/login'
    )
      return url.href
  } catch {
    return '/login'
  }
  return '/login'
}

export async function logout(userId?: string) {
  const start = login
  const revision = accessRevision()
  if (start && (start.user !== userId || start.revision !== revision)) changed()
  if (!start || (!start.context && !start.confirmed)) {
    const verified = await recheck(revision)
    if (verified.user !== userId || revision !== accessRevision() || start !== login) changed()
    login = { ...verified, confirmed: true }
    throw new ApiError(409, 'confirm_logout', 'Confirm current login')
  }
  const send = async () => {
    if (accessRevision() !== revision) changed()
    const result = await apiFetch<{ ok: boolean; idp_logout_url?: string | null }>(
      '/api/auth/logout',
      {
        method: 'POST',
        headers: start.context ? { 'X-Logout-Context': start.context } : undefined,
      },
    )
    if (result?.ok !== true) throw new Error('Logout not acknowledged')
    return result
  }
  try {
    return await send()
  } catch (error) {
    if (
      !start.context ||
      !(error instanceof ApiError) ||
      !(error.status === 401 || (error.status === 403 && error.code === 'csrf_mismatch'))
    )
      throw error
    if (accessRevision() !== revision) changed()
    const refreshed = await refreshForLogout()
    if (refreshed === 'unavailable' || refreshed === 'invalid') throw error
    const current = await recheck(revision)
    if (refreshed === 'expired' || current.context !== start.context || current.user !== start.user)
      changed()
    return send()
  }
}
