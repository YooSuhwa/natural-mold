import type { ReactNode } from 'react'
import type { EnrichedPartState, PartState } from '@assistant-ui/react'
import { isGroupableTool } from '@/lib/chat/tool-group-meta'

export const GROUP_TOOL_PREFIX = 'group-tool:'

const APPROVAL_TOOL = 'request_approval'

function approvalInterruptSuffix(part: PartState): string {
  if (part.type !== 'tool-call' || part.toolName !== APPROVAL_TOOL) return ''
  const id = (part.args as Record<string, unknown> | undefined)?.hitl_interrupt_id
  return typeof id === 'string' && id ? `:${id}` : ''
}

export function groupAssistantParts(part: PartState): readonly [`group-${string}`] | null {
  if (part.type === 'tool-call' && isGroupableTool(part.toolName)) {
    return [
      `${GROUP_TOOL_PREFIX}${part.toolName}${approvalInterruptSuffix(part)}` as `group-${string}`,
    ]
  }
  return null
}

export type GroupToolNode = {
  readonly type: `group-${string}`
  readonly status?: { type?: string }
  readonly indices: readonly number[]
}

export type GroupedRenderInfo = {
  readonly part: GroupToolNode | EnrichedPartState | { readonly type: 'indicator' }
  readonly children: ReactNode
}

export function isGroupToolNode(part: { readonly type: string }): part is GroupToolNode {
  return part.type.startsWith(GROUP_TOOL_PREFIX)
}

export function groupToolName(node: GroupToolNode): string {
  const raw = node.type.slice(GROUP_TOOL_PREFIX.length)
  if (raw.startsWith(`${APPROVAL_TOOL}:`)) return APPROVAL_TOOL
  return raw
}
