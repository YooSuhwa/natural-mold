'use client'

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import {
  agentGuardrailsApi,
  guardrailsApi,
  registrationApi,
  toolPoliciesApi,
} from '@/lib/api/guardrails'
import { agentQueryKeys } from '@/lib/query-keys/agents'
import { gateReviewKeys } from '@/lib/query-keys/gate-review'
import { tenantAdminKeys } from '@/lib/query-keys/tenant-admin'
import { toolApprovalQueryKeys } from '@/lib/query-keys/tool-approval'
import type {
  AgentGuardrailsUpdate,
  ConversationGatePreferences,
  GateReviewItem,
  GuardrailPolicyUpdate,
  GuardrailTemplateCreate,
  GuardrailTemplateUpdate,
  RegistrationSettingsUpdate,
  ToolPolicyUpdate,
  ToolTierUpdate,
} from '@/lib/types/guardrails'
import { useTenantMutation } from './use-tenant-admin'

function byMessage({ items }: { items: GateReviewItem[] }) {
  const groups = new Map<string, GateReviewItem[]>()
  for (const item of items) {
    const group = groups.get(item.message_id) ?? []
    group.push(item)
    groups.set(item.message_id, group)
  }
  return groups
}

export function useGateReviews(
  userId: string,
  conversationId: string,
  refreshKey: string | null,
  optedIn: boolean,
) {
  return useQuery({
    queryKey: gateReviewKeys.list(userId, conversationId, refreshKey),
    queryFn: () => guardrailsApi.getGateReviews(conversationId),
    enabled: optedIn,
    select: byMessage,
    retry: false,
    gcTime: 0,
    refetchInterval: 30_000,
  })
}

export function useSubmitGateReview(userId: string, conversationId: string, item: GateReviewItem) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (correct: boolean) =>
      guardrailsApi.submitGateReview(
        conversationId,
        {
          audit_event_id: item.audit_event_id,
          entity: item.entity,
          correct,
        },
        item.updated_at,
      ),
    onSettled: () =>
      client.invalidateQueries({ queryKey: gateReviewKeys.all(userId, conversationId) }),
  })
}

export function useGateSummary(tenantId: string, isAdmin: boolean) {
  return useQuery({
    queryKey: tenantAdminKeys.gateSummary(tenantId),
    queryFn: () => guardrailsApi.getGateSummary(tenantId),
    enabled: isAdmin,
    retry: false,
    staleTime: 0,
    refetchInterval: 30_000,
  })
}

export function useConversationGateSettings(tenantId: string) {
  return useQuery({
    queryKey: tenantAdminKeys.conversationGate(tenantId),
    queryFn: () => guardrailsApi.getConversationGate(tenantId),
    retry: false,
    refetchInterval: (query) => {
      const paths = query.state.data?.effective
      const active = [paths?.web_ingress, paths?.web_output].some(
        (status) => status === 'observe' || status === 'enforce' || status === 'paused',
      )
      return active ? 30_000 : false
    },
  })
}

export function usePreviewConversationGate(tenantId: string) {
  return useMutation({
    mutationFn: (draft: ConversationGatePreferences) =>
      guardrailsApi.previewConversationGate(tenantId, draft),
  })
}

export function useUpdateConversationGateSettings(tenantId: string) {
  return useTenantMutation(
    tenantId,
    ({ data, version }: { data: ConversationGatePreferences; version: string }) =>
      guardrailsApi.putConversationGate(tenantId, data, version),
  )
}

export function useGuardrailPolicy(tenantId: string) {
  return useQuery({
    queryKey: tenantAdminKeys.guardrails(tenantId),
    queryFn: () => guardrailsApi.getPolicy(tenantId),
    retry: false,
  })
}

export function useGuardrailTemplates(tenantId: string, enabled: boolean) {
  return useQuery({
    queryKey: tenantAdminKeys.guardrailTemplates(tenantId),
    queryFn: () => guardrailsApi.listTemplates(tenantId),
    enabled,
    retry: false,
  })
}

export function useGuardrailTemplateVersions(tenantId: string, templateId: string) {
  return useQuery({
    queryKey: tenantAdminKeys.guardrailTemplateVersions(tenantId, templateId),
    queryFn: () => guardrailsApi.listVersions(tenantId, templateId),
    retry: false,
  })
}

export function useUpdateGuardrailPolicy(tenantId: string) {
  return useTenantMutation(
    tenantId,
    ({ data, version }: { data: GuardrailPolicyUpdate; version: string }) =>
      guardrailsApi.putPolicy(tenantId, data, version),
  )
}

interface TemplateVersion {
  id: string
  version: string
}

export function useGuardrailTemplateMutations(tenantId: string) {
  return {
    create: useTenantMutation(tenantId, (data: GuardrailTemplateCreate) =>
      guardrailsApi.createTemplate(tenantId, data),
    ),
    update: useTenantMutation(
      tenantId,
      ({ id, data, version }: { id: string; data: GuardrailTemplateUpdate; version: string }) =>
        guardrailsApi.updateTemplate(tenantId, id, data, version),
    ),
    publish: useTenantMutation(tenantId, ({ id, version }: TemplateVersion) =>
      guardrailsApi.publishTemplate(tenantId, id, version),
    ),
    revert: useTenantMutation(
      tenantId,
      ({ id, target, version }: TemplateVersion & { target: number }) =>
        guardrailsApi.revertTemplate(tenantId, id, target, version),
    ),
    archive: useTenantMutation(tenantId, ({ id, version }: TemplateVersion) =>
      guardrailsApi.archiveTemplate(tenantId, id, version),
    ),
  }
}

export function useToolPolicies(tenantId: string) {
  return useQuery({
    queryKey: tenantAdminKeys.toolPolicies(tenantId),
    queryFn: () => toolPoliciesApi.list(tenantId),
    retry: false,
  })
}

export function useToolPolicyTargets(tenantId: string, enabled: boolean) {
  return useQuery({
    queryKey: tenantAdminKeys.toolPolicyTargets(tenantId),
    queryFn: () => toolPoliciesApi.targets(tenantId),
    enabled,
    retry: false,
  })
}

interface ToolPolicyInput {
  key: string
  data: ToolPolicyUpdate
}

export function useSaveToolPolicy(tenantId: string) {
  const queryClient = useQueryClient()
  return useTenantMutation(
    tenantId,
    async ({ key, data, version }: ToolPolicyInput & { version: string }) => {
      const saved = await toolPoliciesApi.save(tenantId, key, data, version)
      void queryClient.invalidateQueries({ queryKey: toolApprovalQueryKeys.all })
      return saved
    },
  )
}

export function useSetToolTier(tenantId: string) {
  const queryClient = useQueryClient()
  return useTenantMutation(
    tenantId,
    async (input: { key: string; data: ToolTierUpdate; version: string }) => {
      const saved = await toolPoliciesApi.setTier(tenantId, input.key, input.data, input.version)
      void queryClient.invalidateQueries({ queryKey: toolApprovalQueryKeys.all })
      return saved
    },
  )
}

export function useToolPolicyImpact(tenantId: string) {
  return useMutation({
    mutationFn: ({ key, data }: ToolPolicyInput) => toolPoliciesApi.impact(tenantId, key, data),
  })
}

export function useRegistrationSettings(tenantId: string) {
  return useQuery({
    queryKey: tenantAdminKeys.registration(tenantId),
    queryFn: () => registrationApi.get(tenantId),
    retry: false,
  })
}

export function useUpdateRegistrationSettings(tenantId: string) {
  return useTenantMutation(
    tenantId,
    ({ data, version }: { data: RegistrationSettingsUpdate; version: string }) =>
      registrationApi.put(tenantId, data, version),
  )
}

export function useAgentGuardrails(agentId: string) {
  return useQuery({
    queryKey: agentQueryKeys.guardrails(agentId),
    queryFn: () => agentGuardrailsApi.get(agentId),
    retry: false,
  })
}

export function useUpdateAgentGuardrails(agentId: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (data: AgentGuardrailsUpdate) => agentGuardrailsApi.put(agentId, data),
    onSuccess: (result) => queryClient.setQueryData(agentQueryKeys.guardrails(agentId), result),
  })
}
