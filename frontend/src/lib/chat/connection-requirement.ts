import { z } from 'zod'

import { ApiError } from '@/lib/api/errors'
import type { AgentReadiness } from '@/lib/types/readiness'

/**
 * ConnectionRequirement v1, the one shape every surface reads (start-stage error details,
 * failed-run snapshot, skipped links, in-run interrupt items). Field names stay snake_case
 * like the wire, so parsing an already parsed value gives the same value back.
 */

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

export const CONNECTION_RESOURCE_TYPES = ['mcp_server', 'tool', 'skill'] as const
export type ConnectionResourceType = (typeof CONNECTION_RESOURCE_TYPES)[number]

export type ConnectionPhase = 'admission' | 'launch' | 'in_run'

export interface ConnectionRequirement {
  readonly version: 1
  readonly reason: ConnectionReason
  readonly phase: ConnectionPhase | null
  readonly required: boolean
  readonly resource: {
    readonly type: ConnectionResourceType
    /** Missing for owner items the viewer may not see; never match readiness by name. */
    readonly id: string | null
    readonly name: string
  }
  readonly tool_names: readonly string[]
  readonly fixable_by: 'me' | 'owner'
  readonly connect: {
    readonly kind: ConnectKind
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
        // Only the viewer's own items may carry a credential id or a widened scope.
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

/** Drops bad or unknown-version items one by one instead of rejecting the list. */
export function parseConnectionRequirementList(raw: unknown): ConnectionRequirement[] {
  if (!Array.isArray(raw)) return []
  return raw.flatMap((item) => {
    const parsed = parseConnectionRequirement(item)
    return parsed ? [parsed] : []
  })
}

/** Zod pieces for the snapshot schemas (chat-history-types.ts). */
export const connectionRequirementSchema = z.unknown().transform((value, ctx) => {
  const parsed = parseConnectionRequirement(value)
  if (!parsed) {
    ctx.addIssue({ code: 'custom', message: 'Invalid connection requirement' })
    return z.NEVER
  }
  return parsed
})

/** A bare list (message link `connectionSkipped`). Empty lists become undefined. */
export const connectionRequirementListSchema = z.array(z.unknown()).transform((items) => {
  const parsed = parseConnectionRequirementList(items)
  return parsed.length > 0 ? parsed : undefined
})

/** A `{requirements: [...]}` container (snapshot `connection`, error `details.connection`). */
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

/** `error.details` of a start-stage error → its requirements ([] when there is no card). */
export function parseConnectionDetails(details: unknown): ConnectionRequirement[] {
  const connection = recordOf(recordOf(details)?.connection)
  return connection ? parseConnectionRequirementList(connection.requirements) : []
}

/** Requirements carried by a thrown ApiError ([] for any other error, or an old server). */
export function connectionRequirementsOf(error: unknown): ConnectionRequirement[] {
  return error instanceof ApiError ? parseConnectionDetails(error.details) : []
}

/** Required items first, then by name. */
export function sortConnectionRequirements(
  requirements: readonly ConnectionRequirement[],
): ConnectionRequirement[] {
  return [...requirements].sort(
    (a, b) =>
      Number(b.required) - Number(a.required) || a.resource.name.localeCompare(b.resource.name),
  )
}

/** A React key; it is not used to match readiness. */
export function connectionRequirementKey(req: ConnectionRequirement, index: number): string {
  return [req.resource.type, req.resource.id ?? `#${index}`, req.reason, req.connect.kind].join(':')
}

// --- Copy selection --------------------------------------------------------------------------

/** Where a card is shown. */
export type ConnectionSurface = 'start' | 'failed' | 'inrun' | 'skipped' | 'noContinue'

/** `chat.connection.<key>.title|body` picked from the reason (and the card-copy conditions). */
export type ConnectionReasonCopyKey =
  | 'missing'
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
      return 'missing'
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
    return 'noContinue'
  }
  return connectionReasonCopyKey(req, surface)
}

/** One line of a skipped card: a connect button, or a fixed note without a button. */
export type SkippedItemKind = 'connect' | 'skippedTransient' | 'skippedOwner'

export function skippedItemKind(req: ConnectionRequirement): SkippedItemKind {
  if (req.reason === 'transient') return 'skippedTransient'
  if (req.reason === 'owner_repair' || req.fixable_by === 'owner') return 'skippedOwner'
  return 'connect'
}

// --- Primary action --------------------------------------------------------------------------

/** `chat.connection.action.<key>` of the primary button. */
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

/** The personal binding target of an item, only when the server named the resource id. */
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

export function connectionPrimaryAction(req: ConnectionRequirement): ConnectionPrimaryAction {
  const { kind, credential_id } = req.connect
  if (req.fixable_by === 'owner' && kind !== 'none') return 'recheck'
  switch (kind) {
    case 'oauth':
      if (credential_id) {
        if (req.reason === 'scope_upgrade') return 'oauthScope'
        return req.reason === 'expired' ? 'oauthReconnect' : 'oauth'
      }
      // No credential to sign in with: connect one through the personal binding dialog.
      return bindingTargetOf(req) ? 'binding' : 'recheck'
    case 'binding':
      return bindingTargetOf(req) ? 'binding' : 'recheck'
    case 'api_key':
      return bindingTargetOf(req) ? 'apiKey' : 'recheck'
    case 'notify_owner':
      return 'recheck'
    case 'none':
      return 'retry'
  }
}

/** `chat.connection.status.checkFailed*` for an item that is still not connected. */
export type ConnectionCheckFailedStatus =
  | 'checkFailedOauth'
  | 'checkFailedSetup'
  | 'checkFailedOwner'

/** `null` for an optional item or a transient one ("다시 시도"): neither is a check failure. */
export function checkFailedStatus(req: ConnectionRequirement): ConnectionCheckFailedStatus | null {
  if (!req.required) return null
  const action = connectionPrimaryAction(req)
  if (action === 'oauth' || action === 'oauthReconnect' || action === 'oauthScope') {
    return 'checkFailedOauth'
  }
  if (action === 'binding' || action === 'apiKey') return 'checkFailedSetup'
  if (action === 'retry') return null
  return 'checkFailedOwner'
}

/**
 * The status line of a card the server showed again after a refused re-run: the check-failed
 * copy of the first required item that is not transient, or `null`.
 */
export function refusalStatusOf(
  requirements: readonly ConnectionRequirement[],
): ConnectionCheckFailedStatus | null {
  const first = sortConnectionRequirements(requirements).find(
    (req) => req.required && req.reason !== 'transient',
  )
  return first ? checkFailedStatus(first) : null
}

/** Whether a card registers a key, so it warns not to paste it into the chat. */
export function hasApiKeyItem(requirements: readonly ConnectionRequirement[]): boolean {
  return requirements.some((req) => connectionPrimaryAction(req) === 'apiKey')
}

// --- Readiness (decision 3) ------------------------------------------------------------------

export type ConnectionItemState = 'ready' | 'pending' | 'unverifiable' | 'ignored'

/** How readiness was read: `none` when there is no agent to read it for. */
export type ConnectionReadinessRead = 'ok' | 'failed' | 'none'

/**
 * Whether one item is done.
 * - `ignored`: does not gate a re-run (optional, transient, and for in-run items without id).
 * - `ready`: readiness lists the same kind and id with `result==='ready'` (never by name); a
 *   viewer without config access sees a ready item only as an id-less count row, so when the id
 *   is no longer listed, a ready count row of the same kind counts too. A scope upgrade is ready
 *   only once its OAuth completion arrived (`completed`).
 * - `pending`: readiness lists the same kind and id with another result.
 * - `unverifiable`: the card cannot tell (no resource id, a scope upgrade without completion,
 *   no readiness, or the id is neither listed nor counted ready).
 */
export function connectionItemState(
  req: ConnectionRequirement,
  readiness: AgentReadiness | null | undefined,
  options: { readonly surface: ConnectionSurface; readonly completed?: boolean },
): ConnectionItemState {
  if (!req.required || req.reason === 'transient') return 'ignored'
  if (!req.resource.id) return options.surface === 'inrun' ? 'ignored' : 'unverifiable'
  if (req.reason === 'scope_upgrade') return options.completed ? 'ready' : 'unverifiable'
  if (!readiness) return 'unverifiable'
  const sameKind = readiness.items.filter((item) => item.kind === req.resource.type)
  const own = sameKind.find((item) => item.id === req.resource.id)
  if (own) return own.result === 'ready' ? 'ready' : 'pending'
  return sameKind.some((item) => !item.id && item.result === 'ready') ? 'ready' : 'unverifiable'
}

export interface ConnectionReadinessVerdict {
  /** Every gating item is verified ready. */
  readonly ready: boolean
  /** Items readiness says are still not connected. */
  readonly pending: readonly ConnectionRequirement[]
  /** Items the card cannot verify (see `connectionItemState`). */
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

/** An unverifiable item the card itself must explain instead of re-running. */
function blocksRerun(req: ConnectionRequirement, read: ConnectionReadinessRead): boolean {
  // Readiness cannot see a scope; only its OAuth completion counts.
  if (req.reason === 'scope_upgrade') return true
  // Without an agent there is no readiness to read, so the server decides, as for no-id items.
  return !!req.resource.id && read !== 'none'
}

/**
 * What "다시 확인" does when the verdict is not ready: `rerun` only when nothing is pending and
 * every unverifiable item has no resource id (decision 2); otherwise the status line to show.
 */
export function connectionRecheckOutcome(
  verdict: ConnectionReadinessVerdict,
  canRerun: boolean,
): 'rerun' | ConnectionCheckFailedStatus | 'checkUnavailable' | null {
  if (verdict.pending.length > 0) return checkFailedStatus(verdict.pending[0])
  const blocking = verdict.unverifiable.filter((req) => blocksRerun(req, verdict.read))
  if (blocking.length === 0) {
    if (canRerun) return 'rerun'
    const [first] = verdict.unverifiable
    return first ? checkFailedStatus(first) : null
  }
  if (verdict.read === 'failed' && blocking.some((req) => req.reason !== 'scope_upgrade')) {
    return 'checkUnavailable'
  }
  return checkFailedStatus(blocking[0])
}

/** The status line after one item's connect flow finished and readiness was read. */
export function connectionCompletionStatus(
  req: ConnectionRequirement,
  verdict: ConnectionReadinessVerdict,
): ConnectionCheckFailedStatus | 'checkUnavailable' | null {
  if (verdict.pending.includes(req)) return checkFailedStatus(req)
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

/**
 * The credential definition of a binding or key item. In-run items may come without one; then
 * the readiness row with the same kind and id names it (`connect_by_me` rows carry it).
 */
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
