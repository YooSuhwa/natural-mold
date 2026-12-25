import { ApiError } from './errors'

export type ApiErrorUiKind =
  | 'unauthenticated'
  | 'permission_required'
  | 'capability_required'
  | 'org_access_denied'
  | 'tenant_suspended'
  | 'not_found'
  | 'agent_not_ready'
  | 'quota_exceeded'
  | 'authz_unavailable'
  | 'unknown'

export interface ApiErrorUiState {
  kind: ApiErrorUiKind
  error: ApiError | null
  requestable: boolean
  capability: string | null
  agentId: string | null
  retryable: boolean
}

const RETRYABLE: ReadonlySet<ApiErrorUiKind> = new Set([
  'authz_unavailable',
  'quota_exceeded',
  'unknown',
])

function detail(error: ApiError, key: string): string | null {
  const value = error.details?.[key]
  return typeof value === 'string' ? value : null
}

export function isNotFoundError(error: unknown): error is ApiError {
  return error instanceof ApiError && error.status === 404 && /not_found$/i.test(error.code)
}

export function isSkillHeldError(error: unknown): boolean {
  return error instanceof ApiError && error.code === 'skill_held'
}

export function isTemporaryError(error: unknown): boolean {
  if (!(error instanceof ApiError)) return true
  return error.status >= 500 || error.status === 408 || error.status === 429
}

const CODE_KINDS: ReadonlySet<string> = new Set<ApiErrorUiKind>([
  'permission_required',
  'capability_required',
  'org_access_denied',
  'tenant_suspended',
  'agent_not_ready',
  'quota_exceeded',
  'authz_unavailable',
])

function kindOf(error: ApiError): ApiErrorUiKind {
  if (CODE_KINDS.has(error.code)) return error.code as ApiErrorUiKind
  if (error.status === 401) return 'unauthenticated'
  if (error.status === 429) return 'quota_exceeded'
  if (isNotFoundError(error)) return 'not_found'
  return 'unknown'
}

export function mapApiErrorToUiState(error: unknown): ApiErrorUiState {
  const apiError = error instanceof ApiError ? error : null
  const kind = apiError ? kindOf(apiError) : 'unknown'
  return {
    kind,
    error: apiError,
    requestable: kind === 'permission_required' && apiError?.details?.request_access !== false,
    capability: apiError && kind === 'capability_required' ? detail(apiError, 'capability') : null,
    agentId: apiError && kind === 'agent_not_ready' ? detail(apiError, 'agent_id') : null,
    retryable: RETRYABLE.has(kind),
  }
}
