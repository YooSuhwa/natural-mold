'use client'

import { useMutation, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { agentsApi } from '@/lib/api/agents'
import { agentQueryKeys } from '@/lib/query-keys/agents'
import { readinessQueryKeys } from '@/lib/query-keys/readiness'
import { toolApprovalQueryKeys } from '@/lib/query-keys/tool-approval'
import type { AgentCreateRequest, AgentUpdateRequest } from '@/lib/types'
import { updateAgentConfirmingDelegation } from '@/lib/sharing/delegation-confirm-request'

function invalidateSkillLinkCounts(qc: QueryClient) {
  void qc.invalidateQueries({
    predicate: (query) => query.queryKey[0] === 'skills' && query.queryKey.length === 2,
  })
}

export function useAgents(options?: { readonly enabled?: boolean }) {
  return useQuery({
    queryKey: agentQueryKeys.all,
    queryFn: agentsApi.list,
    enabled: options?.enabled ?? true,
  })
}

export function useAgentSummaries() {
  return useQuery({ queryKey: agentQueryKeys.summary, queryFn: agentsApi.summary })
}

export function useAgent(id: string) {
  return useQuery({
    queryKey: agentQueryKeys.detail(id),
    queryFn: () => agentsApi.get(id),
    enabled: !!id,
  })
}

export function useToolManifestPreview(agentId: string, enabled: boolean) {
  return useQuery({
    queryKey: agentQueryKeys.toolManifestPreview(agentId),
    queryFn: () => agentsApi.toolManifestPreview(agentId),
    enabled: enabled && !!agentId,
    retry: false,
  })
}

export function useCreateAgent() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (data: AgentCreateRequest) => agentsApi.create(data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: agentQueryKeys.all })
      invalidateSkillLinkCounts(qc)
    },
  })
}

export function usePromptEstimate(agentId: string) {
  return useMutation({
    gcTime: 0,
    retry: false,
    mutationFn: (draft: AgentUpdateRequest) =>
      agentsApi.preview(agentId, draft, Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'),
  })
}
export function useUpdateAgent(id: string, version?: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (data: AgentUpdateRequest) => updateAgentConfirmingDelegation(id, data, version),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: agentQueryKeys.all })
      qc.invalidateQueries({ queryKey: agentQueryKeys.detail(id) })
      qc.invalidateQueries({ queryKey: readinessQueryKeys.all })
      qc.invalidateQueries({ queryKey: toolApprovalQueryKeys.all })
      invalidateSkillLinkCounts(qc)
    },
  })
}

export function useDeleteAgent() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => agentsApi.delete(id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: agentQueryKeys.all })
      invalidateSkillLinkCounts(qc)
    },
  })
}

export function useToggleFavorite() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => agentsApi.toggleFavorite(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: agentQueryKeys.all }),
  })
}

export function useGenerateAgentImage(id: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: () => agentsApi.generateImage(id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: agentQueryKeys.all })
      qc.invalidateQueries({ queryKey: agentQueryKeys.detail(id) })
    },
  })
}
