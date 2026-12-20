import { versionProtectedUrl } from './protected-urls'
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

const AUTH_PREAUTH_ENDPOINTS = [
  '/api/auth/login',
  '/api/auth/register',
  '/api/auth/register/confirm',
  '/api/auth/register/resend',
  '/api/auth/password-reset/request',
  '/api/auth/password-reset/confirm',
  '/api/auth/refresh',
] as const
const CSRF_SKIP_ENDPOINTS = AUTH_PREAUTH_ENDPOINTS
const REFRESH_SKIP_ENDPOINTS = [...AUTH_PREAUTH_ENDPOINTS, '/api/auth/logout'] as const

const MUTATION_METHODS = new Set(['POST', 'PATCH', 'PUT', 'DELETE'])

interface RefreshBody {
  csrf_token?: string
}


type AuthRecoveryState = 'refreshing' | 'recovered' | 'denied'
type RecoveryHandler = (state: AuthRecoveryState) => void
const recoveryHandlers = new Set<RecoveryHandler>()
type RefreshResult = 'renewed' | 'expired' | 'unavailable' | 'invalid'
let refreshPromise: Promise<RefreshResult> | null = null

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

const REFRESH_FAIL_BACKOFF_MS = 5_000
let lastRefreshFailureAt = 0

export function resetRefreshBackoff(): void {
  lastRefreshFailureAt = 0
}

export async function refreshForLogout(): Promise<RefreshResult> {
  if (refreshPromise) return refreshPromise
  if (Date.now() - lastRefreshFailureAt < REFRESH_FAIL_BACKOFF_MS) return 'unavailable'
  const flight = Promise.resolve().then(async (): Promise<RefreshResult> => {
    try {
      const res = await fetch(`${API_BASE}/api/auth/refresh`, {
        method: 'POST',
        credentials: 'include',
      })
      if (!res.ok) return res.status === 401 ? 'expired' : 'unavailable'
      const body = (await res.json().catch(() => null)) as RefreshBody | null
      if (typeof body?.csrf_token !== 'string' || !body.csrf_token) return 'invalid'
      csrfStore.set(body.csrf_token)
      return 'renewed'
    } catch {
      return 'unavailable'
    }
  }).then((result) => {
    refreshPromise = null
    if (result === 'expired' || result === 'unavailable') lastRefreshFailureAt = Date.now()
    notifyRecovery(result === 'renewed' || result === 'invalid' ? 'recovered' : 'denied')
    return result
  })
  refreshPromise = flight
  notifyRecovery('refreshing')
  return flight
}

async function tryRefresh(): Promise<boolean> {
  const result = await refreshForLogout()
  return result === 'renewed' || result === 'invalid'
}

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

export async function apiFetchResponse(path: string, options?: RequestInit): Promise<Response> {
  const method = (options?.method ?? 'GET').toUpperCase()
  const signal = withOrgScopeSignal(path, options?.signal)
  const url = API_BASE + path
  const send = (): Promise<Response> =>
    fetch(method === 'GET' ? versionProtectedUrl(url, API_BASE) : url, {
      ...options,
      method,
      credentials: 'include',
      headers: buildHeaders(method, path, options?.headers),
      signal,
    })

  return withAuthRetry(path, signal, send)
}

async function finishNoContent<T>(response: Response): Promise<T> {
  if (response.body) await response.text()
  return undefined as T
}

export async function apiFetch<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await apiFetchResponse(path, options)
  if (!response.ok) await throwApiError(response, 'UNKNOWN_ERROR')
  if (response.status === 204) return finishNoContent<T>(response)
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
    fetch(versionProtectedUrl(url, API_BASE), {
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
  requestKey?: string,
  method: 'POST' | 'PUT' = 'POST',
  ifMatch?: string,
): Promise<T> {
  const scopedSignal = withOrgScopeSignal(path, signal)
  const send = (): Promise<Response> => {
    const headers: Record<string, string> = {}
    if (requestKey) headers['Idempotency-Key'] = requestKey
    if (ifMatch) headers['If-Match'] = ifMatch
    const csrf = csrfStore.get()
    if (csrf) headers['X-CSRF-Token'] = csrf
    return fetch(`${API_BASE}${path}`, {
      method,
      credentials: 'include',
      headers,
      body: formData,
      signal: scopedSignal,
    })
  }

  const response = await withAuthRetry(path, scopedSignal, send)
  if (!response.ok) await throwApiError(response, 'UPLOAD_ERROR')
  if (response.status === 204) return finishNoContent<T>(response)
  return response.json()
}

export { API_BASE, ApiError, throwApiError }
