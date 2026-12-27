import type { RequestableType } from '@/lib/types/access-request'
import type { ReadinessItem, ReadinessKind, ReadinessOverall } from '@/lib/types/readiness'

export type ReadinessItemAction =
  | {
      readonly type: 'bind'
      readonly resourceType: 'tool' | 'mcp_server'
      readonly resourceId: string
      readonly resourceName: string
      readonly definitionKey: string | null
    }
  | { readonly type: 'credentials' }
  | { readonly type: 'settings'; readonly agentId: string }
  | { readonly type: 'notify' }
  | {
      readonly type: 'request'
      readonly resourceType: RequestableType
      readonly resourceId: string
      readonly resourceName: string | null
    }

const REQUESTABLE: Partial<Record<ReadinessKind, RequestableType>> = {
  tool: 'tool',
  skill: 'skill',
  mcp_server: 'mcp_server',
  sub_agent: 'agent',
}

export function keyMisplaced(item: ReadinessItem): boolean {
  return item.action?.type === 'choose_model_key'
}

export function readinessItemAction(
  item: ReadinessItem,
  agentId: string,
): ReadinessItemAction | null {
  if (item.result === 'connect_by_me') {
    if (keyMisplaced(item)) return { type: 'settings', agentId: item.agent_id ?? agentId }
    const bindable = item.kind === 'tool' || item.kind === 'mcp_server'
    if (bindable && item.id && item.credential?.mode === 'per_user') {
      return {
        type: 'bind',
        resourceType: item.kind === 'tool' ? 'tool' : 'mcp_server',
        resourceId: item.id,
        resourceName: item.name ?? '',
        definitionKey: item.credential.definition_key ?? null,
      }
    }
    return { type: 'credentials' }
  }
  if (item.result === 'owner_must_connect') return keyMisplaced(item) ? null : { type: 'notify' }
  if (item.result === 'no_permission' && item.action?.type === 'request_access') {
    const requestable = REQUESTABLE[item.kind]
    if (item.id && requestable) {
      return {
        type: 'request',
        resourceType: requestable,
        resourceId: item.id,
        resourceName: item.name ?? null,
      }
    }
    return { type: 'request', resourceType: 'agent', resourceId: agentId, resourceName: null }
  }
  return null
}

export function onlySkillTools(items: readonly ReadinessItem[]): readonly ReadinessItem[] {
  const wrong = items.filter((item) => item.result !== 'ready')
  return wrong.every((item) => item.kind === 'skill_tool') ? wrong : []
}

export function canStart(overall: ReadinessOverall): boolean {
  return overall === 'ready' || overall === 'limited'
}

export function pendingConnections(items: readonly ReadinessItem[]): number {
  return items.filter((item) => item.required && item.result === 'connect_by_me').length
}
