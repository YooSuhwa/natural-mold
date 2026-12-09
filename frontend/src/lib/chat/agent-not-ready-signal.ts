import { parseApiErrorBody } from '@/lib/api/errors'
import type { AgentReadiness } from '@/lib/types/readiness'

export const AGENT_NOT_READY = 'agent_not_ready'

export interface AgentNotReadyOrigin {
  readonly agentId?: string | null
  readonly conversationId?: string | null
}

export interface AgentNotReadySignal extends AgentNotReadyOrigin {
  readonly details: AgentReadiness | null
}

type Listener = (signal: AgentNotReadySignal) => void

const listeners = new Set<Listener>()

export function onAgentNotReady(listener: Listener): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

export function announceAgentNotReady(signal: AgentNotReadySignal): void {
  for (const listener of listeners) listener(signal)
}

export function signalMatches(
  signal: AgentNotReadySignal,
  agentId: string,
  conversationId?: string | null,
): boolean {
  const agent = signal.details?.agent_id ?? signal.agentId
  if (agent) return agent === agentId
  return !!signal.conversationId && signal.conversationId === conversationId
}

export function originOfPath(path: string): AgentNotReadyOrigin {
  const agent = /^\/api\/agents\/([^/?]+)/.exec(path)?.[1]
  const conversation = /^\/api\/conversations\/([^/?]+)/.exec(path)?.[1]
  return { agentId: agent ?? null, conversationId: conversation ?? null }
}

function readinessOf(details: Record<string, unknown> | null): AgentReadiness | null {
  if (!details || !Array.isArray(details.items) || typeof details.overall !== 'string') {
    return null
  }
  return details as unknown as AgentReadiness
}

export async function announceIfAgentNotReady(
  response: Response,
  origin: AgentNotReadyOrigin = {},
): Promise<void> {
  if (response.status !== 409) return
  const { code, details } = await parseApiErrorBody(response, { clone: true })
  if (code === AGENT_NOT_READY) announceAgentNotReady({ ...origin, details: readinessOf(details) })
}
