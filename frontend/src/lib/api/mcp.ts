import type { ToolTier, ToolTierUpdate } from '@/lib/types/guardrails'
import { apiFetch } from './client'
import { readToolDetail } from './tool-tier'
import type { RegistrationStatus } from '@/lib/types/approval'
import type { ToolApprovalToolV1 } from '@/lib/types/runtime-policy'
import type {
  McpDiscoverResult,
  McpExportResponse,
  McpFromRegistryRequest,
  McpImportRequest,
  McpImportResult,
  McpProbeRequest,
  McpProbeResult,
  McpRegistryEntry,
  McpServer,
  McpServerCreateRequest,
  McpServerDetail,
  McpServerUpdateRequest,
  McpTestResult,
  McpTool,
  McpToolBlock,
  McpToolReviewDecision,
  McpToolWithServer,
} from '@/lib/types/mcp'

export const mcpApi = {
  list: () => apiFetch<McpServer[]>('/api/mcp-servers'),
  get: async (id: string): Promise<McpServerDetail> => {
    const { detail, tierVersion } = await readToolDetail<McpServerDetail>(`/api/mcp-servers/${id}`)
    return { ...detail, tools: detail.tools.map((tool) => ({ ...tool, tierVersion })) }
  },
  create: (data: McpServerCreateRequest) =>
    apiFetch<McpServer>('/api/mcp-servers', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  update: (id: string, data: McpServerUpdateRequest) =>
    apiFetch<McpServer>(`/api/mcp-servers/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  delete: (id: string) => apiFetch<void>(`/api/mcp-servers/${id}`, { method: 'DELETE' }),
  test: (id: string) => apiFetch<McpTestResult>(`/api/mcp-servers/${id}/test`, { method: 'POST' }),
  reviewTool: (
    serverId: string,
    toolId: string,
    data: { decision: McpToolReviewDecision; fingerprint: string },
  ) =>
    apiFetch<McpTool>(`/api/mcp-servers/${serverId}/tools/${toolId}/review`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  setApprovalDefault: (serverId: string, value: ToolApprovalToolV1 | null) =>
    apiFetch<McpServer>(`/api/mcp-servers/${serverId}/approval-default`, {
      method: 'PUT',
      body: JSON.stringify({ default: value }),
    }),
  setToolTier: (serverId: string, toolId: string, data: ToolTierUpdate, version: string) =>
    apiFetch<ToolTier>(`/api/mcp-servers/${serverId}/tools/${toolId}/risk-tier`, {
      method: 'PUT',
      headers: { 'If-Match': version },
      body: JSON.stringify(data),
    }),
  setToolApprovalDefault: (serverId: string, toolId: string, value: ToolApprovalToolV1 | null) =>
    apiFetch<McpTool>(`/api/mcp-servers/${serverId}/tools/${toolId}/approval-default`, {
      method: 'PUT',
      body: JSON.stringify({ default: value }),
    }),
  registration: (serverId: string) =>
    apiFetch<RegistrationStatus>(`/api/mcp-servers/${serverId}/registration`),
  requestRegistration: (serverId: string) =>
    apiFetch<RegistrationStatus>(`/api/mcp-servers/${serverId}/registration`, { method: 'POST' }),
  listToolBlocks: (serverId: string, toolId: string) =>
    apiFetch<{ items: McpToolBlock[] }>(`/api/mcp-servers/${serverId}/tools/${toolId}/blocks`),
  blockTool: (
    serverId: string,
    toolId: string,
    data: { principal_type: 'user' | 'group'; principal_id: string },
  ) =>
    apiFetch<McpToolBlock>(`/api/mcp-servers/${serverId}/tools/${toolId}/blocks`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  unblockTool: (serverId: string, toolId: string, grantId: string) =>
    apiFetch<void>(`/api/mcp-servers/${serverId}/tools/${toolId}/blocks/${grantId}`, {
      method: 'DELETE',
    }),
  discover: (id: string) =>
    apiFetch<McpDiscoverResult>(`/api/mcp-servers/${id}/discover`, {
      method: 'POST',
    }),
  probe: (data: McpProbeRequest) =>
    apiFetch<McpProbeResult>('/api/mcp-servers/probe', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  listAllTools: () => apiFetch<McpToolWithServer[]>('/api/mcp-servers/all-tools'),

  listRegistry: () => apiFetch<McpRegistryEntry[]>('/api/mcp-server-types'),
  createFromRegistry: (data: McpFromRegistryRequest) =>
    apiFetch<McpServer>('/api/mcp-servers/from-registry', {
      method: 'POST',
      body: JSON.stringify(data),
    }),

  importServers: (payload: McpImportRequest) =>
    apiFetch<McpImportResult>('/api/mcp-servers/import', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  exportServers: () => apiFetch<McpExportResponse>('/api/mcp-servers/export'),
}
