import { apiFetch } from './client'
import type { HealthCheckEntry, HealthTargetKind, RunHealthCheckInput } from '@/lib/types/health'

const DEFAULT_HISTORY_LIMIT = 30

export const healthApi = {
  listModels: () => apiFetch<HealthCheckEntry[]>('/api/health/models'),

  listMcpServers: () => apiFetch<HealthCheckEntry[]>('/api/health/mcp-servers'),

  history: (
    targetKind: HealthTargetKind,
    targetId: string,
    limit: number = DEFAULT_HISTORY_LIMIT,
  ) => {
    const qs = new URLSearchParams({
      target_kind: targetKind,
      target_id: targetId,
      limit: String(limit),
    })
    return apiFetch<HealthCheckEntry[]>(`/api/health/history?${qs}`)
  },

  runCheck: ({ targetKind, targetId, credentialId }: RunHealthCheckInput) => {
    const qs = new URLSearchParams({
      target_kind: targetKind,
      target_id: targetId,
    })
    if (credentialId) qs.set('credential_id', credentialId)
    return apiFetch<HealthCheckEntry>(`/api/health/check?${qs}`, {
      method: 'POST',
    })
  },
}
