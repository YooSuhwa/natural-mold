import type {
  ActionRequest,
  DecisionType,
  ReviewConfig,
  StandardInterruptPayload,
} from '@/lib/types'
import { authRequiredAttempt, nativeAuthRequiredPayload } from './auth-required-interrupt'

export interface LangGraphInterruptLike {
  readonly id?: string
  readonly value?: unknown
  readonly interruptId?: string
  readonly payload?: unknown
  readonly namespace?: readonly unknown[]
  readonly ns?: readonly unknown[]
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function textValue(value: unknown): string | undefined {
  return typeof value === 'string' && value.trim() ? value : undefined
}

function arrayValue(value: unknown): readonly unknown[] | undefined {
  return Array.isArray(value) ? value : undefined
}

function recordValue(value: unknown): Record<string, unknown> | undefined {
  return isRecord(value) ? value : undefined
}

function namespaceValue(value: unknown): string[] | undefined {
  const raw = arrayValue(value)
  if (!raw) return undefined
  return raw.filter((item): item is string => typeof item === 'string')
}

function decisionType(value: unknown): DecisionType | null {
  switch (value) {
    case 'approve':
    case 'edit':
    case 'reject':
    case 'respond':
      return value
    default:
      return null
  }
}

function parseActionRequest(value: unknown): ActionRequest | null {
  if (!isRecord(value)) return null
  const name = textValue(value.name)
  if (!name) return null
  const args = recordValue(value.args) ?? {}
  const description = textValue(value.description)
  return {
    name,
    args,
    ...(description ? { description } : {}),
    ...(value.registered_tool === true ? { registered_tool: true } : {}),
    ...(textValue(value.tool_label) ? { tool_label: textValue(value.tool_label) } : {}),
    ...(textValue(value.account_label) ? { account_label: textValue(value.account_label) } : {}),
    ...(textValue(value.destination) ? { destination: textValue(value.destination) } : {}),
    ...(textValue(value.approval_reason)
      ? { approval_reason: textValue(value.approval_reason) }
      : {}),
    ...(value.cost_required === true || value.cost_preview != null
      ? { cost_required: true, cost_preview: value.cost_preview }
      : {}),
  }
}

function parseReviewConfig(value: unknown): ReviewConfig | null {
  if (!isRecord(value)) return null
  const actionName = textValue(value.action_name) ?? textValue(value.actionName)
  if (!actionName) return null
  const rawAllowed = arrayValue(value.allowed_decisions) ?? arrayValue(value.allowedDecisions) ?? []
  const allowed = rawAllowed
    .map((item) => decisionType(item))
    .filter((item): item is DecisionType => item !== null)
  if (allowed.length === 0) return null
  const sessionConsent = value.session_consent_eligible === true
  return sessionConsent
    ? { action_name: actionName, allowed_decisions: allowed, session_consent_eligible: true }
    : { action_name: actionName, allowed_decisions: allowed }
}

function actionRequests(value: Record<string, unknown>): ActionRequest[] | null {
  const raw = arrayValue(value.action_requests) ?? arrayValue(value.actionRequests)
  if (!raw) return null
  const parsed = raw
    .map((item) => parseActionRequest(item))
    .filter((item): item is ActionRequest => item !== null)
  return parsed.length > 0 ? parsed : null
}

function reviewConfigs(value: Record<string, unknown>): ReviewConfig[] | null {
  const raw = arrayValue(value.review_configs) ?? arrayValue(value.reviewConfigs)
  if (!raw) return null
  const parsed = raw
    .map((item) => parseReviewConfig(item))
    .filter((item): item is ReviewConfig => item !== null)
  return parsed.length > 0 ? parsed : null
}

function nativeAskUserPayload(
  interruptId: string,
  value: Record<string, unknown>,
  namespace: string[] | undefined,
): StandardInterruptPayload | null {
  if (value.type !== 'ask_user') return null
  const args = Object.fromEntries(Object.entries(value).filter(([key]) => key !== 'type'))
  const normalizedArgs =
    'mode' in args
      ? args
      : {
          question: textValue(args.question) ?? '',
          options: arrayValue(args.options) ?? [],
        }
  return withNamespace(
    {
      interrupt_id: interruptId,
      action_requests: [{ name: 'ask_user', args: normalizedArgs }],
      review_configs: [{ action_name: 'ask_user', allowed_decisions: ['respond'] }],
    },
    namespace,
  )
}

function interruptNamespace(
  interrupt: LangGraphInterruptLike,
  value: Record<string, unknown>,
): string[] | undefined {
  return (
    namespaceValue(interrupt.namespace) ??
    namespaceValue(interrupt.ns) ??
    namespaceValue(value.namespace) ??
    namespaceValue(value.ns)
  )
}

function withNamespace(
  payload: StandardInterruptPayload,
  namespace: string[] | undefined,
): StandardInterruptPayload {
  if (!namespace) return payload
  return { ...payload, namespace }
}

export function standardPayloadFromInterrupt(
  interrupt: LangGraphInterruptLike,
  index = 0,
): StandardInterruptPayload | null {
  const value = recordValue(interrupt.value) ?? recordValue(interrupt.payload)
  if (!value) return null
  const interruptId =
    textValue(interrupt.id) ??
    textValue(interrupt.interruptId) ??
    textValue(value.interrupt_id) ??
    textValue(value.interruptId) ??
    `interrupt-${index + 1}`
  const namespace = interruptNamespace(interrupt, value)
  const nativeAskUser = nativeAskUserPayload(interruptId, value, namespace)
  if (nativeAskUser) return nativeAskUser
  const nativeAuthRequired = nativeAuthRequiredPayload(interruptId, value)
  if (nativeAuthRequired) return withNamespace(nativeAuthRequired, namespace)
  const actions = actionRequests(value)
  const reviews = reviewConfigs(value)
  if (!actions || !reviews) return null
  return withNamespace(
    {
      interrupt_id: interruptId,
      action_requests: actions,
      review_configs: reviews,
    },
    namespace,
  )
}

export function standardPayloadsFromInterrupts(
  interrupts: readonly LangGraphInterruptLike[],
): StandardInterruptPayload[] {
  const byRequest = new Map<string, StandardInterruptPayload>()
  for (const [index, interrupt] of interrupts.entries()) {
    const payload = standardPayloadFromInterrupt(interrupt, index)
    if (!payload) continue
    const requestId = payload.auth_request_id ?? payload.interrupt_id
    const existing = byRequest.get(requestId)
    if (existing) {
      const previousAttempt = authRequiredAttempt(existing) ?? 0
      const attempt = authRequiredAttempt(payload) ?? 0
      if (previousAttempt > attempt) continue
      if (previousAttempt === attempt && existing.namespace && !payload.namespace) continue
    }
    byRequest.set(requestId, payload)
  }
  return [...byRequest.values()]
}
