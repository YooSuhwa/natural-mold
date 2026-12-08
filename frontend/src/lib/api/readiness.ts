import { apiFetch } from './client'
import type { AgentReadiness, ReadinessSummary } from '@/lib/types/readiness'

export const readinessApi = {
  get: (agentId: string) =>
    apiFetch<AgentReadiness>(`/api/agents/${encodeURIComponent(agentId)}/readiness?source=CHAT`),
  summary: (agentIds: readonly string[]) =>
    apiFetch<Record<string, ReadinessSummary>>('/api/agents/readiness-summary', {
      method: 'POST',
      body: JSON.stringify({ agent_ids: agentIds }),
    }),
  notifyOwner: (agentId: string) =>
    apiFetch<{ notified: number }>(
      `/api/agents/${encodeURIComponent(agentId)}/readiness/notify-owner`,
      { method: 'POST' },
    ),
}
