import { apiFetch } from './client'
import type { ToolApprovalView, ToolGrant } from '@/lib/types/tool-approval'

const grants = (conversationId: string) =>
  `/api/conversations/${encodeURIComponent(conversationId)}/tool-grants`

export const toolApprovalApi = {
  patch: (
    agentId: string,
    revision: number,
    changes: { key: string; mode: string | null; rule?: unknown }[],
  ) =>
    apiFetch<ToolApprovalView>(`/api/agents/${encodeURIComponent(agentId)}/tool-approval`, {
      method: 'PATCH',
      headers: { 'If-Match': `"${revision}"` },
      body: JSON.stringify({ changes }),
    }),
  view: (agentId: string) =>
    apiFetch<ToolApprovalView>(`/api/agents/${encodeURIComponent(agentId)}/tool-approval`),
  grants: (conversationId: string) => apiFetch<ToolGrant[]>(grants(conversationId)),
  grant: (conversationId: string, tool: string) =>
    apiFetch<ToolGrant>(grants(conversationId), { method: 'POST', body: JSON.stringify({ tool }) }),
  revoke: (conversationId: string, tool: string) =>
    apiFetch<void>(`${grants(conversationId)}/${encodeURIComponent(tool)}`, { method: 'DELETE' }),
}
