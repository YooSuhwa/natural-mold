import { useSyncExternalStore } from 'react'
import type { ConnectionRequirement } from '@/lib/chat/connection-requirement'
import type { McpAppRouteContext } from './metadata'

const NONE: readonly ConnectionRequirement[] = []
const refused = new Map<string, readonly ConnectionRequirement[]>()
const listeners = new Set<() => void>()

function keyOf(conversationId: string, context: McpAppRouteContext): string {
  return JSON.stringify([conversationId, context.runId, context.toolCallId])
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

export function noteMcpAppCallConnection(
  conversationId: string,
  context: McpAppRouteContext,
  requirements: readonly ConnectionRequirement[],
): void {
  const key = keyOf(conversationId, context)
  if (requirements.length === 0) {
    if (!refused.delete(key)) return
  } else {
    refused.set(key, requirements)
  }
  for (const listener of listeners) listener()
}

export function useMcpAppCallConnection(
  conversationId: string,
  context: McpAppRouteContext,
): readonly ConnectionRequirement[] {
  const key = keyOf(conversationId, context)
  return useSyncExternalStore(
    subscribe,
    () => refused.get(key) ?? NONE,
    () => NONE,
  )
}
