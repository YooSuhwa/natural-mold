import { csrfStore } from './csrf'
import { authGate } from './session-gate'
import { withOrgScopeSignal } from './org-scope-signal'

import { ApiError, throwApiError } from './api-errors'

const CONFIGURED_API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL || 'http://localhost:8001'
const LOOPBACK_HOSTS = new Set(['localhost', '127.0.0.1'])

function resolveApiBase(configuredBase: string): string {
  if (typeof window === 'undefined') return configuredBase
  if (configuredBase === '/') return window.location.origin
  try {
    const url = new URL(configuredBase)
    const appHost = window.location.hostname
    if (LOOPBACK_HOSTS.has(url.hostname) && LOOPBACK_HOSTS.has(appHost)) {
      url.hostname = appHost
    }
    return url.toString().replace(/\/$/, '')
  } catch {
    return configuredBase
  }
}

const API_BASE = resolveApiBase(CONFIGURED_API_BASE)

// Endpoints that own the auth lifecycle themselves. Logout is the only
// asymmetry: it still needs CSRF (cross-origin POST shouldn't force-logout)
// but must skip the 401 → refresh chain (refresh attempt with an already-
// expired token would just fire the session-expired toast mid-logout).
// Add new auth endpoints here — both arrays derive from this base.
const AUTH_PREAUTH_ENDPOINTS = [
  '/api/auth/login',
  '/api/auth/register',
  '/api/auth/refresh',
] as const
const CSRF_SKIP_ENDPOINTS = AUTH_PREAUTH_ENDPOINTS
const REFRESH_SKIP_ENDPOINTS = [...AUTH_PREAUTH_ENDPOINTS, '/api/auth/logout'] as const

/** HTTP methods considered state-changing for CSRF purposes. */
const MUTATION_METHODS = new Set(['POST', 'PATCH', 'PUT', 'DELETE'])

interface RefreshBody {
  csrf_token?: string
}

// ------------------------------ refresh dedup ------------------------------

type AuthRecoveryState = 'refreshing' | 'recovered' | 'denied'
type RecoveryHandler = (state: AuthRecoveryState) => void
const recoveryHandlers = new Set<RecoveryHandler>()
let refreshPromise: Promise<boolean> | null = null

/** A reader may suspend its current requests while cookie authentication is being restored. */
export function subscribeAuthRecovery(handler: RecoveryHandler): () => void {
  recoveryHandlers.add(handler)
  if (refreshPromise) handler('refreshing')
  return () => { recoveryHandlers.delete(handler) }
}

function notifyRecovery(state: AuthRecoveryState): void {
  for (const handler of [...recoveryHandlers]) {
    try {
      handler(state)
    } catch (error) {
      console.error('Auth recovery listener failed', error)
    }
  }
}

// After a refresh failure (401/429/network), refuse new attempts for this
// window so dozens of concurrent useQuery hooks don't pound /refresh and
// trip the rate limiter — each fresh attempt would just keep returning 401
// since the refresh cookie itself is stale. Cleared on a successful login.
const REFRESH_FAIL_BACKOFF_MS = 5_000
let lastRefreshFailureAt = 0

export function resetRefreshBackoff(): void {
  lastRefreshFailureAt = 0
}

async function tryRefresh(): Promise<boolean> {
  if (refreshPromise) return refreshPromise
  if (Date.now() - lastRefreshFailureAt < REFRESH_FAIL_BACKOFF_MS) {
    return false
  }
  // Publish the shared flight before suspending readers. A reader may abort its
  // initiating request as soon as it hears about the 401.
  const flight = Promise.resolve().then(async (): Promise<boolean> => {
    try {
      const res = await fetch(`${API_BASE}/api/auth/refresh`, {
        method: 'POST',
        credentials: 'include',
      })
      if (!res.ok) {
        lastRefreshFailureAt = Date.now()
        return false
      }
      const body = (await res.json().catch(() => null)) as RefreshBody | null
      if (body?.csrf_token) csrfStore.set(body.csrf_token)
      return true
    } catch {
      lastRefreshFailureAt = Date.now()
      return false
    }
  }).then((recovered) => {
    refreshPromise = null
    notifyRecovery(recovered ? 'recovered' : 'denied')
    return recovered
  })
  refreshPromise = flight
  notifyRecovery('refreshing')
  return flight
}

// ------------------------------ session-expired hook ----------------------

type SessionExpiredHandler = () => void

/** Registered by the QueryProvider on the client. Invoked exactly once per
 *  unrecoverable 401 chain (refresh failed) so the UI can clear cache +
 *  toast + redirect to /login. */
export function setSessionExpiredHandler(handler: SessionExpiredHandler | null): void {
  authGate.setHandler(handler)
}

export function fireSessionExpired(): void {
  authGate.fire()
}

export function resetSessionExpiredFlag(): void {
  authGate.reset()
}

// ------------------------------ core fetch ---------------------------------

function matchesEndpoint(path: string, list: readonly string[]): boolean {
  return list.some((p) => path === p || path.startsWith(`${p}?`))
}

function buildHeaders(method: string, path: string, init?: HeadersInit): Headers {
  const headers = new Headers(init)
  if (!headers.has('Content-Type')) headers.set('Content-Type', 'application/json')

  const upper = method.toUpperCase()
  if (MUTATION_METHODS.has(upper) && !matchesEndpoint(path, CSRF_SKIP_ENDPOINTS)) {
    const csrf = csrfStore.get()
    if (csrf && !headers.has('X-CSRF-Token')) {
      headers.set('X-CSRF-Token', csrf)
    }
  }
  return headers
}

/** Run ``send`` once, retry once after a successful ``/refresh`` if the
 *  response was 401. Endpoints that own the refresh lifecycle skip the
 *  retry (login/register/refresh/logout). If refresh fails, signal the
 *  session-expired latch so the UI surfaces the redirect exactly once.
 *
 *  POST/PATCH/DELETE retry is safe because FastAPI's ``get_current_user``
 *  dependency runs *before* the route handler — a 401 means the request
 *  never touched the resource, so re-sending after a refresh cannot
 *  double-apply the mutation. (Without that invariant we would have to
 *  serialise non-idempotent mutations through a different path.) */
async function withAuthRetry(
  path: string, signal: AbortSignal | null | undefined, send: () => Promise<Response>,
): Promise<Response> {
  const response = await send()
  if (response.status !== 401 || matchesEndpoint(path, REFRESH_SKIP_ENDPOINTS)) {
    return response
  }
  signal?.throwIfAborted()
  if (await tryRefresh()) {
    signal?.throwIfAborted()
    return send()
  }
  fireSessionExpired()
  return response
}

/** Return the authenticated response as a stream. The caller owns its body. */
export async function apiFetchResponse(path: string, options?: RequestInit): Promise<Response> {
  const method = (options?.method ?? 'GET').toUpperCase()
  // Computed once: a 401 → refresh → retry stays on the issuing org generation.
  const signal = withOrgScopeSignal(path, options?.signal)
  const send = (): Promise<Response> =>
    fetch(`${API_BASE}${path}`, {
      ...options,
      method,
      credentials: 'include',
      headers: buildHeaders(method, path, options?.headers),
      signal,
    })

  return withAuthRetry(path, signal, send)
}

export async function apiFetch<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await apiFetchResponse(path, options)
  if (!response.ok) await throwApiError(response, 'UNKNOWN_ERROR')
  if (response.status === 204) return undefined as T
  // A body-less 202 (e.g. an access request on a hidden resource, plan 8.4) has no JSON.
  if (response.status === 202) {
    const text = await response.text()
    return (text ? JSON.parse(text) : undefined) as T
  }
  return response.json()
}

export async function apiFetchText(path: string, options?: RequestInit): Promise<string> {
  const response = await apiFetchResponse(path, options)
  if (!response.ok) await throwApiError(response, 'UNKNOWN_ERROR')
  return response.text()
}

/**
 * Fetch a binary body (artifact bytes, downloads) with cookie auth, the same
 * 401 → refresh → retry semantics and structured error parsing as
 * ``apiFetch``, linked to the active organization's abort signal (plan 13.10).
 * Accepts an API path or an absolute URL on ``API_BASE``.
 */
export async function apiFetchBinary(pathOrUrl: string, signal?: AbortSignal): Promise<Blob> {
  const url = pathOrUrl.startsWith('/') ? `${API_BASE}${pathOrUrl}` : pathOrUrl
  const path = pathOrUrl.startsWith(API_BASE) ? pathOrUrl.slice(API_BASE.length) : pathOrUrl
  const scopedSignal = withOrgScopeSignal(path, signal)
  const send = (): Promise<Response> =>
    fetch(url, {
      method: 'GET',
      credentials: 'include',
      signal: scopedSignal,
    })

  const response = await withAuthRetry(path, scopedSignal, send)
  if (!response.ok) await throwApiError(response, 'UNKNOWN_ERROR')
  return response.blob()
}

/**
 * Upload a ``FormData`` payload (multipart/form-data) with cookie auth,
 * CSRF header, and the same 401 → refresh → retry semantics as ``apiFetch``.
 *
 * ``apiFetch`` can't be reused here because it stamps
 * ``Content-Type: application/json`` which clobbers the multipart boundary
 * the browser auto-generates for ``FormData``.
 */
export async function apiUpload<T>(
  path: string,
  formData: FormData,
  signal?: AbortSignal,
): Promise<T> {
  const scopedSignal = withOrgScopeSignal(path, signal)
  const send = (): Promise<Response> => {
    const headers: Record<string, string> = {}
    const csrf = csrfStore.get()
    if (csrf) headers['X-CSRF-Token'] = csrf
    return fetch(`${API_BASE}${path}`, {
      method: 'POST',
      credentials: 'include',
      headers,
      body: formData,
      signal: scopedSignal,
    })
  }

  const response = await withAuthRetry(path, scopedSignal, send)
  if (!response.ok) await throwApiError(response, 'UPLOAD_ERROR')
  if (response.status === 204) return undefined as T
  return response.json()
}

export { API_BASE, ApiError }
