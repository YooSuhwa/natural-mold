import { apiFetch } from './client'
import type {
  HealthCheckEntry,
  HealthSummaryEntry,
  HealthTargetKind,
  RunHealthCheckInput,
} from '@/lib/types/health'

const DEFAULT_HISTORY_LIMIT = 30

export const healthApi = {
  listModels: () => apiFetch<HealthSummaryEntry[]>('/api/health/models'),

  resetModel: (modelId: string, version: string) =>
    apiFetch<void>('/api/health/models/' + encodeURIComponent(modelId) + '/reset', {
      method: 'POST',
      headers: { 'If-Match': JSON.stringify(version) },
    }),

  listMcpServers: () => apiFetch<HealthSummaryEntry[]>('/api/health/mcp-servers'),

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
