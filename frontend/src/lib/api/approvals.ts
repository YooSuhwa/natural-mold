import { apiFetch, apiFetchResponse, throwApiError } from './client'
import type {
  ApprovalPage,
  ApprovalView,
  EmergencyStopView,
  InboxDecision,
  RunState,
  RunStatusView,
  StopScope,
} from '@/lib/types/approval'

export const approvalsApi = {
  list: (status: 'pending' | 'done', parentConversationId?: string) =>
    apiFetch<ApprovalPage>(
      `/api/approvals?status=${status}${
        parentConversationId
          ? `&parent_conversation_id=${encodeURIComponent(parentConversationId)}`
          : ''
      }`,
    ),
  pendingCount: () => apiFetch<{ count: number }>('/api/approvals/pending-count'),
  decide: (id: string, decisions: InboxDecision[], signal?: AbortSignal) =>
    apiFetch<ApprovalView>(`/api/approvals/${encodeURIComponent(id)}/decision`, {
      method: 'POST',
      body: JSON.stringify({ decisions }),
      signal,
    }),
  runs: (state: RunState) =>
    apiFetch<{ items: RunStatusView[] }>(`/api/approvals/runs?state=${state}`),
}

export const emergencyStopsApi = {
  list: (active: boolean) =>
    apiFetch<{ items: EmergencyStopView[] }>(`/api/emergency-stops?active=${active}`),
  toolState: async (tenantId: string, key: string) => {
    const query = new URLSearchParams({ resource_key: key, tenant_id: tenantId })
    const response = await apiFetchResponse(`/api/emergency-stops?${query}`)
    if (!response.ok) await throwApiError(response, 'UNKNOWN_ERROR')
    const version = response.headers.get('etag')
    if (!version) throw new Error('Missing emergency stop version')
    const { items }: { items: EmergencyStopView[] } = await response.json()
    return { version, active: items.some((item) => item.status === 'active') }
  },
  stop: (scope_type: StopScope, scope_id: string, reason: string, version?: string) =>
    apiFetch<EmergencyStopView>('/api/emergency-stops', {
      method: 'POST',
      ...(scope_type === 'tool' && version ? { headers: { 'If-Match': version } } : {}),
      body: JSON.stringify(
        scope_type === 'tool'
          ? { scope_type, resource_key: scope_id, reason }
          : { scope_type, scope_id, reason },
      ),
    }),
  release: (id: string, reason: string) =>
    apiFetch<EmergencyStopView>(`/api/emergency-stops/${encodeURIComponent(id)}/release`, {
      method: 'POST',
      body: JSON.stringify({ reason }),
    }),
}
