import {
  parseConnectionRequirement,
  type ConnectionReason,
  type ConnectionRequirement,
} from '@/lib/chat/connection-requirement'
import type { Decision, InterruptPayload, StandardInterruptPayload } from '@/lib/types'

export const AUTH_REQUIRED_ACTION = 'moldy_auth_required'
export const AUTH_REQUIRED_RESPONSES = ['retry', 'skip', 'cancel'] as const
export type AuthRequiredResponse = (typeof AUTH_REQUIRED_RESPONSES)[number]

export type AuthConnectKind = 'oauth' | 'api_key' | 'binding'

export interface AuthRequiredItem {
  readonly resourceName: string
  readonly toolNames: readonly string[]
  readonly fixableBy: 'me' | 'owner'
  readonly credentialId: string | null
  readonly connectKind: AuthConnectKind | null
  /**
   * The item's `connection` (ConnectionRequirement v1) when the server sent one, otherwise the
   * same shape built from the old fields above (old servers), without a resource id.
   */
  readonly requirement: ConnectionRequirement
}

function connectKindOf(value: unknown): AuthConnectKind | null {
  const kind = isRecord(value) ? value.kind : null
  return kind === 'oauth' || kind === 'api_key' || kind === 'binding' ? kind : null
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function legacyReason(reason: unknown, fixableBy: 'me' | 'owner'): ConnectionReason {
  if (fixableBy === 'owner') return 'owner_repair'
  return reason === 'expired' || reason === 'scope_upgrade' ? reason : 'missing'
}

/** An old-server item has no resource id, so it is never matched against readiness. */
function legacyRequirement(
  value: Record<string, unknown>,
  item: Omit<AuthRequiredItem, 'requirement'>,
  reason: unknown,
): ConnectionRequirement {
  const scope = isRecord(value.connect) ? value.connect.scope : null
  const mine = item.fixableBy === 'me'
  return {
    version: 1,
    reason: legacyReason(reason, item.fixableBy),
    phase: 'in_run',
    required: true,
    resource: {
      type: value.resource_type === 'mcp_server' ? 'mcp_server' : 'tool',
      id: null,
      name: item.resourceName,
    },
    tool_names: item.toolNames,
    fixable_by: item.fixableBy,
    connect: {
      kind: mine ? (item.connectKind ?? 'binding') : 'notify_owner',
      credential_id: mine ? item.credentialId : null,
      definition_key: null,
      scope: mine && typeof scope === 'string' && scope ? scope : null,
      // Old servers notified the owner of every owner item.
      owner_notified: !mine,
      owner_has_credential: false,
    },
  }
}

function parseItem(value: unknown, reason: unknown): AuthRequiredItem | null {
  if (!isRecord(value)) return null
  const name = typeof value.resource_name === 'string' ? value.resource_name : ''
  if (!name) return null
  const tools = Array.isArray(value.tool_names)
    ? value.tool_names.filter((tool): tool is string => typeof tool === 'string')
    : []
  const item = {
    resourceName: name,
    toolNames: tools,
    fixableBy: value.fixable_by === 'owner' ? 'owner' : 'me',
    credentialId:
      typeof value.credential_id === 'string' && value.credential_id ? value.credential_id : null,
    connectKind: connectKindOf(value.connect),
  } as const
  return {
    ...item,
    requirement:
      parseConnectionRequirement(value.connection) ?? legacyRequirement(value, item, reason),
  }
}

export function authRequiredItems(args: unknown): AuthRequiredItem[] {
  if (!isRecord(args) || !Array.isArray(args.items)) return []
  return args.items
    .map((item) => parseItem(item, args.reason))
    .filter((item): item is AuthRequiredItem => item !== null)
}

export function nativeAuthRequiredPayload(
  interruptId: string,
  value: Record<string, unknown>,
): StandardInterruptPayload | null {
  if (value.type !== 'auth_required') return null
  const reason = typeof value.reason === 'string' ? value.reason : 'auth_needed'
  const items = Array.isArray(value.items) ? value.items : []
  const attempt = typeof value.attempt === 'number' ? value.attempt : 1
  return {
    interrupt_id: interruptId,
    ...(typeof value.auth_request_id === 'string' && value.auth_request_id
      ? { auth_request_id: value.auth_request_id }
      : {}),
    native: 'auth_required',
    action_requests: [{ name: AUTH_REQUIRED_ACTION, args: { reason, items, attempt } }],
    review_configs: [{ action_name: AUTH_REQUIRED_ACTION, allowed_decisions: ['respond'] }],
  }
}

export function toStandardInterruptPayload(data: InterruptPayload): StandardInterruptPayload {
  if (!('type' in data)) return data
  const empty = { interrupt_id: data.interrupt_id, action_requests: [], review_configs: [] }
  return nativeAuthRequiredPayload(data.interrupt_id, { ...data }) ?? empty
}

export function authRequiredDecision(
  response: AuthRequiredResponse,
  attempt: number | undefined,
): Decision {
  return {
    type: 'respond',
    message: response,
    ...(attempt !== undefined && { attempt }),
  }
}

function attemptOf(args: Record<string, unknown> | undefined): number | null {
  return typeof args?.attempt === 'number' ? args.attempt : null
}

export function authRequiredAttempt(payload: StandardInterruptPayload): number | null {
  return payload.native === 'auth_required' ? attemptOf(payload.action_requests[0]?.args) : null
}

export function interruptIdentity(payload: StandardInterruptPayload): string {
  const attempt = authRequiredAttempt(payload)
  return attempt === null ? payload.interrupt_id : `${payload.interrupt_id}#${attempt}`
}

export function resolvedIdentity(name: string, args: Record<string, unknown>): string {
  const id = String(args.hitl_interrupt_id ?? '')
  const attempt = name === AUTH_REQUIRED_ACTION ? attemptOf(args) : null
  return attempt === null ? id : `${id}#${attempt}`
}
