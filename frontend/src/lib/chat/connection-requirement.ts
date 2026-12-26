import { z } from 'zod'

import { ApiError } from '@/lib/api/errors'
import type { AgentReadiness } from '@/lib/types/readiness'

export const CONNECTION_REASONS = [
  'missing',
  'expired',
  'scope_upgrade',
  'owner_repair',
  'transient',
] as const
export type ConnectionReason = (typeof CONNECTION_REASONS)[number]

export const CONNECT_KINDS = ['oauth', 'binding', 'api_key', 'notify_owner', 'none'] as const
export type ConnectKind = (typeof CONNECT_KINDS)[number]

export const CONNECTION_RESOURCE_TYPES = ['mcp_server', 'tool', 'skill', 'provider'] as const
export type ConnectionResourceType = (typeof CONNECTION_RESOURCE_TYPES)[number]

export type ConnectionPhase = 'admission' | 'launch' | 'in_run'

export interface ConnectionRequirement {
  readonly version: 1
  readonly reason: ConnectionReason
  readonly phase: ConnectionPhase | null
  readonly required: boolean
  readonly resource: {
    readonly type: ConnectionResourceType
    readonly id: string | null
    readonly name: string
  }
  readonly tool_names: readonly string[]
  readonly fixable_by: 'me' | 'owner'
  readonly connect: {
    readonly kind: ConnectKind
    readonly provider_key?: string | null
    readonly profile_id?: string | null
    readonly credential_id: string | null
    readonly definition_key: string | null
    readonly scope: string | null
    readonly owner_notified: boolean
    readonly owner_has_credential: boolean
  }
}

const text = z.string().min(1)
const optionalText = text.nullish().catch(null)

const requirementSchema = z
  .object({
    version: z.literal(1),
    reason: z.enum(CONNECTION_REASONS),
    phase: z.enum(['admission', 'launch', 'in_run']).nullish().catch(null),
    required: z.boolean().catch(true),
    resource: z.object({
      type: z.enum(CONNECTION_RESOURCE_TYPES),
      id: optionalText,
      name: text,
    }),
    tool_names: z
      .array(z.unknown())
      .catch([])
      .default([])
      .transform((names) =>
        names.filter((name): name is string => typeof name === 'string' && name.length > 0),
      ),
    fixable_by: z.enum(['me', 'owner']),
    connect: z.object({
      kind: z.enum(CONNECT_KINDS),
      provider_key: optionalText,
      profile_id: text.nullish(),
      credential_id: optionalText,
      definition_key: optionalText,
      scope: optionalText,
      owner_notified: z.boolean().catch(false).default(false),
      owner_has_credential: z.boolean().catch(false).default(false),
    }),
  })
  .transform(
    (req): ConnectionRequirement => ({
      version: req.version,
      reason: req.reason,
      phase: req.phase ?? null,
      required: req.required,
      resource: { type: req.resource.type, id: req.resource.id ?? null, name: req.resource.name },
      tool_names: req.tool_names,
      fixable_by: req.fixable_by,
      connect: {
        kind: req.connect.kind,
        ...(req.resource.type === 'provider' && req.fixable_by === 'me'
          ? {
              provider_key: req.connect.provider_key ?? null,
              profile_id: req.connect.profile_id ?? null,
            }
          : {}),
        credential_id: req.fixable_by === 'me' ? (req.connect.credential_id ?? null) : null,
        definition_key: req.connect.definition_key ?? null,
        scope: req.fixable_by === 'me' ? (req.connect.scope ?? null) : null,
        owner_notified: req.connect.owner_notified,
        owner_has_credential: req.connect.owner_has_credential,
      },
    }),
  )

export function parseConnectionRequirement(raw: unknown): ConnectionRequirement | null {
  const parsed = requirementSchema.safeParse(raw)
  return parsed.success ? parsed.data : null
}

export function parseConnectionRequirementList(raw: unknown): ConnectionRequirement[] {
  if (!Array.isArray(raw)) return []
  return raw.flatMap((item) => {
    const parsed = parseConnectionRequirement(item)
    return parsed ? [parsed] : []
  })
}

export const connectionRequirementSchema = z.unknown().transform((value, ctx) => {
  const parsed = parseConnectionRequirement(value)
  if (!parsed) {
    ctx.addIssue({ code: 'custom', message: 'Invalid connection requirement' })
    return z.NEVER
  }
  return parsed
})

export const connectionRequirementListSchema = z.array(z.unknown()).transform((items) => {
  const parsed = parseConnectionRequirementList(items)
  return parsed.length > 0 ? parsed : undefined
})

export const connectionContainerSchema = z
  .object({ requirements: z.array(z.unknown()) })
  .transform(({ requirements }) => {
    const parsed = parseConnectionRequirementList(requirements)
    return parsed.length > 0 ? { requirements: parsed } : undefined
  })

function recordOf(value: unknown): Record<string, unknown> | null {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null
}

export function parseConnectionDetails(details: unknown): ConnectionRequirement[] {
  const connection = recordOf(recordOf(details)?.connection)
  return connection ? parseConnectionRequirementList(connection.requirements) : []
}

export function connectionRequirementsOf(error: unknown): ConnectionRequirement[] {
  return error instanceof ApiError ? parseConnectionDetails(error.details) : []
}

export function sortConnectionRequirements(
  requirements: readonly ConnectionRequirement[],
): ConnectionRequirement[] {
  return [...requirements].sort(
    (a, b) =>
      Number(b.required) - Number(a.required) || a.resource.name.localeCompare(b.resource.name),
  )
}

export function connectionRequirementKey(req: ConnectionRequirement, index: number): string {
  return [
    req.resource.type,
    req.resource.id ?? `#${index}`,
    req.reason,
    req.connect.kind,
    req.connect.credential_id ?? '',
    req.connect.scope ?? '',
    ...(req.resource.type === 'provider' ? [req.connect.profile_id ?? ''] : []),
  ].join(':')
}

export type ConnectionSurface = 'start' | 'failed' | 'inrun' | 'skipped' | 'noContinue'

export type ConnectionReasonCopyKey =
  | 'missing'
  | 'missingKey'
  | 'expired'
  | 'expiredKey'
  | 'scopeUpgrade'
  | 'ownerRepair'
  | 'ownerRepairManual'
  | 'ownerSetup'
  | 'transient'
  | 'optional'

export type ConnectionBodyKey =
  | ConnectionReasonCopyKey
  | 'noContinue'
  | 'noContinueKey'
  | 'noContinueOwner'
  | 'noContinueTransient'

export function connectionReasonCopyKey(
  req: ConnectionRequirement,
  surface: ConnectionSurface = 'start',
): ConnectionReasonCopyKey {
  const { reason, connect } = req
  if (
    surface === 'inrun' &&
    !req.required &&
    (reason === 'missing' || reason === 'expired' || reason === 'scope_upgrade')
  ) {
    return 'optional'
  }
  switch (reason) {
    case 'missing':
      return req.resource.type === 'skill' && connect.kind === 'api_key' ? 'missingKey' : 'missing'
    case 'expired':
      return connect.kind === 'api_key' ? 'expiredKey' : 'expired'
    case 'scope_upgrade':
      return 'scopeUpgrade'
    case 'transient':
      return 'transient'
    case 'owner_repair':
      if (connect.owner_notified) return 'ownerRepair'
      return connect.owner_has_credential ? 'ownerRepairManual' : 'ownerSetup'
  }
}

export function connectionBodyKey(
  req: ConnectionRequirement,
  surface: ConnectionSurface,
): ConnectionBodyKey {
  if (surface === 'noContinue') {
    if (req.reason === 'owner_repair') return 'noContinueOwner'
    if (req.reason === 'transient') return 'noContinueTransient'
    return connectionReasonCopyKey(req, surface) === 'missingKey' ? 'noContinueKey' : 'noContinue'
  }
  return connectionReasonCopyKey(req, surface)
}

export type SkippedItemKind = 'connect' | 'skippedTransient' | 'skippedOwner'

export function skippedItemKind(req: ConnectionRequirement): SkippedItemKind {
  if (req.reason === 'transient') return 'skippedTransient'
  if (req.reason === 'owner_repair' || req.fixable_by === 'owner') return 'skippedOwner'
  return 'connect'
}

export type ConnectionPrimaryAction =
  | 'oauth'
  | 'oauthReconnect'
  | 'oauthScope'
  | 'binding'
  | 'apiKey'
  | 'recheck'
  | 'retry'

export type BindableConnectionTarget = {
  readonly resourceType: 'tool' | 'mcp_server'
  readonly resourceId: string
  readonly resourceName: string
  readonly definitionKey: string | null
}

export interface ProviderConnectionTarget {
  resourceType: 'provider'
  resourceId: string
  resourceName: string
  providerKey: string
  definitionKey: string
  profileId: string | null
}

export function providerTargetOf(req: ConnectionRequirement): ProviderConnectionTarget | null {
  const { type, id, name } = req.resource
  const {
    provider_key: providerKey,
    definition_key: definitionKey,
    profile_id: profileId,
  } = req.connect
  if (type !== 'provider' || !id || req.fixable_by !== 'me' || req.connect.kind !== 'binding')
    return null
  if (!providerKey || providerKey === 'moldy' || !definitionKey) return null
  const [kind, provider, service, action, ...rest] = id.split(':')
  if (
    kind !== 'provider' ||
    provider !== providerKey ||
    service !== definitionKey ||
    !action ||
    rest.length
  )
    return null
  return {
    resourceType: type,
    resourceId: id,
    resourceName: name,
    providerKey,
    definitionKey,
    profileId: profileId ?? null,
  }
}

export function bindingTargetOf(req: ConnectionRequirement): BindableConnectionTarget | null {
  const { type, id, name } = req.resource
  if (!id || (type !== 'tool' && type !== 'mcp_server')) return null
  return {
    resourceType: type,
    resourceId: id,
    resourceName: name,
    definitionKey: req.connect.definition_key,
  }
}

export type SkillConnectionTarget = {
  readonly skillId: string
  readonly skillName: string
}

export function skillTargetOf(req: ConnectionRequirement): SkillConnectionTarget | null {
  const { type, id, name } = req.resource
  return type === 'skill' && id ? { skillId: id, skillName: name } : null
}

export function connectionPrimaryAction(req: ConnectionRequirement): ConnectionPrimaryAction {
  const { kind, credential_id } = req.connect
  if (req.fixable_by === 'owner' && kind !== 'none') return 'recheck'
  switch (kind) {
    case 'oauth':
      if (credential_id) {
        if (req.reason === 'scope_upgrade') return 'oauthScope'
        return req.reason === 'expired' ? 'oauthReconnect' : 'oauth'
      }
      return bindingTargetOf(req) ? 'binding' : 'recheck'
    case 'binding':
      return bindingTargetOf(req) || providerTargetOf(req) ? 'binding' : 'recheck'
    case 'api_key':
      return bindingTargetOf(req) || skillTargetOf(req) ? 'apiKey' : 'recheck'
    case 'notify_owner':
      return 'recheck'
    case 'none':
      return 'retry'
  }
}

export type ConnectionCheckFailedStatus =
  | 'checkFailedOauth'
  | 'checkFailedSetup'
  | 'checkFailedOwner'

export function checkFailedStatus(req: ConnectionRequirement): ConnectionCheckFailedStatus | null {
  return req.required ? failedStatusOf(req) : null
}

function failedStatusOf(req: ConnectionRequirement): ConnectionCheckFailedStatus | null {
  const action = connectionPrimaryAction(req)
  if (action === 'oauth' || action === 'oauthReconnect' || action === 'oauthScope') {
    return 'checkFailedOauth'
  }
  if (action === 'binding' || action === 'apiKey') return 'checkFailedSetup'
  if (action === 'retry') return null
  return 'checkFailedOwner'
}

export function refusalStatusOf(
  requirements: readonly ConnectionRequirement[],
): ConnectionCheckFailedStatus | null {
  const first = sortConnectionRequirements(requirements).find(
    (req) => req.required && req.reason !== 'transient',
  )
  return first ? checkFailedStatus(first) : null
}

export function hasApiKeyItem(requirements: readonly ConnectionRequirement[]): boolean {
  return requirements.some((req) => connectionPrimaryAction(req) === 'apiKey')
}

export type ConnectionItemState = 'ready' | 'pending' | 'unverifiable' | 'ignored'

export type ConnectionReadinessRead = 'ok' | 'failed' | 'none'

export function connectionItemState(
  req: ConnectionRequirement,
  readiness: AgentReadiness | null | undefined,
  options: { readonly surface: ConnectionSurface; readonly completed?: boolean },
): ConnectionItemState {
  if (req.reason === 'transient') return 'ignored'
  if (!req.required && options.surface !== 'inrun') return 'ignored'
  if (!req.resource.id) return options.surface === 'inrun' ? 'ignored' : 'unverifiable'
  if (req.resource.type === 'provider') return options.completed ? 'ready' : 'unverifiable'
  if (req.reason === 'scope_upgrade' || req.resource.type === 'skill') {
    return options.completed ? 'ready' : 'unverifiable'
  }
  if (!readiness) return 'unverifiable'
  const sameKind = readiness.items.filter((item) => item.kind === req.resource.type)
  const own = sameKind.find((item) => item.id === req.resource.id)
  if (own) return own.result === 'ready' ? 'ready' : 'pending'
  return sameKind.some((item) => !item.id && item.result === 'ready') ? 'ready' : 'unverifiable'
}

export interface ConnectionReadinessVerdict {
  readonly ready: boolean
  readonly pending: readonly ConnectionRequirement[]
  readonly unverifiable: readonly ConnectionRequirement[]
  readonly read: ConnectionReadinessRead
}

export function connectionReadinessVerdict(
  requirements: readonly ConnectionRequirement[],
  readiness: AgentReadiness | null | undefined,
  options: {
    readonly surface: ConnectionSurface
    readonly completed?: ReadonlySet<number>
    readonly read?: ConnectionReadinessRead
  },
): ConnectionReadinessVerdict {
  const pending: ConnectionRequirement[] = []
  const unverifiable: ConnectionRequirement[] = []
  requirements.forEach((req, index) => {
    const state = connectionItemState(req, readiness, {
      surface: options.surface,
      completed: options.completed?.has(index) ?? false,
    })
    if (state === 'pending') pending.push(req)
    if (state === 'unverifiable') unverifiable.push(req)
  })
  return {
    ready: pending.length === 0 && unverifiable.length === 0,
    pending,
    unverifiable,
    read: options.read ?? (readiness ? 'ok' : 'none'),
  }
}

function blocksRerun(req: ConnectionRequirement, read: ConnectionReadinessRead): boolean {
  if (req.reason === 'scope_upgrade') return true
  if (req.resource.type === 'skill') return false
  return !!req.resource.id && read !== 'none'
}

export function connectionRecheckOutcome(
  verdict: ConnectionReadinessVerdict,
  canRerun: boolean,
): 'rerun' | ConnectionCheckFailedStatus | 'checkUnavailable' | null {
  if (verdict.pending.length > 0) return failedStatusOf(verdict.pending[0])
  const blocking = verdict.unverifiable.filter((req) => blocksRerun(req, verdict.read))
  if (blocking.length === 0) {
    if (canRerun) return 'rerun'
    const [first] = verdict.unverifiable
    return first ? failedStatusOf(first) : null
  }
  if (verdict.read === 'failed' && blocking.some((req) => req.reason !== 'scope_upgrade')) {
    return 'checkUnavailable'
  }
  return failedStatusOf(blocking[0])
}

export function connectionCompletionStatus(
  req: ConnectionRequirement,
  verdict: ConnectionReadinessVerdict,
): ConnectionCheckFailedStatus | 'checkUnavailable' | null {
  if (verdict.pending.includes(req)) return failedStatusOf(req)
  if (
    verdict.read === 'failed' &&
    verdict.unverifiable.includes(req) &&
    !!req.resource.id &&
    req.reason !== 'scope_upgrade'
  ) {
    return 'checkUnavailable'
  }
  return null
}

export function connectionDefinitionKey(
  req: ConnectionRequirement,
  readiness: AgentReadiness | null | undefined,
): string | null {
  if (req.connect.definition_key) return req.connect.definition_key
  if (!req.resource.id || !readiness) return null
  const row = readiness.items.find(
    (item) => item.kind === req.resource.type && item.id === req.resource.id,
  )
  return row?.credential?.definition_key || null
}
